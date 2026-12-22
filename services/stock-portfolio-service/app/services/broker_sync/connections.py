"""Connection bookkeeping: preflight, hosted link, exchange, verification, and account toggles."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from shared_lib.plaid_link.cipher import TokenCipher
from shared_lib.plaid_link.client import PlaidApiError, PlaidClient, PlaidTransportError
from shared_lib.plaid_link.link import check_purpose, products_for

from app.models.broker_sync import (
    CONNECTION_ENVIRONMENTS,
    BrokerConnection,
    BrokerConnectionAccount,
)
from app.models.portfolio import Broker

from .plaid_source import PlaidSource
from .source import BrokerSource, LinkMode

_VALID_BROKERS = frozenset(b.value for b in Broker)
_EXCHANGE_RETRY_KINDS = frozenset({"timeout", "connection"})
_MAX_EXCHANGE_RETRIES = 2
# Plaid codes that mean the person has to log in again (repair is update-mode `relink`).
LOGIN_REQUIRED_CODES = frozenset(
    {
        "ITEM_LOGIN_REQUIRED",
        "ITEM_LOCKED",
        "USER_SETUP_REQUIRED",
        "INVALID_CREDENTIALS",
        "USER_PERMISSION_REVOKED",
    }
)


class BrokerSyncError(Exception):
    """Base error for connection lifecycle operations."""


class ProductionItemNotConfirmed(BrokerSyncError):
    """Raised when a production link is started without explicit confirmation."""


class EnvironmentMismatch(BrokerSyncError):
    """Raised when a connection's environment differs from the client's environment."""


class MissingTokenError(BrokerSyncError):
    """Raised when an operation requires a stored token that is absent."""


class AlreadyLinked(BrokerSyncError):
    """Raised when `complete` is asked to exchange for a connection that already holds a token."""


class ConnectionDisabled(BrokerSyncError):
    """Raised when an operation is asked of a connection the owner has disabled."""


class TokenVerificationError(BrokerSyncError):
    """Raised when a newly stored token fails its post-commit decrypt check."""


@dataclass(frozen=True)
class VerifyResult:
    status: str  # "active" | "unverified" | "login_required" | "retry_later"
    institution_id: str | None = None
    problems: tuple[str, ...] = ()
    accounts_enabled: int = 0
    accounts_total: int = 0
    automatic: bool = False
    automatic_reason: str | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class CompleteResult:
    status: str  # "not_finished" | "error" | "active" | "unverified" | "retry_later"
    reason: str | None = None
    verify: VerifyResult | None = None


def _as_source(source: BrokerSource | PlaidClient) -> BrokerSource:
    if isinstance(source, PlaidClient):
        return PlaidSource(source)
    return source


def _ensure_env_matches(connection: BrokerConnection, source: BrokerSource) -> None:
    if connection.environment != source.env:
        raise EnvironmentMismatch(
            f"connection {connection.id} has environment {connection.environment!r}, "
            f"but client is configured for {source.env!r}"
        )


def _parse_iso_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def preflight(
    db: Session,
    cipher: TokenCipher,
    *,
    broker: str | Broker,
    purpose: str = "brokerage",
    environment: str = "sandbox",
) -> BrokerConnection:
    """Validate purpose, broker, environment, cipher, and DB writeability before Plaid is called."""
    products_for(purpose)

    broker_value = broker.value if isinstance(broker, Broker) else str(broker)
    if broker_value not in _VALID_BROKERS:
        raise ValueError(f"unknown broker: {broker_value!r}")

    if environment not in CONNECTION_ENVIRONMENTS:
        raise ValueError(f"unsupported environment: {environment!r}")

    cipher.self_test()

    conn = BrokerConnection(
        purpose=purpose,
        broker=broker_value,
        source="plaid",
        environment=environment,
        status="pending",
    )
    db.add(conn)
    db.commit()
    conn_id = conn.id
    db.expire(conn)
    return db.query(BrokerConnection).filter(BrokerConnection.id == conn_id).one()


def start_link(
    db: Session,
    source: BrokerSource | PlaidClient,
    cipher: TokenCipher,
    connection: BrokerConnection,
    *,
    new_production_item: bool = False,
) -> str:
    """Create a Hosted Link session, store its encrypted link token, and return the URL."""
    src = _as_source(source)
    _ensure_env_matches(connection, src)

    if connection.environment == "production" and not new_production_item:
        raise ProductionItemNotConfirmed(
            "production link requires new_production_item=True"
        )

    session = src.create_link(
        mode=LinkMode.NEW,
        purpose=connection.purpose,
        client_user_id=f"homehub-conn-{connection.id}",
    )
    connection.link_token_enc = cipher.encrypt(session.link_token)
    connection.link_expires_at = _parse_iso_datetime(session.expiration)
    db.commit()
    return session.hosted_link_url


def complete_link(
    db: Session,
    source: BrokerSource | PlaidClient,
    cipher: TokenCipher,
    connection: BrokerConnection,
) -> CompleteResult:
    """Read public token, exchange, commit encrypted credentials, round-trip check, then verify."""
    src = _as_source(source)
    _ensure_env_matches(connection, src)

    # A stored access token is never replaced: an exchange here could overwrite the only copy of
    # the token of an Item that cannot be linked again without using another slot.
    if connection.access_token_enc:
        raise AlreadyLinked(
            f"connection {connection.id} already holds a token; use verify (or relink then verify)"
        )
    if not connection.link_token_enc:
        raise MissingTokenError(f"connection {connection.id} has no stored link token")

    # Decrypt before any Plaid call so a key mismatch fails with zero transport calls.
    link_token = cipher.decrypt(connection.link_token_enc)

    public_tokens = src.read_public_tokens(link_token)
    if not public_tokens:
        return CompleteResult(status="not_finished")
    if len(public_tokens) > 1:
        return CompleteResult(status="error", reason="multiple_items")

    public_token = public_tokens[0]
    attempt = 0
    while True:
        try:
            exchanged = src.complete_link(public_token)
            break
        except PlaidTransportError as exc:
            if exc.kind in _EXCHANGE_RETRY_KINDS and attempt < _MAX_EXCHANGE_RETRIES:
                attempt += 1
                continue
            raise

    connection.access_token_enc = cipher.encrypt(exchanged.access_token)
    connection.item_id_enc = cipher.encrypt(exchanged.item_id)
    connection.status = "unverified"
    db.commit()

    conn_id = connection.id
    db.expire(connection)
    reloaded = db.query(BrokerConnection).filter(BrokerConnection.id == conn_id).one()

    if not reloaded.access_token_enc or not reloaded.item_id_enc:
        raise TokenVerificationError("stored encrypted credentials are missing after commit")
    if (
        cipher.decrypt(reloaded.access_token_enc) != exchanged.access_token
        or cipher.decrypt(reloaded.item_id_enc) != exchanged.item_id
    ):
        raise TokenVerificationError("stored credentials failed post-commit decrypt check")

    verify_res = verify(db, src, cipher, reloaded)
    return CompleteResult(status=verify_res.status, verify=verify_res)


def verify(
    db: Session,
    source: BrokerSource | PlaidClient,
    cipher: TokenCipher,
    connection: BrokerConnection,
) -> VerifyResult:
    """Verify an Item's products and accounts; never clears a stored token on any error."""
    src = _as_source(source)
    _ensure_env_matches(connection, src)

    if connection.status == "disabled":
        raise ConnectionDisabled(f"connection {connection.id} is disabled")
    if not connection.access_token_enc:
        raise MissingTokenError(f"connection {connection.id} has no stored access token")

    # Decrypt before any Plaid call so a key mismatch fails with zero transport calls.
    access_token = cipher.decrypt(connection.access_token_enc)

    try:
        status = src.item_status(access_token)
        accounts = src.list_accounts(access_token)
    except PlaidTransportError as exc:
        connection.last_error_code = exc.kind
        db.commit()
        return VerifyResult(status="retry_later", error_code=exc.kind)
    except PlaidApiError as exc:
        connection.last_error_code = exc.error_code
        if exc.is_transient:
            db.commit()
            return VerifyResult(status="retry_later", error_code=exc.error_code)
        # Not transient: the connection is not usable as it stands. The token stays where it is.
        return _not_usable(db, connection, exc.error_code)

    connection.institution_id = status.institution_id
    if status.error_code:
        # /item/get answered, but the Item itself reports an error (login needed, for example).
        connection.last_error_code = status.error_code
        return _not_usable(db, connection, status.error_code)

    problems = check_purpose(connection.purpose, status)
    if problems:
        connection.status = "unverified"
        db.commit()
        return VerifyResult(
            status="unverified",
            institution_id=status.institution_id,
            problems=tuple(problems),
        )

    connection.last_error_code = None

    existing_rows = (
        db.query(BrokerConnectionAccount)
        .filter(BrokerConnectionAccount.connection_id == connection.id)
        .all()
    )
    existing_by_source_id = {row.source_account_id: row for row in existing_rows}

    for acc in accounts:
        row = existing_by_source_id.get(acc.account_id)
        if row is not None:
            row.mask = acc.mask
            row.name = acc.name
            row.type = acc.type
            row.subtype = acc.subtype
        else:
            db.add(
                BrokerConnectionAccount(
                    connection_id=connection.id,
                    source_account_id=acc.account_id,
                    mask=acc.mask,
                    name=acc.name,
                    type=acc.type,
                    subtype=acc.subtype,
                    enabled=(acc.type == "investment"),
                )
            )

    connection.status = "active"
    automatic_reason: str | None = None
    if connection.environment != "production":
        connection.automatic = False
        automatic_reason = "sandbox connections cannot be automatic"
    elif not connection.automatic:
        other_auto = (
            db.query(BrokerConnection)
            .filter(
                BrokerConnection.broker == connection.broker,
                BrokerConnection.automatic.is_(True),
                BrokerConnection.id != connection.id,
            )
            .first()
        )
        if other_auto is None:
            connection.automatic = True
        else:
            connection.automatic = False
            automatic_reason = (
                f"broker {connection.broker} already has an automatic connection "
                f"(id={other_auto.id})"
            )

    db.commit()

    all_accounts = (
        db.query(BrokerConnectionAccount)
        .filter(BrokerConnectionAccount.connection_id == connection.id)
        .all()
    )
    enabled_count = sum(1 for row in all_accounts if row.enabled)
    return VerifyResult(
        status="active",
        institution_id=connection.institution_id,
        accounts_enabled=enabled_count,
        accounts_total=len(all_accounts),
        automatic=connection.automatic,
        automatic_reason=automatic_reason,
    )


