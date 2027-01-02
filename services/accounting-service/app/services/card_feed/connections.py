"""Card feed connection lifecycle: keygen, preflight, hosted link, exchange, verify, and relink.

Mirrors the broker sync connection rules while keeping the card feed independent: its own tables, its own key file,
and only the endpoints in ``settings.ALLOWED_PATHS``. Never writes link or exchange answers to ``feed_sync_raw`` and
never reads or writes ``ledger_entry``.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from shared_lib.plaid_link.cipher import TokenCipher, TokenDecryptError, generate_key_file
from shared_lib.plaid_link.client import PlaidApiError, PlaidTransportError
from shared_lib.plaid_link.link import ExchangedItem, ItemStatus
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.card_feed import (
    FEED_ENVIRONMENTS,
    FEED_LINKED_STATES,
    FeedConnection,
    FeedConnectionAccount,
    FeedSyncRaw,
    FeedSyncRun,
    FeedTransaction,
)
from app.models.ledger import Account

from . import settings
from .locks import connection_sync_lock
from .source import PlaidCardSource

logger = logging.getLogger(__name__)

_EXCHANGE_RETRY_KINDS = frozenset({"timeout", "connection"})
_MAX_EXCHANGE_RETRIES = 2
_MAX_LABEL = 32
EXPECTED_PRODUCTS = frozenset({"transactions"})
HISTORY_COMPLETE = "HISTORICAL_UPDATE_COMPLETE"
DEFAULT_PRUNE_DAYS = 90
HANDOVER_OVERLAP_DAYS = 7
CONSENT_REMINDER_DAYS = (30, 7, 1)
LEDGER_TZ = ZoneInfo("Asia/Taipei")

# Plaid codes that mean the person has to log in again (repair is update-mode `relink`).
LOGIN_REQUIRED_CODES = frozenset(
    {"ITEM_LOGIN_REQUIRED", "ITEM_LOCKED", "USER_SETUP_REQUIRED", "INVALID_CREDENTIALS", "USER_PERMISSION_REVOKED"}
)


class CardFeedError(Exception):
    """Base class of the card feed's own refusals. Its text never holds a token, an item id or a row's content."""


class ProductionItemNotConfirmed(CardFeedError):
    """Raised when a production link is started without explicit confirmation."""


class EnvironmentMismatch(CardFeedError):
    """The connection belongs to another provider environment than the client in use."""


class MissingToken(CardFeedError):
    """The connection has no stored token required for the operation."""


class AlreadyLinked(CardFeedError):
    """Raised when `complete` is asked to exchange for a connection that already holds a token."""


class ConnectionDisabled(CardFeedError):
    """Raised when an operation is asked of a disabled connection."""


class StoredTokenUnreadable(CardFeedError):
    """Raised when a token already stored in the table cannot be decrypted with the key in use."""


class ConnectionBusy(CardFeedError):
    """A sync of the connection is running; its configuration cannot be changed right now."""


class LinkBusy(CardFeedError):
    """Another command is working on the same link session right now."""


class ChoicePending(CardFeedError):
    """Raised when a connection is one of several Items from one link session and none is chosen yet."""


class TokenVerificationError(CardFeedError):
    """Raised when a newly stored token fails its post-commit decrypt check."""


class LinkSessionExpired(CardFeedError):
    """Raised when `complete` finds no completed login and the stored link session has expired."""


class AccountConfigError(CardFeedError):
    """Raised when mapping or toggling a provider account violates card feed rules."""


class HistoryNotReady(CardFeedError):
    """Raised when `confirm-history` is called before historical sync has finished."""


@dataclass(frozen=True)
class VerifyResult:
    status: str  # "active" | "unverified" | "login_required" | "retry_later"
    institution_id: str | None = None
    problems: tuple[str, ...] = ()
    accounts_enabled: int = 0
    accounts_total: int = 0
    error_code: str | None = None
    accounts: tuple[tuple[str, str], ...] = ()  # (name, mask) only; never source account ids
    restored_from_login_required: bool = False
    unshared_accounts: tuple[tuple[str, str], ...] = ()
    unshared_enabled_accounts: tuple[tuple[str, str], ...] = ()
    disabled_non_credit_accounts: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class LinkCandidate:
    """One Item of a link session that returned several. Carries no token and no source account id."""

    connection_id: int
    has_token: bool = True
    institution_id: str | None = None
    accounts: tuple[tuple[str, str], ...] = ()  # (name, mask)
    error_code: str | None = None


@dataclass(frozen=True)
class CompleteResult:
    # "not_finished" | "multiple_items" | "active" | "unverified" | "login_required" | "retry_later"
    status: str
    reason: str | None = None
    verify: VerifyResult | None = None
    candidates: tuple[LinkCandidate, ...] = ()
    failed_exchanges: tuple[str, ...] = ()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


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
    return dt.astimezone(timezone.utc)


def _ensure_env_matches(connection: FeedConnection, source: PlaidCardSource) -> None:
    if connection.environment != source.env:
        raise EnvironmentMismatch(
            f"connection {connection.id} is a {connection.environment} connection; the client in use is {source.env}"
        )


def create_key_file(environ: Mapping[str, str] | None = None) -> Path:
    """Create the card feed Fernet key file at CARD_FEED_TOKEN_KEY_FILE (mode 600); never overwrites."""
    return generate_key_file(settings.get_key_file_path(environ))


def ensure_stored_tokens_readable(db: Session, cipher: TokenCipher) -> None:
    """Refuse to proceed if the key in use cannot decrypt an already stored token."""
    rows = (
        db.query(FeedConnection)
        .filter(FeedConnection.access_token_enc.isnot(None))
        .order_by(FeedConnection.id)
        .all()
    )
    for row in rows:
        try:
            cipher.decrypt(row.access_token_enc)
            if row.item_id_enc:
                cipher.decrypt(row.item_id_enc)
        except TokenDecryptError:
            raise StoredTokenUnreadable(
                f"the key in use cannot read the stored token of connection {row.id}; "
                "put the right key file in place before making a new link"
            ) from None


def preflight(
    db: Session,
    cipher: TokenCipher,
    *,
    label: str,
    environment: str = "sandbox",
) -> FeedConnection:
    """Validate label, environment, cipher, and database writeability before calling the provider."""
    cleaned = label.strip()
    if not cleaned or len(cleaned) > _MAX_LABEL or "\x00" in cleaned:
        raise CardFeedError(f"label must be 1 to {_MAX_LABEL} characters")
    if environment not in FEED_ENVIRONMENTS:
        raise CardFeedError(f"unsupported environment: {environment!r}")

    cipher.self_test()
    ensure_stored_tokens_readable(db, cipher)

    conn = FeedConnection(
        purpose=settings.PURPOSE,
        label=cleaned,
        source="plaid",
        environment=environment,
        status="pending",
    )
    db.add(conn)
    db.commit()
    conn_id = conn.id
    db.expire(conn)
    return db.query(FeedConnection).filter(FeedConnection.id == conn_id).one()


def start_link(
    db: Session,
    source: PlaidCardSource,
    cipher: TokenCipher,
    connection: FeedConnection,
    *,
    production_ok: bool = False,
) -> str:
    """Create a Hosted Link session, store its encrypted link token and expiration, and return the URL."""
    _ensure_env_matches(connection, source)
    if connection.environment == "production" and not production_ok:
        raise ProductionItemNotConfirmed("production link requires --production-ok")
    if connection.access_token_enc:
        raise AlreadyLinked(
            f"connection {connection.id} already holds a token; use verify (or relink then verify)"
        )

    session = source.create_link(client_user_id=f"homehub-card-conn-{connection.id}")
    connection.link_token_enc = cipher.encrypt(session.link_token)
    connection.link_expires_at = _parse_iso_datetime(session.expiration)
    db.commit()
    return session.hosted_link_url


def complete_link(
    db: Session,
    source: PlaidCardSource,
    cipher: TokenCipher,
    connection: FeedConnection,
    *,
    now: datetime | None = None,
) -> CompleteResult:
    """Read public token, exchange, commit encrypted credentials FIRST, round-trip check, then verify."""
    _ensure_env_matches(connection, source)
    with connection_sync_lock(db, connection.link_group or connection.id) as acquired:
        if not acquired:
            raise LinkBusy(
                f"another command is working on connection {connection.id}; run this again when it has finished"
            )
        try:
            db.refresh(connection)
            return _complete_link_locked(db, source, cipher, connection, now=now)
        except Exception:
            db.rollback()
            raise


def _complete_link_locked(
    db: Session,
    source: PlaidCardSource,
    cipher: TokenCipher,
    connection: FeedConnection,
    *,
    now: datetime | None = None,
) -> CompleteResult:
    if connection.status == "disabled":
        raise ConnectionDisabled(f"connection {connection.id} is disabled")
    resuming_choice = connection.status == "choice_pending"
    if connection.access_token_enc and not resuming_choice:
        raise AlreadyLinked(
            f"connection {connection.id} already holds a token; use verify (or relink then verify)"
        )
    if not connection.link_token_enc:
        raise MissingToken(f"connection {connection.id} has no stored link token")

    # Decrypt before any provider call so a key mismatch fails with zero transport calls.
    link_token = cipher.decrypt(connection.link_token_enc)

    public_tokens = source.read_public_tokens(link_token)
    if not public_tokens:
        expires = _as_utc(connection.link_expires_at)
        if expires is not None and expires <= (now or _utcnow()):
            raise LinkSessionExpired(
                f"connection {connection.id}: link session has expired; start a new link"
            )
        return CompleteResult(status="not_finished")
    if len(public_tokens) > 1 or resuming_choice:
        return _store_every_item(db, source, cipher, connection, public_tokens)

    exchanged = _exchange(source, public_tokens[0])
    reloaded = _store_item(db, cipher, connection, exchanged, status="unverified")
    verify_res = _verify_locked(db, source, cipher, reloaded)
    return CompleteResult(status=verify_res.status, verify=verify_res)


def _exchange(source: PlaidCardSource, public_token: str) -> ExchangedItem:
    """Exchange one public token; a timeout or connection drop is retried with the same token."""
    attempt = 0
    while True:
        try:
            return source.exchange_public_token(public_token)
        except PlaidTransportError as exc:
            if exc.kind in _EXCHANGE_RETRY_KINDS and attempt < _MAX_EXCHANGE_RETRIES:
                attempt += 1
                continue
            raise


def _store_item(
    db: Session,
    cipher: TokenCipher,
    row: FeedConnection,
    exchanged: ExchangedItem,
    *,
    status: str,
) -> FeedConnection:
    """Store an Item's encrypted access token and item id, commit, then verify round-trip decryption."""
    row.access_token_enc = cipher.encrypt(exchanged.access_token)
    row.item_id_enc = cipher.encrypt(exchanged.item_id)
    row.status = status
    db.add(row)
    db.commit()

    row_id = row.id
    db.expire(row)
    reloaded = db.query(FeedConnection).filter(FeedConnection.id == row_id).one()

    if not reloaded.access_token_enc or not reloaded.item_id_enc:
        raise TokenVerificationError("stored encrypted credentials are missing after commit")
    if (
        cipher.decrypt(reloaded.access_token_enc) != exchanged.access_token
        or cipher.decrypt(reloaded.item_id_enc) != exchanged.item_id
    ):
        raise TokenVerificationError("stored credentials failed post-commit decrypt check")
    return reloaded


