"""Daily closes for the symbols of one posting batch, so that a snapshot replay can value the days it added.

The scheduled price refresh stores the latest close of the symbols held today. A batch can put trades on days
in the past, and of symbols that are no longer held: the replay then finds no close for a day the symbol's
market was open and values the holding at zero. This fills those days, and only those:

- the batch's traded symbols, nothing else;
- from the batch's earliest trade day to the last finished session of the symbol's market;
- days on which the ledger held the symbol at the close, every broker together, counted as the replay counts;
- days the market traded and ``price_history`` has no row for.

Add-only: a row that exists is never changed (``INSERT ... ON CONFLICT DO NOTHING``), whatever its source. A
day the history source gives no close for is counted as missing and stays empty; nothing is guessed or carried
forward. Nothing here takes the connection's sync lock or the ledger locks, starts a replay, or runs by itself
for an older batch. The log line carries counts: no symbol, no price; the history source is asked in its quiet
mode, so it names no symbol either.

Two limits, both on the side of filling late rather than wrong. A US session counts as finished at the regular
closing time, so the day of a shortened session is filled only by a run after that time. A market the history
source serves but no calendar here knows (LSE) gets the days the source returns, never a bar dated on the
current day or later (nothing says that session has ended), and its missing days cannot be counted: the report
says for how many symbols that is so instead of saying zero.

A second mode, :func:`fill_ledger_closes`, does the same for the whole ledger instead of one batch: every US and
LSE symbol the ledger ever held, on the days it was held. It reads the source's ``Close`` (never ``Adj Close``),
brings it to the share basis of the ledger day, and writes a symbol only when every ledger trade of it could be
set against the close of its day and agrees with it. Its docstring has the rules.
"""

from __future__ import annotations

import logging
import math
import time as time_module
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from sqlalchemy import tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.models.broker_sync import BrokerConnection, BrokerPostingBatch, BrokerSourceTransaction
from app.models.portfolio import BrokerCashFlow, PositionSide, Transaction, TransactionType
from app.models.price_history import PriceHistory
from app.services.portfolio_service import (
    _load_adjusted_transactions,
    _load_corp_actions_by_symbol,
    _symbol_market_key,
)

from .connections import BrokerSyncError
from .us_market_calendar import is_market_day, previous_market_day

logger = logging.getLogger(__name__)

# The markets the history source serves (the keys of ``yfinance_fetcher._SYMBOL_SUFFIX``; a test keeps the two
# equal). A symbol of any other market is counted and left alone: its closes come from that market's own feed.
HISTORY_MARKETS = ("US", "LSE")
SOURCE = "yfinance"

_NEW_YORK = ZoneInfo("America/New_York")
# Where the day of a market without a calendar is read. A market not named here is read in UTC only.
_MARKET_ZONE = {"LSE": ZoneInfo("Europe/London")}
# A shortened session ends earlier; its close is then taken a few hours late, never early.
_US_CLOSE = time(16, 0)
_FOUR_PLACES = Decimal("0.0001")
_ZERO = Decimal("0")
# Days back, and the period of the source that reaches at least that far.
_PERIODS = ((28, "1mo"), (85, "3mo"), (175, "6mo"), (360, "1y"), (725, "2y"), (1820, "5y"), (3645, "10y"))

Key = tuple[str, str]  # (symbol, market)
# (items, period) -> (rows, errors): the signature of ``yfinance_fetcher.fetch_history``.
HistoryFetch = Callable[[list[Key], str], tuple[list, list[str]]]


class NotFillable(BrokerSyncError):
    """The batch cannot be filled for (not this connection's, undone, outside the market calendar)."""


class CloseFetchFailed(BrokerSyncError):
    """The history source could not be asked. The message names the kind of error only."""


@dataclass(frozen=True)
class CloseFillReport:
    connection_id: int
    batch_id: int
    symbols: int            # traded symbols of the batch
    not_covered: int        # of them: symbols of a market the history source does not serve; nothing was asked
    unanswered: int         # of them: symbols the source returned no close at all for
    days_filled: int        # rows written (dry run: rows that would be written)
    days_missing: int       # held market days without a row that the source gave no close for
    uncounted: int          # of them: asked symbols of a market without a calendar; their missing days are unknown
    replay_from: date | None  # the batch's earliest ledger day, trade or deposit: snapshots from here are stale
    dry_run: bool


def _quiet_history(items: list[Key], period: str) -> tuple[list, list[str]]:
    """The service's own history path: it drops a session that has not finished and skips empty closes. Asked in
    its quiet mode: what it skips is logged as a count and the kinds of error, with no symbol and no message of
    the source."""
    from app.services.quotes import yfinance_fetcher  # imported late: it loads pandas and yfinance

    return yfinance_fetcher.fetch_history(items, period=period, quiet=True)


# The default source of a fill. A name of its own, so that the tests can stand in for it everywhere.
_fetch_history = _quiet_history


def _day(value: object) -> date:
    """The ledger day of a trade, as the replay reads it."""
    return value.date() if isinstance(value, datetime) else value


def last_finished_us_session(now: datetime) -> date:
    """The latest US market day whose regular session has ended at ``now``."""
    local = now.astimezone(_NEW_YORK)
    today = local.date()
    if is_market_day(today) and local.time() >= _US_CLOSE:
        return today
    return previous_market_day(today)


def first_day_not_taken(now: datetime, market: str) -> date:
    """For a market without a calendar: the first day whose bar is not taken, because it may not be a close yet.

    The current day, read both in UTC and where the market is, whichever is earlier: nothing here knows when that
    market's session ends, and the source passes a bar of the running session on when its own session data is
    missing. Such a day is filled by a later run.
    """
    today = now.astimezone(timezone.utc).date()
    zone = _MARKET_ZONE.get(market)
    return min(today, now.astimezone(zone).date()) if zone else today


def period_covering(first: date, today: date) -> str:
    """The shortest history period the source offers that reaches back to ``first``."""
    days = (today - first).days + 7  # a week to spare: the source counts its periods in its own time zone
    for limit, period in _PERIODS:
        if days < limit:
            return period
    return "max"


