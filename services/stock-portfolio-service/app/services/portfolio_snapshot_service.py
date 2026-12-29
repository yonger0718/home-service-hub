"""Persist daily ``PortfolioSummary`` totals into ``portfolio_snapshot``.

One row per TW calendar date keyed by ``date`` primary key. Idempotent on
the same calendar day via ``Session.merge``.
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import date as dt_date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional, Sequence

import structlog
from sqlalchemy.orm import Session

from ..models.broker_account import BrokerAccount
from ..models.cash_transaction import CashTransaction
from ..models.portfolio_snapshot import PortfolioSnapshot
from . import cash_account_service, portfolio_service, sinopac_futures_series

logger = logging.getLogger(__name__)
# Lines that must name their holdings go through structlog: the service's formatter renders a structlog line's
# fields and drops the ``extra=`` of a stdlib one.
log = structlog.get_logger(__name__)

_TW_OFFSET = timezone(timedelta(hours=8))


def _today_tw() -> dt_date:
    return datetime.now(_TW_OFFSET).date()


def _snapshot_realized_pnl(db: Session) -> Decimal:
    from .realized_pnl_service import iter_realized_events

    return sum(
        (
            event.realized_pnl
            for event in iter_realized_events(
                portfolio_service._load_adjusted_transactions(db)
            )
        ),
        Decimal("0"),
    )


NOT_VALUED_NO_QUOTE = "no_quote"  # a TW holding without a live quote and without a stored close to carry
NOT_VALUED_NO_STORED_CLOSE = "no_stored_close"  # a foreign holding with no close in price_history at all
NOT_VALUED_NO_FX_RATE = "no_fx_rate"  # a foreign holding with a close but no live rate for its currency
CARRY_NO_QUOTE = "no_quote"  # ``reason`` of a carried price here: a TW holding without a live quote


@dataclass(frozen=True)
class ValuationGaps:
    """What the live summary could not value, or valued at an earlier price, when a daily snapshot was written.

    ``not_valued``: ``{symbol, market, reason}`` of each holding that is left out of the row's market value while
    its cost is counted. ``stale_prices``: ``{symbol, market, price_date, age_days}`` of each holding counted at
    a stored close more than ``PRICE_STALE_AFTER_DAYS`` days older than the snapshot day. ``carried_prices``:
    each TW holding that had no live quote and is counted at its last stored close, in the shape of the replay's
    ``carried_prices`` (``networth_backfill_service.serialize_carried_price``) for the one day, ``reason``
    ``CARRY_NO_QUOTE``; one whose close is that old is in ``stale_prices`` too.
    """

    not_valued: list[dict] = field(default_factory=list)
    stale_prices: list[dict] = field(default_factory=list)
    carried_prices: list[dict] = field(default_factory=list)


def snapshot_valuation_gaps(
    summary: object, target: dt_date, carried: Sequence[tuple[str, str, dt_date]] = ()
) -> ValuationGaps:
    """Read the gaps off the summary's holdings; the summary itself is not changed.

    A TW holding is not valued when it has no quote (price 0, see ``get_portfolio_summary``); a foreign one when
    its market value is ``None``: no stored close, or a close and no FX rate. ``carried`` is
    ``portfolio_service.TwCloseCarry.used`` of the summary: the TW holdings it valued at a stored close.
    """
    from .networth_backfill_service import PRICE_STALE_AFTER_DAYS, CarriedPrice, serialize_carried_price

    close_date_of = {(symbol, (market or "TW").upper()): close_date for symbol, market, close_date in carried}
    not_valued: list[dict] = []
    stale_prices: list[dict] = []
    carried_prices: list[dict] = []
    for holding in summary.holdings:
        market = (holding.market or "TW").upper()
        if market == "TW":
            close_date = close_date_of.get((holding.symbol, market))
            if close_date is not None:
                age_days = (target - close_date).days
                price_stale = age_days > PRICE_STALE_AFTER_DAYS
                carried_prices.append(
                    serialize_carried_price(
                        CarriedPrice(
                            symbol=holding.symbol,
                            market=market,
                            close_date=close_date,
                            from_date=target,
                            to_date=target,
                            days=1,
                            reason=CARRY_NO_QUOTE,
                            max_age_days=age_days,
                            price_stale=price_stale,
                        )
                    )
                )
                if price_stale:
                    stale_prices.append(
                        {
                            "symbol": holding.symbol,
                            "market": market,
                            "price_date": close_date.isoformat(),
                            "age_days": age_days,
                        }
                    )
                continue
            if not holding.current_price or holding.current_price <= 0:
                not_valued.append({"symbol": holding.symbol, "market": market, "reason": NOT_VALUED_NO_QUOTE})
            continue
        if holding.market_value is None:
            reason = NOT_VALUED_NO_STORED_CLOSE if holding.native_close is None else NOT_VALUED_NO_FX_RATE
            not_valued.append({"symbol": holding.symbol, "market": market, "reason": reason})
            continue
        if holding.price_date is not None:
            age_days = (target - holding.price_date).days
            if age_days > PRICE_STALE_AFTER_DAYS:
                stale_prices.append(
                    {
                        "symbol": holding.symbol,
                        "market": market,
                        "price_date": holding.price_date.isoformat(),
                        "age_days": age_days,
                    }
                )
    return ValuationGaps(not_valued=not_valued, stale_prices=stale_prices, carried_prices=carried_prices)


def write_today_snapshot(
    db: Session, *, today: Optional[dt_date] = None
) -> PortfolioSnapshot:
    """``write_today_snapshot_with_gaps`` for a caller that only wants the row."""
    return write_today_snapshot_with_gaps(db, today=today)[0]


def write_today_snapshot_with_gaps(
    db: Session, *, today: Optional[dt_date] = None
) -> tuple[PortfolioSnapshot, ValuationGaps]:
    """Build the live summary and upsert a row for ``today`` (TW calendar).

    Answers with the row and with what the summary could not value (``snapshot_valuation_gaps``).

    A TW holding without a live quote is counted at its last stored close on or before the day, the close a
    replay of the day values it at, and listed in ``carried_prices``. A holding with no price at all (no quote
    and no stored close, or a foreign one with no stored close or no FX rate) is out of the market value and in
    the cost, as on the dashboard, and listed in ``not_valued``. Each list is logged as a warning and handed to
    the caller, so nothing is carried or left out without a word.

    ``portfolio_xirr`` is stored only when ``not_valued`` is empty: a rate worked out from a market value that
    leaves a holding out is too low and would be read as the day's rate later. A carried close alone is no
    reason to withhold it: the holding is in the value.

    This is close to ``valuation_incomplete`` on the history points (``unpriced_holdings.unpriced_on``) and not
    the same test. Here the live summary decides: was a holding left out of the value just written. There the
    stored closes and rates decide, each time the history is read. A TW holding with a live quote and no stored
    close yet is fully valued here, so the rate is stored, while the history point of the day is marked
    incomplete until a close of the symbol is stored.

    The shared futures lock (spec §6.2) is taken after the stock summary (its own futures value is not used here, and
    anything it might commit cannot release the lock) and before the cash and futures reads, so the series written is
    the committed one; it is held until the commit below.

    ``total_dividends`` is not the summary's figure, which is rounded to cents for display: it is
    ``dividends_counted_to`` of the day, the figure a replay of the day writes, at the column's scale.
    """
    target = today or _today_tw()
    carry = portfolio_service.TwCloseCarry(as_of=target)
    summary = portfolio_service.get_portfolio_summary(db, tw_close_carry=carry)
    gaps = snapshot_valuation_gaps(summary, target, carry.used)
    if gaps.carried_prices:
        log.warning("portfolio_snapshot.carried_prices", date=target.isoformat(), holdings=gaps.carried_prices)
    if gaps.not_valued:
        log.warning("portfolio_snapshot.holdings_not_valued", date=target.isoformat(), holdings=gaps.not_valued)
    if gaps.stale_prices:
        log.warning("portfolio_snapshot.stale_prices", date=target.isoformat(), holdings=gaps.stale_prices)
    sinopac_futures_series.futures_lock(db, shared=True)
    futures = sinopac_futures_series.equity_at(db, target)
    cash_total_twd, skipped = cash_account_service.get_total_balance_in(
        db, "TWD", asof=target
    )
    if skipped:
        logger.warning("snapshot total_cash_twd skipped currencies: %s", skipped)
    row = PortfolioSnapshot(
        date=target,
        total_market_value=summary.total_market_value,
        total_cost=summary.total_cost,
        total_unrealized_pnl=summary.total_unrealized_pnl,
        total_dividends=dividends_counted_to(dividend_flows(db), target),
        total_realized_pnl=_snapshot_realized_pnl(db),
        total_cash_twd=cash_total_twd,
        futures_equity_twd=futures.total_equity if futures is not None else Decimal("0"),
        portfolio_xirr=None if gaps.not_valued else summary.portfolio_xirr,
    )
    merged = db.merge(row)
    db.commit()
    db.refresh(merged)
    return merged, gaps


def _is_cash_only_row(row: PortfolioSnapshot) -> bool:
    """Match the shape inserted by ``refresh_snapshot_cash_range`` — all stock
    columns zero, no futures equity and no XIRR. Used to safely prune
    helper-created rows when a later refresh drops cash back to zero; a row
    carrying futures equity is kept (spec §6.5)."""
    return (
        row.futures_equity_twd == 0
        and row.total_market_value == 0
        and row.total_cost == 0
        and row.total_unrealized_pnl == 0
        and row.total_dividends == 0
        and row.total_realized_pnl == 0
        and row.portfolio_xirr is None
    )


def refresh_snapshot_cash_range(
    db: Session,
    start_date: dt_date,
    end_date: dt_date,
) -> None:
    """Refresh only ``total_cash_twd`` across an inclusive date range.

    UPDATE the cash column on every existing row in range. INSERT a new
    cash-only row only on dates with explicit cash activity
    (``DISTINCT cash_transaction.txn_date`` UNION ``broker_account.opening_date``
    for accounts with ``opening_balance != 0``). Without this gate a single
    backdated CRUD over a long range could insert one phantom cash-only
    row per calendar day where the running cash balance is non-zero.

    Futures (spec §6.5): takes the shared futures lock before it reads the
    series; a zero-cash row is deleted only when its ``futures_equity_twd``
    is 0 too, and an inserted row takes the series value.
    """
    if end_date < start_date:
        logger.debug(
            "snapshot total_cash_twd range skipped: end_date before start_date",
            extra={
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
            },
        )
        return

    sinopac_futures_series.futures_lock(db, shared=True)
    futures_by_date = sinopac_futures_series.equity_by_date(db, start_date, end_date)
    cash_activity_dates = _cash_activity_dates(db)

    cur = start_date
    while cur <= end_date:
        cash_total_twd, skipped = cash_account_service.get_total_balance_in(
            db, "TWD", asof=cur
        )
        if skipped:
            logger.warning("snapshot total_cash_twd skipped currencies: %s", skipped)

        existing = db.get(PortfolioSnapshot, cur)
        if existing is not None:
            if cash_total_twd == 0 and _is_cash_only_row(existing):
                db.delete(existing)
            else:
                existing.total_cash_twd = cash_total_twd
        elif cash_total_twd != 0 and cur in cash_activity_dates:
            futures = futures_by_date[cur]
            db.add(
                PortfolioSnapshot(
                    date=cur,
                    total_market_value=0,
                    total_cost=0,
                    total_unrealized_pnl=0,
                    total_dividends=0,
                    total_realized_pnl=0,
                    total_cash_twd=cash_total_twd,
                    futures_equity_twd=futures.total_equity if futures is not None else Decimal("0"),
                    portfolio_xirr=None,
                )
            )

        cur += timedelta(days=1)

    db.commit()


def refresh_cash_of_existing_rows(db: Session, start_date: dt_date) -> int:
    """Set ``total_cash_twd`` of every snapshot row dated ``start_date`` or later to the cash of that day as the
    ledger now has it; returns how many rows were looked at.

    Narrower than ``refresh_snapshot_cash_range``: no row is added or removed and no other column is read or
    written, so the total a reader derives changes by the cash alone. The caller commits.
    """
    rows = (
        db.query(PortfolioSnapshot)
        .filter(PortfolioSnapshot.date >= start_date)
        .order_by(PortfolioSnapshot.date)
        .all()
    )
    for row in rows:
        cash_total_twd, skipped = cash_account_service.get_total_balance_in(db, "TWD", asof=row.date)
        if skipped:
            # A total without a currency is no total: the row keeps the cash it has.
            logger.warning("snapshot total_cash_twd left as stored for %s: no rate for %s", row.date, skipped)
            continue
        row.total_cash_twd = cash_total_twd
    return len(rows)


def dividend_flows(db: Session) -> list[tuple[dt_date, Decimal]]:
    """Every dividend the totals count as the ledger now has it: ``networth_backfill_service.dividend_flows``."""
    from .networth_backfill_service import dividend_flows as flows

    return flows(db)


def dividends_counted_to(flows: list[tuple[dt_date, Decimal]], day: dt_date) -> Decimal:
    """``total_dividends`` of ``day`` as a snapshot row stores it: ``networth_backfill_service.dividends_counted_to``."""
    from .networth_backfill_service import dividends_counted_to as counted_to

    return counted_to(flows, day)


def _cumulative(flows: list[tuple[dt_date, Decimal]], days: list[dt_date]) -> list[Decimal]:
    """The running total of ``flows`` (oldest first) on each of ``days`` (ascending), unrounded."""
    out: list[Decimal] = []
    total = Decimal("0")
    index = 0
    for day in days:
        while index < len(flows) and flows[index][0] <= day:
            total += flows[index][1]
            index += 1
        out.append(total)
    return out


_CENT = Decimal("0.01")


def first_dividend_flow_change(
    before: list[tuple[dt_date, Decimal]], after: list[tuple[dt_date, Decimal]]
) -> Optional[dt_date]:
    """Return the earliest day whose dividend flows differ between ``before`` and ``after``, or ``None``.

    Compares as multisets so two dividends on the same day with the same amount are distinct from one.
    """
    counts_before, counts_after = Counter(before), Counter(after)
    changed_days = [
        day
        for (day, amount) in counts_before.keys() | counts_after.keys()
        if counts_before[(day, amount)] != counts_after[(day, amount)]
    ]
    return min(changed_days) if changed_days else None


def safe_read_dividend_flows(
    db: Session,
) -> Optional[list[tuple[dt_date, Decimal]]]:
    """Read ``dividend_flows(db)`` inside a SAVEPOINT so a SQL failure never aborts the caller's transaction."""
    try:
        with db.begin_nested():
            return dividend_flows(db)
    except Exception:  # noqa: BLE001 — flow reading must never fail a write
        logger.exception("portfolio_snapshot.dividend_flows_read_failed")
        return None


