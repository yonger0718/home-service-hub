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
from .cash_flow_service import cash_flow_model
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


def _zero_tax_notices(rows: list[import_service.ParsedRow]) -> list[dict]:
    """One warning for each lending rebate of the file, not held, whose description states a tax that is nothing as
    stored: the line is booked as interest without a tax row. It stops nothing and is no part of the confirmation
    value: it follows from the file and the hold day alone, and the value names both."""
    notices = []
    for row in rows:
        stated = row.payload.get(broker_firstrade_service.ZERO_TAX_KEY)
        if stated is None or row.status == HELD:
            continue
        day = _row_day(row).isoformat()
        notices.append({
            "code": "tax_rounds_to_zero", "row_index": row.row_index, "date": day, "stated_tax": stated,
            "message": (
                f"row {row.row_index} ({day}): the stated tax {stated} is zero at four decimals; "
                "the interest is booked and no tax row is written"
            ),
        })
    return notices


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
    """One value for the file, the hold day, every row's outcome and every symbol that would be filled, each with
    the stored row as it was read. A file with nothing to fill gets the value it had before symbols were stored."""
    named = [file_sha256, held_from.isoformat(), rows]
    if fills:
        named.append(fills)
    canonical = json.dumps(named, separators=(",", ":"))
    return sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class StoredRow:
    """A stored cash row of the broker, every value exactly as the database gave it: nothing is trimmed, put in
    upper case or emptied. The confirmation value and the fill carry these values (``named``). Only ``fields`` and
    ``stated_symbol``, which say whether the row is a line's and whether it has a symbol, read them loosely."""

    row_id: int
    fingerprint: str
    day: date
    type: str
    amount: Decimal
    currency: str | None
    note: str | None
    symbol: str | None

    @property
    def fields(self) -> tuple:
        """Day, type, amount, currency and description, as ``_fields`` gives them for a row of the file."""
        return (
            self.day, self.type, import_service._as_stored(self.amount), (self.currency or "").upper(),
            self.note or None,
        )

    @property
    def stated_symbol(self) -> str:
        """The symbol the row has; empty when it has none."""
        return (self.symbol or "").strip()

    @property
    def named(self) -> tuple:
        """The row as read, for the confirmation value: an absent value stays absent, an empty one empty."""
        return (
            self.row_id, self.fingerprint, self.day.isoformat(), self.type, str(self.amount), self.currency,
            self.note, self.symbol,
        )


@dataclass(frozen=True)
class SymbolFill:
    """A stored cash row without a symbol, and the symbol the file states for it."""

    stored: StoredRow
    fingerprint: str  # of the file's row
    symbol: str

    @property
    def named(self) -> tuple:
        """What the confirmation value carries of the fill: the stored row as read, the file's row, the symbol."""
        return (*self.stored.named, self.fingerprint, self.symbol)


def _fields(payload: dict) -> tuple:
    """Day, type, amount, currency and description of a cash row of the file, as a stored row has them. The
    description is the file's own: the place a like row gets in its fingerprint is no part of it."""
    return (
        payload["date"], payload["cash_flow_type"], import_service._as_stored(payload["amount"]),
        str(payload["currency"]).upper(), payload.get("note") or None,
    )


def _stored_rows(db: Session, fingerprints: set[str]) -> dict[str, StoredRow]:
    """The broker's stored cash rows that carry those fingerprints, by fingerprint. No two rows carry the same."""
    query = db.query(
        BrokerCashFlow.id, BrokerCashFlow.import_fingerprint, BrokerCashFlow.date, BrokerCashFlow.type,
        BrokerCashFlow.amount, BrokerCashFlow.currency, BrokerCashFlow.note, BrokerCashFlow.symbol,
    ).filter(BrokerCashFlow.broker == BROKER, BrokerCashFlow.import_fingerprint.in_(sorted(fingerprints)))
    return {row.fingerprint: row for row in (StoredRow(*values) for values in query)}