def _batch_rows(db: Session, connection: BrokerConnection, batch_id: int) -> tuple[list[Transaction], list[date]]:
    """The batch's trades in the ledger, and the days of its deposits."""
    batch = db.get(BrokerPostingBatch, batch_id)
    if batch is None or batch.connection_id != connection.id:
        raise NotFillable(f"connection {connection.id} has no batch {batch_id}")
    if batch.undone_at is not None:
        raise NotFillable(f"batch {batch_id} was undone; it holds no ledger row to fill closes for")
    staged = (
        db.query(BrokerSourceTransaction)
        .filter(
            BrokerSourceTransaction.connection_id == connection.id,
            BrokerSourceTransaction.posting_batch_id == batch.id,
        )
        .all()
    )
    trades, flow_days = [], []
    for row in staged:
        if row.ledger_transaction_id:
            trade = db.get(Transaction, row.ledger_transaction_id)
            if trade is not None:
                trades.append(trade)
        elif row.ledger_cash_flow_id:
            flow = db.get(BrokerCashFlow, row.ledger_cash_flow_id)
            if flow is not None:
                flow_days.append(flow.date)
    return trades, flow_days


def _held_days(db: Session, keys: Iterable[Key], first: date, last: date) -> dict[Key, set[date]]:
    """Per symbol, the days from ``first`` to ``last`` on which the ledger held it at the close.

    The same count as ``networth_backfill_service.replay_snapshots_range``: every broker's rows, split-adjusted,
    in the summary's order; shorts left out; a symbol whose signed buys minus sells are not above zero is not
    held, whatever the clamped quantity says.
    """
    wanted = set(keys)
    trades: dict[Key, list] = defaultdict(list)
    for row in _load_adjusted_transactions(db):
        key = (row.symbol, (getattr(row, "market", "TW") or "TW").upper())
        if key in wanted:
            trades[key].append(row)

    held: dict[Key, set[date]] = {key: set() for key in wanted}
    for key, rows in trades.items():
        quantity, signed, index = _ZERO, _ZERO, 0
        current = first
        while current <= last:
            while index < len(rows) and _day(rows[index].trade_date) <= current:
                row = rows[index]
                index += 1
                side = getattr(row, "position_side", None) or PositionSide.LONG
                if not isinstance(side, PositionSide):
                    side = PositionSide(side)
                if side is PositionSide.SHORT:
                    continue
                amount = Decimal(row.quantity)
                if row.type == TransactionType.BUY:
                    quantity += amount
                    signed += amount
                else:
                    signed -= amount
                    quantity = max(quantity - amount, _ZERO)
            if quantity > 0 and signed > 0:
                held[key].add(current)
            current += timedelta(days=1)
    return held


def _stored_days(db: Session, keys: Iterable[Key], first: date, last: date) -> set[tuple[str, str, date]]:
    keys = sorted(set(keys))
    if not keys:
        return set()
    rows = (
        db.query(PriceHistory.symbol, PriceHistory.market, PriceHistory.date)
        .filter(
            tuple_(PriceHistory.symbol, PriceHistory.market).in_(keys),
            PriceHistory.date >= first,
            PriceHistory.date <= last,
        )
        .all()
    )
    return {(symbol, market, day) for symbol, market, day in rows}


def _price(value: object) -> Decimal | None:
    """A price as the column keeps it (four places); None when there is none or it would not be above zero."""
    if value is None:
        return None
    rounded = Decimal(str(value)).quantize(_FOUR_PLACES, rounding=ROUND_HALF_UP)
    return rounded if rounded > 0 else None


def _values(row: object) -> dict | None:
    """The ``price_history`` row for one bar of the source, or None when the bar carries no usable close."""
    close = _price(row.close)
    if close is None:
        return None
    opening, high, low = _price(row.open), _price(row.high), _price(row.low)
    if high is not None and low is not None and high < low:
        high = low = None  # the table refuses such a bar; the close is what the replay reads
    return {
        "symbol": row.symbol, "market": row.market, "date": row.date, "open": opening, "high": high, "low": low,
        "close": close, "volume": row.volume, "turnover": None, "currency": row.currency, "source": SOURCE,
    }


def _insert_missing_rows(db: Session, rows: list[dict]) -> list[dict]:
    """Insert the rows that do not exist yet; a row that does is left exactly as it is. Returns the rows this
    call wrote: the statement's own row count says so, not a comparison of values afterwards."""
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    written = []
    for values in rows:
        statement = insert(PriceHistory).values(**values).on_conflict_do_nothing(
            index_elements=["symbol", "market", "date"]
        )
        if db.execute(statement).rowcount:
            written.append(values)
    return written


def _insert_missing(db: Session, rows: list[dict]) -> int:
    """Insert the rows that do not exist yet; a row that does is left exactly as it is. Returns the number written."""
    return len(_insert_missing_rows(db, rows))


