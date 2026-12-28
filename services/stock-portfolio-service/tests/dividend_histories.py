"""Invented dividend histories with a known answer, for the tests of ``dividend_match_service``.

A history is made from the answer outwards: who held which symbol, which ex-dates there were, and for each share
whether a broker paid it and with which row. ``dividend_match_service.match`` is then given only the rows, and what
it counts is compared with what the answer says was received. Every value comes from a seeded generator; nothing
here is taken from a ledger.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

from app.services import dividend_match_service as dm
from app.services.dividend_match_service import CashRow, Estimate, Trade

D = Decimal
CENT = D("0.01")
START = date(2031, 1, 6)
PAYING = ("FIRSTRADE", "IB")  # brokers whose files bring dividend rows
BROKERS = PAYING + ("SCHWAB",)
# symbol, market, the estimate's currency token, the currency a broker pays in, tokens per unit of that currency
SYMBOLS = (
    ("ZZZT", "US", "USD", "USD", D("1")),
    ("YYYT", "US", "USD", "USD", D("1")),
    ("AAAT", "LSE", "GBp", "GBP", D("100")),
)
GAPS = (3, 4, 9, 28, 31, 45, 62, 75)  # days between two ex-dates of a symbol: inside the window, and outside
DELAYS = (0, 1, 2, 3, 4, 5, 7, 9, 12, 20, 33, 47, 60)  # days from an ex-date to its payment


@dataclass
class History:
    estimates: list[Estimate] = field(default_factory=list)
    trades: list[Trade] = field(default_factory=list)
    rows: list[CashRow] = field(default_factory=list)
    # The answer. A share is named by its estimate's id and its broker (None: nobody held the symbol).
    paid_by: dict[tuple[int, Optional[str]], int] = field(default_factory=dict)  # share -> its dividend row's id
    shares: list[tuple[int, Optional[str]]] = field(default_factory=list)
    tax_of: dict[int, Decimal] = field(default_factory=dict)  # dividend row id -> tax withheld on it
    # dividend row id -> the rate of its day, whether or not the stored row still carries it
    rate_of: dict[int, Decimal] = field(default_factory=dict)
    # A broker row that is nobody's payment, or a payment whose row carries no symbol: what was received can then
    # not be told from the rows, and only the upper bound is claimed.
    strays: bool = False
    as_of: date = START

    def until(self, day: date) -> "History":
        """The history as an import done on ``day`` leaves it: the broker rows dated up to then."""
        kept = {row.id for row in self.rows if row.day <= day}
        return replace(
            self,
            rows=[row for row in self.rows if row.id in kept],
            paid_by={share: row_id for share, row_id in self.paid_by.items() if row_id in kept},
        )


def _rate(rng: random.Random, currency: str) -> Decimal:
    """A rate with four decimals, so that a TWD amount has more decimals than a stored total keeps."""
    low, high = (395000, 425000) if currency in ("GBP", "GBp") else (290000, 330000)
    return D(rng.randint(low, high)) / D(10000)


def generate(
    rng: random.Random, *, symbols=SYMBOLS, brokers=BROKERS, strays: bool = True, missing_rates: bool = False,
    like_rows: bool = False,
) -> History:
    """One history. ``missing_rates``: some symbols are "flat": their currency did not move, so every row of the
    symbol was paid at the one rate its estimates carry, and some of its dividend and tax rows have lost the
    stored rate. The only rate the rule can give such a row is then the true one. ``like_rows``: beside some
    payments a second dividend row of the same broker, day and description, of the same or another amount, so
    that a tax withheld that day can be given to neither. Both draw from ``rng`` only when asked for.
    """
    history = History()
    ids = iter(range(1, 10_000))
    last_day = START

    def cash_row(row_id: int, flat: Optional[Decimal], **values) -> CashRow:
        """A broker row carrying its day's rate, or in a flat symbol sometimes none."""
        if flat is not None and rng.random() < 0.35:
            values["fx_rate_to_twd"] = None
        return CashRow(id=row_id, **values)

    for symbol, market, token, pays_in, per_major in rng.sample(symbols, rng.randint(1, len(symbols))):
        flat = _rate(rng, pays_in) if missing_rates and rng.random() < 0.4 else None
        # Who holds the symbol, from when, and whether they sell it all.
        held: list[tuple[str, date, Decimal]] = []
        for broker in rng.sample(brokers, rng.randint(0, len(brokers))):
            bought = START - timedelta(days=30) if rng.random() < 0.8 else START + timedelta(days=rng.randint(1, 40))
            quantity = D(rng.choice((5, 10, 20, 35)))
            held.append((broker, bought, quantity))
            history.trades.append(Trade(broker=broker, symbol=symbol, market=market, day=bought, quantity=quantity))
            if rng.random() < 0.15:
                sold = bought + timedelta(days=rng.randint(1, 60))
                held.append((broker, sold, -quantity))
                history.trades.append(Trade(broker=broker, symbol=symbol, market=market, day=sold, quantity=-quantity))
        per_share = D(rng.randint(5, 250)) / D(100)
        ex = START + timedelta(days=rng.randint(0, 20))
        note = f"{symbol} INVENTED CASH DIV"
        for _ in range(rng.randint(1, 4)):
            if rng.random() < 0.4:
                per_share = D(rng.randint(5, 250)) / D(100)
            quantities: dict[str, Decimal] = {}
            for broker, day, quantity in held:
                if day < ex:
                    quantities[broker] = quantities.get(broker, D("0")) + quantity
            holders = {broker: quantity for broker, quantity in quantities.items() if quantity > 0}
            total = sum(holders.values(), D("0")) or D(rng.choice((5, 10)))
            estimate = Estimate(
                id=next(ids), symbol=symbol, market=market, ex_date=ex, amount=per_share * total,
                gross=per_share * total, currency=token, fx_rate_to_twd=flat or _rate(rng, token), count_day=ex,
            )
            history.estimates.append(estimate)
            for broker, quantity in holders.items() or {None: total}.items():
                share = (estimate.id, broker)
                history.shares.append(share)
                payer = broker if broker in PAYING else (rng.choice(PAYING) if broker is None else None)
                if payer is None or rng.random() > 0.7:
                    continue  # not paid, or paid by a broker whose files bring no dividend rows
                exact = per_share * quantity / per_major
                # What the broker pays is the share to the cent, a cent off, or up to one per cent off: always
                # inside the tolerance.
                off = rng.choice((D("0"), CENT, -CENT, exact * D("0.01"), -exact * D("0.01")))
                gross = max((exact + off).quantize(CENT, rounding=ROUND_HALF_UP), CENT)
                if abs(gross - exact) > max(CENT, exact * D("0.01")):
                    gross = max(exact.quantize(CENT, rounding=ROUND_HALF_UP), CENT)
                day = ex + timedelta(days=rng.choice(DELAYS))
                rate = flat or _rate(rng, pays_in)
                legacy = strays and rng.random() < 0.06  # an old row: the file it came from named no symbol
                row = cash_row(
                    next(ids), flat, broker=payer, day=day, type="dividend_cash", amount=gross, currency=pays_in,
                    fx_rate_to_twd=rate, note=note, symbol=None if legacy else symbol,
                )
                history.rows.append(row)
                history.rate_of[row.id] = rate
                if legacy:
                    history.strays = True
                else:
                    history.paid_by[share] = row.id
                if like_rows and not legacy and rng.random() < 0.3:
                    # More money of the same description on the same day, which no estimate tells of.
                    # The same amount, or one outside the tolerance: less than a tax of 30 per cent, about half,
                    # three times as much.
                    small = (gross / 5).quantize(CENT, rounding=ROUND_HALF_UP)
                    half = (gross / 2).quantize(CENT, rounding=ROUND_HALF_UP) + CENT
                    more = rng.choice((gross, max(small, CENT), max(small, CENT), half, gross * 3))
                    like = cash_row(
                        next(ids), flat, broker=payer, day=day, type="dividend_cash", amount=more, currency=pays_in,
                        fx_rate_to_twd=rate, note=note, symbol=symbol,
                    )
                    history.rows.append(like)
                    history.rate_of[like.id] = rate
                if rng.random() < 0.5:
                    withheld = (gross * D("0.3")).quantize(CENT, rounding=ROUND_HALF_UP)
                    history.rows.append(cash_row(
                        next(ids), flat, broker=payer, day=day, type="fee", amount=-withheld, currency=pays_in,
                        fx_rate_to_twd=rate, note=f"TAX WITHHELD ON: {note}", symbol=symbol,
                    ))
                    if not legacy:
                        history.tax_of[row.id] = withheld
            last_day = max(last_day, ex)
            ex += timedelta(days=rng.choice(GAPS))
        if strays and rng.random() < 0.2:
            # A dividend the estimates know nothing of, on any day, of any amount.
            history.strays = True
            rate = flat or _rate(rng, pays_in)
            stray = cash_row(
                next(ids), flat, broker=rng.choice(PAYING), day=START + timedelta(days=rng.randint(-10, 150)),
                type="dividend_cash", amount=D(rng.randint(1, 3000)) / D(100), currency=pays_in,
                fx_rate_to_twd=rate, note=note, symbol=symbol,
            )
            history.rows.append(stray)
            history.rate_of[stray.id] = rate
    history.as_of = last_day + timedelta(days=90)
    return history


def received_twd(history: History, lines: list[dm.Line]) -> Decimal:
    """What the answer says the totals may count, in TWD: the net of every broker dividend row that carries a
    symbol, at the rate of its day (which the stored row may have lost), and the estimate of every share no such
    row was paid on, at the estimate's rate."""
    total = D("0")
    for row in history.rows:
        if row.type == "dividend_cash" and row.symbol:
            total += (row.amount - history.tax_of.get(row.id, D("0"))) * history.rate_of[row.id]
    estimates = {estimate.id: estimate for estimate in history.estimates}
    share_amount = {(line.dividend_id, line.broker): line.estimate for line in lines if line.estimate is not None}
    for share in history.shares:
        if share not in history.paid_by:
            estimate = estimates[share[0]]
            per_major = D("100") if estimate.currency == "GBp" else D("1")
            total += share_amount[share] / per_major * estimate.fx_rate_to_twd
    return total


def counted_twd(lines: list[dm.Line]) -> Decimal:
    return sum((dm.twd(line) for line in lines if line.counted), D("0"))
