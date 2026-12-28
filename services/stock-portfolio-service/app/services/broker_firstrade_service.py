from __future__ import annotations

import csv
import io
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date as date_type, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import structlog

from ..models import portfolio as models
from .cash_flow_service import cash_flow_fingerprint, cash_flow_symbol
from sqlalchemy.orm import Session

from .import_service import (
    PARSE_ERROR,
    TAX_REFUND,
    TAX_UNREADABLE,
    UNSUPPORTED_ROW,
    WITHHELD_NOTE_PREFIX,
    ParseError,
    ParseResult,
    ParsedRow,
    TaxRefundRow,
    TaxUnreadable,
    UnsupportedRow,
    _as_stored,
    _broker_transaction_fingerprint,
    _row_content_key,
    _trade_content_key,
)

log = structlog.get_logger(__name__)

# Order-ticket suffixes Firstrade appends to the security description
# ("***CAMECO CORP UNSOLICITED EXEC TIME: ... S/D: 10/27/2026").
_NAME_NOISE = re.compile(
    r"\s+(?:UNSOLICITED|PRODUCT DESCRIPTION UNDER SEPARATE COVER|EXEC TIME:|S/D:).*$",
    re.IGNORECASE,
)
# Cash ↔ margin sub-account sweeps: each pair nets to zero inside the broker.
_INTERNAL_TRANSFERS = {"XFER CASH TO MARGIN", "XFER MARGIN TO CASH"}
_WIRE_REBATE_PREFIX = "REBATE FOR WIRE"
_CENT = Decimal("0.01")  # transactions.fee is Numeric(12, 2)
# A dividend's 金額 is the amount before tax. What was withheld is in the description only
# ("... NON-RES TAX WITHHELD $1.23000"); the file has no row for it.
_TAX_WITHHELD = re.compile(r"NON-RES TAX WITHHELD\s*\$\s*(\S+)", re.IGNORECASE)
_TAX_AMOUNT = re.compile(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")  # the whole token, or it is not read at all
# The words by which a description is taken to speak of tax. The lists are the whole rule: wording outside them is
# not recognised, and a row with it is booked by its category.
_TAX_WORDS = re.compile(r"\bTAX(?:ES)?\b|WITHH[EO]LD|W/H|NON-RES|\bNRA\b|\bIRS\b|\b1042|FATCA", re.IGNORECASE)
_TAKEN_WORDS = re.compile(r"WITHH[EO]LD|W/H|NON-RES|\bNRA\b|DEDUCT", re.IGNORECASE)
_GIVEN_BACK_STEMS = "REFUND|REVERS|RECLAIM|ADJ|CORRECT|REBATE|RETURN|REIMBURS"
_GIVEN_BACK_WORDS = re.compile(rf"\b(?:{_GIVEN_BACK_STEMS})\w*", re.IGNORECASE)
_DIVIDEND_WORD = re.compile(r"\bDIV(?:IDENDS?)?\b", re.IGNORECASE)
# A fully-paid-lending rebate comes in the interest category. Like a dividend its 金額 is the amount before tax, and
# what was withheld is in the description only, in a form of its own with the due date and a rate before the amount
# ("FULLYPAID LENDING REBATE <month> REBATE NON-RES TAX WITHHELD DUE 12/31/2035 0.000 $0.01000").
# REBATE is a word of ``_GIVEN_BACK_WORDS``, and a rebate's description has it twice of its own: in the name, and
# once more, as a word by itself, after the month.
_LENDING_NAME = re.compile(r"FULLYPAID\s+LENDING\s+REBATE(?=\s|$)", re.IGNORECASE)
_OWN_REBATE = re.compile(r"(?<!\S)REBATE(?!\S)", re.IGNORECASE)
# Something given back or corrected, wherever the letters stand: by themselves or glued to letters, digits or an
# underscore ("Feb_REFUND", "CORRECTION2026").
_GIVEN_BACK_ANYWHERE = re.compile(_GIVEN_BACK_STEMS, re.IGNORECASE)
_MONTH_NAMES = (
    "JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST", "SEPTEMBER", "OCTOBER", "NOVEMBER",
    "DECEMBER",
)
# A month as the description names it: the English name, its first three letters, or SEPT.
_MONTH_WORDS = sorted({word for name in _MONTH_NAMES for word in (name, name[:3])} | {"SEPT"}, key=len, reverse=True)
# The whole description of a rebate that states withheld tax, from its first character to its last. Every part has
# its own spelling and nothing else stands anywhere: the name, a month with a four-digit year, REBATE NON-RES TAX
# WITHHELD DUE, a date mm/dd/yyyy, a rate (digits, at most one point among them), a dollar sign and one plain number.
# Between the parts stand spaces and tabs only, one or more. Letters and digits are the ASCII ones; the case of the
# letters states nothing.
_LENDING_TAXED = re.compile(
    r"[ \t]+".join((
        "FULLYPAID", "LENDING", "REBATE", rf"(?:{'|'.join(_MONTH_WORDS)})\d{{4}}", "REBATE", "NON-RES", "TAX", "WITHHELD",
        "DUE", r"(?P<month>\d{2})/(?P<day>\d{2})/(?P<year>\d{4})", r"\d+(?:\.\d+)?",
        rf"\$[ \t]*(?P<tax>{_TAX_AMOUNT.pattern})",
    )),
    re.IGNORECASE | re.ASCII,
)
# On the interest row of a rebate whose stated tax is nothing as stored: the amount as the description states it.
ZERO_TAX_KEY = "tax_rounds_to_zero"
_ERROR_CODES = ((UnsupportedRow, UNSUPPORTED_ROW), (TaxRefundRow, TAX_REFUND), (TaxUnreadable, TAX_UNREADABLE))


def _decimal(value: str) -> Decimal:
    return Decimal((value or "0").replace(",", "").strip() or "0")


def _trade_date(value: str) -> datetime:
    return datetime.strptime(value.strip(), "%Y/%m/%d").replace(tzinfo=timezone.utc)


def _clean_name(description: str | None) -> str | None:
    if not description:
        return None
    return _NAME_NOISE.sub("", description.lstrip("*")).strip() or None


def _is_clean(description: str | None) -> bool:
    return bool(description) and _clean_name(description) == description


def _sell_fee(quantity: Decimal, price: Decimal, proceeds: Decimal) -> Decimal:
    """SEC fee + FINRA TAF: a sell's 金額 is already net of them (#228).

    A gap under one cent is notional rounding, not a charge, and is left out.
    Buys carry no such fee; their gap is that rounding only.
    """
    fee = (quantity * price - proceeds).quantize(_CENT, rounding=ROUND_HALF_UP)
    return fee if fee >= _CENT else Decimal("0")


def _withheld_tax(note: str | None, amount: Decimal) -> Decimal | None:
    """The tax withheld from a dividend, as its description states it; ``None`` when it states none.

    One statement is read: ``NON-RES TAX WITHHELD $x``, once, x being one whole plain number. Raises
    ``TaxUnreadable`` when the description holds anything else that may state an amount taken: a word of
    ``_TAKEN_WORDS`` or a dollar sign outside that statement, an x that is not wholly a number, is nothing as
    stored, or does not fit the dividend. The amount is never guessed.
    """
    text = note or ""
    stated = _TAX_WITHHELD.findall(text)
    rest = _TAX_WITHHELD.sub(" ", text)
    if _TAKEN_WORDS.search(rest) or "$" in rest or len(stated) > 1:
        raise TaxUnreadable("the description mentions an amount or a tax that cannot be read")
    if not stated:
        return None
    if not _TAX_AMOUNT.fullmatch(stated[0]):
        raise TaxUnreadable("the description mentions an amount or a tax that cannot be read")
    exact = Decimal(stated[0].replace(",", ""))
    if exact == 0:
        return None
    tax = _as_stored(exact)
    if tax == 0 or amount <= 0 or tax >= amount:
        raise TaxUnreadable("the withheld tax in the description does not fit the dividend")
    return tax


def _is_lending_rebate(action: str, note: str | None) -> bool:
    """A fully-paid-lending rebate: the interest category, a description that starts with its name, and nothing of
    something given back or corrected besides the name and one more REBATE that is a word by itself.

    A line with such wording, glued to other characters or not, is not this rule's: it gets what it got before
    lending rebates were read, a refusal as ``tax_refund`` when it speaks of tax (``_is_tax_row``), its category
    otherwise.
    """
    text = note or ""
    name = _LENDING_NAME.match(text) if action == "利息收入" else None
    if name is None:
        return False
    return not _GIVEN_BACK_ANYWHERE.search(_OWN_REBATE.sub(" ", text[name.end():], count=1))


def _speaks_of_tax_or_an_amount(text: str) -> bool:
    return bool(_TAX_WORDS.search(text) or _TAKEN_WORDS.search(text) or "$" in text)


def _lending_form(text: str) -> re.Match | None:
    """The description as the one form that states withheld tax, or ``None``: every character of it is a part of
    ``_LENDING_TAXED``, and the due date is a day of the calendar."""
    form = _LENDING_TAXED.fullmatch(text)
    if form is None:
        return None
    try:
        date_type(int(form["year"]), int(form["month"]), int(form["day"]))
    except ValueError:
        return None
    return form


def _lending_tax(note: str | None, amount: Decimal) -> tuple[Decimal | None, str | None]:
    """(tax, stated): the tax withheld from a lending rebate and the amount as its description states it. Both are
    ``None`` when it states none. The tax alone is ``None`` when the stated amount is nothing as stored: the
    interest is booked without a tax row, and the check of the file says so (``ZERO_TAX_KEY``).

    Tax is read only from a description that is, as a whole, the one form (``_lending_form``). Raises
    ``TaxUnreadable`` for any other description that speaks of tax or carries a dollar sign, and for a tax, zero
    included, that does not fit the rebate: the rebate is above zero as stored and the tax below it. The amount is
    never guessed.
    """
    text = note or ""
    form = _lending_form(text)
    if form is None:
        if _speaks_of_tax_or_an_amount(text):
            raise TaxUnreadable("the description mentions an amount or a tax that cannot be read")
        return None, None
    token = form["tax"]
    # The rebate is looked at before the tax: a rebate of nothing, or one taken back, has no tax withheld from it,
    # whatever amount is stated.
    rebate = _as_stored(amount)
    tax = _as_stored(Decimal(token.replace(",", "")))
    if rebate <= 0 or tax >= rebate:
        raise TaxUnreadable("the withheld tax in the description does not fit the rebate")
    if tax == 0:
        return None, token
    return tax, token


def _is_tax_row(action: str, text: str) -> bool:
    """A cash row about tax that is not a dividend with its tax: tax in another category, tax given back or
    corrected, or a row in the dividend category that speaks of tax and not of a dividend."""
    if not _TAX_WORDS.search(text):
        return False
    return action != "股息" or bool(_GIVEN_BACK_WORDS.search(text)) or not _DIVIDEND_WORD.search(text)


def _cash_flow_type(action: str, note: str | None, amount: Decimal) -> tuple[str, Decimal] | None:
    """(type, signed amount) for a cash row, ``None`` for an internal transfer.

    Outflows are stored negative because ``list_balances`` sums amounts as-is
    (same convention as ``routers.cash_flows._normalize_outflow_sign``).
    Raises ``UnsupportedRow`` for a row we do not know how to book, ``TaxRefundRow`` for one that gives
    withheld tax back or corrects it.
    """
    text = note or ""
    if _is_lending_rebate(action, note):
        # The amount before tax, as an import before the tax rule booked it. The withheld tax is a row of its own,
        # see ``_lending_tax``.
        return models.BrokerCashFlowType.INTEREST.value, amount
    # Never booked as the deposit, interest or dividend its category would make of it.
    if _is_tax_row(action, text):
        raise TaxRefundRow("a tax refund, correction or other tax row is not booked automatically; enter it by hand")
    if action == "存款":
        return models.BrokerCashFlowType.DEPOSIT.value, abs(amount)
    if action == "提款":
        return models.BrokerCashFlowType.WITHDRAWAL.value, -abs(amount)
    if action == "利息收入":
        return models.BrokerCashFlowType.INTEREST.value, amount
    if action == "股息":
        # The amount before tax. The withheld tax is a row of its own, see ``_withheld_tax``.
        return models.BrokerCashFlowType.DIVIDEND_CASH.value, amount
    upper_note = (note or "").upper()
    if action == "其他" and upper_note in _INTERNAL_TRANSFERS:
        return None
    if action == "其他" and upper_note.startswith(_WIRE_REBATE_PREFIX):
        # Firstrade refunds the incoming-wire fee; book it as money in.
        return models.BrokerCashFlowType.DEPOSIT.value, abs(amount)
    raise UnsupportedRow(f"unsupported Firstrade row: {action} {note or ''}".strip())


def _place(likes: Counter, taken: set, day, type_: str, amount: Decimal, note: str | None) -> str:
    """What the fingerprint of a dividend or tax row carries from the second row of one day alike in amount and
    description. A day is in a file whole or not at all, so the place is the same in every file.

    Rows of a file alike in the amount as written never get the same fingerprint: a description that itself ends
    like a place moves on to the next free one. Two rows whose amounts differ only past the fourth decimal each
    take the first place and share one (the ledger stores four decimals); the symbol fill names no row for them.
    """
    likes[(day, type_, amount, note)] += 1
    place = likes[(day, type_, amount, note)]
    while True:
        suffix = f" #{place}" if place > 1 else ""
        key = (day, type_, amount, f"{note or ''}{suffix}")
        if key not in taken:
            taken.add(key)
            return suffix
        place += 1


def _cash_row(
    row_index: int, day, cash_flow_type: str, amount: Decimal, note: str | None, fingerprint_suffix: str = "",
    *, withholding: bool = False, symbol: str | None = None,
) -> ParsedRow:
    payload = {
        "_kind": "cash_flow",
        "broker": models.Broker.FIRSTRADE.value,
        "date": day,
        "cash_flow_type": cash_flow_type,
        "amount": amount,
        "currency": "USD",
        "note": note,
    }
    if withholding:
        payload["withholding"] = True
    if symbol:
        # Stored with the row and left out of the fingerprint below: a row an earlier import wrote without it is
        # still this row.
        payload["symbol"] = symbol
    fingerprint = cash_flow_fingerprint(
        broker=models.Broker.FIRSTRADE.value,
        date_=day,
        type_=cash_flow_type,
        amount=amount,
        currency="USD",
        note=f"{note or ''}{fingerprint_suffix}" or None,
    )
    return ParsedRow(row_index=row_index, fingerprint=fingerprint, payload=payload)


def parse(raw_bytes: bytes) -> ParseResult:
    stream = io.StringIO(raw_bytes.decode("utf-8-sig"))
    reader = csv.DictReader(stream)
    rows: list[ParsedRow] = []
    errors: list[ParseError] = []
    clean_names: dict[str, str] = {}
    stripped_names: dict[str, str] = {}
    occurrences: Counter[tuple] = Counter()
    likes: Counter[tuple] = Counter()
    taken: set[tuple] = set()
    rebates: set[str] = set()
    for row_index, raw in enumerate(reader, start=1):
        date_only = None
        try:
            action = (raw.get("交易類別") or "").strip()
            date_value = _trade_date((raw.get("日期") or "").strip())
            date_only = date_value.date()
            amount = _decimal(raw.get("金額") or "0")
            note = (raw.get("說明") or "").strip() or None
            if action in {"買進", "賣出"}:
                symbol = (raw.get("代號") or "").strip().upper()
                # Rounded to 4 decimals on purpose (even though transactions.quantity is wider), so
                # the ordinal below, the fingerprint and content keys keep matching (0.47445 -> 0.4745).
                quantity = _as_stored(abs(_decimal(raw.get("數量") or "0")))
                price = _as_stored(_decimal(raw.get("價格") or "0"))
                # What the ledger's own checks refuse is an error here, so that a dry run says so. The message
                # names the reason and nothing of the row.
                if not symbol:
                    raise ValueError("the row has no symbol")
                if quantity <= 0:
                    raise ValueError("the quantity is not greater than 0")
                if price < 0:
                    raise ValueError("the price is negative")
                type_ = "BUY" if action == "買進" else "SELL"
                fee = _sell_fee(quantity, price, amount) if type_ == "SELL" else Decimal("0")
                if _is_clean(note):
                    clean_names.setdefault(symbol, note)
                elif _clean_name(note):
                    stripped_names.setdefault(symbol, _clean_name(note))
                # The description is left out of the fingerprint: the same fill
                # arrives with different wording (manual entry vs CSV ticket text).
                # Identical fills in one file stay distinct via their ordinal.
                occurrences[(symbol, type_, quantity, price, date_only)] += 1
                ordinal = occurrences[(symbol, type_, quantity, price, date_only)]
                fingerprint_note = f"#{ordinal}" if ordinal > 1 else None
                fingerprint = _broker_transaction_fingerprint(
                    broker=models.Broker.FIRSTRADE.value,
                    symbol=symbol,
                    market="US",
                    type_=type_,
                    quantity=quantity,
                    price=price,
                    trade_date=date_value,
                    fee=fee,
                    tax=Decimal("0"),
                    currency="USD",
                    note=fingerprint_note,
                )
                rows.append(
                    ParsedRow(
                        row_index=row_index,
                        fingerprint=fingerprint,
                        payload={
                            "_kind": "transaction",
                            "broker": models.Broker.FIRSTRADE.value,
                            "symbol": symbol,
                            "market": "US",
                            "name": _clean_name(note),
                            "fingerprint_note": fingerprint_note,
                            "type": type_,
                            "position_side": models.PositionSide.LONG.value,
                            "quantity": quantity,
                            "price": price,
                            "currency": "USD",
                            "trade_date": date_value,
                            "fee": fee,
                            "tax": Decimal("0"),
                        },
                    )
                )
                continue
            mapped = _cash_flow_type(action, note, amount)
            if mapped is None:
                log.debug("broker.firstrade.skip", row_index=row_index)
                continue
            cash_flow_type, amount = mapped
            is_dividend = cash_flow_type == models.BrokerCashFlowType.DIVIDEND_CASH.value
            is_rebate = _is_lending_rebate(action, note)
            tax, stated_tax = None, None
            if is_dividend:
                tax = _withheld_tax(note, amount)
            elif is_rebate:
                tax, stated_tax = _lending_tax(note, amount)
            # The file names the security of a dividend in 代號. Only that is taken: the description is not read for
            # a name, and a row without a usable symbol is booked without one. A lending rebate is paid for the
            # account, not for one security, and its line has no 代號; whatever stands there is not taken.
            symbol = cash_flow_symbol(raw.get("代號")) if is_dividend else None
            # Two dividends of one day with the same amount and description are two payments. From the second on
            # the fingerprint carries its place among them (``_place``), as for identical fills; the first keeps
            # the fingerprint it always had. Other cash rows are fingerprinted as before.
            paid = _cash_row(
                row_index, date_only, cash_flow_type, amount, note,
                _place(likes, taken, date_only, cash_flow_type, amount, note) if is_dividend else "",
                symbol=symbol,
            )
            rows.append(paid)
            if is_rebate and tax is None and stated_tax is not None:
                paid.payload[ZERO_TAX_KEY] = stated_tax
            if is_rebate:
                # A rebate keeps the fingerprint interest rows always had, without a place: a second line alike in
                # everything is the same row to the ledger, and so brings no second tax row either.
                if paid.fingerprint in rebates:
                    tax = None
                rebates.add(paid.fingerprint)
            if tax is not None:
                # The withheld tax: money out on the day of the dividend or lending rebate, tied to it by the
                # description it repeats. Its fingerprint is its own, so a file whose dividend or rebate the ledger
                # already has still brings it. Its place is counted among the tax rows alike, not taken from the
                # row it belongs to: two dividends of different amounts can state the same tax under the same
                # description.
                tax_note = f"{WITHHELD_NOTE_PREFIX}{note}"
                rows.append(
                    _cash_row(
                        row_index, date_only, models.BrokerCashFlowType.FEE.value, -tax, tax_note,
                        _place(likes, taken, date_only, models.BrokerCashFlowType.FEE.value, -tax, tax_note),
                        withholding=True, symbol=symbol,
                    )
                )
        except (ValueError, InvalidOperation) as exc:
            code = next((code for kind, code in _ERROR_CODES if isinstance(exc, kind)), PARSE_ERROR)
            errors.append(ParseError(row_index=row_index, message=str(exc), code=code, day=date_only))
    # One name per symbol: a plain description elsewhere in the file beats a
    # stripped ticket line (newest first, the export's order), so holdings do
    # not flip between spellings.
    names = {**stripped_names, **clean_names}
    for row in rows:
        payload = row.payload
        if payload["_kind"] == "transaction" and payload["symbol"] in names:
            payload["name"] = names[payload["symbol"]]
    return ParseResult(rows=rows, errors=errors)


@dataclass(frozen=True)
class SellFeeUpdate:
    transaction_id: int
    symbol: str
    trade_date: datetime
    fee: Decimal


def backfill_sell_fees(
    db: Session, parsed_files: list[ParseResult], *, apply: bool
) -> list[SellFeeUpdate]:
    """Give stored Firstrade sells booked with ``fee=0`` the fee their CSV row implies (#228).

    A re-import cannot do this: content matching treats those sells as duplicates.
    All files share one pool, so each CSV sell pairs with one stored sell of the
    same content key (oldest id first) across the whole run. A row whose
    fingerprint an earlier file already had is the same fill from an overlapping
    export and is skipped. Only a stored fee of 0 is changed, so a second run
    changes nothing.
    """
    stored: dict[tuple, list[models.Transaction]] = defaultdict(list)
    for tx in (
        db.query(models.Transaction)
        .filter(models.Transaction.broker == models.Broker.FIRSTRADE.value)
        .filter(models.Transaction.type == models.TransactionType.SELL)
        .filter(models.Transaction.adjustment_kind.is_(None))  # an adjustment is no trade
        .order_by(models.Transaction.id)
    ):
        stored[
            _trade_content_key(tx.broker, tx.symbol, tx.type, tx.quantity, tx.price, tx.trade_date)
        ].append(tx)
    updates: list[SellFeeUpdate] = []
    seen: set[str] = set()
    for parsed in parsed_files:
        fingerprints: set[str] = set()
        for row in parsed.rows:
            payload = row.payload
            if payload["_kind"] != "transaction" or payload["type"] != "SELL":
                continue
            if row.fingerprint in seen:
                continue
            fingerprints.add(row.fingerprint)
            candidates = stored.get(_row_content_key(payload))
            if not candidates:
                continue
            tx = candidates.pop(0)
            if payload["fee"] <= 0 or Decimal(tx.fee or 0) != 0:
                continue
            updates.append(
                SellFeeUpdate(transaction_id=tx.id, symbol=tx.symbol, trade_date=tx.trade_date, fee=payload["fee"])
            )
            if apply:
                tx.fee = payload["fee"]
        seen |= fingerprints
    if apply:
        db.commit()
    return updates
