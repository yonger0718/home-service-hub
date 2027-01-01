"""One-shot historical backfill for ``portfolio_snapshot``.

Two phases:

* :func:`backfill_prices_range` — per-trading-day driver around
  :func:`market_data_service.backfill_date` with weekend skip,
  empty-payload holiday probe, throttle gap, retry-with-backoff, and
  per-date error isolation.
* :func:`replay_snapshots_range` — pure-DB recomputation of
  ``portfolio_snapshot`` rows from existing transactions, dividends,
  and ``price_history`` already in the database. A held symbol with no
  close on the day is valued at its last known close; the result lists
  those symbols and days (``carried_prices``), the holdings that have no
  close at all yet (``unpriced``) and those with no FX rate
  (``missing_fx``).

Idempotent: both phases upsert via ``Session.merge``.

CLI:
    python -m app.services.networth_backfill_service --rebuild-all
    python -m app.services.networth_backfill_service --rebuild-all --dry-run
"""

from __future__ import annotations

import argparse
import logging
import statistics
import sys
import time
from bisect import bisect_right
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date as dt_date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Callable, Dict, Iterable, List, Optional

import structlog
from sqlalchemy import and_, case, delete, func, literal, not_, or_, select, union_all
from sqlalchemy.orm import Session

from ..models import portfolio as portfolio_models
from ..models.broker_account import BrokerAccount
from ..models.cash_transaction import CashTransaction
from ..models.portfolio_snapshot import PortfolioSnapshot
from ..models.price_history import PriceHistory
from . import cash_account_service
from . import dividend_match_service
from . import market_data_service
from . import sinopac_futures_series
from . import unpriced_holdings
from .portfolio_service import (
    _calculate_xirr,
    _load_adjusted_transactions,
    _pence_divisor,
    holding_market_value,
    long_trade_flows,
)
from .quotes import fx_rate_service
from .realized_pnl_service import iter_realized_events

logger = logging.getLogger(__name__)
# The replay's notes go through structlog: the service's formatter renders a structlog line's fields and drops
# the ``extra=`` of a stdlib one, and a note that does not name its symbol and days says nothing.
log = structlog.get_logger(__name__)

DEFAULT_THROTTLE_SEC = 1.5
RETRY_DELAYS_SEC = (2.0, 5.0)
PARTIAL_FETCH_RATIO = 0.8
PARTIAL_FETCH_MIN_BASELINE_DAYS = 10
PARTIAL_FETCH_BASELINE_WINDOW_DAYS = 30
PARTIAL_FETCH_LOOKBACK_DAYS = 45
SNAPSHOT_QUANT = Decimal("0.0001")
SEED_VALUATION_DAY_LOOKBACK = 60
# A close carried for more calendar days than this is still counted, and marked as a stale price in the result.
PRICE_STALE_AFTER_DAYS = 7
CARRY_NO_CLOSE = "no_close"  # the symbol's market has closes that day, the symbol has none
CARRY_MARKET_CLOSED = "market_closed"  # the symbol's market has no close at all that day
# At most this many runs of each list are kept in a result, written to the log and answered; the earliest are
# kept, and the result says how many there were (``valuation_notes``). A symbol whose close is missing every
# other day makes a run per gap, which without a cap is as long as the range times the holdings.
VALUATION_NOTES_LIMIT = 1000
NOTE_LISTS = ("carried_prices", "unpriced", "missing_fx")


@dataclass
class BackfillError:
    date: dt_date
    reason: str


@dataclass
class PriceBackfillResult:
    dates_processed: int = 0
    dates_skipped: int = 0
    dates_inactive: int = 0
    rows_written: int = 0
    errors: List[BackfillError] = field(default_factory=list)


@dataclass
class CarriedPrice:
    """One symbol valued at the close of ``close_date`` on every valued day from ``from_date`` to ``to_date``."""

    symbol: str
    market: str
    close_date: dt_date
    from_date: dt_date
    to_date: dt_date
    days: int
    reason: str  # CARRY_NO_CLOSE | CARRY_MARKET_CLOSED
    max_age_days: int
    # Not the "stale" of ``stale_rows_deleted`` (a snapshot row the replay removes): this is the age of a price.
    price_stale: bool


@dataclass
class UnpricedHolding:
    """A held symbol with no close on or before the day: it counts 0 on these days, its cost is counted."""

    symbol: str
    market: str
    from_date: dt_date
    to_date: dt_date
    days: int


@dataclass
class MissingFxRate:
    """A held symbol whose currency has no rate on or before the day: it counts 0 on these days."""

    symbol: str
    market: str
    currency: str
    from_date: dt_date
    to_date: dt_date
    days: int


@dataclass
class SnapshotReplayResult:
    dates_processed: int = 0
    dates_inactive: int = 0
    snapshots_written: int = 0
    stale_rows_deleted: int = 0
    errors: List[BackfillError] = field(default_factory=list)
    # Listed: every CARRY_NO_CLOSE run, and every run of either reason whose close got older than
    # PRICE_STALE_AFTER_DAYS. A foreign market's ordinary holiday is only counted, in ``market_closed_carries``
    # (symbol-days).
    carried_prices: List[CarriedPrice] = field(default_factory=list)
    market_closed_carries: int = 0
    unpriced: List[UnpricedHolding] = field(default_factory=list)
    missing_fx: List[MissingFxRate] = field(default_factory=list)
    # Per list of NOTE_LISTS: the runs beyond VALUATION_NOTES_LIMIT, which the list does not hold.
    notes_dropped: Dict[str, int] = field(default_factory=dict)


def serialize_carried_price(run: CarriedPrice) -> dict:
    return {
        "symbol": run.symbol,
        "market": run.market,
        "close_date": run.close_date.isoformat(),
        "from": run.from_date.isoformat(),
        "to": run.to_date.isoformat(),
        "days": run.days,
        "reason": run.reason,
        "max_age_days": run.max_age_days,
        "price_stale": run.price_stale,
    }


def serialize_unpriced(run: UnpricedHolding) -> dict:
    return {
        "symbol": run.symbol,
        "market": run.market,
        "from": run.from_date.isoformat(),
        "to": run.to_date.isoformat(),
        "days": run.days,
    }


def serialize_missing_fx(run: MissingFxRate) -> dict:
    return {
        "symbol": run.symbol,
        "market": run.market,
        "currency": run.currency,
        "from": run.from_date.isoformat(),
        "to": run.to_date.isoformat(),
        "days": run.days,
    }


_NOTE_SERIALIZERS = {
    "carried_prices": serialize_carried_price,
    "unpriced": serialize_unpriced,
    "missing_fx": serialize_missing_fx,
}


def valuation_note_totals(result: Any) -> Dict[str, int]:
    """Per list of NOTE_LISTS: how many runs the replay found, kept or not."""
    dropped = result.notes_dropped
    return {name: len(getattr(result, name)) + dropped.get(name, 0) for name in NOTE_LISTS}


def valuation_notes(result: Any) -> dict:
    """What a replay could not value from a close of the day, as JSON: the same keys in the backfill endpoint's
    answer and in the post-import chain's ``networth_backfill`` step detail.

    Each of the three lists holds at most VALUATION_NOTES_LIMIT runs, the earliest. ``valuation_notes_total``
    is the number of runs there were per list and ``valuation_notes_truncated`` names the lists that are cut.
    ``market_closed_carries`` is a count and needs no cap."""
    totals = valuation_note_totals(result)
    lists = {
        name: [_NOTE_SERIALIZERS[name](run) for run in getattr(result, name)[:VALUATION_NOTES_LIMIT]]
        for name in NOTE_LISTS
    }
    return {
        "carried_prices": lists["carried_prices"],
        "market_closed_carries": result.market_closed_carries,
        "unpriced": lists["unpriced"],
        "missing_fx": lists["missing_fx"],
        "valuation_notes_total": totals,
        "valuation_notes_truncated": [name for name in NOTE_LISTS if totals[name] > len(lists[name])],
    }


