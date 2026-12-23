"""Staging sync for broker connections: locking, row validation, upsert, polling, and holdings."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.exc import DataError, IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from shared_lib.plaid_link.cipher import TokenCipher
from shared_lib.plaid_link.client import PlaidApiError, PlaidClient, PlaidTransportError

from app.models.broker_sync import (
    BrokerConnection,
    BrokerConnectionAccount,
    BrokerSourceHolding,
    BrokerSourceTransaction,
    BrokerSyncRaw,
    BrokerSyncRun,
)

from .connections import (
    LOGIN_REQUIRED_CODES,
    MissingTokenError,
    _as_source,
    _ensure_env_matches,
    recheck_login_required,
    record_consent,
    send_consent_reminder,
)
from .history import (  # noqa: F401 - re-exported
    FULL_WINDOW_DAYS,
    accounts_without_full_history,
    run_requested_account,
)
from .locks import _PG_LOCK_NAMESPACE, connection_sync_lock  # noqa: F401 - re-exported
from .source import (
    BrokerSource,
    SourceHolding,
    NotReady,
    RawPage,
    SourceTransaction,
    TransactionsPage,
)

logger = logging.getLogger(__name__)

WAIT_STEPS = (5, 10, 20, 30, 60, 60, 120, 120, 180)
RECENT_WINDOW_DAYS = 90
CATCH_UP_OVERLAP_DAYS = 14  # how far before the last successful sync a fetch starts again
# "Today" and "the day of the last successful sync" are both days of this zone, for the scheduled
# job and for the command alike.
LEDGER_TZ = ZoneInfo("Asia/Taipei")
# States of a readable staged row that nothing in the ledger stands for yet: the source's values replace the stored ones.
_NOT_IN_LEDGER = ("staged", "review")
# Set by an undo of a posting batch on a row the source changed while the row was posted: staging still holds
# the values that were posted. The next sync that returns the row settles it: it takes the source's values, or
# finds them the same again, and the row waits.
STALE_AFTER_UNDO = "the source changed this row while it was posted; sync before it is posted again"


def ledger_today() -> date:
    return datetime.now(LEDGER_TZ).date()


def _ledger_day(moment: datetime) -> date:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(LEDGER_TZ).date()

# Signed 32-bit namespace key for PostgreSQL advisory locks on broker_connection syncs.


_MAX_NUMERIC_INT_DIGITS = 20
_MAX_NUMERIC_FRAC_DIGITS = 18

_TEXT_LIMITS: tuple[tuple[str, int], ...] = (
    ("source_transaction_id", 128),
    ("source_account_id", 128),
    ("source_type", 64),
    ("source_subtype", 64),
    ("symbol", 32),
    ("security_type", 32),
    ("transaction_datetime", 40),
    ("currency", 8),
)


@dataclass(frozen=True)
class SyncResult:
    connection_id: int
    result: str  # "ok" | "not_ready" | "error" | "already_running" | "no_enabled_accounts" | "skipped"
    error_code: str | None = None
    reason: str | None = None
    tx_run_id: int | None = None
    holdings_run_id: int | None = None
    rows_seen: int = 0
    rows_new: int = 0
    rows_changed: int = 0
    rows_error: int = 0
    earliest_date_seen: date | None = None
    complete_fetch: bool = False
    holdings_result: str | None = None
    holdings_error_code: str | None = None
    holdings_count: int = 0
    window_start: date | None = None
    window_end: date | None = None
    # Days that could not be fetched because the last successful sync is too far back.
    gap_start: date | None = None
    gap_end: date | None = None


@dataclass(frozen=True)
class SyncAllResult:
    results: tuple[SyncResult, ...]
    login_rechecks: tuple[tuple[int, str], ...] = ()  # (connection id, outcome)
    reminders_sent: int = 0

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def ok_count(self) -> int:
        return sum(1 for r in self.results if r.result == "ok")

    @property
    def not_ready_count(self) -> int:
        return sum(1 for r in self.results if r.result == "not_ready")

    @property
    def already_running_count(self) -> int:
        return sum(1 for r in self.results if r.result == "already_running")

    @property
    def error_count(self) -> int:
        return sum(1 for r in self.results if r.result == "error")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _db_error_code(exc: SQLAlchemyError) -> str:
    pgcode = getattr(getattr(exc, "orig", None), "pgcode", None)
    suffix = f":{pgcode}" if pgcode else ""
    return f"db_error:{type(exc).__name__}{suffix}"[:64]


def _parse_iso_date(value: str | None) -> date | None:
    if not isinstance(value, str) or len(value) != 10 or value[4] != "-" or value[7] != "-":
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _fits_numeric_38_18(value: Decimal | None) -> bool:
    if value is None:
        return True
    if not isinstance(value, Decimal) or not value.is_finite():
        return False
    if value == 0:
        return True
    # Count the digits as they are. Decimal.normalize() must not be used here: it rounds to the
    # context precision (28 digits), which would hide exactly the digits this check is about.
    _sign, digits_t, exp = value.as_tuple()
    if not isinstance(exp, int):
        return False
    digits = list(digits_t)
    while len(digits) > 1 and digits[0] == 0:
        digits.pop(0)
    while exp < 0 and len(digits) > 1 and digits[-1] == 0:
        digits.pop()
        exp += 1
    if exp < 0 and digits == [0]:
        return True
    frac_digits = max(0, -exp)
    int_digits = max(0, len(digits) + exp)
    return frac_digits <= _MAX_NUMERIC_FRAC_DIGITS and int_digits <= _MAX_NUMERIC_INT_DIGITS


def check_row(row: SourceTransaction) -> list[str]:
    """Validate a fetched transaction row before staging. Never embeds values in reasons."""
    errors: list[str] = []

    if not row.source_transaction_id:
        errors.append("no transaction id")
    if not row.source_account_id:
        errors.append("no account id")
    if not row.source_type:
        errors.append("no source type")

    if not row.currency:
        errors.append("no currency")

    if _parse_iso_date(row.posting_date) is None:
        errors.append("no posting date")

    if row.amount is None:
        errors.append("no amount")
    elif not _fits_numeric_38_18(row.amount):
        errors.append("value does not fit: amount")

    for field in ("quantity", "price", "fees"):
        val = getattr(row, field)
        if val is not None and not _fits_numeric_38_18(val):
            errors.append(f"value does not fit: {field}")

    for field in row.bad_fields:
        errors.append(f"value is not a number: {field}")

    for field, limit in _TEXT_LIMITS:
        val = getattr(row, field)
        if isinstance(val, str) and len(val) > limit:
            errors.append(f"text too long: {field}")

    for field in (
        "source_transaction_id",
        "source_account_id",
        "source_type",
        "source_subtype",
        "symbol",
        "security_name",
        "security_type",
        "currency",
        "transaction_datetime",
    ):
        val = getattr(row, field)
        if isinstance(val, str) and "\x00" in val:
            errors.append(f"text cannot be stored: {field}")

    return errors


def fetch_window(
    today: date, history_status: str, last_sync_at: datetime | None
) -> tuple[date, date, tuple[date, date] | None]:
    """The dates to ask for, and the days that cannot be asked for any more (the gap), if any.

    - History not confirmed (`partial`): the whole 24 months, every time.
    - History confirmed: the last 90 days, or from 14 days before the last successful sync when
      that is further back (after an outage or a login that had to be repaired), so the fetch
      always overlaps what was read before. Rows are upserted by transaction id, so the overlap
      costs nothing.
    - The source cannot go back more than 24 months (counted as 730 days). If the last
      successful sync is older than that, the days from that day (it was only read up to the
      moment of the sync) to the day before the window are a gap; it is returned, never hidden.
    Days are days of LEDGER_TZ.
    """
    limit = today - timedelta(days=FULL_WINDOW_DAYS)
    start = today - timedelta(
        days=FULL_WINDOW_DAYS if history_status == "partial" else RECENT_WINDOW_DAYS
    )
    gap: tuple[date, date] | None = None
    if last_sync_at is not None:
        last_ok = _ledger_day(last_sync_at)
        start = min(start, last_ok - timedelta(days=CATCH_UP_OVERLAP_DAYS))
        if last_ok < limit:
            gap = (last_ok, limit - timedelta(days=1))
    return max(start, limit), today, gap


def runs_usable_for_absence(
    db: Session,
    connection_id: int,
    source_account_id: str,
    *,
    posting_date: date,
    after_run_id: int,
) -> list[BrokerSyncRun]:
    """The only runs from which "this transaction is gone from the source" may ever be concluded.

    A run qualifies for a transaction of an account when ALL of these hold:
    - it is later than the run the transaction was last seen in (`after_run_id`);
    - it finished `ok` and read every page consistently (`complete_fetch`), with no row it
      could not attribute (see `_stage_transactions`);
    - it asked for that account. A run that did not (the account was disabled, or the person
      stopped sharing it) says nothing about its transactions, however complete it was;
    - the transaction's posting date lies inside the run's window: a date outside it was never
      asked for either.
    """
    runs = (
        db.query(BrokerSyncRun)
        .filter(
            BrokerSyncRun.connection_id == connection_id,
            BrokerSyncRun.kind == "transactions",
            BrokerSyncRun.result == "ok",
            BrokerSyncRun.complete_fetch.is_(True),
            BrokerSyncRun.id > after_run_id,
            BrokerSyncRun.window_start <= posting_date,
            BrokerSyncRun.window_end >= posting_date,
        )
        .order_by(BrokerSyncRun.id.asc())
        .all()
    )
    return [run for run in runs if run_requested_account(run, source_account_id)]


def runs_proving_absence(db: Session, row: BrokerSourceTransaction) -> list[BrokerSyncRun]:
    """Runs that prove a staged transaction is no longer at the source. Empty = nothing proven.

    The row itself must have been returned by a complete fetch whose window held its posting
    date, and must be a usable row (an error row or a row without a posting date proves nothing).
    """
    if row.state == "error" or row.posting_date is None or not row.source_account_id:
        return []
    seen_in = db.get(BrokerSyncRun, row.last_seen_run_id)
    if (
        seen_in is None
        or seen_in.result != "ok"
        or not seen_in.complete_fetch
        or seen_in.window_start is None
        or seen_in.window_end is None
        or not (seen_in.window_start <= row.posting_date <= seen_in.window_end)
    ):
        return []
    return runs_usable_for_absence(
        db,
        row.connection_id,
        row.source_account_id,
        posting_date=row.posting_date,
        after_run_id=row.last_seen_run_id,
    )


def _log_login_required(db: Session, connection: BrokerConnection, error_code: str) -> None:
    """The one warning for the alert path. Not repeated until a complete sync has cleared it.

    A connection can go back and forth (the daily look finds no error, `verify` passes, the fetch
    is refused again): that must not turn into one warning a day. And two jobs that reach this
    point at the same moment must send one warning, so the right to send it is claimed in the
    database with one conditional update, committed, and only the winner logs. Whatever the
    caller has changed on the session so far is committed with it.
    """
    db.flush()
    claimed = db.execute(
        sa.update(BrokerConnection)
        .where(BrokerConnection.id == connection.id, BrokerConnection.login_alerted_at.is_(None))
        .values(login_alerted_at=_utcnow())
        .execution_options(synchronize_session=False)
    )
    db.commit()
    db.refresh(connection)
    if claimed.rowcount != 1:
        return
    logger.warning(
        "broker_sync.login_required connection_id=%s broker=%s error_code=%s",
        connection.id,
        connection.broker,
        error_code,
        extra={
            "connection_id": connection.id,
            "broker": connection.broker,
            "error_code": error_code,
        },
    )


def _store_raw_pages(db: Session, run_id: int, raw_pages: tuple[RawPage, ...]) -> None:
    for page in raw_pages:
        digest = hashlib.sha256(page.text.encode("utf-8")).hexdigest()
        db.add(
            BrokerSyncRaw(
                run_id=run_id,
                seq=page.seq,
                endpoint=page.endpoint,
                body=page.text,
                sha256=digest,
            )
        )


def _safe_text(value: str | None, limit: int) -> str | None:
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        return None
    return value


def _safe_num(value: Decimal | None) -> Decimal | None:
    if value is None or not _fits_numeric_38_18(value):
        return None
    return value


def _source_fields_differ(
    existing: BrokerSourceTransaction,
    row: SourceTransaction,
    posting_date: date,
) -> bool:
    """Whether the source now sends other values for a row that is stored clean.

    A security type the stored row lacks is not a change: the row was stored before the type was kept, or the
    source did not say then. The kind is left out: it follows from the fields compared here.
    """
    return (
        existing.source_account_id != row.source_account_id
        or existing.source_type != row.source_type
        or existing.source_subtype != row.source_subtype
        or existing.symbol != row.symbol
        or existing.security_name != row.security_name
        or (existing.security_type is not None and existing.security_type != row.security_type)
        or existing.quantity != row.quantity
        or existing.price != row.price
        or existing.amount != row.amount
        or existing.fees != row.fees
        or existing.currency != row.currency
        or existing.posting_date != posting_date
        or existing.transaction_datetime != row.transaction_datetime
    )


def _apply_clean_fields(
    target: BrokerSourceTransaction,
    row: SourceTransaction,
    posting_date: date,
) -> None:
    target.source_account_id = row.source_account_id  # type: ignore[assignment]
    target.source_type = row.source_type  # type: ignore[assignment]
    target.source_subtype = row.source_subtype
    target.kind = row.kind
    target.symbol = row.symbol
    target.security_name = row.security_name
    target.security_type = row.security_type
    target.quantity = row.quantity
    target.price = row.price
    target.amount = row.amount
    target.fees = row.fees
    target.currency = row.currency
    target.posting_date = posting_date
    target.transaction_datetime = row.transaction_datetime


def _stage_one(
    db: Session,
    connection: BrokerConnection,
    tx_run: BrokerSyncRun,
    row: SourceTransaction,
    existing_by_id: dict[str, BrokerSourceTransaction],
) -> tuple[int, int, int, date | None]:
    """Stage one keyed row. Returns (new, changed, error, posting date of a clean row)."""
    d_new = d_changed = d_error = 0
    errors = check_row(row)
    existing = existing_by_id.get(row.source_transaction_id)

    if errors:
        d_error = 1
        reason = "; ".join(errors)
        safe_source_type = _safe_text(row.source_type, 64) or ""
        safe_source_subtype = _safe_text(row.source_subtype, 64)
        safe_symbol = _safe_text(row.symbol, 32)
        safe_security_type = _safe_text(row.security_type, 32)
        safe_currency = (
            row.currency
            if isinstance(row.currency, str) and 0 < len(row.currency) <= 8
            else None
        )
        safe_posting_date = _parse_iso_date(row.posting_date)
        safe_tx_dt = _safe_text(row.transaction_datetime, 40)
        safe_qty = _safe_num(row.quantity)
        safe_price = _safe_num(row.price)
        safe_amount = _safe_num(row.amount)
        safe_fees = _safe_num(row.fees)

        if existing is None:
            staged = BrokerSourceTransaction(
                connection_id=connection.id,
                source_transaction_id=row.source_transaction_id,
                source_account_id=_safe_text(row.source_account_id, 128) or "",
                source_type=safe_source_type,
                source_subtype=safe_source_subtype,
                kind=row.kind,
                symbol=safe_symbol,
                security_name=_safe_text(row.security_name, 100_000),
                security_type=safe_security_type,
                quantity=safe_qty,
                price=safe_price,
                amount=safe_amount,
                fees=safe_fees,
                currency=safe_currency,
                posting_date=safe_posting_date,
                transaction_datetime=safe_tx_dt,
                trade_date=None,
                trade_date_source=None,
                first_seen_run_id=tx_run.id,
                last_seen_run_id=tx_run.id,
                state="error",
                reason=reason,
                raw_json=row.raw_json,
            )
            db.add(staged)
            existing_by_id[row.source_transaction_id] = staged
            d_new = 1
        else:
            # last_seen_run_id only records "seen in this run". Nothing may conclude that a
            # transaction disappeared from a run whose complete_fetch is False; callers must
            # use runs_usable_for_absence().
            existing.last_seen_run_id = tx_run.id
            if existing.state in (*_NOT_IN_LEDGER, "error"):
                if (
                    existing.state != "error"
                    or existing.reason != reason
                    or existing.raw_json != row.raw_json
                ):
                    d_changed = 1
                existing.source_account_id = row.source_account_id
                existing.source_type = safe_source_type
                existing.source_subtype = safe_source_subtype
                existing.kind = row.kind
                existing.symbol = safe_symbol
                existing.security_name = _safe_text(row.security_name, 100_000)
                existing.security_type = safe_security_type
                existing.quantity = safe_qty
                existing.price = safe_price
                existing.amount = safe_amount
                existing.fees = safe_fees
                existing.currency = safe_currency
                existing.posting_date = safe_posting_date
                existing.transaction_datetime = safe_tx_dt
                existing.state = "error"
                existing.reason = reason
                existing.raw_json = row.raw_json
            else:
                existing.reason = "source row changed (invalid)"
                d_changed = 1
        return d_new, d_changed, d_error, None

    posting_date = _parse_iso_date(row.posting_date)
    assert posting_date is not None

    if existing is None:
        staged = BrokerSourceTransaction(
            connection_id=connection.id,
            source_transaction_id=row.source_transaction_id,
            source_account_id=row.source_account_id,
            source_type=row.source_type,
            source_subtype=row.source_subtype,
            kind=row.kind,
            symbol=row.symbol,
            security_name=row.security_name,
            security_type=row.security_type,
            quantity=row.quantity,
            price=row.price,
            amount=row.amount,
            fees=row.fees,
            currency=row.currency,
            posting_date=posting_date,
            transaction_datetime=row.transaction_datetime,
            trade_date=None,
            trade_date_source=None,
            first_seen_run_id=tx_run.id,
            last_seen_run_id=tx_run.id,
            state="staged",
            reason=None,
            raw_json=None,
        )
        db.add(staged)
        existing_by_id[row.source_transaction_id] = staged
        d_new = 1
    else:
        # last_seen_run_id only records "seen in this run". Nothing may conclude that a
        # transaction disappeared from a run whose complete_fetch is False; callers must
        # use runs_usable_for_absence().
        existing.last_seen_run_id = tx_run.id
        if existing.state == "error":
            _apply_clean_fields(existing, row, posting_date)
            existing.state = "staged"
            existing.reason = None
            existing.raw_json = None
            d_changed = 1
        elif _source_fields_differ(existing, row, posting_date):
            d_changed = 1
            if existing.state in _NOT_IN_LEDGER:
                # A review decided on the old values says nothing about the new ones: the row waits again.
                _apply_clean_fields(existing, row, posting_date)
                existing.state = "staged"
                existing.reason = None
            else:
                existing.reason = "source changed"
        else:
            # The same source row. A type learnt now fills an empty one without counting as a change, whatever
            # the row's state. The kind follows what is known now only while the row is not in the ledger.
            if existing.security_type is None and row.security_type is not None:
                existing.security_type = row.security_type
            if existing.state in _NOT_IN_LEDGER:
                existing.kind = row.kind
            if existing.state == "review" and existing.reason == STALE_AFTER_UNDO:
                # The source says again what staging holds: the row is not out of date any more.
                existing.state = "staged"
                existing.reason = None
                d_changed = 1
    return d_new, d_changed, d_error, posting_date


def _stage_refused_row(
    db: Session,
    connection: BrokerConnection,
    tx_run: BrokerSyncRun,
    row: SourceTransaction,
    exc: SQLAlchemyError,
    existing_by_id: dict[str, BrokerSourceTransaction],
) -> bool:
    """Record a row the database would not take as an error row holding its original only.

    Returns False when even that cannot be written. The exception text is never used: it holds
    the statement's parameters.
    """
    try:
        with db.begin_nested():
            staged = BrokerSourceTransaction(
                connection_id=connection.id,
                source_transaction_id=row.source_transaction_id,
                source_account_id=_safe_text(row.source_account_id, 128) or "",
                source_type="",
                kind="unknown",
                first_seen_run_id=tx_run.id,
                last_seen_run_id=tx_run.id,
                state="error",
                reason=f"database refused row: {type(exc).__name__}",
                raw_json=row.raw_json,
            )
            db.add(staged)
            db.flush()
    except (DataError, IntegrityError):
        return False
    existing_by_id[row.source_transaction_id] = staged
    return True


def _stage_transactions(
    db: Session,
    connection: BrokerConnection,
    tx_run: BrokerSyncRun,
    page: TransactionsPage,
    enabled_account_ids: set[str],
) -> tuple[int, int, int, int, date | None, str | None]:
    """Upsert fetched rows into broker_source_transaction.

    Returns (rows_seen, rows_new, rows_changed, rows_error, earliest_date_seen, problem);
    `problem` is None, or why the run must not count as a complete read.
    """
    existing_rows = (
        db.query(BrokerSourceTransaction)
        .filter(BrokerSourceTransaction.connection_id == connection.id)
        .all()
    )
    existing_by_id = {r.source_transaction_id: r for r in existing_rows}

    rows_seen = 0
    rows_new = 0
    rows_changed = 0
    rows_error = 0
    unexpected_account_rows = 0
    unkeyed_row_seen = False
    earliest_date_seen: date | None = None

    for row in page.transactions:
        if not isinstance(row.source_account_id, str) or not row.source_account_id:
            # No account: nobody can say which account this row belongs to, so this run cannot
            # prove anything about any account. The row itself is kept as an error row below.
            unexpected_account_rows += 1
        elif row.source_account_id not in enabled_account_ids:
            # An account that was not asked for. Nothing is staged for it; the answer is not
            # what was requested, so the run does not count as a complete read.
            unexpected_account_rows += 1
            continue

        if (
            not isinstance(row.source_transaction_id, str)
            or not row.source_transaction_id
            or len(row.source_transaction_id) > 128
        ):
            rows_error += 1
            unkeyed_row_seen = True
            continue

        rows_seen += 1
        was_known = row.source_transaction_id in existing_by_id
        try:
            # One savepoint per row: whatever the database refuses about this row stays this
            # row's problem and the rest of the batch goes on.
            with db.begin_nested():
                d_new, d_changed, d_error, posting_date = _stage_one(
                    db, connection, tx_run, row, existing_by_id
                )
                db.flush()
        except (DataError, IntegrityError) as exc:
            # Only what the database says about THIS row's data. Any other database error
            # (connection lost, timeout) is not a row problem and fails the batch.
            d_new, d_changed, d_error, posting_date = 0, 0, 1, None
            if not was_known:
                existing_by_id.pop(row.source_transaction_id, None)
                if _stage_refused_row(db, connection, tx_run, row, exc, existing_by_id):
                    d_new = 1
                else:
                    unkeyed_row_seen = True
            else:
                # The stored row could not be brought up to date; it is left as it was and the
                # run does not count as a complete read.
                unkeyed_row_seen = True
        rows_new += d_new
        rows_changed += d_changed
        rows_error += d_error
        if posting_date is not None and (
            earliest_date_seen is None or posting_date < earliest_date_seen
        ):
            earliest_date_seen = posting_date

    if unexpected_account_rows > 0:
        logger.warning(
            "broker_sync.unexpected_account_rows connection_id=%s count=%d",
            connection.id,
            unexpected_account_rows,
            extra={
                "connection_id": connection.id,
                "count": unexpected_account_rows,
            },
        )

    # Truthy when this run must not count as a complete read, with the reason as its value.
    problem: str | None = None
    if unexpected_account_rows > 0:
        problem = "unexpected_account_rows"
    elif unkeyed_row_seen:
        problem = "unkeyed_row"
    return rows_seen, rows_new, rows_changed, rows_error, earliest_date_seen, problem


def _finish_run_after_rollback(
    db: Session,
    run_id: int,
    connection_id: int,
    *,
    error_code: str,
) -> None:
    try:
        run_row = db.query(BrokerSyncRun).filter(BrokerSyncRun.id == run_id).first()
        if run_row is not None:
            run_row.result = "error"
            run_row.error_code = error_code[:64]
            run_row.complete_fetch = False
            run_row.finished_at = _utcnow()
        conn_row = (
            db.query(BrokerConnection).filter(BrokerConnection.id == connection_id).first()
        )
        if conn_row is not None:
            conn_row.last_error_code = error_code[:64]
        db.commit()
    except SQLAlchemyError:
        db.rollback()


def check_holding(holding: SourceHolding) -> list[str]:
    """Why a holding cannot be stored as received. Empty = it can."""
    reasons: list[str] = []
    for name in holding.bad_fields:
        reasons.append(f"value is not a number: {name}")
    if holding.quantity is None and "quantity" not in holding.bad_fields:
        reasons.append("no quantity")
    if not holding.currency:
        reasons.append("no currency")
    elif len(holding.currency) > 8:
        reasons.append("text too long: currency")
    for name in ("quantity", "cost_basis", "institution_price", "institution_value"):
        if not _fits_numeric_38_18(getattr(holding, name)):
            reasons.append(f"value does not fit: {name}")
    if holding.symbol is not None and len(holding.symbol) > 32:
        reasons.append("text too long: symbol")
    if holding.security_type is not None and len(holding.security_type) > 32:
        reasons.append("text too long: security_type")
    for name in ("symbol", "security_name", "security_type", "currency"):
        value = getattr(holding, name)
        if isinstance(value, str) and "\x00" in value:
            reasons.append(f"text cannot be stored: {name}")
    return reasons


def _holding_row(
    run_id: int, connection_id: int, holding: SourceHolding, reasons: list[str]
) -> BrokerSourceHolding:
    if reasons:
        # Nothing is rounded or cut: the row holds the source's own row and the reasons only.
        return BrokerSourceHolding(
            run_id=run_id,
            connection_id=connection_id,
            source_account_id=holding.source_account_id[:128],
            state="error",
            reason="; ".join(reasons),
            raw_json=holding.raw_json,
        )
    return BrokerSourceHolding(
        run_id=run_id,
        connection_id=connection_id,
        source_account_id=holding.source_account_id,
        symbol=holding.symbol,
        security_name=holding.security_name,
        security_type=holding.security_type,
        quantity=holding.quantity,
        cost_basis=holding.cost_basis,
        institution_price=holding.institution_price,
        institution_value=holding.institution_value,
        institution_price_as_of=holding.institution_price_as_of,
        currency=holding.currency,
        state="staged",
        raw_json=holding.raw_json,
    )


def _sync_holdings(
    db: Session,
    src: BrokerSource,
    connection: BrokerConnection,
    access_token: str,
    enabled_account_ids: list[str],
) -> tuple[int, str, str | None, int]:
    """Run the holdings fetch and store rows. Returns (run_id, result, error_code, count)."""
    holdings_run = BrokerSyncRun(
        connection_id=connection.id,
        kind="holdings",
        started_at=_utcnow(),
        requested_accounts=json.dumps(sorted(enabled_account_ids)),
    )
    db.add(holdings_run)
    db.commit()
    run_id = holdings_run.id
    enabled_set = set(enabled_account_ids)

    try:
        snapshot = src.fetch_holdings(access_token, enabled_account_ids)
        _store_raw_pages(db, run_id, snapshot.raw_pages)
        db.commit()
        count = 0
        unusable = snapshot.unusable_rows
        for holding in snapshot.holdings:
            if holding.source_account_id not in enabled_set:
                unusable += 1  # not an account that was asked for: nothing is stored for it
                continue
            reasons = check_holding(holding)
            row = _holding_row(run_id, connection.id, holding, reasons)
            try:
                with db.begin_nested():
                    db.add(row)
                    db.flush()
            except (DataError, IntegrityError) as exc:
                reasons = [f"database refused row: {type(exc).__name__}"]
                with db.begin_nested():
                    db.add(_holding_row(run_id, connection.id, holding, reasons))
                    db.flush()
            if reasons:
                unusable += 1
            else:
                count += 1
        holdings_run.result = "ok"
        holdings_run.rows_seen = count
        holdings_run.rows_new = count
        holdings_run.rows_error = unusable
        holdings_run.complete_fetch = unusable == 0
        holdings_run.finished_at = _utcnow()
        db.commit()
        return run_id, "ok", None, count
    except PlaidApiError as exc:
        if exc.error_code in LOGIN_REQUIRED_CODES:
            connection.status = "login_required"
            _log_login_required(db, connection, exc.error_code)
        connection.last_error_code = exc.error_code[:64]
        holdings_run.result = "error"
        holdings_run.error_code = exc.error_code[:64]
        holdings_run.complete_fetch = False
        holdings_run.finished_at = _utcnow()
        db.commit()
        return run_id, "error", exc.error_code, 0
    except PlaidTransportError as exc:
        connection.last_error_code = exc.kind[:64]
        holdings_run.result = "error"
        holdings_run.error_code = exc.kind[:64]
        holdings_run.complete_fetch = False
        holdings_run.finished_at = _utcnow()
        db.commit()
        return run_id, "error", exc.kind, 0
    except SQLAlchemyError as exc:
        db.rollback()
        code = _db_error_code(exc)
        logger.error(
            "broker_sync.db_error connection_id=%s code=%s",
            connection.id,
            code,
            extra={"connection_id": connection.id, "error_code": code},
        )
        _finish_run_after_rollback(db, run_id, connection.id, error_code=code)
        return run_id, "error", code, 0
    except Exception as exc:
        db.rollback()
        _finish_run_after_rollback(db, run_id, connection.id, error_code=type(exc).__name__)
        raise


def sync_connection(
    db: Session,
    source: BrokerSource | PlaidClient,
    cipher: TokenCipher,
    connection: BrokerConnection,
    *,
    today: date,
    wait: bool = False,
    require_automatic: bool = False,
    sleep: Callable[[float], None] = time.sleep,
    on_wait: Callable[[int, int], None] | None = None,
) -> SyncResult:
    """Fetch transactions and holdings for one connection into staging tables only."""
    src = _as_source(source)
    _ensure_env_matches(connection, src)

    with connection_sync_lock(db, connection.id) as acquired:
        if not acquired:
            return SyncResult(connection_id=connection.id, result="already_running")

        # Read the row again now that the lock is held: the sync that just finished may have
        # changed its status.
        db.refresh(connection)
        if connection.status != "active":
            return SyncResult(
                connection_id=connection.id,
                result="skipped",
                reason=f"status={connection.status}",
            )
        if require_automatic and not connection.automatic:
            # The scheduled job chose this connection before the lock was held; it may have
            # stopped being the automatic source since.
            return SyncResult(
                connection_id=connection.id, result="skipped", reason="not_automatic"
            )

        enabled_accounts = (
            db.query(BrokerConnectionAccount)
            .filter(
                BrokerConnectionAccount.connection_id == connection.id,
                BrokerConnectionAccount.enabled.is_(True),
            )
            .order_by(BrokerConnectionAccount.id.asc())
            .all()
        )
        if not enabled_accounts:
            return SyncResult(connection_id=connection.id, result="no_enabled_accounts")

        if not connection.access_token_enc:
            raise MissingTokenError(f"connection {connection.id} has no stored access token")
        access_token = cipher.decrypt(connection.access_token_enc)

        enabled_account_ids = [acc.source_account_id for acc in enabled_accounts]
        # A confirmed history holds for the accounts it was confirmed with. An enabled account
        # that no complete 24-month fetch has covered (see history.account_history_covered) makes
        # this run read the whole window; the connection itself is set back only if the fetch
        # works (below). `set_account_enabled` already does this when the owner enables an
        # account; this is the same rule for any other way an account became enabled.
        uncovered_accounts = (
            accounts_without_full_history(db, connection.id, enabled_account_ids)
            if connection.history_status == "complete"
            else []
        )
        window_start, window_end, gap = fetch_window(
            today,
            "partial" if uncovered_accounts else connection.history_status,
            connection.last_sync_at,
        )

        tx_run = BrokerSyncRun(
            connection_id=connection.id,
            kind="transactions",
            window_start=window_start,
            window_end=window_end,
            started_at=_utcnow(),
            requested_accounts=json.dumps(sorted(enabled_account_ids)),
            gap_start=gap[0] if gap else None,
            gap_end=gap[1] if gap else None,
        )
        db.add(tx_run)
        db.commit()
        tx_run_id = tx_run.id
        window_info = {
            "window_start": window_start,
            "window_end": window_end,
            "gap_start": gap[0] if gap else None,
            "gap_end": gap[1] if gap else None,
        }

        try:
            fetch_res = src.fetch_transactions(
                access_token, window_start, window_end, enabled_account_ids
            )
            if isinstance(fetch_res, NotReady) and wait:
                for step_idx, seconds in enumerate(WAIT_STEPS, start=1):
                    if on_wait is not None:
                        on_wait(step_idx, seconds)
                    sleep(seconds)
                    fetch_res = src.fetch_transactions(
                        access_token, window_start, window_end, enabled_account_ids
                    )
                    if not isinstance(fetch_res, NotReady):
                        break

            if isinstance(fetch_res, NotReady):
                tx_run.result = "not_ready"
                tx_run.error_code = fetch_res.reason[:64]
                tx_run.complete_fetch = False
                tx_run.finished_at = _utcnow()
                db.commit()
                return SyncResult(
                    connection_id=connection.id,
                    result="not_ready",
                    error_code=fetch_res.reason,
                    tx_run_id=tx_run_id,
                **window_info,
                    complete_fetch=False,
                )

            # What the source sent is kept even if staging its rows fails afterwards.
            _store_raw_pages(db, tx_run_id, fetch_res.raw_pages)
            db.commit()
            (
                rows_seen,
                rows_new,
                rows_changed,
                rows_error,
                earliest_date_seen,
                unkeyed_row_seen,
            ) = _stage_transactions(
                db, connection, tx_run, fetch_res, set(enabled_account_ids)
            )
            db.flush()

            is_complete = bool(fetch_res.complete) and not unkeyed_row_seen
            tx_run.rows_seen = rows_seen
            tx_run.rows_new = rows_new
            tx_run.rows_changed = rows_changed
            tx_run.rows_error = rows_error
            tx_run.earliest_date_seen = earliest_date_seen
            tx_run.complete_fetch = is_complete
            tx_run.finished_at = _utcnow()

            if is_complete:
                now = _utcnow()
                tx_run.result = "ok"
                tx_run.error_code = None
                if (window_end - window_start).days >= FULL_WINDOW_DAYS:
                    # Only a complete fetch of the whole 24 months says anything about how far
                    # the history goes and how much there is. A recent-window fetch (history
                    # confirmed) must not replace these with what the last 90 days hold.
                    if connection.history_ready_at is None:
                        connection.history_ready_at = now
                    connection.earliest_trade_date = earliest_date_seen
                    connection.total_transactions = rows_seen
                if uncovered_accounts:
                    connection.history_status = "partial"
                connection.last_sync_at = now
                connection.last_error_code = None
                connection.login_alerted_at = None
                if gap:
                    # Only now, with a fetch that worked: the days in the gap can no longer be
                    # fetched, so the history is not complete whatever was confirmed before.
                    # Only the owner sets it back. A failed fetch changes nothing; the gap is
                    # found again by the next run, since last_sync_at has not moved.
                    connection.history_status = "partial"
                db.commit()
                if gap:
                    logger.warning(
                        "broker_sync.history_gap connection_id=%s broker=%s gap_start=%s gap_end=%s",
                        connection.id,
                        connection.broker,
                        gap[0].isoformat(),
                        gap[1].isoformat(),
                        extra={
                            "connection_id": connection.id,
                            "broker": connection.broker,
                            "gap_start": gap[0].isoformat(),
                            "gap_end": gap[1].isoformat(),
                        },
                    )
            else:
                err_code = fetch_res.error_code or unkeyed_row_seen or "incomplete_fetch"
                tx_run.result = "error"
                tx_run.error_code = err_code[:64]
                if err_code in LOGIN_REQUIRED_CODES:
                    connection.status = "login_required"
                    _log_login_required(db, connection, err_code)
                connection.last_error_code = err_code[:64]
                db.commit()
                return SyncResult(
                    connection_id=connection.id,
                    result="error",
                    error_code=err_code,
                    tx_run_id=tx_run_id,
                **window_info,
                    rows_seen=rows_seen,
                    rows_new=rows_new,
                    rows_changed=rows_changed,
                    rows_error=rows_error,
                    earliest_date_seen=earliest_date_seen,
                    complete_fetch=False,
                )
        except PlaidApiError as exc:
            if exc.error_code in LOGIN_REQUIRED_CODES:
                connection.status = "login_required"
                _log_login_required(db, connection, exc.error_code)
            connection.last_error_code = exc.error_code[:64]
            tx_run.result = "error"
            tx_run.error_code = exc.error_code[:64]
            tx_run.complete_fetch = False
            tx_run.finished_at = _utcnow()
            db.commit()
            return SyncResult(
                connection_id=connection.id,
                result="error",
                error_code=exc.error_code,
                tx_run_id=tx_run_id,
                **window_info,
                complete_fetch=False,
            )
        except PlaidTransportError as exc:
            connection.last_error_code = exc.kind[:64]
            tx_run.result = "error"
            tx_run.error_code = exc.kind[:64]
            tx_run.complete_fetch = False
            tx_run.finished_at = _utcnow()
            db.commit()
            return SyncResult(
                connection_id=connection.id,
                result="error",
                error_code=exc.kind,
                tx_run_id=tx_run_id,
                **window_info,
                complete_fetch=False,
            )
        except SQLAlchemyError as exc:
            db.rollback()
            code = _db_error_code(exc)
            logger.error(
                "broker_sync.db_error connection_id=%s code=%s",
                connection.id,
                code,
                extra={"connection_id": connection.id, "error_code": code},
            )
            _finish_run_after_rollback(db, tx_run_id, connection.id, error_code=code)
            return SyncResult(
                connection_id=connection.id,
                result="error",
                error_code=code,
                tx_run_id=tx_run_id,
                **window_info,
                complete_fetch=False,
            )
        except Exception as exc:
            db.rollback()
            _finish_run_after_rollback(
                db, tx_run_id, connection.id, error_code=type(exc).__name__
            )
            raise

        holdings_run_id, holdings_result, holdings_err, holdings_count = _sync_holdings(
            db, src, connection, access_token, enabled_account_ids
        )
        return SyncResult(
            connection_id=connection.id,
            result="ok",
            tx_run_id=tx_run_id,
                **window_info,
            holdings_run_id=holdings_run_id,
            rows_seen=rows_seen,
            rows_new=rows_new,
            rows_changed=rows_changed,
            rows_error=rows_error,
            earliest_date_seen=earliest_date_seen,
            complete_fetch=True,
            holdings_result=holdings_result,
            holdings_error_code=holdings_err,
            holdings_count=holdings_count,
        )


def sync_all(
    db: Session,
    source: BrokerSource | PlaidClient,
    cipher: TokenCipher,
    *,
    today: date,
) -> SyncAllResult:
    """The daily job: look again at connections that need a login, then sync the automatic ones.

    Only connections of the client's own environment are touched. Order, per run:
    1. every `login_required` connection is looked at again (`recheck_login_required`): it comes
       back to `active` only through a `verify` that passes; otherwise nothing is fetched for it
       and no further warning is logged;
    2. every `active` connection, automatic or not: /item/get is read for the consent date (a
       reminder is logged 30, 7 and 1 days before it, once each);
    3. only the `automatic` ones are then synced, `wait=False`. Nothing is fetched for the others.
    One connection failing never stops the next.
    """
    src = _as_source(source)
    rechecks: list[tuple[int, str]] = []
    waiting = (
        db.query(BrokerConnection)
        .filter(
            BrokerConnection.status == "login_required",
            BrokerConnection.environment == src.env,
        )
        .order_by(BrokerConnection.id.asc())
        .all()
    )
    for conn in waiting:
        conn_id = conn.id
        try:
            outcome = recheck_login_required(db, src, cipher, conn)
        except SQLAlchemyError:
            db.rollback()
            outcome = "unknown"
        except Exception:  # noqa: BLE001 - one connection must not stop the others
            db.rollback()
            outcome = "unknown"
        rechecks.append((conn_id, outcome))
        logger.info(
            "broker_sync.login_recheck connection_id=%s outcome=%s",
            conn_id,
            outcome,
            extra={"connection_id": conn_id, "outcome": outcome},
        )

    connections = (
        db.query(BrokerConnection)
        .filter(
            BrokerConnection.status == "active",
            BrokerConnection.environment == src.env,
        )
        .order_by(BrokerConnection.id.asc())
        .all()
    )
    results: list[SyncResult] = []
    reminders = 0
    for conn in connections:
        conn_id = conn.id
        automatic = bool(conn.automatic)
        try:
            usable, sent = _refresh_item_state(db, src, cipher, conn, today)
            reminders += 1 if sent else 0
            if not automatic:
                continue
            if not usable:
                results.append(
                    SyncResult(connection_id=conn_id, result="error", error_code=conn.last_error_code)
                )
                continue
            res = sync_connection(
                db, src, cipher, conn, today=today, wait=False, require_automatic=True
            )
            results.append(res)
        except Exception as exc:  # noqa: BLE001 - one connection must not stop the others
            db.rollback()
            code = type(exc).__name__
            logger.error(
                "broker_sync.connection_failed connection_id=%s error=%s",
                conn_id,
                code,
                extra={"connection_id": conn_id, "error": code},
            )
            if automatic:
                results.append(SyncResult(connection_id=conn_id, result="error", error_code=code))
    return SyncAllResult(
        results=tuple(results), login_rechecks=tuple(rechecks), reminders_sent=reminders
    )


def _refresh_item_state(
    db: Session,
    src: BrokerSource,
    cipher: TokenCipher,
    connection: BrokerConnection,
    today: date,
) -> tuple[bool, bool]:
    """Before a scheduled sync: read /item/get, store the consent date, send a due reminder.

    Returns (usable, reminder sent). When the Item itself says a login is needed the connection
    goes to `login_required` with the one warning for the alert path and nothing is fetched.
    If /item/get cannot be read at all the sync still runs and reports its own result.
    """
    if not connection.access_token_enc:
        return True, False
    access_token = cipher.decrypt(connection.access_token_enc)
    try:
        status = src.item_status(access_token)
    except PlaidApiError as exc:
        if exc.error_code not in LOGIN_REQUIRED_CODES:
            return True, False  # not a login matter: the sync runs and reports its own result
        login_code: str | None = exc.error_code
    except PlaidTransportError:
        return True, False
    else:
        record_consent(connection, status)
        login_code = status.error_code if status.error_code in LOGIN_REQUIRED_CODES else None
    if login_code is not None:
        connection.status = "login_required"
        connection.last_error_code = login_code[:64]
        _log_login_required(db, connection, login_code)
        db.commit()
        return False, False
    db.commit()
    sent = send_consent_reminder(db, connection, today) is not None
    return True, sent
