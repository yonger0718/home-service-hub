"""Connection bookkeeping: preflight, hosted link, exchange, verification, and account toggles."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
import logging
from datetime import date, datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Session

from shared_lib.plaid_link.cipher import TokenCipher, TokenDecryptError
from shared_lib.plaid_link.client import PlaidApiError, PlaidClient, PlaidTransportError
from shared_lib.plaid_link.link import ItemStatus, check_purpose, products_for

from app.models.broker_sync import (
    CONNECTION_ENVIRONMENTS,
    BrokerConnection,
    BrokerConnectionAccount,
)
from app.models.portfolio import Broker

from .plaid_source import PlaidSource
from .history import account_history_covered
from .locks import broker_way_in_lock, connection_sync_lock
from .source import BrokerSource, LinkedItem, LinkMode

logger = logging.getLogger(__name__)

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


class StoredTokenUnreadable(BrokerSyncError):
    """Raised when a token already in the table cannot be read with the key now in use."""


class ConnectionBusy(BrokerSyncError):
    """A sync of the connection is running; its accounts cannot be changed right now."""


class LinkBusy(BrokerSyncError):
    """Another command is working on the same link session right now."""


class UnexchangedTokens(BrokerSyncError):
    """An Item of the link session has no stored token yet, so no Item may be chosen."""


class ChoicePending(BrokerSyncError):
    """Raised when a connection is one of several Items from one link session and none is chosen yet."""


class TokenVerificationError(BrokerSyncError):
    """Raised when a newly stored token fails its post-commit decrypt check."""


@dataclass(frozen=True)
class VerifyResult:
    status: str  # "active" | "unverified" | "login_required" | "retry_later"
    institution_id: str | None = None
    expected_institution: str | None = None
    problems: tuple[str, ...] = ()
    accounts_enabled: int = 0
    accounts_total: int = 0
    automatic: bool = False
    automatic_reason: str | None = None
    error_code: str | None = None
    new_accounts: tuple[tuple[int, str, str, str], ...] = ()  # (row, mask, name, type), disabled
    restored_from_login_required: bool = False
    unshared_accounts: tuple[tuple[int, str, str, str], ...] = ()  # no longer listed, disabled
    # the ones among them that were enabled until now: their transactions stop being fetched
    unshared_enabled_accounts: tuple[tuple[int, str, str, str], ...] = ()


@dataclass(frozen=True)
class LinkCandidate:
    """One Item of a link session that returned several. Carries no token and no account id."""

    connection_id: int
    has_token: bool = True
    institution_id: str | None = None
    accounts: tuple[tuple[str, str, str], ...] = ()  # (mask, name, type)
    error_code: str | None = None


@dataclass(frozen=True)
class CompleteResult:
    # "not_finished" | "multiple_items" | "active" | "unverified" | "login_required" | "retry_later"
    status: str
    reason: str | None = None
    verify: VerifyResult | None = None
    candidates: tuple[LinkCandidate, ...] = ()
    failed_exchanges: tuple[str, ...] = ()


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
    return dt.astimezone(timezone.utc)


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
    ensure_stored_tokens_readable(db, cipher)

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


def ensure_stored_tokens_readable(db: Session, cipher: TokenCipher) -> None:
    """Refuse to go on when the key in use cannot read a token that is already stored.

    A new link made under the wrong key would leave two sets of tokens that need two keys; the
    owner should find out before a login is spent on it.
    """
    rows = (
        db.query(BrokerConnection)
        .filter(BrokerConnection.access_token_enc.isnot(None))
        .order_by(BrokerConnection.id)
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
    # Two `complete` commands for one link session must not both exchange and both write.
    with connection_sync_lock(db, connection.link_group or connection.id) as acquired:
        if not acquired:
            raise LinkBusy(
                f"another command is working on connection {connection.id}; run this again when it has finished"
            )
        db.refresh(connection)
        return _complete_link_locked(db, src, cipher, connection)


def _complete_link_locked(
    db: Session,
    src: BrokerSource,
    cipher: TokenCipher,
    connection: BrokerConnection,
) -> CompleteResult:
    # A stored access token is never replaced: an exchange here could overwrite the only copy of
    # the token of an Item that cannot be linked again without using another slot.
    resuming_choice = connection.status == "choice_pending"
    if connection.access_token_enc and not resuming_choice:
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
    if len(public_tokens) > 1 or resuming_choice:
        return _store_every_item(db, src, cipher, connection, public_tokens)

    exchanged = _exchange(src, public_tokens[0])
    reloaded = _store_item(db, cipher, connection, exchanged, status="unverified")
    verify_res = verify(db, src, cipher, reloaded)
    return CompleteResult(status=verify_res.status, verify=verify_res)


def _exchange(src: BrokerSource, public_token: str) -> LinkedItem:
    """Exchange one public token; a timeout is retried with the same token, never a new session."""
    attempt = 0
    while True:
        try:
            return src.complete_link(public_token)
        except PlaidTransportError as exc:
            if exc.kind in _EXCHANGE_RETRY_KINDS and attempt < _MAX_EXCHANGE_RETRIES:
                attempt += 1
                continue
            raise


def _store_item(
    db: Session,
    cipher: TokenCipher,
    row: BrokerConnection,
    exchanged: LinkedItem,
    *,
    status: str,
) -> BrokerConnection:
    """Store an Item's token encrypted, commit, then read it back and decrypt it."""
    row.access_token_enc = cipher.encrypt(exchanged.access_token)
    row.item_id_enc = cipher.encrypt(exchanged.item_id)
    row.status = status
    db.add(row)
    db.commit()

    row_id = row.id
    db.expire(row)
    reloaded = db.query(BrokerConnection).filter(BrokerConnection.id == row_id).one()

    if not reloaded.access_token_enc or not reloaded.item_id_enc:
        raise TokenVerificationError("stored encrypted credentials are missing after commit")
    if (
        cipher.decrypt(reloaded.access_token_enc) != exchanged.access_token
        or cipher.decrypt(reloaded.item_id_enc) != exchanged.item_id
    ):
        raise TokenVerificationError("stored credentials failed post-commit decrypt check")
    return reloaded


