from __future__ import annotations

import csv
import io
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import structlog

from ..models import portfolio as models
from .cash_flow_service import cash_flow_fingerprint
from sqlalchemy.orm import Session

from .import_service import (
    PARSE_ERROR,
    TAX_REFUND,
    TAX_UNREADABLE,
    UNSUPPORTED_ROW,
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
_TAX_WITHHELD = re.compile(r"NON-RES TAX WITHHELD\s*\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)", re.IGNORECASE)
_TAX_WITHHOLDING_WORDS = re.compile(r"WITHH[EO]LD|NON-RES TAX|\bNRA\b", re.IGNORECASE)
_TAX_WORD = re.compile(r"\bTAX\b", re.IGNORECASE)
_GIVEN_BACK_WORDS = re.compile(
    r"\b(?:REFUND|REFUNDED|REVERSAL|REVERSED|REVERSE|RECLAIM|RECLAIMED|ADJ|ADJUSTMENT|ADJUSTED)\b", re.IGNORECASE
)
WITHHELD_NOTE_PREFIX = "TAX WITHHELD ON: "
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

    Raises ``TaxUnreadable`` when the description speaks of withholding and gives no amount that fits the dividend.
    """
    text = note or ""
    stated = _TAX_WITHHELD.search(text)
    if stated is None:
        if _TAX_WITHHOLDING_WORDS.search(text):
            raise TaxUnreadable("the description mentions withheld tax but its amount cannot be read")
        return None
    tax = _as_stored(Decimal(stated.group(1).replace(",", "")))
    if tax == 0:
        return None
    if amount <= 0 or tax >= amount:
        raise TaxUnreadable("the withheld tax in the description does not fit the dividend")
    return tax


def _cash_flow_type(action: str, note: str | None, amount: Decimal) -> tuple[str, Decimal] | None:
    """(type, signed amount) for a cash row, ``None`` for an internal transfer.

    Outflows are stored negative because ``list_balances`` sums amounts as-is
    (same convention as ``routers.cash_flows._normalize_outflow_sign``).
    Raises ``UnsupportedRow`` for a row we do not know how to book, ``TaxRefundRow`` for one that gives
    withheld tax back or corrects it.
    """
    text = note or ""
    if (_TAX_WORD.search(text) or _TAX_WITHHOLDING_WORDS.search(text)) and _GIVEN_BACK_WORDS.search(text):
        raise TaxRefundRow("a tax refund or correction is not booked automatically; enter it by hand")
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


def _cash_row(
    row_index: int, day, cash_flow_type: str, amount: Decimal, note: str | None, fingerprint_suffix: str = "",
    *, withholding: bool = False,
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
    dividends: Counter[tuple] = Counter()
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
            tax = _withheld_tax(note, amount) if is_dividend else None
            # Two dividends of one day with the same amount and description are two payments. From the second on
            # the fingerprint carries its place among them, as for identical fills; the first keeps the
            # fingerprint it always had. Other cash rows are fingerprinted as before.
            suffix = ""
            if is_dividend:
                dividends[(date_only, amount, note)] += 1
                ordinal = dividends[(date_only, amount, note)]
                suffix = f" #{ordinal}" if ordinal > 1 else ""
            rows.append(_cash_row(row_index, date_only, cash_flow_type, amount, note, suffix))
            if tax is not None:
                # The withheld tax: money out on the dividend's day, tied to it by the description it repeats.
                # Its fingerprint is its own, so a file whose dividend the ledger already has still brings it.
                rows.append(
                    _cash_row(
                        row_index, date_only, models.BrokerCashFlowType.FEE.value, -tax,
                        f"{WITHHELD_NOTE_PREFIX}{note}", suffix, withholding=True,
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
