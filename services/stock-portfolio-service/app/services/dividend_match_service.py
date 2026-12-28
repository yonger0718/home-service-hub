"""Which foreign dividend money counts: the broker's rows where they pair with an estimate, the estimate elsewhere.

``dividends`` holds one estimated row per foreign symbol and ex-date (gross, across every broker); the brokers'
files bring what was paid as ``broker_cash_flows`` rows carrying the symbol. Nothing links the two in the database.
``match`` pairs them every time it is read, from the stored values alone, so the same rows always give the same
pairs whatever order they arrive in. Every reader that counts foreign dividends takes its figures from here.

The rule, per broker and symbol:

* An estimate is split into one share per broker that held the symbol before the ex-date, by quantity.
* A broker dividend row belongs to the latest ex-date on or before its day, if that is at most
  ``MATCH_WINDOW_DAYS`` back. A row without a symbol belongs nowhere and is never paired.
* Under one ex-date, exactly one row whose gross is within the tolerance of the share is the match: the line
  counts the broker's gross less the tax withheld on it, on the broker's day. No row: the share counts as the
  estimate. A row outside the tolerance, or several inside it: nothing is chosen, the rows count and the share
  does not.
* A broker row with no estimate to stand against counts as received.

Each share and each broker row is on exactly one line, and money is counted from one side of a pair only.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from ..models import portfolio as models

MATCH_WINDOW_DAYS = 60
TOLERANCE_ABSOLUTE = Decimal("0.02")
TOLERANCE_RATIO = Decimal("0.02")
# Brokers whose imports book dividend rows: only their shares can be overdue. A share at any other broker stays
# an estimate however old it is.
PAYING_BROKERS = frozenset({models.Broker.FIRSTRADE.value, models.Broker.IB.value})
# How a withheld-tax row is told from another fee carrying a symbol: by its description.
_TAX_NOTE_PREFIX = "TAX WITHHELD ON: "  # Firstrade: the prefix, then the dividend's own description
_TAX_WORD = re.compile(r"\bTAX\b", re.IGNORECASE)  # IB: "... CASH DIVIDEND ... - US TAX"
_AMOUNT_QUANTUM = Decimal("0.0001")
_TW = timezone(timedelta(hours=8))

# States of a line.
MATCHED = "matched"  # one share, one broker row: the broker's net counts
ESTIMATED = "estimated"  # a share no broker row stands against yet: the estimate counts, before tax
OVERDUE = "overdue"  # the same, and the day a row was due by has passed
RECEIVED = "received_no_estimate"  # a broker row with no estimate: the broker's net counts
AMBIGUOUS = "ambiguous"  # nothing could be chosen: the broker rows count, the share does not
NO_SYMBOL = "no_symbol"  # a broker dividend row without a symbol: paired with nothing, counted nowhere
TAX_ONLY = "tax_without_dividend"  # a withheld-tax row no single dividend row answers for: counted nowhere

# Why a line is ambiguous.
SEVERAL_CANDIDATES = "several_candidates"
AMOUNT_MISMATCH = "amount_mismatch"
CURRENCY_MISMATCH = "currency_mismatch"


@dataclass(frozen=True)
class Estimate:
    """One foreign row of ``dividends`` that is counted today (not pending, not unresolved)."""

    id: int
    symbol: str
    market: str
    ex_date: date
    amount: Decimal  # what the row counts as when nothing replaces it
    gross: Decimal  # amount + fee + tax: what a broker's gross is compared with
    currency: str
    fx_rate_to_twd: Optional[Decimal]
    count_day: date  # the day it counts on: the receipt day of a confirmed row, else the ex-date
    payment_date: Optional[date] = None


@dataclass(frozen=True)
class Trade:
    """One foreign BUY or SELL: ``quantity`` is signed, the broker may be unknown."""

    broker: Optional[str]
    symbol: str
    market: str
    day: date
    quantity: Decimal


@dataclass(frozen=True)
class CashRow:
    """One ``broker_cash_flows`` row of type dividend_cash or fee."""

    id: int
    broker: str
    day: date
    type: str
    amount: Decimal
    currency: str
    fx_rate_to_twd: Optional[Decimal]
    note: Optional[str]
    symbol: Optional[str]


@dataclass(frozen=True)
class Line:
    """One share of an estimate, one broker row, or the pair of them.

    ``amount`` is what the line stands for in ``currency`` (the estimate's own token for a share or a pair, so a
    pence estimate stays in pence); it is added to a total only when ``counted``. ``day`` is the day it counts on.
    """

    state: str
    reason: Optional[str]
    counted: bool
    broker: Optional[str]
    symbol: Optional[str]
    market: Optional[str]
    currency: str
    day: date
    amount: Decimal
    fx_rate_to_twd: Optional[Decimal]
    # The share of an estimate on this line, if any.
    dividend_id: Optional[int] = None
    ex_date: Optional[date] = None
    estimate: Optional[Decimal] = None
    # The broker row on this line, if any, in the broker row's currency.
    cash_flow_id: Optional[int] = None
    paid_date: Optional[date] = None
    gross: Optional[Decimal] = None
    tax: Optional[Decimal] = None
    net: Optional[Decimal] = None
    tax_row_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class _Share:
    estimate: Estimate
    broker: Optional[str]
    amount: Decimal
    gross: Decimal


def _symbol(value: Optional[str]) -> str:
    return (value or "").strip().upper()


def _major(currency: Optional[str]) -> tuple[str, Decimal]:
    """The currency a token is counted in and how many of the token make one of it: pence are pounds / 100.

    Only the exact token ``GBp`` is pence, as everywhere else in the service.
    """
    token = (currency or "").strip()
    if token == "GBp":
        return "GBP", Decimal("100")
    return token.upper(), Decimal("1")


def twd(line: Line, *, rate_if_missing: Optional[Decimal] = None) -> Decimal:
    """The line's amount in TWD at its own rate. A foreign amount without a rate is an error, as for a dividend,
    unless the caller names the rate to use then."""
    name, per_major = _major(line.currency)
    if name == "TWD":
        return line.amount
    rate = line.fx_rate_to_twd if line.fx_rate_to_twd is not None else rate_if_missing
    if rate is None:
        raise ValueError(
            f"missing fx_rate_to_twd for a foreign dividend line "
            f"(dividend_id={line.dividend_id!r}, cash_flow_id={line.cash_flow_id!r}, symbol={line.symbol!r})"
        )
    return line.amount / per_major * Decimal(rate)


def _is_tax_row(row: CashRow) -> bool:
    """A fee carrying a symbol whose description says it is tax. Other fees of a security are left alone."""
    if row.type != models.BrokerCashFlowType.FEE.value or not _symbol(row.symbol):
        return False
    return bool(_TAX_WORD.search(row.note or ""))


def _within_tolerance(gross: Decimal, share: Decimal) -> bool:
    difference = abs(gross - share)
    return difference <= TOLERANCE_ABSOLUTE or difference <= abs(share) * TOLERANCE_RATIO


def _shares(estimates: list[Estimate], trades: list[Trade]) -> list[_Share]:
    """Each estimate cut into one share per broker holding the symbol before the ex-date, by quantity held.

    The shares of an estimate add up to it: the last holder takes what rounding leaves. Quantities are the stored
    ones, so a split between two brokers' purchases makes the cut approximate; the tolerance then shows it as a
    mismatch instead of hiding it. An estimate nobody held is one share of no broker.
    """
    by_key: dict[tuple[str, str], list[Trade]] = defaultdict(list)
    for trade in trades:
        by_key[(_symbol(trade.symbol), trade.market)].append(trade)
    out: list[_Share] = []
    for estimate in estimates:
        held: dict[str, Decimal] = defaultdict(Decimal)
        for trade in by_key.get((_symbol(estimate.symbol), estimate.market), []):
            if trade.day < estimate.ex_date:
                held[trade.broker or ""] += trade.quantity
        holders = sorted(broker for broker, quantity in held.items() if quantity > 0)
        if len(holders) <= 1:
            broker = holders[0] if holders else ""
            out.append(_Share(estimate, broker or None, estimate.amount, estimate.gross))
            continue
        total = sum((held[broker] for broker in holders), Decimal("0"))
        amount_left, gross_left = estimate.amount, estimate.gross
        for index, broker in enumerate(holders):
            if index == len(holders) - 1:
                amount, gross = amount_left, gross_left
            else:
                part = held[broker] / total
                amount = (estimate.amount * part).quantize(_AMOUNT_QUANTUM, rounding=ROUND_HALF_UP)
                gross = (estimate.gross * part).quantize(_AMOUNT_QUANTUM, rounding=ROUND_HALF_UP)
                amount_left -= amount
                gross_left -= gross
            out.append(_Share(estimate, broker or None, amount, gross))
    return out


def _taxes(dividend_rows: list[CashRow], tax_rows: list[CashRow]) -> tuple[dict[int, list[CashRow]], list[CashRow]]:
    """Tax rows by the dividend row they were withheld on, and the ones no single dividend row answers for.

    A tax row belongs to the dividend row of its broker, symbol, day and currency. Several such dividend rows: to
    the one whose description the tax row repeats, if there is exactly one.
    """
    by_place: dict[tuple, list[CashRow]] = defaultdict(list)
    for row in dividend_rows:
        by_place[(row.broker, _symbol(row.symbol), row.day, _major(row.currency)[0])].append(row)
    owned: dict[int, list[CashRow]] = defaultdict(list)
    orphans: list[CashRow] = []
    for tax in tax_rows:
        candidates = by_place.get((tax.broker, _symbol(tax.symbol), tax.day, _major(tax.currency)[0]), [])
        if len(candidates) > 1:
            note = tax.note or ""
            named = note[len(_TAX_NOTE_PREFIX):] if note.upper().startswith(_TAX_NOTE_PREFIX) else None
            candidates = [row for row in candidates if named is not None and (row.note or "") == named]
        if len(candidates) == 1:
            owned[candidates[0].id].append(tax)
        else:
            orphans.append(tax)
    return owned, orphans


def _market_of(broker: str, symbol: str, trades: list[Trade], estimates: list[Estimate]) -> Optional[str]:
    """The market of a broker row that stands against no estimate: where that broker traded the symbol, else
    where the symbol has estimates; ``None`` when that does not name exactly one market."""
    markets = {trade.market for trade in trades if trade.broker == broker and _symbol(trade.symbol) == symbol}
    if len(markets) != 1:
        markets = {estimate.market for estimate in estimates if _symbol(estimate.symbol) == symbol}
    return next(iter(markets)) if len(markets) == 1 else None


def match(
    estimates: Iterable[Estimate],
    trades: Iterable[Trade],
    cash_rows: Iterable[CashRow],
    *,
    as_of: date,
) -> list[Line]:
    """Every share and every broker dividend row on exactly one line, in a fixed order.

    Reads nothing but its arguments. ``as_of`` only tells an estimate that is still waited for (``estimated``) from
    one whose broker row is late (``overdue``); it changes no amount.
    """
    estimates = sorted(estimates, key=lambda e: (e.ex_date, _symbol(e.symbol), e.market, e.id))
    trades = list(trades)
    cash_rows = sorted(cash_rows, key=lambda r: (r.day, r.id))
    dividend_type = models.BrokerCashFlowType.DIVIDEND_CASH.value
    dividend_rows = [row for row in cash_rows if row.type == dividend_type]
    named_rows = [row for row in dividend_rows if _symbol(row.symbol)]
    taxes, orphan_taxes = _taxes(named_rows, [row for row in cash_rows if _is_tax_row(row)])

    shares_by_key: dict[tuple[Optional[str], str], dict[date, list[_Share]]] = defaultdict(lambda: defaultdict(list))
    for share in _shares(estimates, trades):
        shares_by_key[(share.broker, _symbol(share.estimate.symbol))][share.estimate.ex_date].append(share)

    # Each broker row goes to the latest ex-date on or before its day, within the window; else it stands alone.
    rows_of: dict[tuple, list[CashRow]] = defaultdict(list)
    alone: list[CashRow] = []
    for row in named_rows:
        key = (row.broker, _symbol(row.symbol))
        earlier = [ex for ex in shares_by_key.get(key, {}) if ex <= row.day]
        if earlier and (row.day - max(earlier)).days <= MATCH_WINDOW_DAYS:
            rows_of[(key, max(earlier))].append(row)
        else:
            alone.append(row)

    lines: list[Line] = []

    def broker_line(row: CashRow, state: str, reason: Optional[str] = None, share: Optional[_Share] = None) -> Line:
        """A broker row counted by itself: its gross less the tax withheld on it, on its own day."""
        tax_rows = taxes.get(row.id, [])
        tax = -sum((tax_row.amount for tax_row in tax_rows), Decimal("0"))
        counted = state != NO_SYMBOL
        symbol = _symbol(row.symbol) or None
        return Line(
            state=state, reason=reason, counted=counted, broker=row.broker, symbol=symbol,
            market=(share.estimate.market if share else _market_of(row.broker, symbol, trades, estimates))
            if symbol else None,
            currency=row.currency, day=row.day, amount=row.amount - tax, fx_rate_to_twd=row.fx_rate_to_twd,
            dividend_id=share.estimate.id if share else None, ex_date=share.estimate.ex_date if share else None,
            cash_flow_id=row.id, paid_date=row.day, gross=row.amount, tax=tax, net=row.amount - tax,
            tax_row_ids=tuple(sorted(tax_row.id for tax_row in tax_rows)),
        )

    def share_line(share: _Share, state: str, reason: Optional[str] = None) -> Line:
        estimate = share.estimate
        return Line(
            state=state, reason=reason, counted=state in (ESTIMATED, OVERDUE), broker=share.broker,
            symbol=_symbol(estimate.symbol), market=estimate.market, currency=estimate.currency,
            day=estimate.count_day, amount=share.amount, fx_rate_to_twd=estimate.fx_rate_to_twd,
            dividend_id=estimate.id, ex_date=estimate.ex_date, estimate=share.amount,
        )

    def waiting(share: _Share) -> str:
        due = share.estimate.payment_date or share.estimate.ex_date + timedelta(days=MATCH_WINDOW_DAYS)
        return OVERDUE if share.broker in PAYING_BROKERS and as_of > due else ESTIMATED

    for key, by_ex_date in shares_by_key.items():
        for ex_date, shares in by_ex_date.items():
            rows = rows_of.get((key, ex_date), [])
            if not rows:
                lines.extend(share_line(share, waiting(share)) for share in shares)
                continue
            if len(shares) > 1:
                # Two estimates of one symbol and day at one broker: no row can be given to either.
                lines.extend(share_line(share, AMBIGUOUS, SEVERAL_CANDIDATES) for share in shares)
                lines.extend(broker_line(row, AMBIGUOUS, SEVERAL_CANDIDATES) for row in rows)
                continue
            share = shares[0]
            name, per_major = _major(share.estimate.currency)
            comparable = [row for row in rows if _major(row.currency)[0] == name]
            passing = [row for row in comparable if _within_tolerance(row.amount, share.gross / per_major)]
            if len(passing) == 1:
                paid = broker_line(passing[0], MATCHED, share=share)
                lines.append(
                    replace(
                        paid,
                        # In the estimate's own token, so a pence holding keeps one currency.
                        currency=share.estimate.currency,
                        amount=paid.amount * per_major,
                        fx_rate_to_twd=paid.fx_rate_to_twd or share.estimate.fx_rate_to_twd,
                        estimate=share.amount,
                    )
                )
                lines.extend(broker_line(row, RECEIVED) for row in rows if row is not passing[0])
                continue
            if passing:
                reason = SEVERAL_CANDIDATES
            else:
                reason = AMOUNT_MISMATCH if comparable else CURRENCY_MISMATCH
            lines.append(share_line(share, AMBIGUOUS, reason))
            for row in rows:
                if passing and row not in passing:
                    lines.append(broker_line(row, RECEIVED))
                else:
                    row_reason = reason if row in comparable else CURRENCY_MISMATCH
                    lines.append(broker_line(row, AMBIGUOUS, row_reason, share=share))

    lines.extend(broker_line(row, RECEIVED) for row in alone)
    lines.extend(broker_line(row, NO_SYMBOL) for row in dividend_rows if not _symbol(row.symbol))
    for tax in orphan_taxes:
        symbol = _symbol(tax.symbol)
        lines.append(
            Line(
                state=TAX_ONLY, reason=None, counted=False, broker=tax.broker, symbol=symbol,
                market=_market_of(tax.broker, symbol, trades, estimates), currency=tax.currency, day=tax.day,
                amount=tax.amount, fx_rate_to_twd=tax.fx_rate_to_twd, cash_flow_id=tax.id, paid_date=tax.day,
                tax=-tax.amount, tax_row_ids=(tax.id,),
            )
        )
    return sorted(
        lines,
        key=lambda line: (
            line.day, line.symbol or "", line.broker or "", line.dividend_id or 0, line.cash_flow_id or 0, line.state
        ),
    )


def _day(value: object) -> date:
    """The calendar day a stored timestamp stands for, read in Taipei time (as the estimate job reads it)."""
    if isinstance(value, datetime):
        return value.astimezone(_TW).date() if value.tzinfo else value.date()
    return value


def load(db: Session) -> tuple[list[Estimate], list[Trade], list[CashRow]]:
    """The stored rows ``match`` works from, as plain values.

    Columns are read, not objects: a row the session already holds would come back with the values it was loaded
    with, and a symbol written by a bulk update in this transaction would not be seen.
    """
    dividend, trade, cash = models.Dividend, models.Transaction, models.BrokerCashFlow
    estimates = []
    for id_, symbol, market, ex_dividend_date, amount, fee, tax, currency, fx_rate, status, receipt_date, payment_date in (
        db.query(
            dividend.id, dividend.symbol, dividend.market, dividend.ex_dividend_date, dividend.amount, dividend.fee,
            dividend.tax, dividend.currency, dividend.fx_rate_to_twd, dividend.receipt_status, dividend.receipt_date,
            dividend.payment_date,
        )
        .filter(dividend.market != "TW")
        .filter(dividend.receipt_status.notin_(["pending", "unresolved"]))
    ):
        ex_date = _day(ex_dividend_date)
        amount = Decimal(amount)
        estimates.append(
            Estimate(
                id=id_, symbol=symbol, market=market, ex_date=ex_date, amount=amount,
                gross=amount + Decimal(fee or 0) + Decimal(tax or 0), currency=(currency or "").strip(),
                fx_rate_to_twd=Decimal(fx_rate) if fx_rate is not None else None,
                count_day=receipt_date if status == "confirmed" and receipt_date else ex_date,
                payment_date=payment_date,
            )
        )
    trades = []
    for broker, symbol, market, trade_date, type_, quantity in db.query(
        trade.broker, trade.symbol, trade.market, trade.trade_date, trade.type, trade.quantity
    ).filter(trade.market != "TW"):
        if type_ not in (models.TransactionType.BUY, models.TransactionType.SELL):
            continue
        signed = Decimal(str(quantity or 0))
        trades.append(
            Trade(
                broker=broker, symbol=symbol, market=market, day=_day(trade_date),
                quantity=-signed if type_ == models.TransactionType.SELL else signed,
            )
        )
    cash_rows = [
        CashRow(
            id=id_, broker=broker, day=day, type=type_, amount=Decimal(amount), currency=(currency or "").strip(),
            fx_rate_to_twd=Decimal(fx_rate) if fx_rate is not None else None, note=note, symbol=symbol,
        )
        for id_, broker, day, type_, amount, currency, fx_rate, note, symbol in db.query(
            cash.id, cash.broker, cash.date, cash.type, cash.amount, cash.currency, cash.fx_rate_to_twd, cash.note,
            cash.symbol,
        ).filter(
            cash.type.in_([models.BrokerCashFlowType.DIVIDEND_CASH.value, models.BrokerCashFlowType.FEE.value])
        )
    ]
    return estimates, trades, cash_rows


def lines(db: Session, *, as_of: date) -> list[Line]:
    """The lines of the ledger as it is stored now."""
    estimates, trades, cash_rows = load(db)
    return match(estimates, trades, cash_rows, as_of=as_of)
