"""Which foreign dividend money counts: the broker's rows where they pair with an estimate, the estimate elsewhere.

``dividends`` holds one estimated row per foreign symbol and ex-date (gross, across every broker); the brokers'
files bring what was paid as ``broker_cash_flows`` rows carrying the symbol. Nothing links the two in the database.
``match`` pairs them every time it is read, from the stored values alone, so the same rows always give the same
pairs whatever order they arrive in and whatever ids they carry. Every reader that counts foreign dividends takes
its figures from here.

Money is counted from one side only: a broker dividend row carrying a symbol always counts, and a share counts as
its estimate only when no broker row could be its payment. The rule, per broker and symbol:

* An estimate is split into one share per broker that held the symbol before the ex-date, by quantity.
* A broker dividend row stands under the latest ex-date on or before its day, if that is at most
  ``MATCH_WINDOW_DAYS`` back. A row without a symbol stands nowhere and is never paired.
* Under one ex-date, exactly one row whose gross is within the tolerance of the share is the match: the line
  counts the broker's gross less the tax withheld on it, on the broker's day. A row outside the tolerance, or
  several inside it: nothing is chosen, the rows count and the share does not.
* A share with no row under its own ex-date counts as its estimate, unless a row that stands elsewhere may be its
  payment (``_may_be_its_payment``): then nothing is chosen either, and the share does not count.
* A broker row with no estimate to stand against counts as received.
* Which rate a line carries, and whether it counts, is decided once, when the line is made. A line that has no
  rate is listed and not counted, by every reader. Whatever depends on a dividend row being counted (the tax
  that stands beside several of them) reads that line, never the row's own rate column.

Each share and each broker row is on exactly one line.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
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
ESTIMATED = "estimated"  # a share no broker row could be the payment of: the estimate counts, before tax
OVERDUE = "overdue"  # the same, and the day a row was due by has passed
RECEIVED = "received_no_estimate"  # a broker row with no estimate: the broker's net counts
AMBIGUOUS = "ambiguous"  # nothing could be chosen: the broker rows count, the share does not
NO_SYMBOL = "no_symbol"  # a broker dividend row without a symbol: paired with nothing, counted nowhere
TAX_ONLY = "tax_without_dividend"  # a withheld-tax row no single dividend row answers for

# Why a line is ambiguous.
SEVERAL_CANDIDATES = "several_candidates"  # more rows (or shares) under one ex-date than can be paired
AMOUNT_MISMATCH = "amount_mismatch"
CURRENCY_MISMATCH = "currency_mismatch"
# A share with no row under its own ex-date, and a row of its broker under a later ex-date that may be its payment.
PAYMENT_AMONG_LATER_ROWS = "payment_may_be_among_later_rows"
# A share no broker is known to have held, and a broker's row of the symbol that may be its payment.
HOLDER_UNKNOWN = "holder_unknown"

# Why a withheld-tax row stands by itself.
NO_DIVIDEND_ROW = "no_dividend_row"  # no dividend row carrying the symbol beside it: counted nowhere
# Several beside it and none singled out: it counts by itself, as soon as one of them counts.
SEVERAL_DIVIDEND_ROWS = "several_dividend_rows"

# Where the rate of a line comes from.
RATE_BROKER = "broker"  # the broker row's own
RATE_ESTIMATE = "estimate"  # the estimate's: a share, or a pair whose broker row has none
RATE_DIVIDEND_ROW = "dividend_row"  # of the counted dividend rows beside it: a tax standing by itself with none
RATE_NONE = "none"  # there is none: the line is listed and not counted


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
    ``rate_source`` says whose ``fx_rate_to_twd`` the line carries; a line with none is never ``counted``.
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
    rate_source: str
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
    broker_currency: Optional[str] = None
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


def _rate(
    currency: Optional[str], own: Optional[Decimal], own_source: str, spare: Optional[Decimal] = None
) -> tuple[Optional[Decimal], str]:
    """The rate a line carries and where it comes from. The one place that says what happens without a rate, and
    the only reader of a stored rate that decides anything: it is asked once for each line, when the line is made.

    The line's own rate when it has one (a TWD amount needs none). ``spare`` is the estimate's rate, offered only
    for a pair: the money is the broker's, the day's rate is missing, and the line says the rate is the
    estimate's. Otherwise there is no rate, and the line is listed but not counted.
    """
    if own is not None or _major(currency)[0] == "TWD":
        return own, own_source
    if spare is not None:
        return spare, RATE_ESTIMATE
    return None, RATE_NONE


def _loose_tax_rate(tax: CashRow, counted_beside: list["Line"]) -> tuple[Optional[Decimal], str]:
    """The rate of a withheld-tax row that stands by itself, given the lines of the dividend rows beside it that
    count. The one place that says so.

    Its own rate when it has one. Without one it takes the rate those lines carry: the highest of them when they
    differ, so that the tax never lowers the total by less than it lowered what was received. With no counted
    line beside it there is nothing to lower, and it has no rate.
    """
    rate, source = _rate(tax.currency, tax.fx_rate_to_twd, RATE_BROKER)
    if source != RATE_NONE or not counted_beside:
        return rate, source
    return max(line.fx_rate_to_twd for line in counted_beside), RATE_DIVIDEND_ROW


def twd(line: Line) -> Decimal:
    """The line's amount in TWD at the rate it carries. A line without a rate is never counted, so no reader that
    adds up counted lines gets here with one; asking for it is an error."""
    name, per_major = _major(line.currency)
    if name == "TWD":
        return line.amount
    if line.fx_rate_to_twd is None:
        raise ValueError(
            f"missing fx_rate_to_twd for a foreign dividend line "
            f"(dividend_id={line.dividend_id!r}, cash_flow_id={line.cash_flow_id!r}, symbol={line.symbol!r})"
        )
    return line.amount / per_major * Decimal(line.fx_rate_to_twd)


def _is_tax_row(row: CashRow) -> bool:
    """A fee carrying a symbol whose description says it is tax. Other fees of a security are left alone."""
    if row.type != models.BrokerCashFlowType.FEE.value or not _symbol(row.symbol):
        return False
    return bool(_TAX_WORD.search(row.note or ""))


def _within_tolerance(gross: Decimal, share: Decimal) -> bool:
    difference = abs(gross - share)
    return difference <= TOLERANCE_ABSOLUTE or difference <= abs(share) * TOLERANCE_RATIO


def _comparable(row: CashRow, share: "_Share") -> bool:
    return _major(row.currency)[0] == _major(share.estimate.currency)[0]


def _fits(row: CashRow, share: "_Share") -> bool:
    """The row's gross is in the share's currency and within the tolerance of the share's gross."""
    return _comparable(row, share) and _within_tolerance(row.amount, share.gross / _major(share.estimate.currency)[1])


