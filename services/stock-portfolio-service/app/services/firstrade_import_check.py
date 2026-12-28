"""The check of a Firstrade file: what a dry run reports, and what a real import has to match before it writes.

Parsing, fingerprints and duplicate rules are those of ``import_service``; this module sorts the rows into outcomes,
holds back the two most recent market days and names the whole with one value. A real import carries the value of the
dry run the owner looked at. The check is made again under the ledger write lock, and when it still gives that value
every new row is written in that same transaction, or none.

Log lines and refusals name a row by its number and an error by its kind, never by the row's content.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from decimal import Decimal
from hashlib import sha256
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.exc import DataError, IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from ..models.portfolio import Broker, BrokerCashFlow, Transaction
from . import broker_firstrade_service, import_service, portfolio_snapshot_service
from .broker_sync.locks import LedgerBusy, lock_ledger_for_write
from .broker_sync.us_market_calendar import CalendarNotCovered, is_market_day, next_market_day, previous_market_day
from .cash_flow_service import cash_flow_fingerprint, cash_flow_model
from .portfolio_service import _recompute_day_trade_flags, _trade_calendar_date

logger = logging.getLogger(__name__)

BROKER = Broker.FIRSTRADE.value
NEW, DUPLICATE, HELD, FLAGGED, UNSUPPORTED, ERROR = OUTCOMES = (
    "new", "duplicate", "held", "flagged", "unsupported", "error",
)
_OUTCOME_BY_CODE = {
    import_service.RESHAPED_FILL: FLAGGED,
    import_service.TAX_UNREADABLE: FLAGGED,
    import_service.TAX_CONFLICT: FLAGGED,
    import_service.UNSUPPORTED_ROW: UNSUPPORTED,
    import_service.TAX_REFUND: UNSUPPORTED,
    import_service.PARSE_ERROR: ERROR,
}
_NEW_YORK = ZoneInfo("America/New_York")


class ImportRefused(Exception):
    """The import was refused and wrote no ledger row. ``code`` is for programs, the message for people."""

    def __init__(self, code: str, message: str, *, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass
class Checked:
    parsed: import_service.ParseResult  # every row of the file with its outcome; ``errors`` without held rows
    result: import_service.ImportResult
    block: dict                         # ``import_check`` of the answer
    symbol_fills: list = field(default_factory=list)  # stored rows an import gives their symbol, see ``_symbol_fills``

    @property
    def new_rows(self) -> list[import_service.ParsedRow]:
        return [row for row in self.parsed.rows if row.status == NEW]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def held_from_day(now: datetime) -> date:
    """The first day whose rows are held: the market day before the latest one not after today in New York."""
    today = now.astimezone(_NEW_YORK).date()
    latest = today if is_market_day(today) else previous_market_day(today)
    return previous_market_day(latest)


def valid_until(now: datetime) -> datetime:
    """Until when the value of a dry run made at ``now`` can be used, the ledger staying as it is: the start, in
    New York, of the next market day. From then on the held days are others."""
    following = next_market_day(now.astimezone(_NEW_YORK).date())
    return datetime.combine(following, time.min, tzinfo=_NEW_YORK).astimezone(timezone.utc)


def _is_withholding(row: import_service.ParsedRow) -> bool:
    return bool(row.payload.get("withholding"))


def _withholding(rows: list[import_service.ParsedRow]) -> dict:
    """The tax rows among the rows of a file. A dividend with withheld tax is one line of the file and two rows
    here, so the counts add up to more than the file has lines; this says by how many, and what an import writes."""
    tax_rows = [row for row in rows if _is_withholding(row)]
    new = [row for row in tax_rows if row.status == NEW]
    return {
        "rows": len(tax_rows),
        "new": len(new),
        "new_amount": f"{sum((-row.payload['amount'] for row in new), Decimal('0')):.2f}",
        "currency": "USD",
    }


def _row_day(row: import_service.ParsedRow) -> date:
    payload = row.payload
    return payload["date"] if payload["_kind"] == "cash_flow" else _trade_calendar_date(payload["trade_date"])


def _latest_ledger_day(db: Session) -> date | None:
    """The broker's latest day in the ledger, trade or cash row; an adjustment is no trade."""
    trade = (
        db.query(func.max(Transaction.trade_date))
        .filter(Transaction.broker == BROKER, Transaction.adjustment_kind.is_(None))
        .scalar()
    )
    flow = db.query(func.max(BrokerCashFlow.date)).filter(BrokerCashFlow.broker == BROKER).scalar()
    return max((day for day in (_trade_calendar_date(trade) if trade else None, flow) if day), default=None)


