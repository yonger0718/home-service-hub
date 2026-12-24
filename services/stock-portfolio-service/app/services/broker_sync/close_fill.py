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
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.models.broker_sync import BrokerConnection, BrokerPostingBatch, BrokerSourceTransaction
from app.models.portfolio import BrokerCashFlow, PositionSide, Transaction, TransactionType
from app.models.price_history import PriceHistory
from app.services.portfolio_service import _load_adjusted_transactions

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


def _insert_missing(db: Session, rows: list[dict]) -> int:
    """Insert the rows that do not exist yet; a row that does is left exactly as it is. Returns the number written."""
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    written = 0
    for values in rows:
        statement = insert(PriceHistory).values(**values).on_conflict_do_nothing(
            index_elements=["symbol", "market", "date"]
        )
        written += db.execute(statement).rowcount or 0
    return written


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