def fill_closes(
    db: Session,
    connection: BrokerConnection,
    *,
    batch_id: int,
    dry_run: bool = False,
    fetch: HistoryFetch | None = None,
    now: datetime | None = None,
) -> CloseFillReport:
    """Fill the closes one batch's symbols lack, or with ``dry_run`` only count them.

    The call owns the session's transaction: whatever was pending in it is rolled back first. The source is asked
    with no transaction open, and the rows are then written and committed in one short transaction.
    """
    now = now or datetime.now(timezone.utc)
    fetch = fetch or _fetch_history
    db.rollback()
    connection_id = connection.id  # read now: after the commit below the row would have to be loaded again
    try:
        trades, flow_days = _batch_rows(db, connection, batch_id)
        trade_days = [_day(trade.trade_date) for trade in trades]
        replay_from = min(trade_days + flow_days, default=None)
        keys = sorted({(trade.symbol, (trade.market or "TW").upper()) for trade in trades})
        covered = [key for key in keys if key[1] in HISTORY_MARKETS]

        wanted: set[tuple[str, str, date]] = set()   # US: the days a close is owed for
        open_ended: dict[Key, set[date]] = {}        # other markets: the held days; the source says which traded
        stored: set[tuple[str, str, date]] = set()
        first = min(trade_days, default=None)
        if covered:
            today = now.astimezone(timezone.utc).date()
            us_days: set[date] = set()
            last = today
            if any(market == "US" for _symbol, market in covered):
                try:
                    us_last = last_finished_us_session(now)
                    us_days = {
                        first + timedelta(days=offset)
                        for offset in range(max((us_last - first).days + 1, 0))
                        if is_market_day(first + timedelta(days=offset))
                    }
                except ValueError as exc:  # CalendarNotCovered: a year the table does not know
                    raise NotFillable(str(exc)) from None
                last = max(today, us_last)
            held = _held_days(db, covered, first, last)
            stored = _stored_days(db, covered, first, last)
            for key in covered:
                if key[1] == "US":
                    wanted |= {(*key, day) for day in held[key] & us_days} - stored
                else:
                    open_ended[key] = held[key]
    finally:
        db.rollback()  # nothing was written; no transaction stays open while the source is asked

    rows: list = []
    asked = sorted(
        {(symbol, market) for symbol, market, _date in wanted} | {key for key, days in open_ended.items() if days}
    )
    if asked:
        try:
            rows, _errors = fetch(asked, period_covering(first, now.astimezone(timezone.utc).date()))
        except Exception as exc:  # noqa: BLE001 - the source's message may name what was asked for
            raise CloseFetchFailed(f"the history source could not be asked ({type(exc).__name__})") from None

    answered: set[Key] = set()
    to_write: dict[tuple[str, str, date], dict] = {}
    for row in rows:
        key = (row.symbol, row.market)
        values = _values(row)
        if key not in asked or values is None:
            continue
        answered.add(key)
        cell = (*key, row.date)
        if cell in wanted:
            to_write[cell] = values
        elif row.date in open_ended.get(key, ()) and cell not in stored and row.date < first_day_not_taken(now, key[1]):
            to_write[cell] = values

    missing = len(wanted - set(to_write))
    filled = len(to_write)
    if not dry_run and to_write:
        try:
            filled = _insert_missing(db, [to_write[cell] for cell in sorted(to_write)])
            db.commit()
        except BaseException:
            db.rollback()
            raise

    report = CloseFillReport(
        connection_id=connection_id,
        batch_id=batch_id,
        symbols=len(keys),
        not_covered=len(keys) - len(covered),
        unanswered=len(set(asked) - answered),
        days_filled=filled,
        days_missing=missing,
        uncounted=sum(1 for days in open_ended.values() if days),
        replay_from=replay_from,
        dry_run=dry_run,
    )
    logger.info(
        "broker_sync.closes_filled connection_id=%s batch_id=%s symbols=%s not_covered=%s unanswered=%s "
        "filled=%s missing=%s uncounted=%s dry_run=%s",
        report.connection_id, report.batch_id, report.symbols, report.not_covered, report.unanswered,
        report.days_filled, report.days_missing, report.uncounted, str(report.dry_run).lower(),
    )
    return report


# ---- the whole ledger ----

DEFAULT_PAUSE = 1.5  # seconds between two requests to the source
# A close and a trade of the same day, on the same share basis, are this near to each other (close / trade price).
RATIO_LOW, RATIO_HIGH = Decimal("0.8"), Decimal("1.25")
# A larger move between two consecutive closes of a holding is listed for a look: a split undone wrongly shows so.
LARGE_MOVE_PERCENT = Decimal("30")
# A recorded corporate action and a split of the source with the same ratio, this many days apart at most and not
# on the same day, are one event dated twice. The days between them would get a wrong close.
SPLIT_DATE_WINDOW = 5

VERDICT_WRITE = "write"
VERDICT_NOTHING = "nothing to write"
VERDICT_OUT_OF_RANGE = "out of range"
VERDICT_UNVERIFIABLE = "unverifiable"
VERDICT_NOT_FOUND = "not found"
VERDICT_FAILED = "failed"
VERDICT_SPLIT_DATE = "split date differs"

# Why a trade could not be set against a close.
NO_PRICE = "no price"
NO_CLOSE = "no close that day"
OTHER_CURRENCY = "another currency"

_ONE = Decimal(1)
_HUNDRED = Decimal(100)
_THREE_PLACES = Decimal("0.001")
_TWO_PLACES = Decimal("0.01")
_RATIO_PLACES = Decimal("0.00000001")  # ``corporate_actions.ratio`` is Numeric(18, 8)

# (key, period) -> the symbol's bars and splits (``yfinance_fetcher.SymbolHistory``), or None when the source does
# not know the symbol. Any other failure is raised.
SymbolHistoryFetch = Callable[[Key, str], object]


@dataclass(frozen=True)
class LedgerSymbolLine:
    """One symbol of the whole-ledger fill."""

    symbol: str
    market: str
    held_from: date | None    # first and last day the ledger held it at a close, up to the last day taken
    held_to: date | None
    days_needed: int          # held days without a stored close (``counted``: market days; else weekdays)
    days_found: int           # of them: days the source has a close for
    days_without_close: int   # of them: days it has none for (an upper bound unless ``counted``)
    counted: bool             # a calendar says which of the held days the market traded
    trades: int               # ledger trades of the symbol, every broker, long and short; no adjustment rows
    adjustments: int          # its adjustment rows (``adjustment_kind IS NOT NULL``): no trades, never compared
    compared: int             # of the trades: set against the close of their day
    not_compared: int         # of the trades: not set against one; with rows to write, each of these stops them
    not_compared_first: date | None  # the day of the first such trade, and why
    not_compared_reason: str | None
    out_of_range: int         # of the compared: close / trade price outside RATIO_LOW..RATIO_HIGH
    ratio_min: Decimal | None  # three places; the check itself is made on the unrounded ratio
    ratio_max: Decimal | None
    splits_restored: int      # dates on which the source's split ratio and the recorded one differ
    max_change: Decimal | None  # percent, absolute, two places: the largest move between two consecutive closes
    max_change_from: date | None  # of one holding, on the series as it is stored after the fill
    max_change_to: date | None
    changes_over_limit: int   # how many such moves are above LARGE_MOVE_PERCENT, on the unrounded percent
    verdict: str
    written: int              # rows written (dry run: rows that would be written)
    failure: str | None = None  # why the source's answer was not used: a class name or a fixed reason, no value
    note: str | None = None   # ``split date differs``: the two dates; a row stored during the run: that it was
    asked: bool = True        # false: nothing was owed, the source was not asked; the trades were set against the
    #                           stored closes only, so ``not_compared`` and ``splits_restored`` say little


