"""Cumulative external net flow per date (spec 2026-11-28 Part 2, D3).

Flow at date ``t`` = recorded 交割戶 deposits/withdrawals up to ``t`` + a synthetic flow for every trade with no
settlement leg + the futures 累計淨入金 at the latest futures source on or before ``t``. TWD, Decimal only.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import accumulate as _running

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models.broker_account import BrokerAccount
from ..models.cash_transaction import CashTransaction, CashTxnType
from ..models.portfolio import Transaction, TransactionType
from . import futures_cumulative_service, sinopac_futures_series
from .fx_rate_service import get_rate

ZERO = Decimal("0")


@dataclass(frozen=True)
class NetFlow:
    amount: Decimal  # Σ external flows from the beginning through the date, TWD
    known: bool  # False only when the futures source at that date is not connectable


def accumulate(
    dates: Sequence[date],
    events: Sequence[tuple[date, Decimal]],
    futures_sources: Sequence[date],
    futures_net_in: Mapping[date, Decimal],
) -> dict[date, NetFlow]:
    ordered = sorted(events, key=lambda e: e[0])
    event_dates = [d for d, _ in ordered]
    prefix = list(_running((a for _, a in ordered), initial=ZERO))
    sources = sorted(futures_sources)
    out: dict[date, NetFlow] = {}
    for t in dates:
        total = prefix[bisect_right(event_dates, t)]
        i = bisect_right(sources, t)
        futures, known = ZERO, True
        if i:
            net = futures_net_in.get(sources[i - 1])
            if net is None:
                known = False
            else:
                futures = net
        out[t] = NetFlow(total + futures, known)
    return out


def flows_at(db: Session, dates: Sequence[date]) -> dict[date, NetFlow]:
    rates: dict[tuple[date, str], Decimal | None] = {}

    def to_twd(amount: Decimal, d: date, currency: str, row_rate: Decimal | None = None) -> Decimal | None:
        if currency == "TWD":
            return amount
        rate = row_rate
        if rate is None:
            key = (d, currency)
            if key not in rates:
                rates[key] = get_rate(db, d, currency, "TWD")
            rate = rates[key]
        return None if rate is None else amount * rate

    events: list[tuple[date, Decimal]] = []

    cash = db.execute(
        select(CashTransaction.txn_date, CashTransaction.amount, CashTransaction.currency)
        .join(BrokerAccount, BrokerAccount.id == CashTransaction.account_id)
        .where(
            BrokerAccount.is_active.is_(True),
            CashTransaction.type.in_([CashTxnType.DEPOSIT, CashTxnType.WITHDRAW]),
        )
    ).all()
    for d, amount, currency in cash:
        twd = to_twd(Decimal(amount), d, currency)
        if twd is not None:
            events.append((d, twd))

    has_leg = (
        select(CashTransaction.id).where(CashTransaction.related_transaction_id == Transaction.id).exists()
    )
    for t in db.scalars(select(Transaction).where(~has_leg)).all():
        d = t.trade_date.date() if hasattr(t.trade_date, "date") else t.trade_date
        gross = Decimal(t.quantity) * Decimal(t.price)
        fee, tax = Decimal(t.fee or 0), Decimal(t.tax or 0)
        amount = gross + fee + tax if t.type == TransactionType.BUY else -(gross - fee - tax)
        row_rate = Decimal(t.fx_rate_to_twd) if t.fx_rate_to_twd is not None else None
        twd = to_twd(amount, d, t.currency, row_rate)
        if twd is not None:
            events.append((d, twd))

    series = futures_cumulative_service.series(db)
    net_in = {p.date: p.net_in for p in series.points}
    sources = sinopac_futures_series.source_dates(db)
    return accumulate(dates, events, list(sources), net_in)