def _may_be_its_payment(share: "_Share", row: CashRow, paired_with: Optional["_Share"]) -> bool:
    """Whether ``row`` may be what was paid on ``share``, which has no row under its own ex-date.

    The one place that decides when such a share is not counted as its estimate. The caller hands in only dividend
    rows of the share's symbol (at its broker, if it has one) dated from its ex-date to ``MATCH_WINDOW_DAYS``
    after. Nothing is chosen between rows: the row may be the payment when it is paired with no share, and also
    when it is the one match of another share but is within the tolerance of this one as well, because which of
    the two it paid cannot be told from the stored values.
    """
    return paired_with is None or _fits(row, share)


def _opt(value: object) -> tuple:
    """A sort key for a value that may be missing: missing ones last."""
    return (value is None, value)


def _row_order(row: CashRow) -> tuple:
    """Broker rows by what they say, then by id: two rows alike in every field are the same row to every rule."""
    return (
        row.day, _symbol(row.symbol), row.broker, row.type, row.amount, row.currency, row.note or "",
        _opt(row.fx_rate_to_twd), row.id,
    )


def _estimate_order(estimate: Estimate) -> tuple:
    return (
        estimate.ex_date, _symbol(estimate.symbol), estimate.market, estimate.currency, estimate.amount,
        estimate.gross, _opt(estimate.fx_rate_to_twd), estimate.count_day, _opt(estimate.payment_date), estimate.id,
    )


def _line_order(line: Line) -> tuple:
    """Lines by every value they show, and by ids last: ids order only lines that show the same values."""
    return (
        line.day, line.symbol or "", line.broker or "", _opt(line.ex_date), line.state, line.reason or "",
        line.currency, line.amount, _opt(line.estimate), _opt(line.gross), _opt(line.tax), _opt(line.net),
        _opt(line.paid_date), line.market or "", _opt(line.fx_rate_to_twd), line.rate_source,
        _opt(line.dividend_id), _opt(line.cash_flow_id), line.tax_row_ids,
    )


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