@dataclass(frozen=True)
class LargeMove:
    symbol: str
    market: str
    percent: Decimal            # two places; listed because the unrounded percent is above the limit
    day_from: date
    day_to: date
    others: int                 # further moves of the symbol above the limit
    split: Decimal | None       # a share-basis change that falls between the two days, when there is one


@dataclass(frozen=True)
class LedgerCloseFillReport:
    symbols: list[LedgerSymbolLine]
    large_moves: list[LargeMove]
    never_held: int             # foreign symbols with trades that were never held at a close: nothing to fill
    not_in_ledger: list[Key]    # symbols that were named but have no trade in the ledger
    skipped: list[Key]          # symbols of the ledger that were left out by name
    days_written: int           # dry run: days that would be written
    replay_from: date | None    # the earliest day this run wrote: snapshots from here are stale
    dry_run: bool


@dataclass(frozen=True)
class _Plan:
    """What the ledger says about one symbol, read in one pass and kept as plain values."""

    key: Key
    period: str
    first_trade: date
    trades: list[tuple[date, Decimal, str]]     # day, price on the replay's basis, currency; no adjustment rows
    adjustments: int                            # the adjustment rows left out of ``trades``
    actions: list[tuple[date, Decimal]]         # the recorded corporate actions: effective day, ratio
    held: set[date]                             # every day held at a close
    eligible: set[date]                         # of them: up to the last day taken
    wanted: set[date]                           # of them: days a close is owed for
    counted: bool
    stored: dict[date, tuple[Decimal, str]] = field(default_factory=dict)  # close, currency


@dataclass(frozen=True)
class _Bar:
    close: Decimal      # on the ledger's basis of the day, not rounded: what a trade is compared with
    currency: str
    values: dict        # the ``price_history`` row, prices at four places: what is stored


@dataclass(frozen=True)
class _Outcome:
    line: LedgerSymbolLine
    to_write: dict[date, dict]      # empty unless the verdict is ``write``
    split: Decimal | None           # the share-basis change between the two days of the largest move


class _Rejected(Exception):
    """The source's answer for one symbol cannot be used. The message is a fixed reason: no symbol, no value."""


def _quiet_symbol_history(key: Key, period: str):
    """The service's own path for one symbol: ``Close`` of a request with ``auto_adjust=False``, and the splits of
    the period. Asked in its quiet mode, so that the library logs no symbol."""
    from app.services.quotes import yfinance_fetcher  # imported late: it loads pandas and yfinance

    return yfinance_fetcher.fetch_history_with_splits(key[0], key[1], period, quiet=True)


# The default source of the whole-ledger fill. A name of its own, so that the tests can stand in for it everywhere.
_fetch_symbol_history = _quiet_symbol_history


def last_day_taken(now: datetime, market: str) -> date:
    """The last day the whole-ledger fill takes a close for: never the current day or a later one.

    US: the last market day before the current day in New York. A session that ended an hour ago is left to the
    daily refresh. Any other market, or a year the US calendar does not know: the day before
    :func:`first_day_not_taken`.
    """
    if market == "US":
        try:
            return previous_market_day(now.astimezone(_NEW_YORK).date())
        except ValueError:  # CalendarNotCovered
            pass
    return first_day_not_taken(now, market) - timedelta(days=1)


def _product(pairs: Iterable[tuple[date, Decimal]], after: date) -> Decimal:
    """The product of the ratios dated after ``after``: the rule of ``portfolio_service._factor_for_trade``."""
    result = _ONE
    for day, ratio in pairs:
        if day > after:
            result *= ratio
    return result


def _named(keys: Sequence[Key] | None) -> list[Key]:
    return list(dict.fromkeys((symbol.strip().upper(), market.strip().upper()) for symbol, market in keys or ()))


def _is_adjustment(row: object) -> bool:
    """Whether a ledger row is a bookkeeping row and no market trade: ``adjustment_kind IS NOT NULL``.

    The table allows one kind (``ck_transactions_adjustment_kind``): ``rounding_residue``, a row at price 0 that
    ``broker_sync.residue`` plans to close a remainder of share dust. Every importer reads such a row the same way
    ("an adjustment is no trade"). It still counts for the held days, as in the replay; it is only not compared
    with a close, and the report says how many there are. A row without a kind is a trade whatever its price.
    """
    return getattr(getattr(row, "_base", row), "adjustment_kind", None) is not None