@dataclass
class _Run:
    ident: tuple
    from_date: dt_date
    to_date: dt_date
    last_valued_day_no: int
    days: int = 1
    max_age_days: int = 0


class _RunLog:
    """Collapses per-day notes into runs: one run per key while the note repeats, with the same ``ident``, on
    consecutive valued days (the days the replay values holdings one by one; weekends and whole-market holidays
    in between do not break a run)."""

    def __init__(self) -> None:
        self._open: Dict[tuple, _Run] = {}
        self._closed: List[tuple[tuple, _Run]] = []

    def note(self, key: tuple, ident: tuple, day: dt_date, valued_day_no: int, age_days: int = 0) -> None:
        run = self._open.get(key)
        if run is not None and run.ident == ident and run.last_valued_day_no == valued_day_no - 1:
            run.to_date = day
            run.last_valued_day_no = valued_day_no
            run.days += 1
            run.max_age_days = max(run.max_age_days, age_days)
            return
        if run is not None:
            self._closed.append((key, run))
        self._open[key] = _Run(
            ident=ident, from_date=day, to_date=day, last_valued_day_no=valued_day_no, max_age_days=age_days
        )

    def runs(self) -> List[tuple[tuple, _Run]]:
        """Every run, oldest first, then by key."""
        return sorted((*self._closed, *self._open.items()), key=lambda item: (item[1].from_date, item[0]))


def _snapshot_amount(value: Decimal) -> Decimal:
    return Decimal(value).quantize(SNAPSHOT_QUANT, rounding=ROUND_HALF_UP)


def _display_snapshot_amount(value: Decimal) -> str:
    amount = Decimal(value)
    if amount == 0:
        return "0"
    cents = amount.quantize(Decimal("0.01"))
    if amount == cents:
        return str(cents)
    return str(amount)


# ---------- Helpers ----------


def _iter_trading_days(from_d: dt_date, to_d: dt_date):
    """Yield weekdays (Mon-Fri) inclusive. Holiday probe happens per-fetch."""
    cur = from_d
    while cur <= to_d:
        if cur.weekday() < 5:
            yield cur
        cur += timedelta(days=1)


def count_trading_days(from_d: dt_date, to_d: dt_date) -> int:
    """Count weekdays (Mon-Fri) in ``[from_d, to_d]`` inclusive."""
    return sum(1 for _ in _iter_trading_days(from_d, to_d))


def _fetch_with_retry(
    fetcher: Callable[[dt_date], list],
    date: dt_date,
    *,
    delays: tuple[float, ...] = RETRY_DELAYS_SEC,
    sleep: Callable[[float], None] = time.sleep,
) -> list:
    """Call ``fetcher(date)``. Retry on empty result with backoff delays.

    The underlying ``market_data_service`` HTTP helpers already log and
    return ``[]`` on transport failures, so an empty list is the
    failure signal we retry on. A genuinely-closed market (holiday)
    will return ``[]`` on every attempt — the caller then treats the
    final empty as a holiday-skip.
    """
    result = fetcher(date)
    if result:
        return result
    for delay in delays:
        sleep(delay)
        result = fetcher(date)
        if result:
            return result
    return []


def _existing_price_dates(
    db: Session, from_d: dt_date, to_d: dt_date
) -> dict[str, set[dt_date]]:
    """Return per-source sets of dates already present in ``price_history``.

    Keyed by ``source`` (``"TWSE"`` / ``"TPEx"``). Used by the price-range
    driver to skip dates we've already pulled for that source, so
    re-running a backfill costs zero requests per already-done (source,
    date) pair.
    """
    rows = (
        db.query(PriceHistory.source, PriceHistory.date)
        .filter(PriceHistory.date >= from_d, PriceHistory.date <= to_d)
        .distinct()
        .all()
    )
    out: dict[str, set[dt_date]] = {}
    for source, d in rows:
        out.setdefault(source, set()).add(d)
    return out


def _recent_row_counts(session: Session, *, source: str, today: dt_date) -> list[int]:
    """Return recent per-date ``price_history`` counts for one source."""
    cutoff = today - timedelta(days=PARTIAL_FETCH_LOOKBACK_DAYS)
    rows = (
        session.query(PriceHistory.date, func.count())
        .filter(
            PriceHistory.source == source,
            PriceHistory.date >= cutoff,
            PriceHistory.date < today,
        )
        .group_by(PriceHistory.date)
        .order_by(PriceHistory.date.desc())
        .limit(PARTIAL_FETCH_BASELINE_WINDOW_DAYS)
        .all()
    )
    return [int(count) for _date, count in rows]


def _is_partial_response(
    session: Session,
    *,
    source: str,
    date: dt_date,
    fetched_rows: int,
) -> bool:
    """Return whether a non-empty whole-market fetch is under baseline."""
    if fetched_rows == 0:
        return False

    baseline = _recent_row_counts(session, source=source, today=date)
    if len(baseline) < PARTIAL_FETCH_MIN_BASELINE_DAYS:
        logger.info(
            "phase1.partial_check_skipped_cold_start",
            extra={
                "source": source,
                "date": date.isoformat(),
                "baseline_days": len(baseline),
            },
        )
        return False

    baseline_median = statistics.median(baseline)
    ratio = fetched_rows / baseline_median
    if ratio < PARTIAL_FETCH_RATIO:
        logger.warning(
            "phase1.partial_fetch_skipped",
            extra={
                "source": source,
                "date": date.isoformat(),
                "fetched_rows": fetched_rows,
                "baseline_median": baseline_median,
                "ratio": ratio,
            },
        )
        return True
    return False


def compute_active_dates(
    db: Session,
    from_d: dt_date,
    to_d: dt_date,
    *,
    include_non_trading: bool = False,
) -> set[dt_date]:
    """Return held dates in ``[from_d, to_d]`` from all tx/dividend events."""
    tx_events = select(
        portfolio_models.Transaction.symbol.label("symbol"),
        portfolio_models.Transaction.trade_date.label("event_at"),
        case(
            (
                portfolio_models.Transaction.type
                == portfolio_models.TransactionType.BUY,
                portfolio_models.Transaction.quantity,
            ),
            else_=-portfolio_models.Transaction.quantity,
        ).label("delta"),
        case(
            (
                portfolio_models.Transaction.type
                == portfolio_models.TransactionType.BUY,
                literal(0),
            ),
            else_=literal(2),
        ).label("event_rank"),
    ).where(portfolio_models.Transaction.trade_date <= to_d)
    dividend_events = (
        select(
            portfolio_models.Dividend.symbol.label("symbol"),
            portfolio_models.Dividend.ex_dividend_date.label("event_at"),
            portfolio_models.Dividend.stock_dividend_shares.label("delta"),
            literal(1).label("event_rank"),
        )
        .where(
            portfolio_models.Dividend.stock_dividend_shares > 0,
            portfolio_models.Dividend.receipt_status == 'legacy_unknown',
            portfolio_models.Dividend.ex_dividend_date <= to_d,
        )
    )
    events = union_all(tx_events, dividend_events).subquery()
    rows = db.execute(
        select(
            events.c.symbol,
            events.c.event_at,
            events.c.delta,
            events.c.event_rank,
        ).order_by(
            events.c.symbol,
            events.c.event_at,
            events.c.event_rank,
        )
    ).all()

    active_dates: set[dt_date] = set()
    current_symbol: Optional[str] = None
    running_qty: Decimal = Decimal("0")
    open_date: Optional[dt_date] = None

    def add_interval(start: dt_date, end: dt_date) -> None:
        clipped_start = max(start, from_d)
        clipped_end = min(end, to_d)
        if clipped_start <= clipped_end:
            if include_non_trading:
                cur = clipped_start
                while cur <= clipped_end:
                    active_dates.add(cur)
                    cur += timedelta(days=1)
            else:
                active_dates.update(_iter_trading_days(clipped_start, clipped_end))

    for symbol, event_at, delta, _event_rank in rows:
        if symbol != current_symbol:
            if current_symbol is not None and open_date is not None:
                add_interval(open_date, to_d)
            current_symbol = symbol
            running_qty = Decimal("0")
            open_date = None

        event_date = event_at.date() if hasattr(event_at, "date") else event_at
        previous_qty = running_qty
        running_qty += Decimal(delta) if delta is not None else Decimal("0")
        if previous_qty == 0 and running_qty != 0:
            open_date = event_date
        elif previous_qty != 0 and running_qty == 0 and open_date is not None:
            add_interval(open_date, event_date)
            open_date = None

    if current_symbol is not None and open_date is not None:
        add_interval(open_date, to_d)

    return active_dates