def _symbol_fills(db: Session, rows: list[import_service.ParsedRow]) -> tuple[list[SymbolFill], int, int]:
    """(fills, differ, not_identified) for the cash rows of the file the ledger already has and the file states a
    symbol for. ``rows`` are the rows of the file that are not held. Reads only.

    A line names the stored row that carries its fingerprint, and only if that row also has the line's day, type,
    amount, currency and description. No other row is ever taken in its place: a row stored under another
    fingerprint or under none is not filled by an import, whatever its fields are.

    A line names a row only when the file leaves no doubt that the row is that line's. Both conditions are read
    from what the ledger would store of a line (the amount at the four decimals of the column), never from the
    text of the file:

    - No other cash line of the file has the line's fingerprint. Lines that differ only past the fourth decimal of
      their amount are not counted as alike by the parser and get one fingerprint, so several lines stand for one
      stored row: the ledger holds fewer rows than the file has lines, and which line the row is cannot be said,
      whether or not they state the same symbol.
    - Lines alike in the five fields all state the same symbol. Their fingerprints differ only by their place among
      them, and which comes first in an export is not known.

    So a stored row is named by one line at most and filled once at most. A line that names no row is counted in
    ``not_identified`` and nothing is written for it: the ledger has the line by its day and amount only, or its
    row has other fields by now, or the line is one of such lines. A named row whose symbol is empty gets the
    line's; one that has another symbol keeps it and is counted in ``differ``.
    """
    flows = [row for row in rows if row.payload["_kind"] == "cash_flow"]
    # A fingerprint the file itself writes is repeated in the file, not held by the ledger.
    written = {row.fingerprint for row in flows if row.status == NEW}
    lines = [
        row for row in flows
        if row.status == DUPLICATE and row.payload.get("symbol") and row.fingerprint not in written
    ]
    if not lines:
        return [], 0, 0
    # Every line counts in both, new ones and ones without a symbol too.
    lines_of = Counter(row.fingerprint for row in flows)
    symbols_of: dict[tuple, set] = {}
    for row in flows:
        symbols_of.setdefault(_fields(row.payload), set()).add(row.payload.get("symbol") or None)
    stored = _stored_rows(db, {row.fingerprint for row in lines})
    fills: list[SymbolFill] = []
    differ = not_identified = 0
    for line in lines:
        fields, symbol = _fields(line.payload), line.payload["symbol"]
        owner = stored.get(line.fingerprint)
        the_only_line = lines_of[line.fingerprint] == 1 and len(symbols_of[fields]) == 1
        if owner is None or owner.fields != fields or not the_only_line:
            not_identified += 1
        elif not owner.stated_symbol:
            fills.append(SymbolFill(owner, line.fingerprint, symbol))
        elif owner.stated_symbol != symbol:
            differ += 1  # the row keeps the symbol it has
    return sorted(fills, key=lambda fill: fill.stored.row_id), differ, not_identified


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
    warnings += _zero_tax_notices(parsed.rows)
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
            # get the file's, ``differ`` have another symbol and keep it, ``not_identified`` have no stored row
            # under their fingerprint with their fields and are left as they are.
            "symbol_fill": {"fill": len(fills), "differ": differ, "not_identified": not_identified},
            "warnings": warnings,
            "confirmation": _confirmation(file_sha256, held_from, named, [fill.named for fill in fills]),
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
        # Anything written here can change which money the dividend totals count: a dividend or its tax, a symbol
        # given to a stored row, and a trade too (who held a symbol before an ex-date decides the shares of the
        # estimate). So no kind of row is singled out: what the totals count is read before the first write, under
        # the lock, and again after the last.
        dividends_from = None
        dividends_before = (
            portfolio_snapshot_service.dividend_flows(db) if new_rows or checked.symbol_fills else None
        )
        created_ids = _write(db, new_rows)
        _fill_symbols(db, checked.symbol_fills)
        # Withheld tax written for a past day lowers the cash of every day since. Only the cash of the snapshots
        # is set again, in this transaction: with the rows, or not at all.
        tax_days = [_row_day(row) for row in new_rows if _is_withholding(row)]
        cash_from = min(tax_days, default=None)
        if cash_from is not None:
            portfolio_snapshot_service.refresh_cash_of_existing_rows(db, cash_from)
        if dividends_before is not None:
            # Only the dividend total of the snapshots moves, by the difference of the two readings, in this
            # transaction: with the rows, or not at all.
            db.flush()
            dividends_from = portfolio_snapshot_service.shift_dividends_of_existing_rows(
                db, dividends_before, portfolio_snapshot_service.dividend_flows(db)
            )
        db.commit()
    result = checked.result
    result.dry_run, result.created, result.created_ids = False, len(new_rows), created_ids
    checked.block["snapshot_cash_from"] = cash_from.isoformat() if cash_from else None
    checked.block["snapshot_dividends_from"] = dividends_from.isoformat() if dividends_from else None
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

    The statement itself only touches the row the check read: that id, with every value the check read of it, to
    the letter. Nothing is compared loosely here: a currency in another case, or a description that went from
    nothing to an empty text, is another row. A row that is anything else by now, or is gone, refuses the whole
    import.
    """
    for fill in fills:
        row = fill.stored
        changed = (
            db.query(BrokerCashFlow)
            .filter(
                BrokerCashFlow.id == row.row_id,
                BrokerCashFlow.broker == BROKER,
                BrokerCashFlow.import_fingerprint.is_not_distinct_from(row.fingerprint),
                BrokerCashFlow.date == row.day,
                BrokerCashFlow.type == row.type,
                BrokerCashFlow.amount == row.amount,
                BrokerCashFlow.currency.is_not_distinct_from(row.currency),
                BrokerCashFlow.note.is_not_distinct_from(row.note),
                BrokerCashFlow.symbol.is_not_distinct_from(row.symbol),
            )
            .update({BrokerCashFlow.symbol: fill.symbol}, synchronize_session=False)
        )
        if changed != 1:
            logger.error("firstrade_import.symbol_fill_refused row_id=%s", row.row_id)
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