def _ledger_plans(
    db: Session, only: Sequence[Key] | None, skip: Sequence[Key] | None, now: datetime
) -> tuple[list[_Plan], list[tuple[Key, str]], int, list[Key], list[Key]]:
    """The plans, the symbols no plan could be made for (with the kind of error), and the counts of the report."""
    today = now.astimezone(timezone.utc).date()
    rows_of: dict[Key, list] = defaultdict(list)
    for row in _load_adjusted_transactions(db):
        market = (getattr(row, "market", "TW") or "TW").upper()
        if market in HISTORY_MARKETS:
            rows_of[(row.symbol, market)].append(row)

    not_in_ledger: list[Key] = []
    if only is not None:
        named = _named(only)
        not_in_ledger = [key for key in named if key not in rows_of]
        rows_of = {key: rows for key, rows in rows_of.items() if key in named}
    skipped = [key for key in _named(skip) if key in rows_of]
    keys = sorted(set(rows_of) - set(skipped))
    if not keys:
        return [], [], 0, not_in_ledger, skipped

    limits = {market: last_day_taken(now, market) for market in {market for _symbol, market in keys}}
    first = min(_day(row.trade_date) for rows in rows_of.values() for row in rows)
    last = max(max(limits.values()), first)
    held = _held_days(db, keys, first, last)
    actions_of = _load_corp_actions_by_symbol(db)
    stored: dict[Key, dict[date, tuple[Decimal, str]]] = defaultdict(dict)
    for symbol, market, day, close, currency in (
        db.query(
            PriceHistory.symbol, PriceHistory.market, PriceHistory.date, PriceHistory.close, PriceHistory.currency
        )
        .filter(
            tuple_(PriceHistory.symbol, PriceHistory.market).in_(keys),
            PriceHistory.date >= first,
            PriceHistory.date <= last,
        )
        .all()
    ):
        stored[(symbol, market)][day] = (Decimal(str(close)), currency or "")

    plans: list[_Plan] = []
    broken: list[tuple[Key, str]] = []
    never_held = 0
    for key in keys:
        try:
            rows = rows_of[key]
            eligible = {day for day in held[key] if day <= limits[key[1]]}
            if not eligible:
                never_held += 1
                continue
            counted = key[1] == "US"
            wanted: set[date] = set()
            if counted:
                try:
                    wanted = {day for day in eligible if is_market_day(day)}
                except ValueError:  # CalendarNotCovered: a held day in a year the table does not know
                    counted = False
            if not counted:
                wanted = {day for day in eligible if day.weekday() < 5}
            first_trade = min(_day(row.trade_date) for row in rows)
            trades = [
                (_day(row.trade_date), Decimal(row.price), (row.currency or "").strip())
                for row in rows if not _is_adjustment(row)
            ]
            plans.append(_Plan(
                key=key,
                period=period_covering(first_trade, today),
                first_trade=first_trade,
                trades=trades,
                adjustments=len(rows) - len(trades),
                actions=[
                    (action.effective_date, Decimal(action.ratio))
                    for action in actions_of.get(_symbol_market_key(rows[0]), [])
                ],
                held=held[key],
                eligible=eligible,
                wanted=wanted - set(stored[key]),
                counted=counted,
                stored=dict(stored[key]),
            ))
        except Exception as exc:  # noqa: BLE001 - one symbol's rows must not stop the others
            broken.append((key, type(exc).__name__))
    return plans, broken, never_held, not_in_ledger, skipped


def _ask(fetch: SymbolHistoryFetch, plan: _Plan, pause: float, sleep: Callable[[float], None]):
    """One request, and one more after a pause when the first failed. Returns (history, the kind of failure)."""
    failure = None
    for attempt in (1, 2):
        try:
            return fetch(plan.key, plan.period), None
        except Exception as exc:  # noqa: BLE001 - the source's message may name what was asked for
            failure = type(exc).__name__
            if attempt == 1:
                sleep(pause)
    return None, failure


def _finite(value: object) -> Decimal | None:
    """A number of the source as a Decimal; None when there is none or it is not finite (NaN, an infinity)."""
    if value is None:
        return None
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _same_ratio(one: Decimal, other: Decimal) -> bool:
    """Whether two ratios are the same at the precision the ledger keeps one at: eight places, rounded as the
    column rounds. A relative margin would not do: one new share for 600 is 0.00166667 in the table and
    0.0016666667 from the source, two parts in a million apart."""
    return (
        one.quantize(_RATIO_PLACES, rounding=ROUND_HALF_UP) == other.quantize(_RATIO_PLACES, rounding=ROUND_HALF_UP)
    )


def _split_date_conflicts(plan: _Plan, splits: list[tuple[date, Decimal]]) -> list[tuple[date, date]]:
    """(the source's split day, the ledger's effective day) of each event the two date differently.

    A recorded action and a split of the source with the same ratio cancel in ``S ÷ F`` only when they carry the
    same date. One to ``SPLIT_DATE_WINDOW`` days apart, the days from the earlier date to the day before the
    later one would be stored a whole ratio off, and the trade check cannot see it: the trade's price is on the
    same wrong basis. An action with no such split near it, and a split with no such action, are what the rule is
    for and are left to it. An event that ends on or before the first trade day changes nothing here.
    """
    actions = plan.actions
    paired_actions = {
        index for index, (day, ratio) in enumerate(actions)
        if any(day == split_day and _same_ratio(split_ratio, ratio) for split_day, split_ratio in splits)
    }
    paired_splits = {
        index for index, (day, ratio) in enumerate(splits)
        if any(day == action_day and _same_ratio(ratio, action_ratio) for action_day, action_ratio in actions)
    }
    conflicts: list[tuple[date, date]] = []
    for index, (action_day, action_ratio) in enumerate(actions):
        if index in paired_actions:
            continue
        for other, (split_day, split_ratio) in enumerate(splits):
            if other in paired_splits or not _same_ratio(split_ratio, action_ratio):
                continue
            apart = abs((split_day - action_day).days)
            if 1 <= apart <= SPLIT_DATE_WINDOW and max(split_day, action_day) > plan.first_trade:
                conflicts.append((split_day, action_day))
    return conflicts