# ---------- Phase 1: prices ----------


def _fetch_twse_once(date: dt_date) -> list:
    """Single-attempt TWSE fetch for the walker (which runs its own retry loop)."""
    return market_data_service.fetch_twse_date(
        date,
        attempts=1,
        timeout=market_data_service.DEFAULT_TIMEOUT_SEC,
        pauses=(),
    )


def _fetch_tpex_once(date: dt_date) -> list:
    """Single-attempt TPEx fetch for the walker (which runs its own retry loop)."""
    return market_data_service.fetch_tpex_date(
        date,
        attempts=1,
        timeout=market_data_service.DEFAULT_TIMEOUT_SEC,
        pauses=(),
    )


def backfill_prices_range(
    db: Session,
    from_d: dt_date,
    to_d: dt_date,
    *,
    throttle_sec: float = DEFAULT_THROTTLE_SEC,
    sleep: Callable[[float], None] = time.sleep,
    twse_fetcher: Callable[[dt_date], list] = _fetch_twse_once,
    tpex_fetcher: Callable[[dt_date], list] = _fetch_tpex_once,
    active_dates: Optional[set[dt_date]] = None,
) -> PriceBackfillResult:
    """Walk ``[from_d, to_d]`` weekdays, persist TWSE+TPEx rows per date.

    Empty payload from BOTH markets ⇒ treat as holiday, log + skip, no
    throttle sleep. Any other failure ⇒ rollback, log, continue to next
    date.
    """
    result = PriceBackfillResult()
    first = True
    already = _existing_price_dates(db, from_d, to_d)
    twse_done = already.get("TWSE", set())
    tpex_done = already.get("TPEx", set())
    # Fire TWSE + TPEx fetches concurrently per date — the two endpoints
    # are independent and IO-bound, so a 2-thread pool roughly halves
    # per-date wall time without raising rate-limit pressure (still one
    # request per second to each host).
    pool = ThreadPoolExecutor(max_workers=2)
    try:
        for date in _iter_trading_days(from_d, to_d):
            if active_dates is not None and date not in active_dates:
                result.dates_inactive += 1
                continue
            need_twse = date not in twse_done
            need_tpex = date not in tpex_done
            if not need_twse and not need_tpex:
                result.dates_skipped += 1
                continue
            if not first:
                sleep(throttle_sec)
            first = False
            try:
                twse_future = (
                    pool.submit(_fetch_with_retry, twse_fetcher, date, sleep=sleep)
                    if need_twse
                    else None
                )
                tpex_future = (
                    pool.submit(_fetch_with_retry, tpex_fetcher, date, sleep=sleep)
                    if need_tpex
                    else None
                )
                twse_rows = twse_future.result() if twse_future else []
                tpex_rows = tpex_future.result() if tpex_future else []
            except Exception as exc:  # noqa: BLE001 — per-date isolation
                db.rollback()
                logger.exception(
                    "networth_backfill.prices.fetch_failed",
                    extra={"date": date.isoformat(), "error": str(exc)},
                )
                result.errors.append(BackfillError(date=date, reason=f"fetch: {exc}"))
                continue

            if not twse_rows and not tpex_rows:
                if need_twse and need_tpex:
                    # Both sides actually fetched and both empty → genuine full-market holiday.
                    logger.info(
                        "networth_backfill.prices.holiday_skip",
                        extra={"date": date.isoformat()},
                    )
                    result.dates_skipped += 1
                    continue
                # Cached side proves the market was open; the fetched side
                # returning empty is a fetch failure, not a holiday.
                missing = "TWSE" if need_twse else "TPEx"
                logger.warning(
                    "networth_backfill.prices.empty_fetch",
                    extra={"date": date.isoformat(), "source": missing},
                )
                result.errors.append(
                    BackfillError(date=date, reason=f"{missing} returned no rows")
                )
                continue

            if twse_rows and _is_partial_response(
                db,
                source="TWSE",
                date=date,
                fetched_rows=len(twse_rows),
            ):
                twse_rows = []
                result.errors.append(
                    BackfillError(date=date, reason="TWSE partial response, skipped")
                )
            if tpex_rows and _is_partial_response(
                db,
                source="TPEx",
                date=date,
                fetched_rows=len(tpex_rows),
            ):
                tpex_rows = []
                result.errors.append(
                    BackfillError(date=date, reason="TPEx partial response, skipped")
                )

            if not twse_rows and not tpex_rows:
                continue

            try:
                written = market_data_service.upsert_rows(db, [*twse_rows, *tpex_rows])
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                logger.exception(
                    "networth_backfill.prices.upsert_failed",
                    extra={"date": date.isoformat(), "error": str(exc)},
                )
                result.errors.append(BackfillError(date=date, reason=f"upsert: {exc}"))
                continue

            result.dates_processed += 1
            result.rows_written += written
            logger.info(
                "networth_backfill.prices.date_done",
                extra={
                    "date": date.isoformat(),
                    "twse_rows": len(twse_rows),
                    "tpex_rows": len(tpex_rows),
                    "written": written,
                },
            )
    finally:
        pool.shutdown(wait=True)
    return result


# ---------- Phase 2: snapshot replay ----------


_trade_date_of = unpriced_holdings.trade_date_of


def unpriced_holdings_on(
    db: Session, days: Iterable[dt_date]
) -> Dict[dt_date, List[unpriced_holdings.UnpricedOnDay]]:
    """For each of ``days``: the held symbols a replay of that day lists as ``unpriced`` or ``missing_fx``, the
    holdings its row counts as 0. Loads the transactions the replay walks; see ``unpriced_holdings.unpriced_on``."""
    return unpriced_holdings.unpriced_on(db, days, _load_adjusted_transactions(db))


def _ex_date_of(d: portfolio_models.Dividend) -> dt_date:
    if d.receipt_status == 'confirmed':
        return d.receipt_date
    ex = d.ex_dividend_date
    return ex.date() if hasattr(ex, "date") else ex