def _confirmation(file_sha256: str, held_from: date, rows: list[tuple], fills: list[tuple]) -> str:
    """One value for the file, the hold day, every row's outcome and every symbol that would be filled. A file with
    nothing to fill gets the value it had before symbols were stored."""
    named = [file_sha256, held_from.isoformat(), rows]
    if fills:
        named.append(fills)
    canonical = json.dumps(named, separators=(",", ":"))
    return sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SymbolFill:
    """A stored cash row without a symbol, and the symbol the file states for it."""

    row_id: int
    fingerprint: str                # of the file's row
    symbol: str
    stored_fingerprint: str | None  # what the stored row carries; an older import may have computed another


def _stored_by_fields(db: Session, wanted: set[str], claimed: set[str]) -> dict[str, list[tuple]]:
    """Stored rows whose own day, type, amount, currency and description give one of the ``wanted`` fingerprints,
    though they are stored under another: an import before the present fingerprint wrote them. A row a file row
    owns by its stored fingerprint (``claimed``) is nobody else's."""
    found: dict[str, list[tuple]] = {}
    query = db.query(
        BrokerCashFlow.id, BrokerCashFlow.date, BrokerCashFlow.type, BrokerCashFlow.amount, BrokerCashFlow.currency,
        BrokerCashFlow.note, BrokerCashFlow.import_fingerprint, BrokerCashFlow.symbol,
    ).filter(BrokerCashFlow.broker == BROKER)
    for row_id, day, type_, amount, currency, note, stored_fingerprint, symbol in query:
        if stored_fingerprint in claimed:
            continue
        fingerprint = cash_flow_fingerprint(
            broker=BROKER, date_=day, type_=type_, amount=Decimal(amount), currency=currency, note=note,
        )
        if fingerprint in wanted:
            found.setdefault(fingerprint, []).append((row_id, stored_fingerprint, symbol))
    return found


def _symbol_fills(db: Session, rows: list[import_service.ParsedRow]) -> tuple[list[SymbolFill], int, int]:
    """(fills, differ, not_identified) for the cash rows of the file the ledger already has.

    A stored row is the file's row when it carries the row's fingerprint, or when no row does and exactly one
    stored row has the day, type, amount, currency and description the fingerprint is made of. A duplicate that is
    recognised by day and amount only, or that two stored rows answer to, names no single row: it is counted in
    ``not_identified`` and left alone. An identified row whose symbol is empty gets the file's; one that has a
    symbol keeps it, and a file that states another is counted in ``differ``. Reads only.
    """
    # A fingerprint the file itself writes is repeated in the file, not held by the ledger.
    written = {row.fingerprint for row in rows if row.status == NEW and row.payload["_kind"] == "cash_flow"}
    stated: dict[str, set[str]] = {}
    for row in rows:
        symbol = row.payload.get("symbol")
        if row.status == DUPLICATE and row.payload["_kind"] == "cash_flow" and symbol:
            if row.fingerprint not in written:
                stated.setdefault(row.fingerprint, set()).add(symbol)
    if not stated:
        return [], 0, 0
    stored = {
        fingerprint: (row_id, fingerprint, symbol)
        for row_id, fingerprint, symbol in db.query(
            BrokerCashFlow.id, BrokerCashFlow.import_fingerprint, BrokerCashFlow.symbol
        ).filter(BrokerCashFlow.broker == BROKER, BrokerCashFlow.import_fingerprint.in_(sorted(stated)))
    }
    unnamed = set(stated) - set(stored)
    if unnamed:
        claimed = {row.fingerprint for row in rows if row.payload["_kind"] == "cash_flow"}
        for fingerprint, alike in _stored_by_fields(db, unnamed, claimed).items():
            if len(alike) == 1:
                stored[fingerprint] = alike[0]
    fills: list[SymbolFill] = []
    differ = not_identified = 0
    for fingerprint in sorted(stated):
        symbols = stated[fingerprint]
        if fingerprint not in stored:
            not_identified += 1
            continue
        row_id, stored_fingerprint, has = stored[fingerprint]
        has = (has or "").strip()
        if len(symbols) > 1 or (has and has not in symbols):
            differ += 1  # the file states another symbol, or two for one row: nothing is written
        elif not has:
            fills.append(SymbolFill(row_id, fingerprint, next(iter(symbols)), stored_fingerprint))
    return sorted(fills, key=lambda fill: fill.row_id), differ, not_identified