def _on_ledger_basis(
    plan: _Plan, history
) -> tuple[dict[date, _Bar], dict[date, Decimal], list[tuple[date, date]]]:
    """The source's bars on the share basis the replay counts each day in.

    Per day ``d``: ``Close(d) × S(d) ÷ F(d)``. ``S(d)`` is the product of the source's split ratios dated after
    ``d``: the source restates every bar for the splits that came later, and this takes that back, to the price
    quoted on the day. ``F(d)`` is the product of the recorded ``corporate_actions`` ratios with an effective day
    after ``d``: the factor ``portfolio_service._factor_for_trade`` multiplies a trade's quantity of that day by
    (and divides its price by), so the close is divided by it as well. A split that is in both is therefore not
    undone twice: its ratio is in ``S`` and in ``F`` and cancels. The volume goes the other way (``÷ S × F``).

    Each bar keeps the unrounded close (what a trade is compared with) and the row to store (four places).
    Also returned: per date, the source's ratio divided by the recorded one where the two differ, and the events
    the two date differently (:func:`_split_date_conflicts`).

    Raises ``_Rejected`` for an answer that cannot be read one way only: a split date or a bar date that is there
    twice (a ratio must never be multiplied twice), or a split ratio that is not a finite number above zero. A
    bar whose close is missing, not finite or not above zero is a day without a close.
    """
    splits: list[tuple[date, Decimal]] = []
    for day, raw in getattr(history, "splits", None) or []:
        ratio = _finite(raw)
        if ratio is None or ratio <= 0:
            raise _Rejected("bad split ratio")
        if any(day == other for other, _ratio in splits):
            raise _Rejected("duplicate split date")
        splits.append((day, ratio))

    of_source = dict(splits)
    of_ledger: dict[date, Decimal] = defaultdict(lambda: _ONE)
    for day, ratio in plan.actions:
        of_ledger[day] *= ratio
    changes = {
        day: of_source.get(day, _ONE) / of_ledger.get(day, _ONE)
        for day in set(of_source) | set(of_ledger)
        if day > plan.first_trade and not _same_ratio(of_source.get(day, _ONE), of_ledger.get(day, _ONE))
    }

    bars: dict[date, _Bar] = {}
    seen: set[date] = set()
    symbol, market = plan.key
    for row in getattr(history, "rows", None) or []:
        if row.date in seen:
            raise _Rejected("duplicate bar date")
        seen.add(row.date)
        close = _finite(row.close)
        if close is None or close <= 0:
            continue
        factor = _product(splits, row.date) / _product(plan.actions, row.date)

        def scaled(value: object, factor: Decimal = factor) -> Decimal | None:
            number = _finite(value)
            return None if number is None else number * factor

        volume = _finite(row.volume)
        values = _values(SimpleNamespace(
            symbol=symbol, market=market, date=row.date, open=scaled(row.open), high=scaled(row.high),
            low=scaled(row.low), close=close * factor,
            volume=None if volume is None else int((volume / factor).to_integral_value(rounding=ROUND_HALF_UP)),
            currency=row.currency,
        ))
        if values is not None:
            bars[row.date] = _Bar(close=close * factor, currency=row.currency or "", values=values)
    return bars, changes, _split_date_conflicts(plan, splits)


def _in_trade_unit(close_currency: str, trade_currency: str) -> Decimal | None:
    """What a close is multiplied by to be read in the unit of a trade; None when the two cannot be compared.

    ``GBp`` is pence and ``GBP`` pounds: the only pair of different units that is compared.
    """
    close_currency, trade_currency = (close_currency or "").strip(), (trade_currency or "").strip()
    if not close_currency or not trade_currency:
        return None
    if close_currency == trade_currency:
        return _ONE
    if {close_currency, trade_currency} == {"GBp", "GBP"}:
        return _ONE / _HUNDRED if close_currency == "GBp" else _HUNDRED
    if "GBp" not in (close_currency, trade_currency) and close_currency.upper() == trade_currency.upper():
        return _ONE
    return None


def _compare(plan: _Plan, bars: dict[date, _Bar]) -> tuple[list[Decimal], list[tuple[date, str]]]:
    """Every trade of the symbol against the close of its day: the ratios, and the trades that have none.

    The close is the stored one, else the source's on the ledger's basis and not rounded, also on a day that gets
    no row (the day a holding was sold in full is not held at the close). A trade without a price above zero, on
    a day with neither, or in another currency than the close has no ratio: (its day, why).
    """
    ratios: list[Decimal] = []
    without: list[tuple[date, str]] = []
    for day, price, currency in plan.trades:
        if not price.is_finite() or price <= 0:
            without.append((day, NO_PRICE))
            continue
        if day in plan.stored:
            close, close_currency = plan.stored[day]
        elif day in bars:
            close, close_currency = bars[day].close, bars[day].currency
        else:
            without.append((day, NO_CLOSE))
            continue
        unit = _in_trade_unit(close_currency, currency)
        if unit is None:
            without.append((day, OTHER_CURRENCY))
            continue
        ratios.append(close * unit / price)
    return ratios, sorted(without)


def _in_major_unit(close: Decimal, currency: str) -> tuple[Decimal, str]:
    """A close in the currency's major unit, with that currency: pence (exactly ``GBp``, the token the read path
    divides by 100) become pounds, so that a row in pence next to a row in pounds is no move."""
    currency = (currency or "").strip()
    if currency == "GBp":
        return close / _HUNDRED, "GBP"
    return close, currency.upper()


def _largest_moves(
    plan: _Plan, closes: dict[date, tuple[Decimal, str]]
) -> tuple[Decimal | None, date | None, date | None, int]:
    """The largest move between two consecutive closes of one holding, in percent of the earlier close and not
    rounded, and how many moves are above the limit. Two closes with a day between them on which the symbol was
    not held belong to two holdings and are not compared; neither are two closes in different currencies."""
    best: tuple[Decimal, date, date] | None = None
    over = 0
    days = sorted(day for day in closes if day in plan.eligible)
    for earlier, later in zip(days, days[1:]):
        if any(earlier + timedelta(days=step) not in plan.held for step in range(1, (later - earlier).days)):
            continue
        before, unit = _in_major_unit(*closes[earlier])
        after, other_unit = _in_major_unit(*closes[later])
        if unit != other_unit or before <= 0:
            continue
        percent = abs(after / before - _ONE) * _HUNDRED
        if percent > LARGE_MOVE_PERCENT:
            over += 1
        if best is None or percent > best[0]:
            best = (percent, earlier, later)
    if best is None:
        return None, None, None, 0
    return best[0], best[1], best[2], over


def _failed_line(key: Key, plan: _Plan | None, failure: str) -> LedgerSymbolLine:
    """The line of a symbol that an error stopped: nothing about it is known for sure, nothing was written."""
    return LedgerSymbolLine(
        symbol=key[0], market=key[1],
        held_from=min(plan.eligible) if plan else None, held_to=max(plan.eligible) if plan else None,
        days_needed=len(plan.wanted) if plan else 0, days_found=0,
        days_without_close=len(plan.wanted) if plan else 0, counted=plan.counted if plan else False,
        trades=len(plan.trades) if plan else 0, adjustments=plan.adjustments if plan else 0, compared=0,
        not_compared=0, not_compared_first=None, not_compared_reason=None, out_of_range=0, ratio_min=None,
        ratio_max=None, splits_restored=0, max_change=None, max_change_from=None, max_change_to=None,
        changes_over_limit=0, verdict=VERDICT_FAILED, written=0, failure=failure,
    )