def _link_group_rows(db: Session, group_id: int) -> list[FeedConnection]:
    return (
        db.query(FeedConnection)
        .filter(FeedConnection.link_group == group_id)
        .order_by(FeedConnection.id)
        .all()
    )


def _store_every_item(
    db: Session,
    source: PlaidCardSource,
    cipher: TokenCipher,
    connection: FeedConnection,
    public_tokens: list[str],
) -> CompleteResult:
    """Keep every token when one link session produced several Items; none is used yet."""
    group_id = connection.link_group or connection.id
    connection.link_group = group_id
    connection.status = "choice_pending"
    leader = db.get(FeedConnection, group_id)
    (leader or connection).link_unresolved = len(public_tokens)
    db.commit()

    stored_item_ids = {
        cipher.decrypt(row.item_id_enc) for row in _link_group_rows(db, group_id) if row.item_id_enc
    }
    failures: list[str] = []
    for public_token in public_tokens:
        try:
            exchanged = _exchange(source, public_token)
        except PlaidApiError as exc:
            failures.append(exc.error_code)
            continue
        except PlaidTransportError as exc:
            failures.append(exc.kind)
            continue
        if exchanged.item_id in stored_item_ids:
            continue
        if connection.access_token_enc:
            target = FeedConnection(
                purpose=connection.purpose,
                label=connection.label,
                source=connection.source,
                environment=connection.environment,
                link_group=group_id,
            )
        else:
            target = connection
        stored = _store_item(db, cipher, target, exchanged, status="choice_pending")
        if target is connection:
            connection = stored
        stored_item_ids.add(exchanged.item_id)

    leader = db.get(FeedConnection, group_id)
    if leader is not None:
        leader.link_unresolved = len(failures)
        db.commit()

    candidates = tuple(_describe_candidate(db, source, cipher, row) for row in _link_group_rows(db, group_id))
    return CompleteResult(
        status="multiple_items",
        reason="multiple_items",
        candidates=candidates,
        failed_exchanges=tuple(failures),
    )