def check(db: Session, raw: bytes, *, held_from: date) -> Checked:
    """What an import of the file would do to the ledger as it is now. Reads only and asks no rate source."""
    parsed = broker_firstrade_service.parse(raw)
    held_rows = [row for row in parsed.rows if _row_day(row) >= held_from]
    held_errors, open_errors = [], []
    for error in parsed.errors:
        (held_errors if error.day is not None and error.day >= held_from else open_errors).append(error)
    # A held row is not looked at further. Fingerprints and content keys carry the day, so leaving it out changes
    # nothing for the others.
    rest = import_service.ParseResult(
        rows=[row for row in parsed.rows if _row_day(row) < held_from], errors=open_errors
    )
    result = import_service.commit_transactions(db, rest, dry_run=True)
    result.parsed = len(parsed.rows)

    codes = {error.row_index: error.code for error in result.errors}
    for row in held_rows:
        row.status = HELD
    for row in rest.rows:
        if row.status == "error":
            row.status = _OUTCOME_BY_CODE[codes[row.row_index]]

    named = [
        (row.row_index, row.status, row.payload["_kind"], row.fingerprint, codes.get(row.row_index))
        for row in parsed.rows
    ]
    named += [(error.row_index, HELD, None, None, None) for error in held_errors]
    named += [(error.row_index, _OUTCOME_BY_CODE[error.code], None, None, error.code) for error in open_errors]
    named.sort(key=lambda row: row[0])

    counts = Counter(row[1] for row in named)
    days = [_row_day(row) for row in rest.rows] + [error.day for error in open_errors if error.day is not None]
    first_day, last_day = min(days, default=None), max(days, default=None)
    warnings = []
    previous_end = _latest_ledger_day(db)
    # A row the ledger has is dated on or before its latest day, so a file with such a row never gets here.
    if first_day is not None and previous_end is not None and first_day > previous_end:
        warnings.append({
            "code": "coverage_gap", "previous_end": previous_end.isoformat(), "first_day": first_day.isoformat(),
        })
    file_sha256 = sha256(raw).hexdigest()
    fills, differ, not_identified = _symbol_fills(db, rest.rows)
    return Checked(
        parsed=import_service.ParseResult(rows=parsed.rows, errors=open_errors),
        result=result,
        symbol_fills=fills,
        block={
            "file_sha256": file_sha256,
            "held_from": held_from.isoformat(),
            "coverage_start": first_day.isoformat() if first_day else None,
            "coverage_end": last_day.isoformat() if last_day else None,
            "counts": {outcome: counts[outcome] for outcome in OUTCOMES},
            "withholding": _withholding(parsed.rows),
            # Rows the ledger already has, not counted above a second time: ``fill`` of them have no symbol and
            # get the file's, ``differ`` have another symbol and keep it, ``not_identified`` name no single row.
            "symbol_fill": {"fill": len(fills), "differ": differ, "not_identified": not_identified},
            "warnings": warnings,
            "confirmation": _confirmation(
                file_sha256, held_from, named, [(fill.row_id, fill.fingerprint, fill.symbol) for fill in fills]
            ),
        },
    )