def _judge(plan: _Plan, history, failure: str | None, note: str | None = None) -> _Outcome:
    """The line of one symbol and the rows to write for it (none unless the verdict is ``write``).

    The order of the verdicts. With days a close is owed for: ``failed`` (the source could not be asked, or its
    answer could not be read one way only), ``not found``. With rows the source has for them: ``split date
    differs``. Then ``out of range`` whenever a compared trade is outside the range, rows to write or not (a
    stored close that disagrees with a trade is worth a look either way). Then ``nothing to write`` when there
    is no row to write: nothing is refused, whatever could not be compared. Then ``unverifiable`` when a trade
    could not be compared, and ``write``.
    """
    bars: dict[date, _Bar] = {}
    changes: dict[date, Decimal] = {}
    conflicts: list[tuple[date, date]] = []
    if history is not None:
        try:
            bars, changes, conflicts = _on_ledger_basis(plan, history)
        except _Rejected as exc:
            failure = str(exc)
    candidates = {day: bars[day].values for day in plan.wanted if day in bars}
    ratios, without = _compare(plan, bars)
    out_of_range = sum(1 for ratio in ratios if not RATIO_LOW <= ratio <= RATIO_HIGH)

    if failure is not None and plan.wanted:
        verdict = VERDICT_FAILED
    elif failure is None and history is None and plan.wanted:
        verdict = VERDICT_NOT_FOUND
    elif conflicts and candidates:
        verdict = VERDICT_SPLIT_DATE
        note = "; ".join(
            f"source {split_day.isoformat()}, ledger {action_day.isoformat()}" for split_day, action_day in conflicts
        )
    elif out_of_range:
        verdict = VERDICT_OUT_OF_RANGE
    elif not candidates:
        verdict = VERDICT_NOTHING
    elif without or not ratios:
        verdict = VERDICT_UNVERIFIABLE
    else:
        verdict = VERDICT_WRITE
    to_write = candidates if verdict == VERDICT_WRITE else {}

    # The series as it is stored after the fill: what is there, and what this verdict adds to it.
    series = dict(plan.stored)
    series.update({day: (values["close"], values["currency"] or "") for day, values in to_write.items()})
    percent, change_from, change_to, over = _largest_moves(plan, series)
    split = None
    if change_from is not None:
        between = _ONE
        for day, ratio in changes.items():
            if change_from < day <= change_to:
                between *= ratio
        split = None if _same_ratio(between, _ONE) else between

    def three(value: Decimal) -> Decimal:
        return value.quantize(_THREE_PLACES, rounding=ROUND_HALF_UP)

    line = LedgerSymbolLine(
        symbol=plan.key[0],
        market=plan.key[1],
        held_from=min(plan.eligible),
        held_to=max(plan.eligible),
        days_needed=len(plan.wanted),
        days_found=len(candidates),
        days_without_close=len(plan.wanted) - len(candidates),
        counted=plan.counted,
        trades=len(plan.trades),
        adjustments=plan.adjustments,
        compared=len(ratios),
        not_compared=len(without),
        not_compared_first=without[0][0] if without else None,
        not_compared_reason=without[0][1] if without else None,
        out_of_range=out_of_range,
        ratio_min=three(min(ratios)) if ratios else None,
        ratio_max=three(max(ratios)) if ratios else None,
        splits_restored=len(changes),
        max_change=None if percent is None else percent.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP),
        max_change_from=change_from,
        max_change_to=change_to,
        changes_over_limit=over,
        verdict=verdict,
        written=len(to_write),
        failure=failure,
        note=note,
    )
    return _Outcome(line=line, to_write=to_write, split=split)


def _stored_on(db: Session, key: Key, days: set[date]) -> dict[date, tuple[Decimal, str]]:
    """The closes ``price_history`` holds for one symbol on ``days``, read in the caller's transaction."""
    if not days:
        return {}
    rows = (
        db.query(PriceHistory.date, PriceHistory.close, PriceHistory.currency)
        .filter(
            PriceHistory.symbol == key[0],
            PriceHistory.market == key[1],
            PriceHistory.date >= min(days),
            PriceHistory.date <= max(days),
        )
        .all()
    )
    return {day: (Decimal(str(close)), currency or "") for day, close, currency in rows if day in days}


def _write(db: Session, plan: _Plan, history, outcome: _Outcome) -> tuple[_Outcome, set[date]]:
    """Insert one symbol's rows, look at what the table then holds, and commit only when the check still passes.

    Between the plan and the insert someone else may have stored a close: ``ON CONFLICT DO NOTHING`` keeps theirs.
    So the rows of the trade days and of the days just written are read back inside the transaction. Where the
    table holds something else than the plan knew (a row that won a conflict, a row that appeared on a trade
    day, a stored row that changed), the symbol is judged again against what is really there. Any other verdict
    than ``write`` rolls the symbol back: nothing of this run stays for it. Returns the outcome that holds and
    the days this run wrote.

    Which rows are this run's is what the insert itself reports, never a guess from equal values: a row of
    someone else's with the same rounded close is theirs, counts as stored, and is what the trade of its day is
    then compared with (the plan compared the unrounded close).
    """
    try:
        inserted = _insert_missing_rows(db, [outcome.to_write[day] for day in sorted(outcome.to_write)])
        days = set(outcome.to_write) | {day for day, _price, _currency in plan.trades}
        actual = _stored_on(db, plan.key, days)
        ours = {values["date"] for values in inserted}
        stored_now = {day: row for day, row in plan.stored.items() if day not in days}
        stored_now.update({day: row for day, row in actual.items() if day not in ours})
        if stored_now != plan.stored:
            again = replace(plan, stored=stored_now, wanted=plan.wanted - set(stored_now))
            outcome = _judge(again, history, None, note="a close stored during the run was kept")
            if outcome.line.verdict != VERDICT_WRITE:
                db.rollback()
                return outcome, set()
            ours &= set(outcome.to_write)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return replace(outcome, line=replace(outcome.line, written=len(ours))), ours