def _taxes(
    dividend_rows: list[CashRow], tax_rows: list[CashRow]
) -> tuple[dict[int, list[CashRow]], list[tuple[CashRow, list[CashRow]]]]:
    """Tax rows by the dividend row they were withheld on, and the ones that stand by themselves, each with the
    dividend rows beside it.

    A tax row stands beside the dividend rows of its broker, symbol, day and currency. One such row: the tax is
    withheld on it. Several: on the one whose description the tax row repeats, if exactly one has it. Otherwise it
    is given to none of them, whatever their ids, and stands by itself.
    """
    by_place: dict[tuple, list[CashRow]] = defaultdict(list)
    for row in dividend_rows:
        by_place[(row.broker, _symbol(row.symbol), row.day, _major(row.currency)[0])].append(row)
    owned: dict[int, list[CashRow]] = defaultdict(list)
    loose: list[tuple[CashRow, list[CashRow]]] = []
    for tax in tax_rows:
        beside = by_place.get((tax.broker, _symbol(tax.symbol), tax.day, _major(tax.currency)[0]), [])
        candidates = beside
        if len(candidates) > 1:
            note = tax.note or ""
            named = note[len(_TAX_NOTE_PREFIX):] if note.upper().startswith(_TAX_NOTE_PREFIX) else None
            candidates = [row for row in candidates if named is not None and (row.note or "") == named]
        if len(candidates) == 1:
            owned[candidates[0].id].append(tax)
        else:
            loose.append((tax, beside))
    return owned, loose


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
    one whose broker row is late (``overdue``); it changes no amount. Ids name the rows on the lines and decide
    nothing: rows are told apart by what they say.
    """
    estimates = sorted(estimates, key=_estimate_order)
    trades = list(trades)
    cash_rows = sorted(cash_rows, key=_row_order)
    dividend_type = models.BrokerCashFlowType.DIVIDEND_CASH.value
    dividend_rows = [row for row in cash_rows if row.type == dividend_type]
    named_rows = [row for row in dividend_rows if _symbol(row.symbol)]
    taxes, loose_taxes = _taxes(named_rows, [row for row in cash_rows if _is_tax_row(row)])

    shares_by_key: dict[tuple[Optional[str], str], dict[date, list[_Share]]] = defaultdict(lambda: defaultdict(list))
    for share in _shares(estimates, trades):
        shares_by_key[(share.broker, _symbol(share.estimate.symbol))][share.estimate.ex_date].append(share)

    # Each broker row stands under the latest ex-date on or before its day, within the window; else it stands alone.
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
    line_of: dict[int, Line] = {}  # the line of each dividend row carrying a symbol, by the row's id

    def row_line(row: CashRow, state: str, reason: Optional[str] = None, share: Optional[_Share] = None) -> Line:
        """The one line of a broker dividend row: its gross less the tax withheld on it, on its own day. The rate
        the row counts at, and whether it counts, are decided here and nowhere else.

        As the one match of a share (``MATCHED``) the line is in the estimate's own token, so a pence holding keeps
        one currency, and a row without a rate counts at the estimate's; the line says so. The tax withheld on
        the row is part of the line and counts at the line's rate: the tax row's own rate is not read.
        """
        pair = state == MATCHED
        tax_rows = taxes.get(row.id, [])
        tax = -sum((tax_row.amount for tax_row in tax_rows), Decimal("0"))
        net = row.amount - tax
        symbol = _symbol(row.symbol) or None
        rate, rate_source = _rate(
            row.currency, row.fx_rate_to_twd, RATE_BROKER, spare=share.estimate.fx_rate_to_twd if pair else None
        )
        line = Line(
            state=state, reason=reason, counted=state != NO_SYMBOL and rate_source != RATE_NONE, broker=row.broker,
            symbol=symbol,
            market=(share.estimate.market if share else _market_of(row.broker, symbol, trades, estimates))
            if symbol else None,
            currency=share.estimate.currency if pair else row.currency, day=row.day,
            amount=net * _major(share.estimate.currency)[1] if pair else net,
            fx_rate_to_twd=rate, rate_source=rate_source,
            dividend_id=share.estimate.id if share else None, ex_date=share.estimate.ex_date if share else None,
            estimate=share.amount if pair else None,
            cash_flow_id=row.id, paid_date=row.day, gross=row.amount, tax=tax, net=net,
            broker_currency=row.currency,
            tax_row_ids=tuple(sorted(tax_row.id for tax_row in tax_rows)),
        )
        line_of[row.id] = line
        return line

    def share_line(share: _Share, state: str, reason: Optional[str] = None) -> Line:
        estimate = share.estimate
        rate, rate_source = _rate(estimate.currency, estimate.fx_rate_to_twd, RATE_ESTIMATE)
        return Line(
            state=state, reason=reason, counted=state in (ESTIMATED, OVERDUE) and rate_source != RATE_NONE,
            broker=share.broker, symbol=_symbol(estimate.symbol), market=estimate.market,
            currency=estimate.currency, day=estimate.count_day, amount=share.amount, fx_rate_to_twd=rate,
            rate_source=rate_source, dividend_id=estimate.id, ex_date=estimate.ex_date, estimate=share.amount,
        )

    def waiting(share: _Share) -> str:
        due = share.estimate.payment_date or share.estimate.ex_date + timedelta(days=MATCH_WINDOW_DAYS)
        return OVERDUE if share.broker in PAYING_BROKERS and as_of > due else ESTIMATED

    paired: dict[int, _Share] = {}  # the share a row is the one match of, by the row's id
    without_rows: list[_Share] = []  # shares with no row under their own ex-date
    for key, by_ex_date in shares_by_key.items():
        for ex_date, shares in by_ex_date.items():
            rows = rows_of.get((key, ex_date), [])
            if not rows:
                without_rows.extend(shares)
                continue
            if len(shares) > 1:
                # Two estimates of one symbol and day at one broker: no row can be given to either.
                lines.extend(share_line(share, AMBIGUOUS, SEVERAL_CANDIDATES) for share in shares)
                lines.extend(row_line(row, AMBIGUOUS, SEVERAL_CANDIDATES) for row in rows)
                continue
            share = shares[0]
            comparable = [row for row in rows if _comparable(row, share)]
            passing = [row for row in comparable if _fits(row, share)]
            if len(passing) == 1:
                paired[passing[0].id] = share
                lines.append(row_line(passing[0], MATCHED, share=share))
                lines.extend(row_line(row, RECEIVED) for row in rows if row is not passing[0])
                continue
            if passing:
                reason = SEVERAL_CANDIDATES
            else:
                reason = AMOUNT_MISMATCH if comparable else CURRENCY_MISMATCH
            lines.append(share_line(share, AMBIGUOUS, reason))
            for row in rows:
                if passing and row not in passing:
                    lines.append(row_line(row, RECEIVED))
                else:
                    row_reason = reason if row in comparable else CURRENCY_MISMATCH
                    lines.append(row_line(row, AMBIGUOUS, row_reason, share=share))

    # A share with no row of its own counts as its estimate only when no row that stands elsewhere may be its
    # payment. The rows count whatever is decided here.
    rows_by_symbol: dict[str, list[CashRow]] = defaultdict(list)
    for row in named_rows:
        rows_by_symbol[_symbol(row.symbol)].append(row)
    for share in without_rows:
        first = share.estimate.ex_date
        last = first + timedelta(days=MATCH_WINDOW_DAYS)
        unsettled = any(
            _may_be_its_payment(share, row, paired.get(row.id))
            for row in rows_by_symbol.get(_symbol(share.estimate.symbol), [])
            if (share.broker is None or row.broker == share.broker) and first <= row.day <= last
        )
        if not unsettled:
            lines.append(share_line(share, waiting(share)))
        elif share.broker is None:
            lines.append(share_line(share, AMBIGUOUS, HOLDER_UNKNOWN))
        else:
            lines.append(share_line(share, AMBIGUOUS, PAYMENT_AMONG_LATER_ROWS))

    lines.extend(row_line(row, RECEIVED) for row in alone)
    lines.extend(row_line(row, NO_SYMBOL) for row in dividend_rows if not _symbol(row.symbol))
    for tax, beside in loose_taxes:
        # Withheld on one of the dividend rows beside it, and nothing says which. It counts as soon as one of them
        # counts: left out, the total would hold a gross whose tax was never taken off. Whether they count is
        # read from their lines, where it was decided. With no dividend row beside it, or none that counts, the
        # money it was withheld on is not counted from the broker's side, and neither is the tax.
        symbol = _symbol(tax.symbol)
        counted_beside = [line_of[row.id] for row in beside if line_of[row.id].counted]
        rate, rate_source = _loose_tax_rate(tax, counted_beside)
        lines.append(
            Line(
                state=TAX_ONLY, reason=SEVERAL_DIVIDEND_ROWS if beside else NO_DIVIDEND_ROW,
                counted=bool(counted_beside), broker=tax.broker, symbol=symbol,
                market=_market_of(tax.broker, symbol, trades, estimates), currency=tax.currency, day=tax.day,
                amount=tax.amount, fx_rate_to_twd=rate, rate_source=rate_source, cash_flow_id=tax.id,
                paid_date=tax.day, tax=-tax.amount, broker_currency=tax.currency, tax_row_ids=(tax.id,),
            )
        )
    return sorted(lines, key=_line_order)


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


def counted_until(db: Session, day: date) -> list[Line]:
    """The lines a total of ``day`` adds up: counted, and dated on or before that day."""
    return [line for line in lines(db, as_of=day) if line.counted and line.day <= day]