def widen_recalc_from_dividend_flows(
    db: Session,
    recalc_from: Optional[dt_date],
    flows_before: Optional[list[tuple[dt_date, Decimal]]],
) -> Optional[dt_date]:
    """Widen ``recalc_from`` to the earliest day whose dividend flows changed since ``flows_before``.

    Falls back to ``recalc_from`` if either reading failed.
    """
    if flows_before is None:
        return recalc_from
    flows_after = safe_read_dividend_flows(db)
    if flows_after is None:
        return recalc_from
    flow_from = first_dividend_flow_change(flows_before, flows_after)
    if flow_from is None:
        return recalc_from
    if recalc_from is None:
        return flow_from
    return min(recalc_from, flow_from)


def shift_dividends_of_existing_rows(
    db: Session, before: list[tuple[dt_date, Decimal]], after: list[tuple[dt_date, Decimal]]
) -> Optional[dt_date]:
    """Move ``total_dividends`` of the stored snapshot rows by what a change of the ledger did to the dividends
    counted up to each day; returns the first day whose row changed, or ``None``.

    ``before`` and ``after`` are ``dividend_flows`` read before and after the change, in the same transaction. A
    broker's dividend row arriving for a past day replaces the estimate it pairs with: counted before tax on the
    ex-date until now, after tax on the broker's day from now on.

    Every figure is taken at the column's scale, where the replay and the daily snapshot round too. Of the rows
    dated from the first day the change reaches: a row that holds the figure of before holds the figure of after
    afterwards, what a replay of that day writes. So does a row that holds the figure of before rounded to cents,
    as the daily snapshot wrote it until this rule, also on a day whose own figure the change leaves as it was.
    Any other row moves by the difference of the two figures, so whatever else its stored total holds is kept;
    ``refresh_dividends_of_existing_rows`` is what sets such a row right, and the rows dated earlier, which are
    not read here.

    Which of the two a row is, is told from its number alone: a total that is off for another reason and happens
    to equal the cents of the figure is put on the replay's figure too. No row is added or removed, no other
    column is read or written, and a row that only carries cash (every stock column 0) keeps its 0. The caller
    commits.
    """
    from .networth_backfill_service import _snapshot_amount

    # Counted, not as sets: two dividends of one day and amount are two flows.
    first_changed = first_dividend_flow_change(before, after)
    if first_changed is None:
        return None
    rows = (
        db.query(PortfolioSnapshot)
        .filter(PortfolioSnapshot.date >= first_changed)
        .order_by(PortfolioSnapshot.date)
        .all()
    )
    days = [row.date for row in rows]
    first: Optional[dt_date] = None
    for row, old, new in zip(rows, _cumulative(before, days), _cumulative(after, days)):
        if _is_cash_only_row(row):
            continue
        old_figure, new_figure = _snapshot_amount(old), _snapshot_amount(new)
        stored = Decimal(row.total_dividends)
        # The cents are looked for before anything is skipped: a day the change leaves alone may still hold them.
        if stored in (old_figure, old.quantize(_CENT, rounding=ROUND_HALF_UP)):
            moved = new_figure
        else:
            moved = stored + (new_figure - old_figure)
        if moved != stored:
            row.total_dividends = moved
            first = first or row.date
    return first