def _link_group_rows(db: Session, group_id: int) -> list[BrokerConnection]:
    return (
        db.query(BrokerConnection)
        .filter(BrokerConnection.link_group == group_id)
        .order_by(BrokerConnection.id)
        .all()
    )


def _store_every_item(
    db: Session,
    src: BrokerSource,
    cipher: TokenCipher,
    connection: BrokerConnection,
    public_tokens: list[str],
) -> CompleteResult:
    """One link session produced several Items: keep every token, use none until the owner picks.

    Each Item counts against the Item allowance whether it is used or not, so no token is thrown
    away. Every exchanged token is committed on its own before the next exchange. Running this
    again is safe: an Item that is already stored is recognised by its item id and skipped.
    """
    group_id = connection.link_group or connection.id
    connection.link_group = group_id
    connection.status = "choice_pending"
    # Unresolved from this first commit on: if the command stops anywhere before the loop below
    # has gone through every token, the session must not look finished. Only the end of a whole
    # round sets the real number.
    leader = db.get(BrokerConnection, group_id)
    (leader or connection).link_unresolved = len(public_tokens)
    db.commit()

    stored_item_ids = {
        cipher.decrypt(row.item_id_enc) for row in _link_group_rows(db, group_id) if row.item_id_enc
    }
    failures: list[str] = []
    for public_token in public_tokens:
        try:
            exchanged = _exchange(src, public_token)
        except PlaidApiError as exc:
            failures.append(exc.error_code)
            continue
        except PlaidTransportError as exc:
            failures.append(exc.kind)
            continue
        if exchanged.item_id in stored_item_ids:
            continue
        if connection.access_token_enc:
            target = BrokerConnection(
                purpose=connection.purpose,
                broker=connection.broker,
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

    # Remembered on the first row of the session: while a token of this login is still not
    # exchanged, no Item may be chosen (see choose_connection).
    leader = db.get(BrokerConnection, group_id)
    if leader is not None:
        leader.link_unresolved = len(failures)
        db.commit()

    candidates = tuple(_describe_candidate(db, src, cipher, row) for row in _link_group_rows(db, group_id))
    return CompleteResult(
        status="multiple_items",
        reason="multiple_items",
        candidates=candidates,
        failed_exchanges=tuple(failures),
    )


def _describe_candidate(
    db: Session, src: BrokerSource, cipher: TokenCipher, row: BrokerConnection
) -> LinkCandidate:
    """What the owner needs to tell the Items apart. A failure here never touches the token."""
    if not row.access_token_enc:
        return LinkCandidate(connection_id=row.id, has_token=False)
    try:
        access_token = cipher.decrypt(row.access_token_enc)
        status = src.item_status(access_token)
        accounts = src.list_accounts(access_token)
    except PlaidApiError as exc:
        return LinkCandidate(connection_id=row.id, error_code=exc.error_code)
    except PlaidTransportError as exc:
        return LinkCandidate(connection_id=row.id, error_code=exc.kind)
    row.institution_id = status.institution_id
    db.commit()
    return LinkCandidate(
        connection_id=row.id,
        institution_id=status.institution_id,
        accounts=tuple((acc.mask or "-", acc.name or "-", acc.type or "-") for acc in accounts),
    )


def choose_connection(
    db: Session, connection: BrokerConnection, *, abandon_unexchanged: bool = False
) -> list[int]:
    """Pick one Item of a link session that returned several; the others become disabled.

    Tokens of the disabled rows stay stored. Returns the ids that were disabled.

    Refused while a public token of the session is still not exchanged: choosing ends the
    session, and that Item's token could then never be stored although the Item exists and
    counts. `complete` is run again first. Only when that is hopeless (the public token has
    expired) may the owner pass `abandon_unexchanged`.
    """
    with connection_sync_lock(db, connection.link_group or connection.id) as acquired:
        if not acquired:
            raise LinkBusy(
                f"another command is working on connection {connection.id}; run this again when it has finished"
            )
        db.refresh(connection)
        return _choose_locked(db, connection, abandon_unexchanged=abandon_unexchanged)


def _choose_locked(
    db: Session, connection: BrokerConnection, *, abandon_unexchanged: bool
) -> list[int]:
    if connection.status != "choice_pending" or connection.link_group is None:
        raise BrokerSyncError(f"connection {connection.id} is not waiting for a choice")
    if not connection.access_token_enc:
        raise MissingTokenError(f"connection {connection.id} has no stored access token")
    leader = db.get(BrokerConnection, connection.link_group)
    # No number on record means "not known", and that is treated as unresolved.
    if leader is None or leader.link_unresolved is None:
        unresolved = 1
    else:
        unresolved = leader.link_unresolved
    if unresolved and not abandon_unexchanged:
        raise UnexchangedTokens(
            f"{unresolved} Item(s) of this login are not stored yet; run complete again first"
        )
    disabled: list[int] = []
    for row in _link_group_rows(db, connection.link_group):
        if row.id != connection.id and row.status == "choice_pending":
            row.status = "disabled"
            disabled.append(row.id)
    connection.status = "unverified"
    db.commit()
    return disabled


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
    if connection.status == "choice_pending":
        raise ChoicePending(
            f"connection {connection.id} is one of several Items from one link session; "
            "run choose first"
        )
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
    record_consent(connection, status)
    if status.error_code:
        # /item/get answered, but the Item itself reports an error (login needed, for example).
        connection.last_error_code = status.error_code
        return _not_usable(db, connection, status.error_code)

    # The Item must belong to the institution of the ledger broker this connection is for:
    # trades of another broker must never be staged (and later posted) under this broker.
    expected = src.expected_institution(connection.broker)
    actual = status.institution_id
    if expected is None:
        institution_problem = (
            f"no institution is on record for broker {connection.broker}; "
            f"expected=- actual={actual or '-'}"
        )
    elif not actual:
        institution_problem = f"the Item reports no institution; expected={expected} actual=-"
    elif actual != expected:
        institution_problem = (
            f"the Item belongs to another institution than broker {connection.broker}; "
            f"expected={expected} actual={actual}"
        )
    else:
        institution_problem = None
    if institution_problem:
        connection.status = "unverified"
        connection.automatic = False
        db.commit()
        return VerifyResult(
            status="unverified",
            institution_id=actual,
            expected_institution=expected,
            problems=(institution_problem,),
        )

    problems = check_purpose(connection.purpose, status)
    if problems:
        connection.status = "unverified"
        db.commit()
        return VerifyResult(
            status="unverified",
            institution_id=status.institution_id,
            expected_institution=expected,
            problems=tuple(problems),
        )

    connection.last_error_code = None

    existing_rows = (
        db.query(BrokerConnectionAccount)
        .filter(BrokerConnectionAccount.connection_id == connection.id)
        .all()
    )
    existing_by_source_id = {row.source_account_id: row for row in existing_rows}

    # The first listing enables investment accounts. After that an account that shows up (the
    # person shared one more, or the broker opened one) is stored disabled: the owner looks at it
    # and enables it. An account the source no longer lists is disabled and marked; its row and
    # everything staged for it stay.
    # "First" is a recorded fact, not "there are no rows yet": an empty first answer, or account
    # selection opened before the first listing, must not make later accounts enabled by default.
    first_listing = connection.accounts_listed_at is None and connection.account_selection_at is None
    if connection.accounts_listed_at is None:
        connection.accounts_listed_at = datetime.now(timezone.utc)
    listed: set[str] = set()
    added_rows: list[BrokerConnectionAccount] = []
    unshared_rows: list[BrokerConnectionAccount] = []
    unshared_enabled_rows: list[BrokerConnectionAccount] = []
    for acc in accounts:
        listed.add(acc.account_id)
        row = existing_by_source_id.get(acc.account_id)
        if row is not None:
            row.mask = acc.mask
            row.name = acc.name
            row.type = acc.type
            row.subtype = acc.subtype
            row.unshared_at = None  # shared again; it stays disabled until the owner enables it
        else:
            row = BrokerConnectionAccount(
                connection_id=connection.id,
                source_account_id=acc.account_id,
                mask=acc.mask,
                name=acc.name,
                type=acc.type,
                subtype=acc.subtype,
                enabled=(first_listing and acc.type == "investment"),
            )
            db.add(row)
            if not first_listing:
                added_rows.append(row)
    for row in existing_rows:
        if row.source_account_id not in listed and row.unshared_at is None:
            if row.enabled:
                unshared_enabled_rows.append(row)
            row.enabled = False
            row.unshared_at = datetime.now(timezone.utc)
            unshared_rows.append(row)

    restored = connection.status == "login_required"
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
        if other_auto is not None:
            connection.automatic = False
            automatic_reason = (
                f"broker {connection.broker} already has an automatic connection "
                f"(id={other_auto.id})"
            )
        else:
            # From this commit on the broker's files are refused (`upload_guard`). The switch waits for a file
            # that is on its way into the ledger: the posting checks must see its rows.
            with ExitStack() as way_in:
                if way_in.enter_context(broker_way_in_lock(db, connection.broker, exclusive=True)):
                    connection.automatic = True
                else:
                    connection.automatic = False
                    automatic_reason = (
                        f"a file of broker {connection.broker} is being imported right now; "
                        "run verify again when it is done"
                    )
                db.commit()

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
        restored_from_login_required=restored,
        new_accounts=tuple(_account_note(row) for row in added_rows),
        unshared_accounts=tuple(_account_note(row) for row in unshared_rows),
        unshared_enabled_accounts=tuple(_account_note(row) for row in unshared_enabled_rows),
    )


