"""Firstrade import batches: a posted file is kept with its preview; the owner confirms that file and that preview.

The preview is the dry run of the ordinary import (``import_service.commit_transactions``): one parser, one set of
fingerprints and duplicate rules. This module only sorts its rows into outcomes, holds back the two most recent
market days, and names the whole with one digest.

A confirmation previews the stored file again on the ledger as it is, under the ledger write lock. When the digest
still is the one the owner saw, every ``new`` row is written in that same transaction, or none. Nothing is started
afterwards: the answer says which closes are missing and from which day a recalculation should run.

Log lines and database errors carry ids, states, counts and kinds of error, never a row's content or a file name.
"""

from __future__ import annotations

import csv
import json
import logging
import os
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from zoneinfo import ZoneInfo

from sqlalchemy import case, func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import DataError, IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from ..models.import_batch import BrokerImportBatch, BrokerImportBatchItem, BrokerImportFolderRun, BrokerImportMailDay
from ..models.portfolio import Broker, BrokerCashFlow, Transaction
from . import broker_firstrade_service, import_service
from .broker_dispatch_service import sniff
from .broker_sync import upload_guard
from .broker_sync.close_fill import _held_days, _stored_days, last_finished_us_session
from .broker_sync.locks import LedgerBusy, broker_way_in_lock, lock_ledger_for_write
from .broker_sync.posting import _broker_ledger_problem, _row_digest
from .broker_sync.us_market_calendar import CalendarNotCovered, is_market_day, previous_market_day
from .cash_flow_service import cash_flow_model
from .portfolio_service import _recompute_day_trade_flags, _symbol_market_key, _trade_calendar_date

logger = logging.getLogger(__name__)

BROKER = Broker.FIRSTRADE.value
MAX_FILE_BYTES = 5 * 1024 * 1024  # as the manual upload
RETENTION_ENV = "IMPORT_BATCH_FILE_RETENTION_DAYS"
DEFAULT_RETENTION_DAYS = 30
FOLDER_RUNS_KEPT = 200
FOLDER_RUN_COUNTS = ("files_seen", "files_posted", "files_known", "files_skipped", "files_failed")
MAIL_DAY_MAX_AGE = timedelta(days=60)
MAIL_REMINDER_MARKET_DAYS = 3

NEW, DUPLICATE, HELD, FLAGGED, ERROR = OUTCOMES = ("new", "duplicate", "held", "flagged", "error")
_OUTCOME_BY_CODE = {
    import_service.RESHAPED_FILL: FLAGGED,
    import_service.UNSUPPORTED_ROW: FLAGGED,
    import_service.PARSE_ERROR: ERROR,
}
_NEW_YORK = ZoneInfo("America/New_York")
_CONFIRMATION_LENGTH = 12