def refresh_dividends_of_existing_rows(db: Session, start_date: dt_date) -> list[tuple[dt_date, Decimal, Decimal]]:
    """Set ``total_dividends`` of every snapshot row dated ``start_date`` or later to the dividends counted up to
    that day as the ledger now has them, the figure a replay of that day writes; returns ``(day, old, new)`` of
    each row it changed.

    Run by hand (``scripts/refresh_snapshot_dividends.py``) after dividend rows were changed outside an import.
    Unlike ``shift_dividends_of_existing_rows`` it replaces the stored figure, so running it twice changes nothing
    the second time, and a row whose stored total was off for another reason is put right too. No row is added
    or removed, no other column is read or written, a cash-only row keeps its 0. The caller commits.
    """
    from .networth_backfill_service import _snapshot_amount

    rows = (
        db.query(PortfolioSnapshot)
        .filter(PortfolioSnapshot.date >= start_date)
        .order_by(PortfolioSnapshot.date)
        .all()
    )
    changed: list[tuple[dt_date, Decimal, Decimal]] = []
    for row, total in zip(rows, _cumulative(dividend_flows(db), [row.date for row in rows])):
        amount = _snapshot_amount(total)
        old = Decimal(row.total_dividends)
        if old == amount or _is_cash_only_row(row):
            continue
        row.total_dividends = amount
        changed.append((row.date, old, amount))
    return changed