def _account_note(row: BrokerConnectionAccount) -> tuple[int, str, str, str]:
    """(row number, mask, name, type): enough to recognise an account, never its source id."""
    return (row.id, row.mask or "-", row.name or "-", row.type or "-")


CONSENT_REMINDER_DAYS = (30, 7, 1)


def record_consent(connection: BrokerConnection, status: ItemStatus) -> None:
    """Store when the person's consent ends, as the source reports it. Does not commit.

    No date from the source is stored as NULL with the time of the check. That is "not provided";
    it is never read as "does not expire". What was already reminded is kept with the date it
    was for (`consent_reminder_for`), so a date that goes missing for a day and comes back the
    same does not start the reminders again; a different date does.
    """
    expires = _parse_iso_datetime(status.consent_expiration_time)
    connection.consent_expires_at = expires
    connection.consent_checked_at = datetime.now(timezone.utc)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def consent_reminder_due(connection: BrokerConnection, today: date) -> tuple[int, int] | None:
    """(threshold, days left) when a reminder is due today, else None.

    One reminder per threshold in CONSENT_REMINDER_DAYS for one expiry date. A threshold that was
    skipped (the job did not run that day) is caught up by the next smaller-or-equal check; a
    threshold already sent, or a larger one, is never sent again.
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


def send_consent_reminder(db: Session, connection: BrokerConnection, today: date) -> int | None:
    """Log the reminder for the alert path, once per threshold. Returns the threshold sent."""
    due = consent_reminder_due(connection, today)
    if due is None:
        return None
    threshold, days_left = due
    expires = connection.consent_expires_at
    expires_on = _as_utc(expires).date().isoformat()  # type: ignore[union-attr]
    # Claim the reminder in the database first, in one statement: of two jobs running at once
    # only one gets the row, and a reminder is logged only after its claim is committed. If the
    # process dies between the commit and the log line this threshold is lost, never doubled.
    claimed = db.execute(
        sa.update(BrokerConnection)
        .where(
            BrokerConnection.id == connection.id,
            # The date must still be the one this job read: a job that was overtaken by another
            # one storing a newer date must not put the old date back and reopen its reminders.
            BrokerConnection.consent_expires_at == expires,
            sa.or_(
                BrokerConnection.consent_reminder_for.is_(None),
                BrokerConnection.consent_reminder_for != expires,
                BrokerConnection.consent_reminder_days.is_(None),
                BrokerConnection.consent_reminder_days > threshold,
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
        "broker_sync.consent_expiring connection_id=%s broker=%s days_left=%s threshold=%s expires_on=%s",
        connection.id,
        connection.broker,
        days_left,
        threshold,
        expires_on,
        extra={
            "connection_id": connection.id,
            "broker": connection.broker,
            "days_left": days_left,
            "threshold": threshold,
            "expires_on": expires_on,
        },
    )
    return threshold


def recheck_login_required(
    db: Session,
    source: BrokerSource | PlaidClient,
    cipher: TokenCipher,
    connection: BrokerConnection,
) -> str:
    """Look again at a connection that needs a login. Never alerts, never fetches data.

    The warning for the alert path was logged once, when the connection went to
    `login_required`. Here: if /item/get no longer reports an error, `verify` runs, and only a
    verify that passes makes the connection `active` again. Anything else leaves it as it is.
    Returns "restored", "still_login_required" or "unknown" (the source could not be asked).
    """
    src = _as_source(source)
    _ensure_env_matches(connection, src)
    if connection.status != "login_required" or not connection.access_token_enc:
        return "unknown"
    access_token = cipher.decrypt(connection.access_token_enc)
    try:
        status = src.item_status(access_token)
    except (PlaidApiError, PlaidTransportError):
        return "unknown"
    record_consent(connection, status)
    if status.error_code:
        connection.last_error_code = status.error_code
        db.commit()
        return "still_login_required"
    db.commit()
    result = verify(db, src, cipher, connection)
    return "restored" if result.status == "active" else "still_login_required"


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
    *,
    select_accounts: bool = False,
) -> str:
    """Create an update-mode Hosted Link URL from the stored access token.

    Update mode repairs or changes the existing Item. It never creates one, the stored token stays
    the same, and nothing is exchanged afterwards: the next step is `verify`.
    With `select_accounts` the person is shown the account selection again.
    """
    src = _as_source(source)
    _ensure_env_matches(connection, src)

    if connection.status in ("disabled", "choice_pending"):
        raise ConnectionDisabled(f"connection {connection.id} is {connection.status}")
    if not connection.access_token_enc:
        raise MissingTokenError(f"connection {connection.id} has no stored access token")

    # Decrypt before any Plaid call so a key mismatch fails with zero transport calls.
    access_token = cipher.decrypt(connection.access_token_enc)

    session = src.create_link(
        mode=LinkMode.UPDATE,
        purpose=connection.purpose,
        client_user_id=f"homehub-conn-{connection.id}",
        access_token=access_token,
        select_accounts=select_accounts,
    )
    connection.link_token_enc = cipher.encrypt(session.link_token)
    connection.link_expires_at = _parse_iso_datetime(session.expiration)
    if select_accounts:
        # From here on an account that shows up is new by the person's own choice of accounts:
        # it is stored disabled, also when no account was listed before.
        connection.account_selection_at = datetime.now(timezone.utc)
    db.commit()
    return session.hosted_link_url


def set_account_enabled(
    db: Session,
    connection: BrokerConnection,
    source_account_id: str,
    enabled: bool,
) -> BrokerConnectionAccount:
    """Enable or disable a stored source account on a connection.

    Not while a sync of this connection is running: a sync that started before an account was
    enabled would finish as a complete run without it, and the rule that sets the history back
    (below, and in the sync) would be decided on a picture that is already out of date. The
    change takes the same lock as the sync and reads the rows again under it; when the lock is
    held it is refused and nothing changes.
    """
    with connection_sync_lock(db, connection.id) as acquired:
        if not acquired:
            raise ConnectionBusy(
                f"a sync of connection {connection.id} is running; change its accounts when it has finished"
            )
        db.refresh(connection)
        return _set_account_enabled_locked(db, connection, source_account_id, enabled)


def _set_account_enabled_locked(
    db: Session,
    connection: BrokerConnection,
    source_account_id: str,
    enabled: bool,
) -> BrokerConnectionAccount:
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
    if enabled and account.unshared_at is not None:
        raise BrokerSyncError(
            f"account {account.id} is no longer shared by the source; share it again "
            "(relink --select-accounts, then verify) before enabling it"
        )
    account.enabled = bool(enabled)
    if (
        enabled
        and connection.history_status == "complete"
        and not account_history_covered(db, connection.id, source_account_id)
    ):
        # The history was confirmed without this account, or the account was left out of
        # fetches since: the connection's history is not complete any more. The next sync reads
        # the whole 24 months, and only the owner confirms again. Disabling changes nothing.
        connection.history_status = "partial"
    db.commit()
    return account


def list_connections(db: Session) -> list[BrokerConnection]:
    """Return all broker connections ordered by id."""
    return db.query(BrokerConnection).order_by(BrokerConnection.id.asc()).all()
