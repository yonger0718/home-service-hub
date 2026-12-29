"""Which held symbols had no price to be valued at on a day.

The snapshot replay values a held symbol at its latest close on or before the day. A symbol with no such close
counts 0 while its cost is counted, and so does a foreign one whose currency has no FX rate on or before the day:
the stored row of that day is too low. The replay lists those holdings as ``unpriced`` and ``missing_fx``;
``unpriced_on`` answers the same question for single days without running a replay, for the readers that must
not show a figure built on such a row (window XIRR, the history points).

It also holds the one rule of what "held" means on the long side, ``apply_long_transaction``, which the replay
walks with too. No import of ``portfolio_service`` here: that module reads this one.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date as dt_date
from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import portfolio as portfolio_models
from ..models.fx_rate import FXRate
from ..models.portfolio import PositionSide
from ..models.price_history import PriceHistory

NO_CLOSE_YET = "no_close_yet"  # no close on or before the day
NO_FX_RATE = "no_fx_rate"  # a close, in a currency with no rate on or before the day
_SYMBOLS_PER_QUERY = 500  # an IN list stays well below the driver's parameter limit


@dataclass(frozen=True)
class UnpricedOnDay:
    symbol: str
    market: str
    reason: str  # NO_CLOSE_YET | NO_FX_RATE

    def as_dict(self) -> dict:
        return {"symbol": self.symbol, "market": self.market, "reason": self.reason}


def trade_date_of(t: portfolio_models.Transaction) -> dt_date:
    td = t.trade_date
    return td.date() if hasattr(td, "date") else td


def apply_long_transaction(
    t: portfolio_models.Transaction,
    qty: Dict[tuple[str, str], Decimal],
    cost: Dict[tuple[str, str], Decimal],
    signed_net: Dict[tuple[str, str], Decimal],
) -> None:
    """Apply one transaction to the long-side state of its ``(symbol, market)``.

    ``qty`` and ``cost`` are the clamped holding and its average-cost basis in TWD; ``signed_net`` is the running
    BUY minus SELL without a clamp. A symbol is held when ``is_held`` says so. SHORT rows are left out of the
    long side (design.md decision 2).
    """
    side = getattr(t, "position_side", None) or PositionSide.LONG
    if not isinstance(side, PositionSide):
        side = PositionSide(side)
    if side is PositionSide.SHORT:
        return
    state_key = (t.symbol, (getattr(t, "market", "TW") or "TW").upper())
    tx_qty = Decimal(t.quantity)
    if t.type == portfolio_models.TransactionType.BUY:
        tx_fx = Decimal(getattr(t, "fx_rate_to_twd", None) or 1)
        qty[state_key] += tx_qty
        cost[state_key] += tx_qty * Decimal(t.price) * tx_fx + Decimal(t.fee or 0) * tx_fx
        signed_net[state_key] += tx_qty
    else:  # SELL
        signed_net[state_key] -= tx_qty
        if qty[state_key] > 0:
            avg = cost[state_key] / qty[state_key]
            sold = min(tx_qty, qty[state_key])
            qty[state_key] -= sold
            cost[state_key] -= sold * avg
            if qty[state_key] <= 0:
                qty[state_key] = 0
                cost[state_key] = Decimal("0")


def is_held(
    state_key: tuple[str, str],
    qty: Dict[tuple[str, str], Decimal],
    signed_net: Dict[tuple[str, str], Decimal],
) -> bool:
    """Held on the long side: a positive clamped quantity and a positive signed net. The second half treats a
    symbol whose sells outran its buys as fully exited, the ``portfolio_service`` active-holdings convention."""
    return qty.get(state_key, 0) > 0 and signed_net.get(state_key, 0) > 0


def _rate_currency(currency: Optional[str]) -> Optional[str]:
    """The ``fx_rates`` currency a price currency is converted with, ``None`` for TWD: the rule of
    ``quotes.fx_rate_service.get_rate`` (pence use the pound's rate)."""
    if currency is None:
        return None
    if currency == "GBp":
        return "GBP"
    base = currency.strip().upper()
    return None if base in ("", "TWD") else base


def unpriced_on(
    db: Session,
    days: Iterable[dt_date],
    transactions: Sequence[portfolio_models.Transaction],
) -> Dict[dt_date, List[UnpricedOnDay]]:
    """For each of ``days``, ascending: the symbols held on that day that the replay could not value, sorted by
    symbol and market; an empty list for a day on which every holding has a price.

    ``transactions`` are the split-adjusted rows in ledger order, ``portfolio_service._load_adjusted_transactions``,
    the rows the replay walks. A transaction counts from its trade date on, as in the replay.

    Two grouped queries whatever the number of days (the first close per currency of the symbols held on any of
    the days, the first rate of each currency), none when nothing is held, and one walk over the transactions.
    The price query is limited to those symbols: ``price_history`` holds the whole market of every day. The
    currency of a symbol on a day is that of the price rows that started last on or before the day, which is the
    replay's currency unless a symbol's rows switch currency back and forth.
    """
    wanted = sorted(set(days))
    if not wanted:
        return {}

    qty: Dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    cost: Dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    signed_net: Dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    held_on: Dict[dt_date, List[tuple[str, str]]] = {}
    tx_i = 0
    for day in wanted:
        while tx_i < len(transactions) and trade_date_of(transactions[tx_i]) <= day:
            apply_long_transaction(transactions[tx_i], qty, cost, signed_net)
            tx_i += 1
        held_on[day] = sorted(state_key for state_key in qty if is_held(state_key, qty, signed_net))

    symbols = sorted({symbol for held in held_on.values() for symbol, _market in held})
    if not symbols:
        return {day: [] for day in wanted}

    first_closes: Dict[tuple[str, str], list[tuple[dt_date, Optional[str]]]] = defaultdict(list)
    for at in range(0, len(symbols), _SYMBOLS_PER_QUERY):
        for symbol, market, currency, first_date in db.execute(
            select(PriceHistory.symbol, PriceHistory.market, PriceHistory.currency, func.min(PriceHistory.date))
            .where(PriceHistory.symbol.in_(symbols[at : at + _SYMBOLS_PER_QUERY]))
            .group_by(PriceHistory.symbol, PriceHistory.market, PriceHistory.currency)
        ):
            first_closes[(symbol, (market or "TW").upper())].append((first_date, currency))
    for entries in first_closes.values():
        entries.sort(key=lambda entry: entry[0])
    first_rate: Dict[str, dt_date] = dict(
        db.execute(select(FXRate.currency, func.min(FXRate.date)).group_by(FXRate.currency)).all()
    )

    def reason_on(state_key: tuple[str, str], day: dt_date) -> Optional[str]:
        started = [currency for first_date, currency in first_closes.get(state_key, ()) if first_date <= day]
        if not started:
            return NO_CLOSE_YET
        rate_currency = _rate_currency(started[-1])
        if rate_currency is None:
            return None
        rate_from = first_rate.get(rate_currency)
        return NO_FX_RATE if rate_from is None or rate_from > day else None

    out: Dict[dt_date, List[UnpricedOnDay]] = {}
    for day in wanted:
        listed = []
        for state_key in held_on[day]:
            reason = reason_on(state_key, day)
            if reason is not None:
                listed.append(UnpricedOnDay(symbol=state_key[0], market=state_key[1], reason=reason))
        out[day] = listed
    return out