def _not_usable(db: Session, connection: BrokerConnection, error_code: str) -> VerifyResult:
    """Record why a connection cannot be used. Never touches the stored token."""
    connection.status = "login_required" if error_code in LOGIN_REQUIRED_CODES else "unverified"
    db.commit()
    return VerifyResult(
        status=connection.status,
        institution_id=connection.institution_id,
        problems=(f"plaid reports {error_code}",),
        error_code=error_code,
    )


def start_relink(
    db: Session,
    source: BrokerSource | PlaidClient,
    cipher: TokenCipher,
    connection: BrokerConnection,
) -> str:
    """Create an update-mode Hosted Link URL from the stored access token."""
    src = _as_source(source)
    _ensure_env_matches(connection, src)

    if not connection.access_token_enc:
        raise MissingTokenError(f"connection {connection.id} has no stored access token")

    # Decrypt before any Plaid call so a key mismatch fails with zero transport calls.
    access_token = cipher.decrypt(connection.access_token_enc)

    session = src.create_link(
        mode=LinkMode.UPDATE,
        purpose=connection.purpose,
        client_user_id=f"homehub-conn-{connection.id}",
        access_token=access_token,
    )
    connection.link_token_enc = cipher.encrypt(session.link_token)
    connection.link_expires_at = _parse_iso_datetime(session.expiration)
    db.commit()
    return session.hosted_link_url


def set_account_enabled(
    db: Session,
    connection: BrokerConnection,
    source_account_id: str,
    enabled: bool,
) -> BrokerConnectionAccount:
    """Enable or disable a stored source account on a connection."""
    account = (
        db.query(BrokerConnectionAccount)
        .filter(
            BrokerConnectionAccount.connection_id == connection.id,
            BrokerConnectionAccount.source_account_id == source_account_id,
        )
        .first()
    )
    if account is None:
        raise LookupError(
            f"account {source_account_id!r} not found on connection {connection.id}"
        )
    account.enabled = bool(enabled)
    db.commit()
    return account


def list_connections(db: Session) -> list[BrokerConnection]:
    """Return all broker connections ordered by id."""
    return db.query(BrokerConnection).order_by(BrokerConnection.id.asc()).all()