def dividend_flows(db: Session) -> list[tuple[dt_date, Decimal]]:
    """Every dividend the totals count, as (day, TWD), oldest first: what ``total_dividends`` of a day adds up.

    TW rows count as stored, on their receipt day when confirmed and their ex-date otherwise. Foreign rows are
    estimates and go through ``dividend_match_service``: a broker's row replaces the estimate it pairs with (its
    gross less the tax withheld, on the broker's day at the broker's rate). The live summary counts the same
    lines up to its day, and the daily snapshot stores ``dividends_counted_to`` of its day, so a replayed day, the
    summary and the daily snapshot agree.
    """
    flows: list[tuple[dt_date, Decimal]] = []
    for dividend in (
        db.query(portfolio_models.Dividend)
        .filter(portfolio_models.Dividend.market == "TW")
        .filter(portfolio_models.Dividend.receipt_status.notin_(['pending', 'unresolved']))
    ):
        # GBp (pence) rows are valued in pounds — same rule as
        # portfolio_service._dividend_amount_twd (#115).
        flows.append((
            _ex_date_of(dividend),
            (Decimal(dividend.amount) / _pence_divisor(dividend.currency)) * Decimal(dividend.fx_rate_to_twd or 1),
        ))
    from . import portfolio_snapshot_service

    for line in dividend_match_service.lines(db, as_of=portfolio_snapshot_service._today_tw()):
        if line.counted:  # a line without a rate is not counted, here as in the summary
            flows.append((line.day, dividend_match_service.twd(line)))
    return sorted(flows, key=lambda flow: flow[0])


def dividends_counted_to(flows: list[tuple[dt_date, Decimal]], day: dt_date) -> Decimal:
    """``total_dividends`` of ``day`` as a snapshot row stores it: the flows up to that day, added up unrounded and
    rounded once, to the column's scale. The figure ``replay_snapshots_range`` writes for the day, which keeps a
    running total of the same flows and rounds it the same way."""
    return _snapshot_amount(sum((amount for flow_day, amount in flows if flow_day <= day), Decimal("0")))


def _load_price_map(
    db: Session, from_d: dt_date, to_d: dt_date
) -> Dict[tuple[str, str, dt_date], tuple[Decimal, str | None]]:
    """Pull close prices in range as ``{(symbol, market, date): (close, currency)}``."""
    rows = (
        db.query(
            PriceHistory.symbol,
            PriceHistory.market,
            PriceHistory.date,
            PriceHistory.close,
            PriceHistory.currency,
        )
        .filter(
            PriceHistory.date >= from_d,
            PriceHistory.date <= to_d,
        )
        .all()
    )
    return {
        (sym, (market or "TW").upper(), d): (Decimal(close), currency)
        for sym, market, d, close, currency in rows
    }


def _is_valued_day(
    day: dt_date,
    *,
    trading_dates: set[dt_date],
    active_dates: Optional[set[dt_date]] = None,
) -> bool:
    """Whether ``replay_snapshots_range`` values ``day`` rather than skipping it.

    Shared by the replay loop and the prior-snapshot seed: a day is valued
    only when it is a weekday, not excluded by ``active_dates``, and present
    in ``trading_dates`` (distinct ``price_history.date`` values).
    """
    return (
        day.weekday() < 5
        and (active_dates is None or day in active_dates)
        and day in trading_dates
    )


def _phantom_row_filter() -> tuple:
    """An all-zero row: the shape the replay's phantom delete removes."""
    return (
        PortfolioSnapshot.total_market_value == 0,
        PortfolioSnapshot.total_cost == 0,
        PortfolioSnapshot.total_cash_twd == 0,
        PortfolioSnapshot.futures_equity_twd == 0,
        PortfolioSnapshot.total_dividends == 0,
        PortfolioSnapshot.total_realized_pnl == 0,
        PortfolioSnapshot.portfolio_xirr.is_(None),
    )