def _describe_candidate(
    db: Session, source: PlaidCardSource, cipher: TokenCipher, row: FeedConnection
) -> LinkCandidate:
    if not row.access_token_enc:
        return LinkCandidate(connection_id=row.id, has_token=False)
    try:
        access_token = cipher.decrypt(row.access_token_enc)
        status = source.item_status(access_token)
        accounts = source.list_accounts(access_token)
    except PlaidApiError as exc:
        return LinkCandidate(connection_id=row.id, error_code=exc.error_code)
    except PlaidTransportError as exc:
        return LinkCandidate(connection_id=row.id, error_code=exc.kind)
    row.institution_id = status.institution_id
    db.commit()
    return LinkCandidate(
        connection_id=row.id,
        institution_id=status.institution_id,
        accounts=tuple((acc.name or "-", acc.mask or "-") for acc in accounts),
    )


def check_products(status: ItemStatus) -> list[str]:
    """Products for credit_card must be exactly transactions (no others).

    ``consented_products`` is intentionally not checked: Plaid widens consent beyond the requested product.
    """
    problems: list[str] = []
    actual = set(status.products)
    for missing in sorted(EXPECTED_PRODUCTS - actual):
        problems.append(f"missing required product: {missing}")
    for extra in sorted(actual - EXPECTED_PRODUCTS):
        problems.append(f"unexpected product outside purpose 'credit_card': {extra}")
    for extra in sorted(set(status.billed_products) - EXPECTED_PRODUCTS):
        problems.append(f"unexpected billed product outside purpose 'credit_card': {extra}")
    return problems