def run(db: Session, raw: bytes, *, dry_run: bool, confirmation: str) -> Checked:
    """A dry run reports the check. A real import writes every new row in one transaction, or raises
    ``ImportRefused`` and writes none."""
    if dry_run:
        now = _now()
        checked = check(db, raw, held_from=held_from_day(now))
        try:
            checked.block["valid_until"] = valid_until(now).isoformat()
        except CalendarNotCovered:  # the last day the calendar covers: the hold day is known, the day after is not
            checked.block["valid_until"] = None
        return checked
    if not confirmation:
        raise ImportRefused(
            "confirmation_required",
            "a Firstrade file is imported with the confirmation value of its dry run; no ledger entries were written",
        )
    with _whole_or_nothing(db):
        # Rates are market data and are stored whatever becomes of the import, so they are fetched first, with no
        # lock held, and only for the result the owner saw. Everything is decided again below, under the lock.
        seen = check(db, raw, held_from=held_from_day(_now()))
        if seen.block["confirmation"] == confirmation:
            import_service._backfill_missing_fx(db, import_service.ParseResult(rows=seen.new_rows, errors=[]))
        db.rollback()

        lock_ledger_for_write(db, cash_flows=True)
        # The clock is read again: the rate fetch or the wait for the lock may have run into the next market day,
        # and then the hold day of the dry run no longer applies.
        checked = check(db, raw, held_from=held_from_day(_now()))
        if checked.block["confirmation"] != confirmation:
            raise ImportRefused(
                "preview_changed",
                "the ledger or the file is not what the dry run saw; no ledger entries were written, "
                "do the dry run again",
            )
        new_rows = checked.new_rows
        if any(row.fx_pending for row in new_rows):
            raise ImportRefused("fx_missing", "an exchange rate could not be found; no ledger entries were written")
        created_ids = _write(db, new_rows)
        _fill_symbols(db, checked.symbol_fills)
        # Withheld tax written for a past day lowers the cash of every day since. Only the cash of the snapshots
        # is set again, in this transaction: with the rows, or not at all.
        tax_days = [_row_day(row) for row in new_rows if _is_withholding(row)]
        cash_from = min(tax_days, default=None)
        if cash_from is not None:
            portfolio_snapshot_service.refresh_cash_of_existing_rows(db, cash_from)
        db.commit()
    result = checked.result
    result.dry_run, result.created, result.created_ids = False, len(new_rows), created_ids
    checked.block["snapshot_cash_from"] = cash_from.isoformat() if cash_from else None
    checked.block["symbol_fill"]["filled"] = len(checked.symbol_fills)
    logger.info(
        "firstrade_import.written new=%s held=%s symbols_filled=%s",
        len(new_rows), checked.block["counts"][HELD], len(checked.symbol_fills),
    )
    return checked


@contextmanager
def _whole_or_nothing(db: Session) -> Iterator[None]:
    """Whatever ends the block early rolls the session back. A database error is passed on by its kind only: its
    message carries the values of the row."""
    try:
        yield
    except LedgerBusy:
        db.rollback()
        raise ImportRefused(
            "ledger_busy", "the ledger is being written by something else; no ledger entries were written, "
            "try again in a moment"
        ) from None
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error("firstrade_import.database_error error=%s", type(exc).__name__)
        raise ImportRefused("database_error", "the database could not be used", status=500) from None
    except BaseException:
        db.rollback()
        raise


def _fill_symbols(db: Session, fills: list[SymbolFill]) -> None:
    """Give each named row its symbol, and change nothing else of it. The caller holds the ledger lock and commits.

    The statement itself only touches a row that still has no symbol; a row that got one since the check under the
    lock, or is gone, refuses the whole import.
    """
    for fill in fills:
        changed = (
            db.query(BrokerCashFlow)
            .filter(
                BrokerCashFlow.id == fill.row_id,
                BrokerCashFlow.broker == BROKER,
                BrokerCashFlow.import_fingerprint.is_not_distinct_from(fill.stored_fingerprint),
                func.coalesce(func.trim(BrokerCashFlow.symbol), "") == "",
            )
            .update({BrokerCashFlow.symbol: fill.symbol}, synchronize_session=False)
        )
        if changed != 1:
            logger.error("firstrade_import.symbol_fill_refused row_id=%s", fill.row_id)
            raise ImportRefused(
                "preview_changed",
                "a ledger row is not what the dry run saw; no ledger entries were written, do the dry run again",
            )


def _write(db: Session, rows: list[import_service.ParsedRow]) -> list[int]:
    """Flush the rows; returns the ids of the trades. The caller commits."""
    trade_ids: list[int] = []
    trade_days: set[tuple[str, date]] = set()
    for row in rows:
        currency = import_service.normalize_currency(str(row.payload["currency"]))
        rate = import_service._broker_fx_rate(db, BROKER, currency, _row_day(row))
        is_trade = row.payload["_kind"] == "transaction"
        if is_trade:
            ledger_row = import_service.broker_transaction(row, rate)
        else:
            ledger_row = cash_flow_model(import_service.broker_cash_flow(row, rate), row.fingerprint)
        db.add(ledger_row)
        try:
            db.flush()
        except (IntegrityError, DataError) as exc:
            # The kind and the row number only: the database's message carries the row's values.
            logger.error("firstrade_import.row_refused error=%s row=%s", type(exc).__name__, row.row_index)
            raise ImportRefused(
                "write_failed", f"row {row.row_index} of the file cannot be written; no ledger entries were written"
            ) from None
        if is_trade:
            trade_ids.append(ledger_row.id)
            trade_days.add((ledger_row.symbol, _row_day(row)))
    for symbol, day in sorted(trade_days):
        _recompute_day_trade_flags(db, symbol, day)
    return trade_ids