def _rollback_quietly(db: Session) -> None:
    try:
        db.rollback()
    except Exception:  # noqa: BLE001 - the database is away; the next symbol finds out for itself
        pass


def fill_ledger_closes(
    db: Session,
    *,
    dry_run: bool = False,
    only: Sequence[Key] | None = None,
    skip: Sequence[Key] | None = None,
    fetch: SymbolHistoryFetch | None = None,
    now: datetime | None = None,
    pause: float = DEFAULT_PAUSE,
    sleep: Callable[[float], None] = time_module.sleep,
) -> LedgerCloseFillReport:
    """Fill the closes of every US and LSE symbol the ledger ever held, or with ``dry_run`` only say what would
    be written. ``only`` names the symbols to do instead of all of them; ``skip`` names symbols to leave out.

    Which days: the days the ledger held the symbol at the close, every broker together, counted as the replay
    counts (:func:`_held_days`); that ``price_history`` has no row for; up to :func:`last_day_taken`, so never
    the current day. US: the market days of the calendar here. LSE, and a US holding in a year the calendar
    does not know: the days the source has a bar for; the days without a close are then an upper bound
    (weekdays), and the line says so (``counted`` is false).

    Which value: the source's ``Close`` of a request with ``auto_adjust=False``. That is the price of the day
    restated for later splits and not adjusted for dividends; ``Adj Close`` is never read. It is brought to the
    replay's share basis of the day as :func:`_on_ledger_basis` describes: ``Close(d) × S(d) ÷ F(d)``.

    The check, per symbol and before anything is written: every ledger trade of the symbol, long and short, at
    the price the replay reads it at, is compared with the close of its day (stored, or the source's before it
    is rounded for storage). Close ÷ trade price has to be within ``RATIO_LOW``..``RATIO_HIGH``. One trade
    outside it and nothing is written for the symbol (``out of range``). Every trade means every trade: one
    that cannot be compared (no price above zero, no close that day, another currency than the close) keeps
    the symbol's rows from being written too (``unverifiable``). The one kind of row that is no trade is a
    bookkeeping row, ``adjustment_kind IS NOT NULL`` (:func:`_is_adjustment`); the report counts those. A
    recorded corporate action and a split of the source that are the same event on two different dates stop
    the symbol as well (``split date differs``, :func:`_split_date_conflicts`). A symbol the source does not
    know gets nothing: no price is derived from the trades. After the insert the rows the table really holds
    are checked once more (:func:`_write`). A symbol with no row to write is refused nothing: it is ``nothing
    to write`` whatever could not be compared.

    The source is asked once per symbol that is owed a close, with ``pause`` seconds between two requests. A
    symbol that is owed none is not asked, except when its stored closes show a move above
    ``LARGE_MOVE_PERCENT``: the source's splits are then wanted for the note on that move. A request that
    fails is made once more after the same pause, and then the symbol is listed as failed and the next one is
    asked. An answer that cannot be read one way only (a date twice, a split ratio that is no number) is not
    used. An error at any step of one symbol is rolled back for that symbol, listed with the kind of error
    only, and the next symbol is done.

    Add-only and safe to run again: a row that exists is never changed, and each symbol is committed by itself,
    so a run that stops half way keeps what it wrote. The call owns the session's transaction as
    :func:`fill_closes` does. No replay is started. The log line carries counts only.
    """
    if not (math.isfinite(pause) and pause >= 0):
        raise ValueError("the pause has to be a finite number of seconds, zero or more")
    now = now or datetime.now(timezone.utc)
    fetch = fetch or _fetch_symbol_history
    db.rollback()
    try:
        plans, broken, never_held, not_in_ledger, skipped = _ledger_plans(db, only, skip, now)
    finally:
        db.rollback()  # nothing was written; no transaction stays open while the source is asked

    lines = [_failed_line(key, None, failure) for key, failure in broken]
    large_moves: list[LargeMove] = []
    days_written = 0
    replay_from: date | None = None
    requests = 0
    for plan in plans:
        try:
            history, failure = None, None
            asked = bool(plan.wanted or _largest_moves(plan, plan.stored)[3])
            if asked:
                if requests:
                    sleep(pause)
                requests += 1
                history, failure = _ask(fetch, plan, pause, sleep)
            outcome = _judge(plan, history, failure)
            if not asked:
                outcome = replace(outcome, line=replace(outcome.line, asked=False))
            written_days = set(outcome.to_write)
            if outcome.to_write and not dry_run:
                outcome, written_days = _write(db, plan, history, outcome)
        except Exception as exc:  # noqa: BLE001 - one symbol must not stop the others; its message may carry values
            _rollback_quietly(db)
            lines.append(_failed_line(plan.key, plan, type(exc).__name__))
            continue
        line = outcome.line
        if written_days:
            days_written += len(written_days)
            replay_from = min(written_days) if replay_from is None else min(replay_from, *written_days)
        if line.changes_over_limit:
            large_moves.append(LargeMove(
                symbol=line.symbol, market=line.market, percent=line.max_change, day_from=line.max_change_from,
                day_to=line.max_change_to, others=line.changes_over_limit - 1, split=outcome.split,
            ))
        lines.append(line)
    lines.sort(key=lambda line: (line.symbol, line.market))

    report = LedgerCloseFillReport(
        symbols=lines,
        large_moves=large_moves,
        never_held=never_held,
        not_in_ledger=not_in_ledger,
        skipped=skipped,
        days_written=days_written,
        replay_from=replay_from,
        dry_run=dry_run,
    )
    verdicts = [line.verdict for line in lines]
    logger.info(
        "broker_sync.ledger_closes_filled symbols=%s written=%s out_of_range=%s unverifiable=%s not_found=%s "
        "failed=%s split_date_differs=%s large_moves=%s never_held=%s dry_run=%s",
        len(lines), days_written, verdicts.count(VERDICT_OUT_OF_RANGE), verdicts.count(VERDICT_UNVERIFIABLE),
        verdicts.count(VERDICT_NOT_FOUND), verdicts.count(VERDICT_FAILED), verdicts.count(VERDICT_SPLIT_DATE),
        len(large_moves), never_held, str(dry_run).lower(),
    )
    return report