def replay_snapshots_range(
    db: Session,
    from_d: dt_date,
    to_d: dt_date,
    *,
    active_dates: Optional[set[dt_date]] = None,
    dry_run: bool = False,
) -> SnapshotReplayResult:
    """Recompute one ``portfolio_snapshot`` row per date in range.

    Walks transactions + dividends in chronological order, maintains
    per-symbol holdings and cost basis, and at each target date emits
    a snapshot computed against the same-date ``price_history.close``
    using :func:`portfolio_service.holding_market_value` (Taiwan holdings
    net of per-holding estimated selling costs, foreign holdings gross —
    matching the dashboard summary and daily snapshot).
    A held symbol with no close that day is valued at its latest close
    on or before the day, whether its market was closed or its own row is
    missing; ``result.carried_prices`` says which symbols on which days
    (see ``SnapshotReplayResult``). A symbol with no close on or before
    the day at all still counts 0 and is listed in ``result.unpriced``;
    one with no FX rate counts 0 and is listed in ``result.missing_fx``.
    A dry run fills the three lists too.

    Stock dividends are already represented as zero-cost BUY transactions
    by the auto-record service, so they are picked up via the
    transactions walk. Corporate-action split factors are NOT applied
    here (out of scope for v1; live daily-cron path still applies them
    going forward).

    Each trading-day or forward-filled row stores ``portfolio_xirr``
    computed from the counted trade and dividend flows dated on or
    before the row's day, closed with the row's own market value
    quantized to the stored precision (``PortfolioSnapshot.total_market_value``
    scale, ``ROUND_HALF_UP``) on that day. It is left ``NULL`` when the
    quantized market value is not positive, when a held symbol was left
    out of the valuation (no close or no FX rate), or on a forward-fill
    day after an incomplete day or with a trade flow between the source
    day and the row's day. When a range starts with a forward-fill seeded
    from a prior positive snapshot, the source day is the latest date on
    or before that prior row that the replay itself would value (a
    weekday, active, with ``price_history`` and a stored positive
    snapshot, within a bounded look-back; incomplete if none exists).
    Stockless and carried gap rows always leave ``portfolio_xirr``
    ``NULL``.
    """
    result = SnapshotReplayResult()
    # Shared futures lock (spec §6.2) in the outer transaction, before any
    # futures read, held until the final commit; the per-date SAVEPOINTs
    # below never release it.
    sinopac_futures_series.futures_lock(db, shared=True)
    futures_by_date = sinopac_futures_series.equity_by_date(db, from_d, to_d)
    # Futures source dates join the eligibility gates (spec §6.5).
    futures_source_dates = sinopac_futures_series.source_dates(db)

    def futures_equity(snapshot_date: dt_date) -> Decimal:
        value = futures_by_date[snapshot_date]
        return value.total_equity if value is not None else Decimal("0")

    held_calendar = compute_active_dates(
        db, from_d, to_d, include_non_trading=True
    )
    # Cash-activity dates: only these days are allowed to emit a cash-only
    # snapshot row when no stock activity exists. Without this gate, every
    # calendar day where the running cash balance is positive would write a
    # row, inflating the snapshot table by 365 rows/year per cash-only
    # period. Sources: explicit cash transactions + account opening dates
    # for accounts that started with a non-zero opening_balance.
    cash_txn_dates = {
        row[0]
        for row in db.query(CashTransaction.txn_date).distinct().all()
        if row[0] is not None
    }
    opening_dates = {
        row[0]
        for row in db.query(BrokerAccount.opening_date)
        .filter(BrokerAccount.opening_balance != 0)
        .distinct()
        .all()
        if row[0] is not None
    }
    cash_activity_dates = cash_txn_dates | opening_dates

    transactions = list(_load_adjusted_transactions(db))
    events = list(iter_realized_events(transactions))
    realized_by_date: dict[dt_date, Decimal] = defaultdict(lambda: Decimal("0"))
    for event in events:
        realized_by_date[event.trade_date] += event.realized_pnl

    cumulative_realized = sum(
        (
            amount
            for event_date, amount in realized_by_date.items()
            if event_date < from_d
        ),
        Decimal("0"),
    )
    for event_date in [event_date for event_date in realized_by_date if event_date < from_d]:
        realized_by_date.pop(event_date, None)

    dividends = dividend_flows(db)
    trade_flows = [
        (flow_day, amount) for _key, flow_day, amount in long_trade_flows(transactions)
    ]
    all_xirr_flows = sorted(
        [*trade_flows, *dividends], key=lambda flow: flow[0]
    )
    all_xirr_flow_days = [flow[0] for flow in all_xirr_flows]
    trade_flow_days = sorted(flow_day for flow_day, _amount in trade_flows)

    def row_xirr(
        day: dt_date, market_value: Decimal, complete: bool
    ) -> Optional[Decimal]:
        terminal_mv = _snapshot_amount(market_value)
        if not complete or terminal_mv <= 0:
            return None
        upto = bisect_right(all_xirr_flow_days, day)
        if upto == 0:
            return None
        return _calculate_xirr([*all_xirr_flows[:upto], (day, terminal_mv)])

    price_map = _load_price_map(db, from_d, to_d)
    trading_dates = {d for (_s, _m, d) in price_map.keys()}
    trading_dates_by_market: Dict[str, set[dt_date]] = defaultdict(set)
    for (_sym, _market, _d) in price_map.keys():
        trading_dates_by_market[_market].add(_d)
    # Stock activity dates — transaction trade dates plus dividend
    # ex-dividend dates. Used by the trading-day cash-only gate so a
    # close-out SELL or dividend date still writes a row even when
    # holdings are zero and cash did not change that day.
    stock_activity_dates = {
        _trade_date_of(t) for t in transactions
    } | {day for day, _amount in dividends}
    prior_snapshot = (
        db.query(PortfolioSnapshot)
        .filter(
            PortfolioSnapshot.date < from_d,
            PortfolioSnapshot.total_market_value > 0,
        )
        .order_by(PortfolioSnapshot.date.desc())
        .first()
    )
    last_trading_mv: Decimal | None = (
        Decimal(prior_snapshot.total_market_value)
        if prior_snapshot is not None
        else None
    )
    last_trading_cost: Decimal | None = (
        Decimal(prior_snapshot.total_cost) if prior_snapshot is not None else None
    )
    # The prior snapshot may itself be a forward-fill row (weekend or
    # holiday), so its source valuation day is the latest date on or before
    # it that the replay loop itself would value (via _is_valued_day) and
    # that persisted a positive snapshot row.
    last_trading_date: dt_date | None = None
    if prior_snapshot is not None:
        candidate_dates = [
            row[0]
            for row in (
                db.query(PriceHistory.date)
                .filter(PriceHistory.date <= prior_snapshot.date)
                .distinct()
                .order_by(PriceHistory.date.desc())
                .limit(SEED_VALUATION_DAY_LOOKBACK)
                .all()
            )
        ]
        if candidate_dates:
            candidate_price_dates = set(candidate_dates)
            if active_dates is None:
                seed_active_dates: Optional[set[dt_date]] = None
            elif not active_dates or any(d < from_d for d in active_dates):
                seed_active_dates = active_dates
            else:
                seed_active_dates = compute_active_dates(
                    db, min(candidate_dates), prior_snapshot.date
                )
            stored_positive_dates = {
                row[0]
                for row in (
                    db.query(PortfolioSnapshot.date)
                    .filter(
                        PortfolioSnapshot.date.in_(candidate_dates),
                        PortfolioSnapshot.total_market_value > 0,
                    )
                    .all()
                )
            }
            for candidate in candidate_dates:
                if (
                    _is_valued_day(
                        candidate,
                        trading_dates=candidate_price_dates,
                        active_dates=seed_active_dates,
                    )
                    and candidate in stored_positive_dates
                ):
                    last_trading_date = candidate
                    break
    last_trading_complete: bool = (
        not unpriced_holdings.unpriced_on(db, [last_trading_date], transactions)[
            last_trading_date
        ]
        if last_trading_date is not None
        else False
    )

    # The most recent price_history row before from_d for each
    # (symbol, market): the last known close of a symbol that has none in
    # the range yet. Lets the first dates of the range still revalue
    # against it instead of dropping the symbol's contribution.
    # SQL pushes the per-key max-date selection so we don't pull every
    # historical row into Python.
    latest_pre_from = (
        db.query(
            PriceHistory.symbol.label("symbol"),
            PriceHistory.market.label("market"),
            func.max(PriceHistory.date).label("max_date"),
        )
        .filter(PriceHistory.date < from_d)
        .group_by(PriceHistory.symbol, PriceHistory.market)
        .subquery()
    )
    seed_rows = (
        db.query(
            PriceHistory.symbol,
            PriceHistory.market,
            PriceHistory.close,
            PriceHistory.currency,
            PriceHistory.date,
        )
        .join(
            latest_pre_from,
            and_(
                PriceHistory.symbol == latest_pre_from.c.symbol,
                PriceHistory.market == latest_pre_from.c.market,
                PriceHistory.date == latest_pre_from.c.max_date,
            ),
        )
        .all()
    )
    close_before_range: Dict[tuple[str, str], tuple[Decimal, str | None, dt_date]] = {}
    for sym, market, close, currency, close_date in seed_rows:
        key = (sym, (market or "TW").upper())
        close_before_range[key] = (Decimal(close), currency, close_date)
    close_dates_in_range: Dict[tuple[str, str], list[dt_date]] = defaultdict(list)
    for (_sym, _market, _d) in price_map.keys():
        close_dates_in_range[(_sym, _market)].append(_d)
    for _dates in close_dates_in_range.values():
        _dates.sort()

    def last_close(
        sym: str, market: str, day: dt_date
    ) -> Optional[tuple[Decimal, str | None, dt_date]]:
        """The symbol's latest close on or before ``day`` with its date,
        looked up by date: a close stored for a day the symbol was not
        held yet counts too."""
        dates = close_dates_in_range.get((sym, market))
        if dates:
            at = bisect_right(dates, day)
            if at:
                close, currency = price_map[(sym, market, dates[at - 1])]
                return close, currency, dates[at - 1]
        return close_before_range.get((sym, market))

    # Notes for the result, one per symbol and valued day, collapsed into
    # runs at the end. ``valued_day_no`` counts the days whose holdings
    # are valued one by one below.
    carried_log, unpriced_log, missing_fx_log = _RunLog(), _RunLog(), _RunLog()
    valued_day_no = 0

    qty: Dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    cost: Dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    # Signed running BUY-SELL per symbol (no clamp). Matches the
    # portfolio_service active-holdings convention: if net <= 0 at a
    # given date, treat the symbol as fully exited so a dropped SELL
    # (qty=0 at the time) doesn't leave phantom holdings behind once
    # later BUY+SELL pairs cancel out the deficit.
    signed_net: Dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    cumulative_dividends = Decimal("0")
    warned_missing: set[tuple[str, str, dt_date]] = set()
    warned_missing_fx: set[tuple[str, str, dt_date]] = set()
    stale_candidates: list[dt_date] = []
    # Distinct list of dates the NEW cash-only gate suppressed. These
    # dates may carry a phantom all-zero row written by a prior
    # backfill, which must be cleaned up so `--rebuild-all` actually
    # repairs history. Kept separate from `stale_candidates` so the
    # explicit `active_dates` opt-out path (caller said "leave my
    # inactive-date rows alone") is unaffected.
    gated_phantom_candidates: list[dt_date] = []

    def write_snapshot(snapshot_date: dt_date, row: PortfolioSnapshot) -> bool:
        """Merge one snapshot inside its own SAVEPOINT."""
        row.total_market_value = _snapshot_amount(row.total_market_value)
        row.total_cost = _snapshot_amount(row.total_cost)
        row.total_unrealized_pnl = _snapshot_amount(row.total_unrealized_pnl)
        row.total_dividends = _snapshot_amount(row.total_dividends)
        row.total_realized_pnl = _snapshot_amount(row.total_realized_pnl)
        row.total_cash_twd = _snapshot_amount(row.total_cash_twd)
        row.futures_equity_twd = _snapshot_amount(row.futures_equity_twd)
        if dry_run:
            existing = db.get(PortfolioSnapshot, snapshot_date)
            old = (
                Decimal(existing.total_realized_pnl)
                if existing is not None
                else Decimal("0")
            )
            new = Decimal(row.total_realized_pnl)
            old_display = str(old) if existing is not None else "0"
            print(
                f"{snapshot_date} old={old_display} "
                f"new={_display_snapshot_amount(new)} "
                f"delta={str(new - old) if new != old else '0'}"
            )
            return True

        sp = db.begin_nested()
        try:
            db.merge(row)
            sp.commit()
            result.snapshots_written += 1
            return True
        except Exception as exc:  # noqa: BLE001 — per-date isolation
            sp.rollback()
            logger.exception(
                "networth_backfill.replay.date_failed",
                extra={"date": snapshot_date.isoformat(), "error": str(exc)},
            )
            result.errors.append(BackfillError(date=snapshot_date, reason=str(exc)))
            return False

    def phantom_delete_dates() -> list[dt_date]:
        """Gated dates whose all-zero row the phantom delete removes.

        A futures source date keeps its row even when every column is 0 (a
        positive → zero transition, spec §6.5; the trading-day gate never
        queues one, this keeps it true by construction), and so does a date
        whose series value is non-zero (R20): that row is kept and the
        kept-row refresh below sets its futures from the series.
        """
        return [
            d
            for d in gated_phantom_candidates
            if d not in futures_source_dates and futures_equity(d) == 0
        ]

    def latest_surviving_row_before(snapshot_date: dt_date) -> Optional[PortfolioSnapshot]:
        """Latest row before ``snapshot_date`` that the end-of-run deletes keep.

        Rows the replay already wrote are visible (each SAVEPOINT flushes).
        A stale-shaped row (market 0, cost > 0: a data-gap dip, the shape
        the stale delete removes) is never a template, in or before the
        range, consistent with ``prior_snapshot`` (R19 M1). Rows on dates
        already queued for the phantom delete and matching its filter are
        skipped: they are about to disappear.
        """
        doomed_phantom = and_(
            PortfolioSnapshot.date.in_(phantom_delete_dates()),
            *_phantom_row_filter(),
        )
        return (
            db.query(PortfolioSnapshot)
            .filter(
                PortfolioSnapshot.date < snapshot_date,
                or_(
                    PortfolioSnapshot.total_market_value > 0,
                    PortfolioSnapshot.total_cost == 0,
                ),
                not_(doomed_phantom),
            )
            .order_by(PortfolioSnapshot.date.desc())
            .first()
        )

    def total_cash_twd(snapshot_date: dt_date) -> Decimal:
        cash_total, skipped = cash_account_service.get_total_balance_in(
            db, "TWD", asof=snapshot_date
        )
        if skipped:
            logger.warning(
                "networth_backfill.replay.cash_skipped_currencies",
                extra={"date": snapshot_date.isoformat(), "skipped": skipped},
            )
        return cash_total

    def stockless_row(
        snapshot_date: dt_date, cash: Decimal, futures: Decimal
    ) -> PortfolioSnapshot:
        """Market 0 / cost 0 with the running dividend and realised totals."""
        return PortfolioSnapshot(
            date=snapshot_date,
            total_market_value=Decimal("0"),
            total_cost=Decimal("0"),
            total_unrealized_pnl=Decimal("0"),
            total_dividends=cumulative_dividends,
            total_realized_pnl=cumulative_realized,
            total_cash_twd=cash,
            futures_equity_twd=futures,
            portfolio_xirr=None,
        )

    def carried_row(snapshot_date: dt_date, futures: Decimal) -> PortfolioSnapshot:
        """A row kept for futures (R16 / R17), written like the skip-day
        forward fill: no price is fetched or invented, and market 0 /
        cost > 0 (a full stock dip on /history) is never written. Market and
        cost carry the last trading day's, else the latest surviving row's
        before ``snapshot_date``, else 0; dividends and realised P&L are the
        running totals; cash as computed for the date; XIRR NULL."""
        if last_trading_mv is not None and last_trading_cost is not None:
            carry_mv, carry_cost = last_trading_mv, last_trading_cost
        else:
            template = latest_surviving_row_before(snapshot_date)
            carry_mv = (
                Decimal(template.total_market_value)
                if template is not None
                else Decimal("0")
            )
            carry_cost = (
                Decimal(template.total_cost) if template is not None else Decimal("0")
            )
        return PortfolioSnapshot(
            date=snapshot_date,
            total_market_value=carry_mv,
            total_cost=carry_cost,
            total_unrealized_pnl=carry_mv - carry_cost,
            total_dividends=cumulative_dividends,
            total_realized_pnl=cumulative_realized,
            total_cash_twd=total_cash_twd(snapshot_date),
            futures_equity_twd=futures,
            portfolio_xirr=None,
        )

    tx_i = 0
    div_i = 0
    cur = from_d
    while cur <= to_d:
        cumulative_realized += realized_by_date.pop(cur, Decimal("0"))

        # Advance transactions up to and including ``cur``.
        while tx_i < len(transactions) and _trade_date_of(transactions[tx_i]) <= cur:
            unpriced_holdings.apply_long_transaction(
                transactions[tx_i], qty, cost, signed_net
            )
            tx_i += 1

        # Advance dividends up to and including ``cur``.
        while div_i < len(dividends) and dividends[div_i][0] <= cur:
            cumulative_dividends += dividends[div_i][1]
            div_i += 1

        is_weekend = cur.weekday() >= 5
        is_inactive = active_dates is not None and cur not in active_dates
        would_skip = not _is_valued_day(
            cur, trading_dates=trading_dates, active_dates=active_dates
        )
        if is_inactive and not is_weekend:
            result.dates_inactive += 1

        if would_skip:
            wrote_forward_fill = False
            if (
                cur in held_calendar
                and last_trading_mv is not None
                and last_trading_cost is not None
                and sum(qty.values()) > 0
            ):
                forward_complete = (
                    last_trading_complete
                    and last_trading_date is not None
                    and bisect_right(trade_flow_days, cur)
                    == bisect_right(trade_flow_days, last_trading_date)
                )
                wrote_forward_fill = write_snapshot(
                    cur,
                    PortfolioSnapshot(
                        date=cur,
                        total_market_value=last_trading_mv,
                        total_cost=last_trading_cost,
                        total_unrealized_pnl=last_trading_mv - last_trading_cost,
                        total_dividends=cumulative_dividends,
                        total_realized_pnl=cumulative_realized,
                        total_cash_twd=total_cash_twd(cur),
                        futures_equity_twd=futures_equity(cur),
                        portfolio_xirr=row_xirr(
                            cur, last_trading_mv, forward_complete
                        ),
                    ),
                )
            if not wrote_forward_fill and (
                cur in cash_activity_dates or cur in futures_source_dates
            ):
                cash_total = total_cash_twd(cur)
                # A futures source date is admitted even when its value
                # and the cash are 0: that row records a positive → zero
                # transition (spec §6.5 source-date eligibility).
                futures_eligible = (
                    cur in futures_source_dates or futures_equity(cur) != 0
                )
                if futures_eligible and sum(qty.values()) > 0:
                    # Stock is held but the held forward fill could not run
                    # (no last trading day yet): carry the last good market
                    # value, never market 0 / cost 0 (R18).
                    wrote_forward_fill = write_snapshot(
                        cur, carried_row(cur, futures_equity(cur))
                    )
                elif cash_total != 0 or futures_eligible:
                    wrote_forward_fill = write_snapshot(
                        cur, stockless_row(cur, cash_total, futures_equity(cur))
                    )
            if not wrote_forward_fill:
                # A row the stale delete would drop (mv 0, cost > 0) is
                # kept on a futures source date or a non-zero series date and
                # rewritten as a carried row (R17, the gap-day rule below).
                skip_futures = futures_equity(cur)
                existing = (
                    db.get(PortfolioSnapshot, cur)
                    if cur in futures_source_dates or skip_futures != 0
                    else None
                )
                if (
                    existing is not None
                    and existing.total_market_value == 0
                    and existing.total_cost > 0
                ):
                    # Stock held: carry the last good market value (R17).
                    # None held: the cost is not real, rewrite it stockless
                    # with that day's cash and the series (R19 M3).
                    write_snapshot(
                        cur,
                        carried_row(cur, skip_futures)
                        if sum(qty.values()) > 0
                        else stockless_row(cur, total_cash_twd(cur), skip_futures),
                    )
                else:
                    stale_candidates.append(cur)
            cur += timedelta(days=1)
            continue

        mv = Decimal("0")
        complete = True
        valued_day_no += 1
        for (sym, market), q in qty.items():
            state_key = (sym, market)
            if not unpriced_holdings.is_held(state_key, qty, signed_net):
                continue
            price_row = price_map.get((sym, market, cur))
            if price_row is None:
                # No close for the symbol today: its market is closed on a
                # TW-open day (US Memorial Day, UK bank holidays), or the
                # market has rows today but not this one (a partial fetch,
                # a stray row on a holiday). Either way the holding is
                # valued at its last known close and the result says so
                # (#604); before, the second case counted 0. Only a symbol
                # with no close on or before the day at all still counts
                # 0, and is listed as unpriced.
                known = last_close(sym, market, cur)
                if known is None:
                    complete = False
                    unpriced_log.note((sym, market), (), cur, valued_day_no)
                    key = (sym, market, cur)
                    if key not in warned_missing:
                        warned_missing.add(key)
                        logger.warning(
                            "networth_backfill.replay.missing_price",
                            extra={
                                "symbol": sym,
                                "market": market,
                                "date": cur.isoformat(),
                            },
                        )
                    continue
                close, currency, close_date = known
                market_closed = cur not in trading_dates_by_market.get(market, set())
                carried_log.note(
                    (sym, market),
                    (close_date, CARRY_MARKET_CLOSED if market_closed else CARRY_NO_CLOSE),
                    cur,
                    valued_day_no,
                    age_days=(cur - close_date).days,
                )
            else:
                close, currency = price_row
            if currency in (None, "TWD"):
                close_in_base = close
                price_fx = Decimal("1")
            else:
                stripped_currency = currency.strip()
                if stripped_currency == "GBp":
                    close_in_base = close / Decimal("100")
                    base_currency = "GBP"
                else:
                    close_in_base = close
                    base_currency = stripped_currency.upper()
                rate = fx_rate_service.get_rate(db, base_currency, as_of=cur)
                if rate is None:
                    # ``get_rate`` answers with the latest rate on or
                    # before the day, so this is a currency with no rate
                    # yet: nothing to carry.
                    complete = False
                    missing_fx_log.note((sym, market), (currency,), cur, valued_day_no)
                    key = (sym, market, cur)
                    if key not in warned_missing_fx:
                        warned_missing_fx.add(key)
                        logger.warning(
                            "networth_backfill.replay.missing_fx_rate",
                            extra={
                                "symbol": sym,
                                "market": market,
                                "currency": currency,
                                "date": cur.isoformat(),
                            },
                        )
                    continue
                price_fx = Decimal(rate)
            _gross, _sell_costs, net_mv = holding_market_value(
                market, Decimal(q), close_in_base, price_fx
            )
            mv += net_mv

        total_cost = sum(
            (
                c
                for s, c in cost.items()
                if unpriced_holdings.is_held(s, qty, signed_net)
            ),
            Decimal("0"),
        )

        # Data-gap guard: no held symbol could be valued on a date that
        # price_history nominally covers (trading_dates check passed
        # because *some* row exists): each one has no close on or before
        # the day, or no FX rate. A symbol with an earlier close is valued
        # at it above, so a day where only today's rows are missing is not
        # a gap any more and gets its row (#604).
        # Writing mv=0,cost>0 would pollute `last_trading_mv` and
        # propagate the zero through every subsequent forward-fill.
        # Treat as a stale candidate so the bulk DELETE removes any
        # pre-existing bad row and the chart bridges the gap via
        # interpolation against the prior good snapshot.
        #
        # Futures history survives the gap (spec §6.5): on a futures
        # source date, or a date whose series value is non-zero, an
        # existing row is kept (never a stale candidate) and a source date
        # with no row gets one. Either is written as a carried row
        # (see below) with the series futures value.
        if mv == 0 and total_cost > 0:
            gap_futures = futures_equity(cur)
            is_source = cur in futures_source_dates
            existing = (
                db.get(PortfolioSnapshot, cur)
                if is_source or gap_futures != 0
                else None
            )
            if existing is not None or is_source:
                write_snapshot(cur, carried_row(cur, gap_futures))
            else:
                stale_candidates.append(cur)
            cur += timedelta(days=1)
            continue

        # Cash-only on a trading day (no held stock at all) — only emit
        # when the date has actual activity (stock txn / dividend /
        # cash). Otherwise we'd bloat the snapshot table by one row per
        # trading day where price_history happens to cover the symbol.
        # Mirrors the gate in the would_skip branch above. Close-out
        # SELL and dividend dates remain captured because they're in
        # stock_activity_dates.
        if (
            mv == 0
            and total_cost == 0
            and cur not in cash_activity_dates
            and cur not in stock_activity_dates
            and cur not in futures_source_dates
        ):
            # Pre-existing all-zero rows on a now-gated date must be
            # cleaned up by the end-of-run DELETE, otherwise a prior
            # backfill's phantom rows survive --rebuild-all.
            gated_phantom_candidates.append(cur)
            cur += timedelta(days=1)
            continue

        wrote_trading_day = write_snapshot(
            cur,
            PortfolioSnapshot(
                date=cur,
                total_market_value=mv,
                total_cost=total_cost,
                total_unrealized_pnl=mv - total_cost,
                total_dividends=cumulative_dividends,
                total_realized_pnl=cumulative_realized,
                total_cash_twd=total_cash_twd(cur),
                futures_equity_twd=futures_equity(cur),
                portfolio_xirr=row_xirr(cur, mv, complete),
            ),
        )
        if wrote_trading_day:
            result.dates_processed += 1
            last_trading_mv = mv
            last_trading_cost = total_cost
            last_trading_date = cur
            last_trading_complete = complete

        cur += timedelta(days=1)

    def keep(name: str, listed: list, run: Any) -> bool:
        """Append ``run`` to its list while the list is below the cap, else count it; the runs come oldest
        first, so the ones kept are the earliest."""
        if len(listed) < VALUATION_NOTES_LIMIT:
            listed.append(run)
            return True
        result.notes_dropped[name] = result.notes_dropped.get(name, 0) + 1
        return False

    for (sym, market), run in carried_log.runs():
        close_date, reason = run.ident
        price_stale = run.max_age_days > PRICE_STALE_AFTER_DAYS
        if reason == CARRY_MARKET_CLOSED and not price_stale:
            # A foreign market's ordinary holiday: counted, not listed.
            result.market_closed_carries += run.days
            continue
        carried = CarriedPrice(
            symbol=sym,
            market=market,
            close_date=close_date,
            from_date=run.from_date,
            to_date=run.to_date,
            days=run.days,
            reason=reason,
            max_age_days=run.max_age_days,
            price_stale=price_stale,
        )
        if keep("carried_prices", result.carried_prices, carried):
            (log.warning if price_stale else log.info)(
                "networth_backfill.replay.carried_price", **serialize_carried_price(carried)
            )
    for (sym, market), run in unpriced_log.runs():
        unpriced = UnpricedHolding(
            symbol=sym, market=market, from_date=run.from_date, to_date=run.to_date, days=run.days
        )
        if keep("unpriced", result.unpriced, unpriced):
            log.warning("networth_backfill.replay.unpriced", **serialize_unpriced(unpriced))
    for (sym, market), run in missing_fx_log.runs():
        missing = MissingFxRate(
            symbol=sym,
            market=market,
            currency=run.ident[0],
            from_date=run.from_date,
            to_date=run.to_date,
            days=run.days,
        )
        if keep("missing_fx", result.missing_fx, missing):
            log.warning("networth_backfill.replay.missing_fx", **serialize_missing_fx(missing))
    if result.notes_dropped:
        # One line for all the runs that got no line of their own.
        log.warning(
            "networth_backfill.replay.notes_truncated",
            limit=VALUATION_NOTES_LIMIT,
            totals=valuation_note_totals(result),
            truncated=[name for name in NOTE_LISTS if result.notes_dropped.get(name)],
        )

    if stale_candidates and not dry_run:
        delete_result = db.execute(
            delete(PortfolioSnapshot).where(
                PortfolioSnapshot.date.in_(stale_candidates),
                PortfolioSnapshot.total_market_value == 0,
                PortfolioSnapshot.total_cost > 0,
            )
        )
        result.stale_rows_deleted += max(delete_result.rowcount or 0, 0)

    phantom_dates = phantom_delete_dates()
    if phantom_dates and not dry_run:
        phantom_result = db.execute(
            delete(PortfolioSnapshot).where(
                PortfolioSnapshot.date.in_(phantom_dates),
                *_phantom_row_filter(),
            )
        )
        result.stale_rows_deleted += max(phantom_result.rowcount or 0, 0)

    # Rows the replay kept without rewriting (dates it declined to write,
    # surviving the deletes above) take the series futures value, only that
    # column (R19 M2): the live writer may have stored an older value. Only
    # on futures-eligible dates (a source date or a non-zero series); a
    # series-0 non-source date keeps its row untouched (legacy).
    kept_dates = {
        d
        for d in (*stale_candidates, *gated_phantom_candidates)
        if d in futures_source_dates or futures_equity(d) != 0
    }
    if kept_dates and not dry_run:
        for kept in (
            db.query(PortfolioSnapshot)
            .filter(PortfolioSnapshot.date >= from_d, PortfolioSnapshot.date <= to_d)
            .all()
        ):
            if kept.date not in kept_dates:
                continue
            series = _snapshot_amount(futures_equity(kept.date))
            if Decimal(kept.futures_equity_twd) != series:
                kept.futures_equity_twd = series
        db.flush()

    if dry_run:
        return result

    try:
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.exception(
            "networth_backfill.replay.commit_failed",
            extra={"error": str(exc)},
        )
        result.errors.append(BackfillError(date=to_d, reason=f"commit: {exc}"))

    return result


