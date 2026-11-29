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
from ..models.fx_rate import FxRate
from ..models.portfolio import PositionSide, Transaction, TransactionType
from . import futures_cumulative_service, sinopac_futures_series
from . import fx_rate_service as cash_fx
from .quotes import fx_rate_service as holdings_fx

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
    memo: dict[tuple[str, date, str], Decimal | None] = {}

    def rate(kind: str, d: date, currency: str) -> Decimal | None:
        key = (kind, d, currency)
        if key not in memo:
            memo[key] = (
                cash_fx.get_rate(db, d, currency, "TWD") if kind == "cash" else holdings_fx.get_rate(db, currency, d)
            )
        return memo[key]

    first_later: dict[str, tuple[date, Decimal] | None] = {}

    def first_rate_after(currency: str) -> tuple[date, Decimal] | None:
        # A date with no cash rate on or before it has no direct row before it, so the first later row is
        # simply the currency's first direct row: one lookup per currency.
        if currency not in first_later:
            row = db.execute(
                select(FxRate.date, FxRate.rate)
                .where(FxRate.base_currency == currency, FxRate.quote_currency == "TWD")
                .order_by(FxRate.date)
                .limit(1)
            ).first()
            first_later[currency] = None if row is None else (row[0], Decimal(row[1]))
        return first_later[currency]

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
        amount = Decimal(amount)
        if currency == "TWD":
            events.append((d, amount))
            continue
        r = rate("cash", d, currency)
        if r is not None:
            events.append((d, amount * r))
            continue
        later = first_rate_after(currency)
        if later is not None:
            events.append((later[0], amount * later[1]))

    has_leg = (
        select(CashTransaction.id)
        .join(BrokerAccount, BrokerAccount.id == CashTransaction.account_id)
        .where(
            CashTransaction.related_transaction_id == Transaction.id,
            CashTransaction.type.in_([CashTxnType.BUY_SETTLE, CashTxnType.SELL_SETTLE]),
            BrokerAccount.is_active.is_(True),
        )
        .exists()
    )
    trades = db.scalars(select(Transaction).where(Transaction.position_side == PositionSide.LONG, ~has_leg)).all()
    for t in trades:
        d = t.trade_date.date()
        gross = Decimal(t.quantity) * Decimal(t.price)
        fee, tax = Decimal(t.fee or 0), Decimal(t.tax or 0)
        amount = gross + fee + tax if t.type == TransactionType.BUY else -(gross - fee - tax)
        if t.currency == "TWD":
            events.append((d, amount))
            continue
        r = Decimal(t.fx_rate_to_twd) if t.fx_rate_to_twd is not None else rate("holdings", d, t.currency)
        if r is not None:
            events.append((d, amount * r))

    series = futures_cumulative_service.series(db)
    net_in = {p.date: p.net_in for p in series.points}
    sources = sinopac_futures_series.source_dates(db)
    return accumulate(dates, events, list(sources), net_in)