def record_consent(connection: FeedConnection, status: ItemStatus) -> None:
    """Store consent expiry (or NULL when the API gives none) and the check time. Does not commit."""
    connection.consent_expires_at = _parse_iso_datetime(status.consent_expiration_time)
    connection.consent_checked_at = _utcnow()


def ledger_today() -> date:
    return datetime.now(LEDGER_TZ).date()


def _to_ledger_date(value: datetime) -> date:
    aware = _as_utc(value)
    assert aware is not None
    return aware.astimezone(LEDGER_TZ).date()


def _last_successful_sync_date(db: Session, connection: FeedConnection) -> date | None:
    """Return the connection's last successful sync date in Asia/Taipei, or None if it never succeeded."""
    if connection.last_sync_at is not None:
        return _to_ledger_date(connection.last_sync_at)
    finished = db.scalar(
        sa.select(sa.func.max(FeedSyncRun.finished_at)).where(
            FeedSyncRun.connection_id == connection.id,
            FeedSyncRun.result == "ok",
            FeedSyncRun.finished_at.isnot(None),
        )
    )
    return _to_ledger_date(finished) if finished is not None else None


def consent_reminder_due(connection: FeedConnection, today: date) -> tuple[int, int] | None:
    """(threshold, days left) when a reminder is due today, else None.

    One reminder per threshold in CONSENT_REMINDER_DAYS for one expiry date. A skipped threshold is
    caught up by the next smaller-or-equal check; a threshold already sent (or a larger one) is not
    repeated. A changed expiry date resets the thresholds. NULL expiry never sends a reminder.
    """
    expires = _as_utc(connection.consent_expires_at)
    if expires is None:
        return None
    days_left = (expires.date() - today).days
    if days_left < 0:
        return None
    reached = [t for t in CONSENT_REMINDER_DAYS if days_left <= t]
    if not reached:
        return None
    threshold = min(reached)
    same_date = _as_utc(connection.consent_reminder_for) == expires
    sent = connection.consent_reminder_days if same_date else None
    if sent is not None and sent <= threshold:
        return None
    return threshold, days_left