class BatchRefused(Exception):
    """The request was refused and the ledger is as it was. ``code`` is for programs, the message for people."""

    def __init__(
        self, code: str, message: str, *, status: int = 409, batch: BrokerImportBatch | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.batch = batch


@dataclass
class Preview:
    rows: list[dict]                      # in file order, as stored on the batch
    new_rows: list[import_service.ParsedRow]
    counts: Counter
    coverage: tuple[date, date] | None    # first and last day among the rows that are not held
    warnings: list[dict]
    digest: str


@dataclass(frozen=True)
class FollowUp:
    recalc_from: date | None                       # the earliest day of a written row, trade or cash
    closes_missing: list[tuple[str, date]] | None  # None: the market calendar does not cover these days


@dataclass(frozen=True)
class Confirmed:
    batch: BrokerImportBatch
    rows_written: int
    follow_up: FollowUp


@dataclass(frozen=True)
class UndoReview:
    batch: BrokerImportBatch
    transactions: int
    cash_flows: int
    confirmation: str
    undone: bool

    @property
    def rows(self) -> int:
        return self.transactions + self.cash_flows


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------------------------------- the preview


def held_from_day(now: datetime) -> date:
    """The first day whose rows are held: the market day before the latest one not after today in New York."""
    today = now.astimezone(_NEW_YORK).date()
    latest = today if is_market_day(today) else previous_market_day(today)
    return previous_market_day(latest)


def _plain(value: object) -> str | None:
    if value is None:
        return None
    return format(value, "f") if isinstance(value, Decimal) else str(value)


def _row_day(row: import_service.ParsedRow) -> date:
    payload = row.payload
    return payload["date"] if payload["_kind"] == "cash_flow" else _trade_calendar_date(payload["trade_date"])


def _preview_row(row: import_service.ParsedRow, outcome: str, error: import_service.ParseError | None) -> dict:
    payload = row.payload
    out = {
        "row": row.row_index, "outcome": outcome, "code": error.code if error else None,
        "message": error.message if error else None, "fx_pending": outcome == NEW and row.fx_pending,
        "kind": payload["_kind"], "day": _row_day(row).isoformat(), "fingerprint": row.fingerprint,
        "type": payload["type"] if payload["_kind"] == "transaction" else payload["cash_flow_type"],
        "currency": payload["currency"],
    }
    names = ("symbol", "name", "quantity", "price", "fee") if payload["_kind"] == "transaction" else ("amount", "note")
    return out | {name: _plain(payload.get(name)) for name in names}


def preview_digest(file_sha256: str, held_from: date, rows: Iterable[dict]) -> str:
    """Equal exactly when two previews are the same: file, cutoff, and every row's outcome, kind, fingerprint, code."""
    canonical = json.dumps(
        [
            file_sha256, held_from.isoformat(),
            [[row["row"], row["outcome"], row["kind"], row["fingerprint"], row["code"]] for row in rows],
        ],
        separators=(",", ":"),
    )
    return sha256(canonical.encode("utf-8")).hexdigest()


def _latest_trade_day(db: Session) -> date | None:
    """The broker's latest trade day in the ledger; an adjustment is no trade."""
    trade = (
        db.query(func.max(Transaction.trade_date))
        .filter(Transaction.broker == BROKER, Transaction.adjustment_kind.is_(None))
        .scalar()
    )
    return _trade_calendar_date(trade) if trade else None


def _previous_coverage_end(db: Session) -> date | None:
    """The last day the broker's confirmed batches reach, or without one the broker's latest ledger day."""
    confirmed = (
        db.query(func.max(BrokerImportBatch.coverage_end))
        .filter(BrokerImportBatch.broker == BROKER, BrokerImportBatch.state == "confirmed")
        .scalar()
    )
    if confirmed is not None:
        return confirmed
    flow = db.query(func.max(BrokerCashFlow.date)).filter(BrokerCashFlow.broker == BROKER).scalar()
    return max((day for day in (_latest_trade_day(db), flow) if day), default=None)


def build_preview(db: Session, raw: bytes, *, held_from: date) -> Preview:
    """What a confirmation would write now. Reads only."""
    try:
        parsed = broker_firstrade_service.parse(raw)
    except csv.Error:
        raise BatchRefused("unreadable_file", "the file cannot be read as CSV", status=422) from None
    result = import_service.commit_transactions(db, parsed, dry_run=True)
    errors = {error.row_index: error for error in result.errors}

    rows: list[dict] = []
    new_rows: list[import_service.ParsedRow] = []
    for row in parsed.rows:
        if _row_day(row) >= held_from:
            rows.append(_preview_row(row, HELD, None))
        elif row.status == "error":
            error = errors[row.row_index]
            rows.append(_preview_row(row, _OUTCOME_BY_CODE[error.code], error))
        else:
            rows.append(_preview_row(row, row.status, None))
            if row.status == NEW:
                new_rows.append(row)
    for error in parsed.errors:
        held = error.day is not None and error.day >= held_from
        rows.append({
            "row": error.row_index, "outcome": HELD if held else _OUTCOME_BY_CODE[error.code],
            "code": None if held else error.code, "message": None if held else error.message, "fx_pending": False,
            "kind": None, "day": error.day.isoformat() if error.day else None, "fingerprint": None,
        })
    rows.sort(key=lambda row: row["row"])

    counts = Counter(row["outcome"] for row in rows)
    days = sorted(date.fromisoformat(row["day"]) for row in rows if row["outcome"] != HELD and row["day"])
    warnings = []
    if days and not counts[DUPLICATE]:
        previous = _previous_coverage_end(db)
        if previous is not None and days[0] > previous:
            warnings.append({
                "code": "coverage_gap", "previous_end": previous.isoformat(), "first_day": days[0].isoformat(),
            })
    return Preview(
        rows=rows, new_rows=new_rows, counts=counts, coverage=(days[0], days[-1]) if days else None,
        warnings=warnings, digest=preview_digest(sha256(raw).hexdigest(), held_from, rows),
    )


def _store_preview(batch: BrokerImportBatch, preview: Preview, now: datetime) -> None:
    batch.coverage_start, batch.coverage_end = preview.coverage or (None, None)
    for outcome in OUTCOMES:
        setattr(batch, f"rows_{outcome}", preview.counts[outcome])
    batch.preview_rows = preview.rows
    batch.preview_digest = preview.digest
    batch.warnings = preview.warnings
    batch.previewed_at = now


# ------------------------------------------------------------------------------------------- shared steps


@contextmanager
def _way_in(db: Session, action: str) -> Iterator[None]:
    """Files of a broker that broker sync feeds are refused, and none is on its way in while that is switched."""
    with broker_way_in_lock(db, BROKER, exclusive=False) as taken:
        if not taken:
            logger.warning("import_batch.refused action=%s cause=switching", action)
            raise BatchRefused(
                "broker_switching",
                f"{BROKER} is being switched to broker sync right now. No ledger entries were written; "
                "try again in a moment.",
            )
        found = upload_guard.refusals(db, [BROKER])
        if found:
            logger.warning(
                "import_batch.refused action=%s connection=%s cause=%s", action, found[0].connection_id, found[0].cause
            )
            raise BatchRefused("broker_synced", found[0].message)
        yield


@contextmanager
def _whole_or_nothing(db: Session) -> Iterator[None]:
    """Whatever ends the block early rolls the session back. A database error is passed on by its kind only: its
    message carries the values of the row."""
    try:
        yield
    except LedgerBusy as exc:
        db.rollback()
        raise BatchRefused("ledger_busy", f"{exc}; nothing was changed, try again in a moment") from None
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error("import_batch.database_error error=%s", type(exc).__name__)
        if isinstance(exc, (IntegrityError, DataError)):
            raise BatchRefused("write_failed", "a row cannot be written; nothing was changed") from None
        raise BatchRefused("database_error", "the database could not be used", status=500) from None
    except BaseException:
        db.rollback()
        raise


def _locked(query):
    """The row as it is now, kept from other writers until the transaction ends."""
    return query.populate_existing().with_for_update()


def get_batch(db: Session, batch_id: int) -> BrokerImportBatch:
    batch = db.get(BrokerImportBatch, batch_id)
    if batch is None:
        raise BatchRefused("not_found", f"there is no import batch {batch_id}", status=404)
    return batch


def _lock_batch(db: Session, batch_id: int, *, state: str) -> BrokerImportBatch:
    batch = _locked(db.query(BrokerImportBatch).filter(BrokerImportBatch.id == batch_id)).one_or_none()
    if batch is None:
        raise BatchRefused("not_found", f"there is no import batch {batch_id}", status=404)
    if batch.state != state:
        raise BatchRefused(f"not_{state}", f"batch {batch_id} is {batch.state}, not {state}")
    return batch


def _log_counts(event: str, batch: BrokerImportBatch) -> None:
    logger.info(
        "import_batch.%s batch_id=%s state=%s new=%s duplicate=%s held=%s flagged=%s error=%s",
        event, batch.id, batch.state, batch.rows_new, batch.rows_duplicate, batch.rows_held, batch.rows_flagged,
        batch.rows_error,
    )


# ------------------------------------------------------------------------------------------- post, list, reject


def post_file(
    db: Session, raw: bytes, file_name: str | None, *, now: datetime | None = None
) -> tuple[BrokerImportBatch, bool]:
    """Keep a file as a waiting batch; returns the batch and whether it is a new one.

    A file that waits already gets its preview made again, with the cutoff of the first one. A file that was
    confirmed is answered with that batch, unchanged.
    """
    now = now or _now()
    if len(raw) > MAX_FILE_BYTES:
        raise BatchRefused("file_too_large", f"CSV exceeds {MAX_FILE_BYTES} bytes", status=413)
    if sniff(raw) is not Broker.FIRSTRADE:
        raise BatchRefused("not_firstrade", "the file is not a Firstrade export", status=422)
    file_sha256 = sha256(raw).hexdigest()

    with _way_in(db, "post"), _whole_or_nothing(db):
        batch = _open_batch(db, file_sha256)
        if batch is None:
            try:
                held_from = held_from_day(now)
            except CalendarNotCovered as exc:
                raise BatchRefused("calendar_not_covered", str(exc), status=422) from None
            batch = BrokerImportBatch(
                broker=BROKER, state="waiting", file_name=(file_name or "")[:255] or None, file_sha256=file_sha256,
                file_size=len(raw), file_bytes=raw, held_from=held_from, created_at=now,
            )
            _store_preview(batch, build_preview(db, raw, held_from=held_from), now)
            db.add(batch)
            try:
                db.commit()
            except IntegrityError:
                # The same file was posted by another request between the look and the insert.
                db.rollback()
                batch = _open_batch(db, file_sha256)
                if batch is None:
                    raise
            else:
                _log_counts("created", batch)
                return batch, True
        if batch.state == "waiting":
            _store_preview(batch, build_preview(db, raw, held_from=batch.held_from), now)
            db.commit()
            _log_counts("refreshed", batch)
        else:
            db.rollback()  # gives the row lock back
        return batch, False


def _open_batch(db: Session, file_sha256: str) -> BrokerImportBatch | None:
    return _locked(
        db.query(BrokerImportBatch).filter(
            BrokerImportBatch.broker == BROKER,
            BrokerImportBatch.file_sha256 == file_sha256,
            BrokerImportBatch.state.in_(("waiting", "confirmed")),
        )
    ).one_or_none()


def list_batches(db: Session, *, state: str | None = None, limit: int = 50) -> list[BrokerImportBatch]:
    """Newest first."""
    query = db.query(BrokerImportBatch)
    if state is not None:
        query = query.filter(BrokerImportBatch.state == state)
    return query.order_by(BrokerImportBatch.id.desc()).limit(limit).all()


def summary(db: Session, *, now: datetime | None = None) -> dict:
    """The waiting batches in numbers, the last folder run and the mail reminder: counts and days only."""
    names = ("rows_new", "rows_flagged", "rows_error", "rows_held")
    waiting, *sums = (
        db.query(
            func.count(BrokerImportBatch.id),
            *(func.coalesce(func.sum(getattr(BrokerImportBatch, name)), 0) for name in names),
        )
        .filter(BrokerImportBatch.state == "waiting")
        .one()
    )
    warnings = db.query(BrokerImportBatch.warnings).filter(BrokerImportBatch.state == "waiting")
    return {
        "waiting": waiting,
        **{name: int(value) for name, value in zip(names, sums)},
        "coverage_gaps": sum(any(warning["code"] == "coverage_gap" for warning in found) for (found,) in warnings),
        "last_folder_run": _last_folder_run(db),
        "mail_reminder": mail_reminder(db, now=now or _now()),
    }


def reject(db: Session, batch_id: int, *, now: datetime | None = None) -> BrokerImportBatch:
    with _whole_or_nothing(db):
        batch = _lock_batch(db, batch_id, state="waiting")
        batch.state = "rejected"
        batch.rejected_at = now or _now()
        db.commit()
    _log_counts("rejected", batch)
    return batch


# ------------------------------------------------------------------------------------------- folder job, mail days


def record_folder_run(
    db: Session, *, result: str, error_kind: str | None, counts: dict[str, int], now: datetime | None = None
) -> BrokerImportFolderRun:
    """Keep a run the folder job reports at its end; the newest ``FOLDER_RUNS_KEPT`` stay."""
    now = now or _now()
    with _whole_or_nothing(db):
        run = BrokerImportFolderRun(
            broker=BROKER, finished_at=now, result=result, error_kind=error_kind, created_at=now,
            **{name: counts[name] for name in FOLDER_RUN_COUNTS},
        )
        db.add(run)
        db.flush()
        oldest_kept = (
            db.query(BrokerImportFolderRun.id)
            .filter(BrokerImportFolderRun.broker == BROKER)
            .order_by(BrokerImportFolderRun.id.desc())
            .offset(FOLDER_RUNS_KEPT - 1)
            .limit(1)
            .scalar()
        )
        if oldest_kept is not None:
            db.query(BrokerImportFolderRun).filter(
                BrokerImportFolderRun.broker == BROKER, BrokerImportFolderRun.id < oldest_kept
            ).delete(synchronize_session=False)
        db.commit()
    logger.info(
        "import_batch.folder_run run_id=%s result=%s seen=%s posted=%s known=%s skipped=%s failed=%s",
        run.id, run.result, *(getattr(run, name) for name in FOLDER_RUN_COUNTS),
    )
    return run


def folder_run_out(run: BrokerImportFolderRun) -> dict:
    finished_at = run.finished_at
    if finished_at.tzinfo is None:  # SQLite gives the zone back as nothing; what was stored is UTC
        finished_at = finished_at.replace(tzinfo=timezone.utc)
    return {
        "finished_at": finished_at.isoformat(), "result": run.result, "error_kind": run.error_kind,
        **{name: getattr(run, name) for name in FOLDER_RUN_COUNTS},
    }


def _last_folder_run(db: Session) -> dict | None:
    run = (
        db.query(BrokerImportFolderRun)
        .filter(BrokerImportFolderRun.broker == BROKER)
        .order_by(BrokerImportFolderRun.id.desc())
        .first()
    )
    return folder_run_out(run) if run else None


def store_mail_days(db: Session, days: Iterable[date], *, now: datetime | None = None) -> dict[str, int]:
    """Store each day once. A day older than ``MAIL_DAY_MAX_AGE`` or later than today in New York is ignored."""
    now = now or _now()
    today = now.astimezone(_NEW_YORK).date()
    sent = set(days)
    accepted = sorted(day for day in sent if today - MAIL_DAY_MAX_AGE <= day <= today)
    stored = 0
    with _whole_or_nothing(db):
        insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
        for day in accepted:
            stored += db.execute(
                insert(BrokerImportMailDay)
                .values(broker=BROKER, day=day, first_seen_at=now)
                .on_conflict_do_nothing(index_elements=["broker", "day"])
            ).rowcount
        db.commit()
    out = {"stored": stored, "known": len(accepted) - stored, "ignored": len(sent) - len(accepted)}
    logger.info("import_batch.mail_days stored=%s known=%s ignored=%s", *out.values())
    return out


def _market_days_ended(day: date, today: date, wanted: int) -> bool:
    """Whether ``wanted`` market days after ``day`` are over, ``today`` being the day in New York."""
    ended = 0
    current = day + timedelta(days=1)
    while current < today and ended < wanted:
        ended += is_market_day(current)
        current += timedelta(days=1)
    return ended >= wanted


def mail_reminder(db: Session, *, now: datetime) -> dict | None:
    """The mail days no file covers although three US market days have ended since: how many, the first, the last.

    A market day has ended when the next day has begun in New York. A mail day is left out when the market calendar
    does not cover the years needed to count: the summary is still answered, without a reminder for that day.
    """
    today = now.astimezone(_NEW_YORK).date()
    days = [
        day
        for (day,) in db.query(BrokerImportMailDay.day)
        .filter(BrokerImportMailDay.broker == BROKER, BrokerImportMailDay.day >= today - MAIL_DAY_MAX_AGE)
        .order_by(BrokerImportMailDay.day)
    ]
    if not days:
        return None
    coverages = (
        db.query(BrokerImportBatch.coverage_start, BrokerImportBatch.coverage_end)
        .filter(
            BrokerImportBatch.broker == BROKER, BrokerImportBatch.state.in_(("waiting", "confirmed")),
            BrokerImportBatch.coverage_start.isnot(None), BrokerImportBatch.coverage_end >= days[0],
        )
        .all()
    )
    latest_trade = _latest_trade_day(db)

    def is_due(day: date) -> bool:
        if latest_trade is not None and latest_trade >= day:
            return False
        if any(start <= day <= end for start, end in coverages):
            return False
        try:
            return _market_days_ended(day, today, MAIL_REMINDER_MARKET_DAYS)
        except CalendarNotCovered:
            return False

    due = [day for day in days if is_due(day)]
    return {"days": len(due), "first_day": due[0].isoformat(), "last_day": due[-1].isoformat()} if due else None


# ------------------------------------------------------------------------------------------- confirm


def confirm(
    db: Session, batch_id: int, *, file_sha256: str, preview_digest: str, now: datetime | None = None
) -> Confirmed:
    """Write every ``new`` row of the batch in one transaction, if file and preview are what the owner saw."""
    now = now or _now()
    with _way_in(db, "confirm"), _whole_or_nothing(db):
        db.rollback()
        batch = get_batch(db, batch_id)
        if batch.state == "waiting" and batch.file_sha256 == file_sha256:
            # Rates are market data and are stored whatever becomes of the batch, so they are fetched first, with no
            # lock held. Only for the preview the owner saw; the decisions are all made again below, under the lock.
            preview = build_preview(db, batch.file_bytes, held_from=batch.held_from)
            if preview.digest == preview_digest:
                import_service._backfill_missing_fx(
                    db, import_service.ParseResult(rows=preview.new_rows, errors=[]),
                    today=now.astimezone(timezone.utc).date(),
                )
        db.rollback()

        lock_ledger_for_write(db, cash_flows=True)
        batch = _lock_batch(db, batch_id, state="waiting")
        raw = batch.file_bytes
        if file_sha256 != batch.file_sha256 or sha256(raw).hexdigest() != batch.file_sha256:
            raise BatchRefused("file_mismatch", f"batch {batch_id} holds another file; nothing was written")
        preview = build_preview(db, raw, held_from=batch.held_from)
        _store_preview(batch, preview, now)
        if preview.digest != preview_digest:
            db.commit()  # the new preview only
            _log_counts("refreshed", batch)
            raise BatchRefused(
                "preview_changed", f"the preview of batch {batch_id} is not the confirmed one; nothing was written",
                batch=batch,
            )
        trades = _write_rows(db, batch, preview.new_rows)
        batch.state = "confirmed"
        batch.confirmed_at = now
        follow_up = _follow_up(db, trades, min((_row_day(row) for row in preview.new_rows), default=None), now)
        db.commit()
    _log_counts("confirmed", batch)
    return Confirmed(batch=batch, rows_written=len(preview.new_rows), follow_up=follow_up)


def _write_rows(
    db: Session, batch: BrokerImportBatch, rows: list[import_service.ParsedRow]
) -> list[tuple[str, str, date]]:
    """Flush the rows and what was written of them; returns the trades' (symbol, market, day). The caller commits."""
    rates = {}
    for row in rows:
        currency = import_service.normalize_currency(str(row.payload["currency"]))
        rates[row.row_index] = import_service._broker_fx_rate(db, BROKER, currency, _row_day(row))
        if rates[row.row_index] is None and currency != "TWD":
            raise BatchRefused("fx_missing", "an exchange rate could not be found; nothing was written")

    trades = []
    for row in rows:
        if row.payload["_kind"] == "cash_flow":
            ledger_row = cash_flow_model(import_service.broker_cash_flow(row, rates[row.row_index]), row.fingerprint)
        else:
            ledger_row = import_service.broker_transaction(row, rates[row.row_index])
        db.add(ledger_row)
        try:
            db.flush()
        except (IntegrityError, DataError) as exc:
            # The kind and the row number only: the database's message carries the row's values.
            logger.error("import_batch.database_error error=%s row=%s", type(exc).__name__, row.row_index)
            raise BatchRefused(
                "write_failed", f"row {row.row_index} of the file cannot be written; nothing was changed"
            ) from None
        db.refresh(ledger_row)  # as the database returns it, for the digest
        is_trade = isinstance(ledger_row, Transaction)
        db.add(BrokerImportBatchItem(
            batch_id=batch.id,
            row_number=row.row_index,
            ledger_transaction_id=ledger_row.id if is_trade else None,
            ledger_cash_flow_id=None if is_trade else ledger_row.id,
            row_digest=_row_digest(ledger_row),
        ))
        if is_trade:
            trades.append((ledger_row.symbol, ledger_row.market, _row_day(row)))
    db.flush()
    for symbol, day in sorted({(symbol, day) for symbol, _market, day in trades}):
        _recompute_day_trade_flags(db, symbol, day)
    db.flush()
    return trades


def _follow_up(db: Session, trades: list[tuple[str, str, date]], first_written: date | None, now: datetime) -> FollowUp:
    """What the owner may want to run next. Nothing is fetched or started here.

    A recalculation starts at the earliest written row, cash rows included: they change the cash of every later
    day. A close is missing for a written symbol on a market day on which the ledger holds it and no close is stored.
    """
    if not trades:
        return FollowUp(recalc_from=first_written, closes_missing=[])
    first_day: dict[tuple[str, str], date] = {}
    for symbol, market, day in trades:
        first_day[symbol, market] = min(day, first_day.get((symbol, market), day))
    earliest = min(first_day.values())
    try:
        last = last_finished_us_session(now)
        market_days = {
            day for day in (earliest + timedelta(days=n) for n in range((last - earliest).days + 1)) if is_market_day(day)
        }
    except CalendarNotCovered:
        return FollowUp(recalc_from=first_written, closes_missing=None)
    held = _held_days(db, first_day, earliest, last)
    stored = _stored_days(db, first_day, earliest, last)
    missing = sorted(
        (symbol, day)
        for (symbol, market), first in first_day.items()
        for day in held[symbol, market] & market_days
        if day >= first and (symbol, market, day) not in stored
    )
    return FollowUp(recalc_from=first_written, closes_missing=missing)


# ------------------------------------------------------------------------------------------- undo


def review_undo(db: Session, batch_id: int) -> UndoReview:
    """What an undo would remove and the value that confirms it. Nothing stays changed."""
    try:
        with _whole_or_nothing(db):
            db.rollback()
            return _undo(db, batch_id, confirm=None, now=None)
    finally:
        db.rollback()


def undo(db: Session, batch_id: int, *, confirm: str, now: datetime | None = None) -> UndoReview:
    """Remove every ledger row the batch wrote, or none."""
    with _whole_or_nothing(db):
        db.rollback()
        lock_ledger_for_write(db, cash_flows=True)
        review = _undo(db, batch_id, confirm=confirm, now=now or _now())
        db.commit()
    logger.info(
        "import_batch.undone batch_id=%s state=%s removed=%s", review.batch.id, review.batch.state, review.rows
    )
    return review


def _undo(db: Session, batch_id: int, *, confirm: str | None, now: datetime | None) -> UndoReview:
    """The removal, flushed. The caller commits it, or rolls it back when it only wanted the report."""
    batch = _lock_batch(db, batch_id, state="confirmed")
    items = (
        db.query(BrokerImportBatchItem)
        .filter(BrokerImportBatchItem.batch_id == batch.id)
        .order_by(BrokerImportBatchItem.id)
        .all()
    )
    # The items are the only record of what the batch wrote. A list that is not the confirmed preview's new rows
    # is damaged, and removing what is left of it would leave a ledger row behind.
    written = sorted(row["row"] for row in batch.preview_rows if row["outcome"] == NEW)
    if sorted(item.row_number for item in items) != written or len(items) != batch.rows_new:
        raise BatchRefused(
            "items_incomplete",
            f"the record of what batch {batch_id} wrote is not complete; nothing was changed",
        )

    confirmation = sha256(
        json.dumps([
            "undo-import-batch", batch.id, batch.preview_digest,
            [[item.ledger_transaction_id, item.ledger_cash_flow_id, item.row_digest] for item in items],
        ]).encode("utf-8")
    ).hexdigest()[:_CONFIRMATION_LENGTH]
    if confirm is not None and confirm.strip().lower() != confirmation:
        raise BatchRefused("wrong_confirmation", "the confirmation value does not match; nothing was changed")

    ledger_rows = []
    for item in items:
        if item.ledger_transaction_id is not None:
            ledger_row = db.get(Transaction, item.ledger_transaction_id)
        else:
            ledger_row = db.get(BrokerCashFlow, item.ledger_cash_flow_id)
        if ledger_row is None or _row_digest(ledger_row) != item.row_digest:
            raise BatchRefused(
                "row_changed", f"a ledger row of batch {batch_id} is missing or was changed since; nothing was changed"
            )
        ledger_rows.append(ledger_row)

    trades = [row for row in ledger_rows if isinstance(row, Transaction)]
    keys = sorted({_symbol_market_key(row) for row in trades})
    if trades:
        first_id = min(row.id for row in trades)
        later_adjustments = db.query(Transaction).filter(
            Transaction.broker == BROKER, Transaction.adjustment_kind.isnot(None), Transaction.id > first_id
        )
        if any(_symbol_market_key(row) in keys for row in later_adjustments):
            raise BatchRefused(
                "adjustment_rests_on_batch",
                "a rounding adjustment written later rests on a symbol of the batch; remove the adjustment first",
            )
    days = sorted({(row.symbol, _trade_calendar_date(row.trade_date)) for row in trades})
    for ledger_row in ledger_rows:
        db.delete(ledger_row)
    batch.state = "undone"
    batch.undone_at = now
    db.flush()
    for symbol, day in days:
        _recompute_day_trade_flags(db, symbol, day)
    db.flush()
    db.expire_all()
    if any(_broker_ledger_problem(db, BROKER, key) for key in keys):
        raise BatchRefused(
            "ledger_guard", "other ledger rows of this broker sell what the batch bought; nothing was changed"
        )
    return UndoReview(
        batch=batch, transactions=len(trades), cash_flows=len(ledger_rows) - len(trades), confirmation=confirmation,
        undone=confirm is not None,
    )


# ------------------------------------------------------------------------------------------- retention


def retention_days() -> int:
    raw = (os.getenv(RETENTION_ENV) or "").strip()
    days = int(raw) if raw else DEFAULT_RETENTION_DAYS
    if days < 0:
        raise ValueError(f"{RETENTION_ENV} must not be negative")
    return days


def purge_files(db: Session, *, now: datetime | None = None, days: int | None = None) -> int:
    """Clear the file of every batch closed longer ago than the retention period; the batch and its items stay."""
    limit = (now or _now()) - timedelta(days=retention_days() if days is None else days)
    closed_at = case(
        (BrokerImportBatch.state == "confirmed", BrokerImportBatch.confirmed_at),
        (BrokerImportBatch.state == "rejected", BrokerImportBatch.rejected_at),
        (BrokerImportBatch.state == "undone", BrokerImportBatch.undone_at),
    )
    with _whole_or_nothing(db):
        ids = [
            batch_id
            for (batch_id,) in _locked(
                db.query(BrokerImportBatch.id)
                .filter(BrokerImportBatch.file_bytes.isnot(None), closed_at < limit)
                .order_by(BrokerImportBatch.id)
            )
        ]
        if ids:
            db.query(BrokerImportBatch).filter(BrokerImportBatch.id.in_(ids)).update(
                {BrokerImportBatch.file_bytes: None}, synchronize_session=False
            )
        db.commit()
    logger.info("import_batch.purged batches=%s batch_ids=%s", len(ids), ",".join(map(str, ids)) or "-")
    return len(ids)
