"""期貨累計損益: 權益 − 累計淨入金 at each connectable statement date (spec 2026-11-28 Part 1, 「接得上」).

Monthly row: ``a`` opening balance, ``b`` 存提淨額, ``m`` closing balance, ``total_equity``. Daily row:
``prev_balance``, ``deposits_net``, ``balance``, ``total_equity``.

- A monthly row is usable when its ``a`` equals the previous usable ``m`` (or it is the first month, whose ``a`` is the
  anchor). Its point sits on ``month_end`` with 累計淨入金 = anchor + Σ ``b`` through that month.
- A month's dailies are points while they chain: the first ``prev_balance`` equals the previous monthly ``m``, each
  later one equals the previous daily's ``balance``. The first break skips that daily and the rest of the month.
  A daily dated on or after its month's ``month_end`` gives way to the monthly row.
- The first month that has no usable monthly row ends the series (``ends_early``), after its own chained dailies,
  except for the newest month's late statement: with no monthly row after it and no daily two months on, the next
  month's dailies may chain from its last daily when the whole month chained (month-start bridge).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models.sinopac_futures_statement import FuturesStatementDay, FuturesStatementMonth


@dataclass(frozen=True)
class CumulativePoint:
    date: date
    total_equity: Decimal
    net_in: Decimal

    @property
    def pnl(self) -> Decimal:
        return self.total_equity - self.net_in


@dataclass(frozen=True)
class CumulativeSeries:
    start: date | None  # first of the earliest statement's month
    points: tuple[CumulativePoint, ...]  # oldest first
    ends_early: date | None  # first of the first month that could not be linked

    @property
    def latest(self) -> CumulativePoint | None:
        return self.points[-1] if self.points else None


def _add_months(month: date, n: int) -> date:
    i = month.year * 12 + month.month - 1 + n
    return date(i // 12, i % 12 + 1, 1)


def _chain(
    days: Sequence[FuturesStatementDay], x: Decimal, net: Decimal, out: list[CumulativePoint]
) -> tuple[Decimal, Decimal, bool]:
    """Draw ``days`` (date order) while each ``prev_balance`` equals ``x``; returns (x, net, every day chained)."""
    for row in days:
        if row.prev_balance != x:
            return x, net, False
        net += row.deposits_net
        out.append(CumulativePoint(row.statement_date, row.total_equity, net))
        x = row.balance
    return x, net, True


def build(
    days: Sequence[FuturesStatementDay], months: Sequence[FuturesStatementMonth]
) -> CumulativeSeries:
    daily: dict[date, list[FuturesStatementDay]] = defaultdict(list)
    for row in sorted(days, key=lambda r: r.statement_date):
        daily[row.statement_date.replace(day=1)].append(row)
    monthly = {row.month: row for row in months}
    keys = set(daily) | set(monthly)
    if not keys:
        return CumulativeSeries(None, (), None)

    first, last = min(keys), max(keys)
    # Call 2: the first monthly a is the anchor; without one, the earliest daily's prev_balance is.
    anchor = monthly[first].a if first in monthly else daily[first][0].prev_balance
    m_prev = net = anchor
    usable = _add_months(first, -1)  # L, the last month with a usable monthly row (virtual before the first)
    points: list[CumulativePoint] = []
    ends_early: date | None = None

    month = first
    while month <= last:
        row = monthly.get(month)
        eligible = [d for d in daily.get(month, ()) if row is None or d.statement_date < row.month_end]
        x, month_net, intact = _chain(eligible, m_prev, net, points)
        if row is not None and row.a == m_prev:
            net += row.b
            points.append(CumulativePoint(row.month_end, row.total_equity, net))
            m_prev, usable = row.m, month
            month = _add_months(month, 1)
            continue
        # `month` is L+1: its month-end figure is missing or does not link.
        newest_missing = (
            row is None
            and not any(k > usable for k in monthly)
            and not any(k >= _add_months(usable, 3) for k in daily)
        )
        if newest_missing:
            # Rule 5: L+2 chains from L+1's last daily only when every L+1 daily chained.
            if intact and eligible:
                _chain(daily.get(_add_months(month, 1), ()), x, month_net, points)
        else:
            ends_early = month  # call 1
        break

    return CumulativeSeries(first, tuple(points), ends_early)


def series(db: Session, as_of: date | None = None) -> CumulativeSeries:
    day_q = select(FuturesStatementDay)
    month_q = select(FuturesStatementMonth)
    if as_of is not None:
        day_q = day_q.where(FuturesStatementDay.statement_date <= as_of)
        month_q = month_q.where(FuturesStatementMonth.month_end <= as_of)
    return build(db.scalars(day_q).all(), db.scalars(month_q).all())


def point_out(p: CumulativePoint | None) -> dict | None:
    return None if p is None else {"date": p.date.isoformat(), "pnl": f"{Decimal(p.pnl):.4f}"}


def response(s: CumulativeSeries) -> dict:
    """The ``/futures/cumulative`` body: months as ``YYYY-MM``, amounts as 4-decimal strings."""
    return {
        "start": None if s.start is None else s.start.strftime("%Y-%m"),
        "points": [point_out(p) for p in s.points],
        "latest": point_out(s.latest),
        "ends_early": None if s.ends_early is None else s.ends_early.strftime("%Y-%m"),
    }