def refresh_snapshot_futures_range(
    db: Session,
    start_date: dt_date,
    end_date: dt_date,
) -> int:
    """Set ``futures_equity_twd`` on the existing rows in ``[start_date, end_date]`` from the futures series (spec
    §6.5); return the number of rows touched.

    Runs inside the caller's transaction, which holds the futures lock: it never commits, inserts or deletes a row.
    """
    if end_date < start_date:
        return 0
    rows = (
        db.query(PortfolioSnapshot)
        .filter(PortfolioSnapshot.date >= start_date, PortfolioSnapshot.date <= end_date)
        .all()
    )
    if not rows:
        return 0
    values = sinopac_futures_series.equity_by_date(db, start_date, end_date)
    for row in rows:
        value = values[row.date]
        row.futures_equity_twd = value.total_equity if value is not None else Decimal("0")
    db.flush()
    return len(rows)


def _cash_activity_dates(db: Session) -> set[dt_date]:
    """Dates a cash-only snapshot row may be inserted on. Includes explicit
    transaction dates plus account opening dates for non-zero opening
    balances. Same source of truth as ``networth_backfill_service``."""
    txn_dates = {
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
    return txn_dates | opening_dates


def list_snapshots(
    db: Session,
    *,
    from_date: Optional[dt_date] = None,
    to_date: Optional[dt_date] = None,
    interval: str = "day",
) -> list[PortfolioSnapshot]:
    """Return snapshot rows; optionally downsampled.

    ``interval``:
      - ``day``: every row
      - ``week``: last row in each ISO week
      - ``month``: last row in each calendar month
    """
    if interval not in ("day", "week", "month"):
        raise ValueError(f"unsupported interval: {interval}")

    q = db.query(PortfolioSnapshot)
    if from_date is not None:
        q = q.filter(PortfolioSnapshot.date >= from_date)
    if to_date is not None:
        q = q.filter(PortfolioSnapshot.date <= to_date)
    rows = q.order_by(PortfolioSnapshot.date.asc()).all()

    if interval == "day" or not rows:
        return rows

    bucket_of = (
        (lambda d: d.isocalendar()[:2]) if interval == "week"
        else (lambda d: (d.year, d.month))
    )
    # Keep the last row of each bucket (rows already sorted ascending).
    by_bucket: dict = {}
    for row in rows:
        by_bucket[bucket_of(row.date)] = row
    return [by_bucket[k] for k in sorted(by_bucket.keys())]