# ---------- Combined dispatcher ----------


@dataclass
class NetworthBackfillResult:
    dates_processed: int = 0
    dates_skipped: int = 0
    dates_inactive: int = 0
    snapshots_written: int = 0
    stale_rows_deleted: int = 0
    rows_written: int = 0
    errors: List[BackfillError] = field(default_factory=list)
    # From the snapshot replay; empty when only the prices phase ran. See ``SnapshotReplayResult``.
    carried_prices: List[CarriedPrice] = field(default_factory=list)
    market_closed_carries: int = 0
    unpriced: List[UnpricedHolding] = field(default_factory=list)
    missing_fx: List[MissingFxRate] = field(default_factory=list)
    notes_dropped: Dict[str, int] = field(default_factory=dict)


def run_backfill(
    db: Session,
    from_d: dt_date,
    to_d: dt_date,
    *,
    phase: str = "both",
    throttle_sec: float = DEFAULT_THROTTLE_SEC,
    active_dates: Optional[set[dt_date]] = None,
) -> NetworthBackfillResult:
    """Dispatch on ``phase`` ∈ {prices, snapshots, both}."""
    combined = NetworthBackfillResult()
    phase = phase.lower()
    if phase not in {"prices", "snapshots", "both"}:
        raise ValueError(f"unsupported phase: {phase}")

    if phase in {"prices", "both"}:
        pres = backfill_prices_range(
            db,
            from_d,
            to_d,
            throttle_sec=throttle_sec,
            active_dates=active_dates,
        )
        combined.dates_processed += pres.dates_processed
        combined.dates_skipped += pres.dates_skipped
        combined.dates_inactive = max(combined.dates_inactive, pres.dates_inactive)
        combined.rows_written += pres.rows_written
        combined.errors.extend(pres.errors)

    if phase in {"snapshots", "both"}:
        sres = replay_snapshots_range(
            db,
            from_d,
            to_d,
            active_dates=active_dates,
        )
        combined.snapshots_written += sres.snapshots_written
        combined.stale_rows_deleted += sres.stale_rows_deleted
        combined.dates_inactive = max(combined.dates_inactive, sres.dates_inactive)
        if phase == "snapshots":
            combined.dates_processed += sres.dates_processed
        combined.errors.extend(sres.errors)
        combined.carried_prices.extend(sres.carried_prices)
        combined.market_closed_carries += sres.market_closed_carries
        combined.unpriced.extend(sres.unpriced)
        combined.missing_fx.extend(sres.missing_fx)
        for name, dropped in sres.notes_dropped.items():
            combined.notes_dropped[name] = combined.notes_dropped.get(name, 0) + dropped

    return combined


