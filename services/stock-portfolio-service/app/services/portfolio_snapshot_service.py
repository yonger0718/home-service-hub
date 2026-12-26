"""Persist daily ``PortfolioSummary`` totals into ``portfolio_snapshot``.

One row per TW calendar date keyed by ``date`` primary key. Idempotent on
the same calendar day via ``Session.merge``.
"""

from __future__ import annotations

import logging
from datetime import date as dt_date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy.orm import Session

from ..models.broker_account import BrokerAccount
from ..models.cash_transaction import CashTransaction
from ..models.portfolio_snapshot import PortfolioSnapshot
from . import cash_account_service, portfolio_service, sinopac_futures_series

logger = logging.getLogger(__name__)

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


def write_today_snapshot(
    db: Session, *, today: Optional[dt_date] = None
) -> PortfolioSnapshot:
    """Build the live summary and upsert a row for ``today`` (TW calendar).

    The shared futures lock (spec §6.2) is taken after the stock summary (its own futures value is not used here, and
    anything it might commit cannot release the lock) and before the cash and futures reads, so the series written is
    the committed one; it is held until the commit below.
    """
    target = today or _today_tw()
    summary = portfolio_service.get_portfolio_summary(db)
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
        total_dividends=summary.total_dividends,
        total_realized_pnl=_snapshot_realized_pnl(db),
        total_cash_twd=cash_total_twd,
        futures_equity_twd=futures.total_equity if futures is not None else Decimal("0"),
        portfolio_xirr=summary.portfolio_xirr,
    )
    merged = db.merge(row)
    db.commit()
    db.refresh(merged)
    return merged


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