def send_consent_reminder(db: Session, connection: FeedConnection, today: date) -> int | None:
    """Log the consent expiry warning once per threshold per expiry date. Returns the threshold sent."""
    due = consent_reminder_due(connection, today)
    if due is None:
        return None
    threshold, days_left = due
    expires = connection.consent_expires_at
    expires_on = _as_utc(expires).date().isoformat()  # type: ignore[union-attr]
    claimed = db.execute(
        sa.update(FeedConnection)
        .where(
            FeedConnection.id == connection.id,
            FeedConnection.consent_expires_at == expires,
            sa.or_(
                FeedConnection.consent_reminder_for.is_(None),
                FeedConnection.consent_reminder_for != expires,
                FeedConnection.consent_reminder_days.is_(None),
                FeedConnection.consent_reminder_days > threshold,
            ),
        )
        .values(consent_reminder_days=threshold, consent_reminder_for=expires)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    db.refresh(connection)
    if claimed.rowcount != 1:
        return None
    logger.warning(
        "card_feed.consent_expiring connection_id=%s label=%s days_left=%s threshold=%s expires_on=%s",
        connection.id,
        connection.label,
        days_left,
        threshold,
        expires_on,
        extra={
            "connection_id": connection.id,
            "label": connection.label,
            "days_left": days_left,
            "threshold": threshold,
            "expires_on": expires_on,
        },
    )
    return threshold


def check_consent_reminders(
    db: Session,
    *,
    environment: str,
    today: date | None = None,
) -> int:
    """Check every active connection in `environment` and log any due consent reminder."""
    day = today or ledger_today()
    connections = (
        db.query(FeedConnection)
        .filter(
            FeedConnection.status == "active",
            FeedConnection.environment == environment,
        )
        .order_by(FeedConnection.id)
        .all()
    )
    sent = 0
    for connection in connections:
        try:
            if send_consent_reminder(db, connection, day) is not None:
                sent += 1
        except SQLAlchemyError:
            db.rollback()
    return sent


def _not_usable(db: Session, connection: FeedConnection, error_code: str) -> VerifyResult:
    """Record why a connection cannot be used. Never clears a stored token."""
    connection.status = "login_required" if error_code in LOGIN_REQUIRED_CODES else "unverified"
    db.commit()
    return VerifyResult(
        status=connection.status,
        institution_id=connection.institution_id,
        problems=(f"plaid reports {error_code}",),
        error_code=error_code,
    )


def _account_label(row: FeedConnectionAccount) -> tuple[str, str]:
    """(name, mask) only; never the provider's source account id."""
    return (row.name or "-", row.mask or "-")


def verify(
    db: Session,
    source: PlaidCardSource,
    cipher: TokenCipher,
    connection: FeedConnection,
) -> VerifyResult:
    """Verify products are exactly transactions, record consent expiry, and upsert accounts.

    Never clears a stored token on any error.
    """
    _ensure_env_matches(connection, source)
    with connection_sync_lock(db, connection.id) as acquired:
        if not acquired:
            raise ConnectionBusy(
                f"a sync of connection {connection.id} is running; verify when it has finished"
            )
        try:
            db.refresh(connection)
            return _verify_locked(db, source, cipher, connection)
        except Exception:
            db.rollback()
            raise


def _verify_locked(
    db: Session,
    source: PlaidCardSource,
    cipher: TokenCipher,
    connection: FeedConnection,
) -> VerifyResult:
    _ensure_env_matches(connection, source)
    if connection.status == "disabled":
        raise ConnectionDisabled(f"connection {connection.id} is disabled")
    if connection.status == "choice_pending":
        raise ChoicePending(f"connection {connection.id} is waiting for an Item choice")
    if not connection.access_token_enc:
        raise MissingToken(f"connection {connection.id} has no stored access token")

    # Decrypt before any provider call so a key mismatch fails with zero transport calls.
    access_token = cipher.decrypt(connection.access_token_enc)

    try:
        status = source.item_status(access_token)
    except PlaidTransportError as exc:
        connection.last_error_code = exc.kind
        db.commit()
        return VerifyResult(status="retry_later", error_code=exc.kind)
    except PlaidApiError as exc:
        connection.last_error_code = exc.error_code
        if exc.is_transient:
            db.commit()
            return VerifyResult(status="retry_later", error_code=exc.error_code)
        return _not_usable(db, connection, exc.error_code)

    connection.institution_id = status.institution_id
    record_consent(connection, status)
    if status.error_code:
        connection.last_error_code = status.error_code
        return _not_usable(db, connection, status.error_code)

    problems = check_products(status)
    if problems:
        connection.status = "unverified"
        connection.automatic = False
        db.commit()
        return VerifyResult(
            status="unverified",
            institution_id=status.institution_id,
            problems=tuple(problems),
        )

    try:
        accounts = source.list_accounts(access_token)
    except PlaidTransportError as exc:
        connection.last_error_code = exc.kind
        db.commit()
        return VerifyResult(status="retry_later", error_code=exc.kind)
    except PlaidApiError as exc:
        connection.last_error_code = exc.error_code
        if exc.is_transient:
            db.commit()
            return VerifyResult(status="retry_later", error_code=exc.error_code)
        return _not_usable(db, connection, exc.error_code)

    connection.last_error_code = None
    now = _utcnow()
    if connection.accounts_listed_at is None:
        connection.accounts_listed_at = now

    existing_rows = (
        db.query(FeedConnectionAccount)
        .filter(FeedConnectionAccount.connection_id == connection.id)
        .order_by(FeedConnectionAccount.id)
        .all()
    )
    existing_by_source_id = {row.source_account_id: row for row in existing_rows}

    listed: set[str] = set()
    unshared_rows: list[FeedConnectionAccount] = []
    unshared_enabled_rows: list[FeedConnectionAccount] = []
    disabled_non_credit_rows: list[FeedConnectionAccount] = []

    for acc in accounts:
        listed.add(acc.account_id)
        row = existing_by_source_id.get(acc.account_id)
        if row is not None:
            row.mask = acc.mask
            row.name = acc.name
            row.type = acc.type
            row.subtype = acc.subtype
            row.unshared_at = None
            if row.enabled and acc.type != "credit":
                row.enabled = False
                disabled_non_credit_rows.append(row)
        else:
            # Newly listed accounts start disabled until mapped to a ledger credit account and enabled.
            row = FeedConnectionAccount(
                connection_id=connection.id,
                source_account_id=acc.account_id,
                mask=acc.mask,
                name=acc.name,
                type=acc.type,
                subtype=acc.subtype,
                enabled=False,
            )
            db.add(row)

    for row in existing_rows:
        if row.source_account_id not in listed and row.unshared_at is None:
            if row.enabled:
                unshared_enabled_rows.append(row)
            row.enabled = False
            row.unshared_at = now
            unshared_rows.append(row)

    restored = connection.status == "login_required"
    connection.status = "active"
    db.commit()

    all_accounts = (
        db.query(FeedConnectionAccount)
        .filter(FeedConnectionAccount.connection_id == connection.id)
        .order_by(FeedConnectionAccount.id)
        .all()
    )
    for row in disabled_non_credit_rows:
        logger.warning(
            "card_feed.account_disabled_non_credit connection_id=%s account_id=%s type=%s",
            connection.id,
            row.id,
            row.type or "-",
            extra={
                "connection_id": connection.id,
                "account_id": row.id,
                "type": row.type or "-",
                "reason": "non_credit_type",
            },
        )
    return VerifyResult(
        status="active",
        institution_id=connection.institution_id,
        accounts_enabled=sum(1 for row in all_accounts if row.enabled),
        accounts_total=len(all_accounts),
        accounts=tuple(_account_label(row) for row in all_accounts),
        restored_from_login_required=restored,
        unshared_accounts=tuple(_account_label(row) for row in unshared_rows),
        unshared_enabled_accounts=tuple(_account_label(row) for row in unshared_enabled_rows),
        disabled_non_credit_accounts=tuple(_account_label(row) for row in disabled_non_credit_rows),
    )


def start_relink(
    db: Session,
    source: PlaidCardSource,
    cipher: TokenCipher,
    connection: FeedConnection,
    *,
    select_accounts: bool = False,
) -> str:
    """Create an update-mode Hosted Link URL for an existing connection (no new Item)."""
    _ensure_env_matches(connection, source)
    if connection.status in ("disabled", "choice_pending"):
        raise ConnectionDisabled(f"connection {connection.id} is {connection.status}")
    if not connection.access_token_enc:
        raise MissingToken(f"connection {connection.id} has no stored access token")

    # Decrypt before any provider call so a key mismatch fails with zero transport calls.
    access_token = cipher.decrypt(connection.access_token_enc)

    session = source.create_link(
        client_user_id=f"homehub-card-conn-{connection.id}",
        access_token=access_token,
        select_accounts=select_accounts,
    )
    connection.link_token_enc = cipher.encrypt(session.link_token)
    connection.link_expires_at = _parse_iso_datetime(session.expiration)
    if select_accounts:
        connection.account_selection_at = _utcnow()
    db.commit()
    return session.hosted_link_url


def list_connections(db: Session) -> list[FeedConnection]:
    return db.query(FeedConnection).order_by(FeedConnection.id).all()


def list_connection_accounts(db: Session, connection_id: int) -> list[FeedConnectionAccount]:
    return (
        db.query(FeedConnectionAccount)
        .filter(FeedConnectionAccount.connection_id == connection_id)
        .order_by(FeedConnectionAccount.id)
        .all()
    )


def _direct_predecessor_mapping(
    existing_mappings: list[FeedConnectionAccount],
) -> FeedConnectionAccount | None:
    """Return the card's direct predecessor mapping: the most recently created disabled mapping
    (highest ``FeedConnectionAccount.id`` for that ledger account, excluding the account being mapped),
    or ``None`` if it cannot be determined unambiguously."""
    disabled = [m for m in existing_mappings if not m.enabled]
    if not disabled:
        return None
    predecessor = max(disabled, key=lambda m: m.id)
    if predecessor.handover_date is None and any(m.handover_date is not None for m in disabled):
        return None
    return predecessor


def map_account(
    db: Session,
    connection: FeedConnection,
    source_account_id: str,
    ledger_account_id: int,
    *,
    handover_date: date | None = None,
) -> FeedConnectionAccount:
    """Map one provider account on `connection` to one ledger credit card account.

    Refuses if the ledger account does not exist, is not a credit card account, or is already mapped to another
    provider account on the same connection or to an enabled provider account on another connection. Also refuses to
    move a provider account to a different ledger account while any of its rows holds an active claim (``matched``
    or ``created``). Re-mapping a card from a disabled mapping on another connection records a ``handover_date``
    (explicit, or defaulting to the direct predecessor connection's last successful sync date in ``Asia/Taipei``
    minus 7 days, where the direct predecessor is the card's most recently created disabled mapping). Serialises
    the check-and-write per ledger account with a row lock on the ledger row. Never writes to ledger tables.
    """
    with connection_sync_lock(db, connection.id) as acquired:
        if not acquired:
            raise ConnectionBusy(
                f"a sync of connection {connection.id} is running; map accounts when it has finished"
            )
        try:
            db.refresh(connection)
            account = (
                db.query(FeedConnectionAccount)
                .filter(
                    FeedConnectionAccount.connection_id == connection.id,
                    FeedConnectionAccount.source_account_id == source_account_id,
                )
                .first()
            )
            if account is None:
                raise AccountConfigError(f"account {source_account_id!r} not found on connection {connection.id}")

            ledger_account = (
                db.execute(
                    sa.select(Account)
                    .where(Account.id == ledger_account_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                .scalar_one_or_none()
            )
            if ledger_account is None:
                raise AccountConfigError(f"ledger account {ledger_account_id} not found")
            if not ledger_account.is_credit:
                raise AccountConfigError(f"ledger account {ledger_account_id} is not a credit card account")

            if account.ledger_account_id != ledger_account_id:
                active_claims = db.scalar(
                    sa.select(sa.func.count(FeedTransaction.id)).where(
                        FeedTransaction.connection_id == connection.id,
                        FeedTransaction.provider_account_id == source_account_id,
                        FeedTransaction.ledger_entry_id.isnot(None),
                        FeedTransaction.state.in_(FEED_LINKED_STATES),
                    )
                )
                if active_claims:
                    current_target = (
                        f"ledger account {account.ledger_account_id}"
                        if account.ledger_account_id is not None
                        else "another ledger account"
                    )
                    raise AccountConfigError(
                        f"account {source_account_id!r} on connection {connection.id} still has {active_claims} "
                        f"active claim(s) on {current_target}; "
                        "reopen or ignore those rows before re-mapping to a different ledger account"
                    )

            existing_mappings = (
                db.query(FeedConnectionAccount)
                .filter(
                    FeedConnectionAccount.ledger_account_id == ledger_account_id,
                    FeedConnectionAccount.id != account.id,
                )
                .order_by(FeedConnectionAccount.id)
                .all()
            )
            if not existing_mappings:
                if handover_date is not None:
                    raise AccountConfigError(
                        "--handover-date is only allowed when re-mapping a card to a new connection"
                    )
                account.ledger_account_id = ledger_account_id
                account.handover_date = None
            else:
                if any(m.connection_id == connection.id for m in existing_mappings):
                    raise AccountConfigError(
                        f"ledger account {ledger_account_id} is already mapped to another provider account"
                    )
                if any(m.enabled for m in existing_mappings):
                    raise AccountConfigError(
                        f"ledger account {ledger_account_id} is already mapped to an enabled provider account; "
                        "disable it first"
                    )
                if handover_date is not None:
                    resolved_handover = handover_date
                else:
                    predecessor = _direct_predecessor_mapping(existing_mappings)
                    if predecessor is None:
                        raise AccountConfigError(
                            f"ledger account {ledger_account_id} is already mapped to another connection "
                            "(cannot determine the direct predecessor mapping); "
                            "pass --handover-date to re-map"
                        )
                    prev_conn = db.get(FeedConnection, predecessor.connection_id)
                    if prev_conn is None:
                        raise AccountConfigError(
                            f"ledger account {ledger_account_id} is already mapped to another connection "
                            f"(previous connection {predecessor.connection_id} was not found); "
                            "pass --handover-date to re-map"
                        )
                    sync_date = _last_successful_sync_date(db, prev_conn)
                    if sync_date is None:
                        raise AccountConfigError(
                            f"ledger account {ledger_account_id} is already mapped to another connection "
                            f"(previous connection {prev_conn.id} has no successful sync); "
                            "pass --handover-date to re-map"
                        )
                    resolved_handover = sync_date - timedelta(days=HANDOVER_OVERLAP_DAYS)

                account.ledger_account_id = ledger_account_id
                account.handover_date = resolved_handover

            db.commit()
            return account
        except Exception:
            db.rollback()
            raise


def set_account_enabled(
    db: Session,
    connection: FeedConnection,
    source_account_id: str,
    enabled: bool,
) -> FeedConnectionAccount:
    """Enable or disable a provider account on `connection`.

    Only `credit` type accounts mapped to a ledger credit card account (and still shared) may be enabled.
    Enabling an account after a cursor was already stored resets the cursor so the next sync reads from the start.
    """
    with connection_sync_lock(db, connection.id) as acquired:
        if not acquired:
            raise ConnectionBusy(
                f"a sync of connection {connection.id} is running; change its accounts when it has finished"
            )
        db.refresh(connection)
        account = (
            db.query(FeedConnectionAccount)
            .filter(
                FeedConnectionAccount.connection_id == connection.id,
                FeedConnectionAccount.source_account_id == source_account_id,
            )
            .first()
        )
        if account is None:
            raise AccountConfigError(f"account {source_account_id!r} not found on connection {connection.id}")

        if enabled:
            if account.type != "credit":
                raise AccountConfigError(
                    f"only credit accounts can be enabled (got type={account.type or '-'})"
                )
            if account.unshared_at is not None:
                raise AccountConfigError(
                    "account is no longer shared by the provider; relink with account selection and verify first"
                )
            if account.ledger_account_id is None:
                raise AccountConfigError(
                    "account must be mapped to a ledger credit card account before enabling"
                )
            ledger_account = db.get(Account, account.ledger_account_id)
            if ledger_account is None or not ledger_account.is_credit:
                raise AccountConfigError(
                    f"mapped ledger account {account.ledger_account_id} is not a credit card account"
                )
            conflict = (
                db.query(FeedConnectionAccount)
                .filter(
                    FeedConnectionAccount.ledger_account_id == account.ledger_account_id,
                    FeedConnectionAccount.enabled.is_(True),
                    FeedConnectionAccount.id != account.id,
                )
                .first()
            )
            if conflict is not None:
                raise AccountConfigError(
                    f"ledger account {account.ledger_account_id} already has an enabled provider account"
                )
            if not account.enabled and connection.sync_cursor is not None:
                connection.sync_cursor = None
                connection.history_ready_at = None
                connection.update_status = None
                if connection.history_status == "complete":
                    connection.history_status = "partial"
                    connection.history_confirmed_at = None

        account.enabled = bool(enabled)
        db.commit()
        return account


def confirm_history(db: Session, connection: FeedConnection) -> FeedConnection:
    """Confirm the connection's history complete once the provider reported HISTORICAL_UPDATE_COMPLETE."""
    with connection_sync_lock(db, connection.id) as acquired:
        if not acquired:
            raise ConnectionBusy(
                f"a sync of connection {connection.id} is running; confirm history when it has finished"
            )
        db.refresh(connection)
        if connection.status == "disabled":
            raise ConnectionDisabled(f"connection {connection.id} is disabled")
        ready = connection.history_ready_at is not None or connection.update_status == HISTORY_COMPLETE
        if not ready:
            raise HistoryNotReady(
                f"connection {connection.id}: history is not ready yet "
                f"(history={connection.history_status}, provider_history={connection.update_status or '-'}); "
                f"run sync until {HISTORY_COMPLETE} first"
            )
        now = _utcnow()
        if connection.history_ready_at is None:
            connection.history_ready_at = now
        connection.history_status = "complete"
        connection.history_confirmed_at = now
        db.commit()
        return connection


def set_automatic(db: Session, connection: FeedConnection, automatic: bool) -> FeedConnection:
    """Turn scheduled syncing on or off for a connection. Only active production connections can be automatic."""
    with connection_sync_lock(db, connection.id) as acquired:
        if not acquired:
            raise ConnectionBusy(
                f"a sync of connection {connection.id} is running; change automatic when it has finished"
            )
        db.refresh(connection)
        if automatic:
            if connection.environment != "production":
                raise CardFeedError(f"connection {connection.id}: sandbox connections cannot be automatic")
            if connection.status != "active":
                raise CardFeedError(
                    f"connection {connection.id}: only active connections can be automatic (status={connection.status})"
                )
        connection.automatic = bool(automatic)
        db.commit()
        return connection


def prune_raw(db: Session, *, days: int = DEFAULT_PRUNE_DAYS, now: datetime | None = None) -> int:
    """Delete feed_sync_raw rows older than `days` days. Never touches any other table."""
    if days < 1:
        raise CardFeedError("days must be at least 1")
    cutoff = (now or _utcnow()) - timedelta(days=days)
    deleted = db.execute(sa.delete(FeedSyncRaw).where(FeedSyncRaw.created_at < cutoff))
    db.commit()
    return int(deleted.rowcount or 0)