def _date_of(value: object) -> dt_date:
    return value.date() if hasattr(value, "date") else value  # type: ignore[return-value]


def _main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Rebuild portfolio_snapshot rows from transaction history."
    )
    parser.add_argument(
        "--rebuild-all",
        action="store_true",
        help="replay snapshots from earliest transaction date through today",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print per-date realized-PnL diffs without writing rows",
    )
    args = parser.parse_args(argv)

    if not args.rebuild_all:
        parser.print_help(sys.stderr)
        return 2

    from app.database import SessionLocal

    db = SessionLocal()
    try:
        transactions = db.query(portfolio_models.Transaction).all()
        earliest_stock_date = (
            min(_date_of(t.trade_date) for t in transactions)
            if transactions
            else None
        )
        earliest_cash_date = db.query(func.min(CashTransaction.txn_date)).scalar()
        # Include accounts initialized with a non-zero opening_balance even
        # when they have no cash_transaction rows yet — their cash history
        # starts at opening_date, not at the first explicit deposit.
        earliest_opening_date = (
            db.query(func.min(BrokerAccount.opening_date))
            .filter(BrokerAccount.opening_balance != 0)
            .scalar()
        )
        candidates = [
            d
            for d in (earliest_stock_date, earliest_cash_date, earliest_opening_date)
            if d is not None
        ]
        if not candidates:
            print("No transactions found; nothing to rebuild.")
            return 0

        from_d = min(candidates)
        from . import portfolio_snapshot_service

        to_d = portfolio_snapshot_service._today_tw()
        result = replay_snapshots_range(db, from_d, to_d, dry_run=args.dry_run)
        if result.errors:
            for error in result.errors:
                print(error, file=sys.stderr)
            return 1
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(_main())
