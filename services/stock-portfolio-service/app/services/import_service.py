"""CSV importers for transactions + dividends.

Mirrors stonk's importer pattern (apps/api/src/finapp/importers/manual_csv.py)
but maps to home-hub's flat transactions / dividends schema instead of the
unified-ledger StagedEntry model. Idempotency comes from a SHA256 fingerprint
over the canonical row, stored in ``transactions.import_fingerprint`` /
``dividends.import_fingerprint`` (UNIQUE) — re-uploading the same CSV is a
no-op.

CSV schemas:

- transactions.csv: ``symbol,type,quantity,price,trade_date,fee,tax,name``
- dividends.csv:    ``symbol,amount,ex_dividend_date,received_date``

Datetime columns accept any ISO 8601 string; naive values are interpreted as
UTC. Empty optional cells become NULL (``name``, ``received_date``) or zero
(``fee``, ``tax``).
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from collections import Counter, defaultdict
from datetime import date as date_type, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from hashlib import sha256
from typing import Literal

import structlog
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models.fx_rate import FXRate
from ..models.cash_transaction import CashTxnSource
from ..models import portfolio as models
from ..schemas.portfolio import normalize_currency
from .cash_flow_service import CashFlowRow, write_cash_flows
from . import cash_account_service
from . import portfolio_service as svc
from .per_date_verify import OverrideValidation

log = structlog.get_logger(__name__)

TRANSACTION_FIELDS = (
    "symbol",
    "type",
    "quantity",
    "price",
    "trade_date",
    "fee",
    "tax",
    "name",
)
DIVIDEND_FIELDS = ("symbol", "amount", "ex_dividend_date", "received_date")
SOURCE_TRANSACTIONS = "manual-csv-v1:transactions"
SOURCE_DIVIDENDS = "manual-csv-v1:dividends"
SOURCE_BROKER_TRANSACTIONS = "broker-csv-v1:transactions"

# Traditional Chinese column-name synonyms → canonical English keys.
# Lets a Taiwan-localised CSV ship "代號,類別,股數,..." instead of the
# canonical English headers.
#
# `order_id` is intentionally NOT in TRANSACTION_FIELDS — it's an optional
# extension column folded into the fingerprint hash when present. Keeping it
# out of TRANSACTION_FIELDS preserves: (a) byte-for-byte hash compatibility
# with pre-feature CSVs that have no order_id column, and (b) the no-header
# CSV mode (which auto-prepends TRANSACTION_FIELDS as the canonical header).
TRANSACTION_HEADER_SYNONYMS = {
    "代號": "symbol", "代碼": "symbol", "股票代號": "symbol",
    "類別": "type", "買賣別": "type", "交易類別": "type",
    "股數": "quantity", "數量": "quantity",
    "價格": "price", "成交價": "price", "單價": "price",
    "交易日期": "trade_date", "日期": "trade_date", "成交日": "trade_date",
    "手續費": "fee",
    "稅金": "tax", "證交稅": "tax",
    "名稱": "name", "股票名稱": "name",
    "order_id": "order_id",
    "委託書號": "order_id", "訂單編號": "order_id", "委託編號": "order_id",
}
DIVIDEND_HEADER_SYNONYMS = {
    "代號": "symbol", "代碼": "symbol", "股票代號": "symbol",
    "金額": "amount", "股利金額": "amount",
    "除息日": "ex_dividend_date", "除息日期": "ex_dividend_date",
    "入帳日": "received_date", "入帳日期": "received_date",
}

# Type column value synonyms (e.g. "買進" → "BUY").
TYPE_VALUE_SYNONYMS = {
    "買進": "BUY", "買": "BUY", "現買": "BUY",
    "賣出": "SELL", "賣": "SELL", "現賣": "SELL",
}


RowStatus = Literal[
    "new", "duplicate", "rehash", "covered", "unresolved", "error", "held", "flagged", "unsupported"
]


@dataclass
class ParsedRow:
    row_index: int  # 1-based, for human-readable error messages
    fingerprint: str
    payload: dict
    # Set by the dry-run / commit paths (response-only, never persisted):
    # ``new`` = inserted (or would be), ``duplicate`` = fingerprint already
    # stored or seen earlier in the batch, ``rehash`` = Cathay only: an
    # existing trade re-fingerprinted in place (fingerprint, side, day-trade
    # marker, cash legs refreshed; nothing inserted), ``covered`` = Cathay
    # only: the date is owned by an accepted 國泰 daily statement whose lines
    # these rows sum to (nothing written), ``unresolved`` =
    # skipped for an unverified name override, ``error`` =
    # parsed but rejected at write time (FX missing, ledger guard, rows that
    # differ from the owning statement). ``held`` / ``flagged`` / ``unsupported`` =
    # Firstrade files only, see ``firstrade_import_check``. Rows that
    # fail to parse never become a ParsedRow — they live in ``errors``.
    status: RowStatus | None = None
    # Dry run only, on a ``new`` row: no usable exchange rate is stored yet; the import fetches it.
    fx_pending: bool = False


# Why a row is reported in ``errors`` instead of written.
RESHAPED_FILL = "reshaped_fill"
UNSUPPORTED_ROW = "unsupported_row"
FX_MISSING = "fx_missing"
PARSE_ERROR = "parse_error"
TAX_UNREADABLE = "tax_unreadable"
TAX_REFUND = "tax_refund"
TAX_CONFLICT = "tax_conflict"
# The note of the cash row that books the tax withheld from a dividend, before the dividend's description.
WITHHELD_NOTE_PREFIX = "TAX WITHHELD ON: "


class UnsupportedRow(ValueError):
    """A row the parser reads but does not know how to book."""


class TaxRefundRow(ValueError):
    """A row that gives withheld tax back or corrects it. It is not booked by guessing."""


class TaxUnreadable(ValueError):
    """A dividend whose note speaks of withheld tax, without an amount that can be used."""


@dataclass
class ParseError:
    row_index: int
    message: str
    code: str | None = None
    day: date_type | None = None  # the row's day, when the parser could read it
    # Of the cash row an earlier release booked a refused line as, when one booked it. It writes nothing: it says
    # which stored row is this line's.
    fingerprint: str | None = None


@dataclass
class UnresolvedName:
    name: str
    occurrences: int
    sample_dates: list[str]


@dataclass
class ParseResult:
    rows: list[ParsedRow]
    errors: list[ParseError]
    unresolved_names: list[UnresolvedName] = field(default_factory=list)


@dataclass
class ImportResult:
    parsed: int
    created: int
    skipped_duplicates: int
    errors: list[ParseError]
    dry_run: bool
    created_ids: list[int] = field(default_factory=list)
    rehashed: int = 0
    skipped_unresolved: int = 0
    skipped_unverified: int = 0
    unresolved_names: list[UnresolvedName] = field(default_factory=list)
    override_validations: list[OverrideValidation] = field(default_factory=list)
    would_rehash: int = 0
    would_insert: int = 0
    would_skip_duplicate: int = 0
    # Cathay rows on statement-owned dates that match the statement (dry run and commit alike).
    covered: int = 0


def _required(row: dict, key: str, row_index: int) -> str:
    value = (row.get(key) or "").strip()
    if not value:
        raise ValueError(f"row {row_index}: column '{key}' is required")
    return value


def _decimal(value: str, key: str, row_index: int) -> Decimal:
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(
            f"row {row_index}: column '{key}' is not a decimal: {value!r}"
        ) from exc


def _parse_datetime(value: str, key: str, row_index: int) -> datetime:
    """Parse an ISO 8601 timestamp; naive values default to UTC."""

    try:
        normalized = value.replace("Z", "+00:00") if value.endswith("Z") else value
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(
            f"row {row_index}: column '{key}' is not ISO 8601: {value!r}"
        ) from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _normalize_header(
    fieldnames: list[str] | None,
    expected: tuple[str, ...],
    synonyms: dict[str, str],
) -> dict[str, str]:
    """Return mapping {source-column → canonical-column}.

    Accepts canonical English names OR any localised synonym. Raises if a
    required canonical column cannot be mapped from the source header.
    """
    if not fieldnames:
        raise ValueError("CSV is empty")
    mapping: dict[str, str] = {}
    for raw in fieldnames:
        if raw is None:
            continue
        key = raw.strip()
        if not key:
            continue
        canonical = key if key in expected else synonyms.get(key)
        if canonical is None:
            # Unknown column — ignore (lenient) rather than reject, so brokers
            # that include extra metadata columns still import.
            continue
        mapping[raw] = canonical
    missing = [col for col in expected if col not in mapping.values()]
    # Optional columns are tolerated; required columns are not.
    required = {
        TRANSACTION_FIELDS: {"symbol", "type", "quantity", "price", "trade_date"},
        DIVIDEND_FIELDS: {"symbol", "amount", "ex_dividend_date"},
    }[expected]
    missing_required = [col for col in missing if col in required]
    if missing_required:
        raise ValueError(
            "CSV header missing required column(s): "
            + ",".join(missing_required)
            + " (accepted English names: " + ",".join(expected) + ")"
        )
    return mapping


def _remap_row(row: dict, mapping: dict[str, str]) -> dict:
    """Translate one DictReader row from source-columns to canonical-columns."""
    out: dict[str, str] = {}
    for source_key, value in row.items():
        canonical = mapping.get(source_key)
        if canonical is not None:
            out[canonical] = value
    return out


def _prepend_canonical_header(raw: bytes, expected: tuple[str, ...]) -> bytes:
    """Insert a canonical English header at the top of a header-less CSV."""
    header = (",".join(expected) + "\n").encode("utf-8")
    # Strip UTF-8 BOM if present so we don't end up with BOM mid-stream.
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return header + raw


def detect_csv_format(raw: bytes) -> Literal["generic", "cathay", "IB", "FIRSTRADE", "SCHWAB"]:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        # Surface as ValueError so the router translates to 400 instead of 500.
        raise ValueError("CSV must be UTF-8 encoded") from exc
    first_non_empty = next((line for line in text.splitlines() if line.strip()), "")
    if first_non_empty.startswith("根據您篩選的結果"):
        return "cathay"
    from .broker_dispatch_service import sniff

    broker = sniff(raw)
    return broker.value if broker is not None else "generic"


def _transaction_fingerprint(
    symbol: str,
    type_: str,
    quantity: int,
    price: Decimal,
    trade_date: datetime,
    fee: Decimal,
    tax: Decimal,
    order_id: str | None = None,
    position_side: str | None = None,
) -> str:
    """SHA256 over the canonical row; identical CSV rows produce identical hashes.

    When `order_id` is supplied (typically from a Taiwan broker export's
    ``委託書號`` column), it is appended as ``|order_id=<value>`` so that
    otherwise-identical same-day fills produce distinct fingerprints.

    When `position_side` is supplied AND not ``"LONG"`` (the default), it is
    appended as ``|side=SHORT``. LONG is omitted so legacy long-only rows
    keep the original hash and rehash cleanly against pre-position_side DB
    state. SHORT differentiates 券買/券賣 rows from same-key 現買/現賣.
    """

    canonical = "|".join(
        (
            SOURCE_TRANSACTIONS,
            symbol,
            type_,
            str(quantity),
            f"{price:.4f}",
            trade_date.astimezone(timezone.utc).isoformat(),
            f"{fee:.4f}",
            f"{tax:.4f}",
        )
    )
    if order_id:
        canonical += f"|order_id={order_id}"
    if position_side and position_side != "LONG":
        canonical += f"|side={position_side}"
    return sha256(canonical.encode("utf-8")).hexdigest()


def _broker_transaction_fingerprint(
    *,
    broker: str,
    symbol: str,
    market: str,
    type_: str,
    quantity: Decimal,
    price: Decimal,
    trade_date: datetime,
    fee: Decimal,
    tax: Decimal,
    currency: str,
    note: str | None = None,
) -> str:
    canonical = "|".join(
        (
            SOURCE_BROKER_TRANSACTIONS,
            broker,
            market,
            symbol,
            type_,
            f"{quantity:.4f}",
            f"{price:.4f}",
            trade_date.astimezone(timezone.utc).isoformat(),
            f"{fee:.4f}",
            f"{tax:.4f}",
            currency.upper(),
            note or "",
        )
    )
    return sha256(canonical.encode("utf-8")).hexdigest()


def _dividend_fingerprint(
    symbol: str,
    amount: Decimal,
    ex_dividend_date: datetime,
    received_date: datetime | None,
) -> str:
    canonical = "|".join(
        (
            SOURCE_DIVIDENDS,
            symbol,
            f"{amount:.4f}",
            ex_dividend_date.astimezone(timezone.utc).isoformat(),
            received_date.astimezone(timezone.utc).isoformat()
            if received_date is not None
            else "",
        )
    )
    return sha256(canonical.encode("utf-8")).hexdigest()


def parse_transactions_csv(raw: bytes, *, has_header: bool = True) -> ParseResult:
    from .broker_dispatch_service import sniff

    broker = sniff(raw)
    if broker is not None:
        if broker is models.Broker.IB:
            from . import broker_ib_service

            return broker_ib_service.parse(raw)
        if broker is models.Broker.FIRSTRADE:
            from . import broker_firstrade_service

            return broker_firstrade_service.parse(raw)
        if broker is models.Broker.SCHWAB:
            from . import broker_schwab_service

            return broker_schwab_service.parse(raw)

    if not has_header:
        raw = _prepend_canonical_header(raw, TRANSACTION_FIELDS)
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    header_map = _normalize_header(
        reader.fieldnames, TRANSACTION_FIELDS, TRANSACTION_HEADER_SYNONYMS
    )
    rows: list[ParsedRow] = []
    errors: list[ParseError] = []
    for row_index, source_row in enumerate(reader, start=1):
        raw_row = _remap_row(source_row, header_map)
        try:
            symbol = svc.sanitize_symbol(_required(raw_row, "symbol", row_index))
            if not symbol:
                raise ValueError(f"row {row_index}: 'symbol' is blank after normalization")
            type_raw = _required(raw_row, "type", row_index).strip()
            type_ = TYPE_VALUE_SYNONYMS.get(type_raw, type_raw.upper())
            if type_ not in {"BUY", "SELL"}:
                raise ValueError(
                    f"row {row_index}: 'type' must be BUY/SELL or 買進/賣出 (got {type_raw!r})"
                )
            quantity_raw = _required(raw_row, "quantity", row_index)
            try:
                quantity = int(quantity_raw)
            except ValueError as exc:
                raise ValueError(
                    f"row {row_index}: 'quantity' must be an integer (got {quantity_raw!r})"
                ) from exc
            if quantity <= 0:
                raise ValueError(f"row {row_index}: 'quantity' must be positive")
            price = _decimal(
                _required(raw_row, "price", row_index), "price", row_index
            )
            if price <= 0:
                raise ValueError(f"row {row_index}: 'price' must be positive")
            trade_date = _parse_datetime(
                _required(raw_row, "trade_date", row_index),
                "trade_date",
                row_index,
            )
            fee = _decimal((raw_row.get("fee") or "0").strip() or "0", "fee", row_index)
            tax = _decimal((raw_row.get("tax") or "0").strip() or "0", "tax", row_index)
            if fee < 0:
                raise ValueError(f"row {row_index}: 'fee' must be non-negative")
            if tax < 0:
                raise ValueError(f"row {row_index}: 'tax' must be non-negative")
            name = (raw_row.get("name") or "").strip() or None
            order_id = (raw_row.get("order_id") or "").strip() or None

            fingerprint = _transaction_fingerprint(
                symbol, type_, quantity, price, trade_date, fee, tax, order_id
            )
            rows.append(
                ParsedRow(
                    row_index=row_index,
                    fingerprint=fingerprint,
                    payload={
                        "symbol": symbol,
                        "type": type_,
                        "quantity": quantity,
                        "price": price,
                        "trade_date": trade_date,
                        "fee": fee,
                        "tax": tax,
                        "name": name,
                        "order_id": order_id,
                    },
                )
            )
        except ValueError as exc:
            errors.append(ParseError(row_index=row_index, message=str(exc)))
    return ParseResult(rows=rows, errors=errors)


def parse_dividends_csv(raw: bytes, *, has_header: bool = True) -> ParseResult:
    if not has_header:
        raw = _prepend_canonical_header(raw, DIVIDEND_FIELDS)
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    header_map = _normalize_header(
        reader.fieldnames, DIVIDEND_FIELDS, DIVIDEND_HEADER_SYNONYMS
    )
    rows: list[ParsedRow] = []
    errors: list[ParseError] = []
    for row_index, source_row in enumerate(reader, start=1):
        raw_row = _remap_row(source_row, header_map)
        try:
            symbol = svc.sanitize_symbol(_required(raw_row, "symbol", row_index))
            if not symbol:
                raise ValueError(f"row {row_index}: 'symbol' is blank after normalization")
            amount = _decimal(
                _required(raw_row, "amount", row_index), "amount", row_index
            )
            if amount <= 0:
                raise ValueError(f"row {row_index}: 'amount' must be positive")
            ex_dividend_date = _parse_datetime(
                _required(raw_row, "ex_dividend_date", row_index),
                "ex_dividend_date",
                row_index,
            )
            received_raw = (raw_row.get("received_date") or "").strip()
            received_date = (
                _parse_datetime(received_raw, "received_date", row_index)
                if received_raw
                else None
            )

            fingerprint = _dividend_fingerprint(
                symbol, amount, ex_dividend_date, received_date
            )
            rows.append(
                ParsedRow(
                    row_index=row_index,
                    fingerprint=fingerprint,
                    payload={
                        "symbol": symbol,
                        "amount": amount,
                        "ex_dividend_date": ex_dividend_date,
                        "received_date": received_date,
                    },
                )
            )
        except ValueError as exc:
            errors.append(ParseError(row_index=row_index, message=str(exc)))
    return ParseResult(rows=rows, errors=errors)


def _persist_transaction(db: Session, row: ParsedRow) -> models.Transaction:
    """Insert one parsed transaction.

    Reuses the private validation + day-trade recompute helpers from
    ``portfolio_service`` so imported rows behave identically to API-created
    rows. The fingerprint is set during INSERT (single atomic commit) so a
    concurrent re-upload of the same CSV always loses the UNIQUE race
    cleanly.
    """

    payload = dict(row.payload)
    payload["type"] = models.TransactionType(payload["type"])
    svc._validate_transaction_ledger(db, payload)
    db_tx = models.Transaction(
        symbol=payload["symbol"],
        market=payload.get("market", "TW"),
        name=payload["name"],
        type=payload["type"],
        position_side=models.PositionSide(
            payload.get("position_side", models.PositionSide.LONG.value)
        ),
        quantity=file_import_quantity(payload["quantity"]),
        price=payload["price"],
        currency=payload.get("currency", "TWD"),
        fx_rate_to_twd=payload.get("fx_rate_to_twd"),
        trade_date=payload["trade_date"],
        fee=payload["fee"],
        tax=payload["tax"],
        broker=payload.get("broker", models.Broker.TW_MANUAL.value),
        import_fingerprint=row.fingerprint,
    )
    db.add(db_tx)
    db.flush()
    svc._recompute_day_trade_flags(
        db, db_tx.symbol, svc._trade_calendar_date(db_tx.trade_date)
    )
    db.commit()
    db.refresh(db_tx)
    return db_tx


def _row_date(value: object) -> date_type:
    return value.date() if hasattr(value, "date") else value  # type: ignore[return-value]


_FX_QUANT = Decimal("0.00000001")  # fx_rate_to_twd is Numeric(20, 8)


def _exact_fx_rate(db: Session, currency: str, date_: date_type) -> Decimal | None:
    """The day's stored rate. ``GBp`` (pence) reads the GBP row and returns it per penny (÷100), the unit a GBp
    transaction's ``fx_rate_to_twd`` is stored in (#125 review); fx_rates never holds a GBp row."""
    return _fx_rate_on_or_before(db, currency, date_, lookback_days=0)


_FX_LOOKBACK_DAYS = 7  # covers weekends and US/TW holidays without a stored rate


def _fx_rate_on_or_before(
    db: Session, currency: str, date_: date_type, *, lookback_days: int = _FX_LOOKBACK_DAYS
) -> Decimal | None:
    """The latest stored rate dated ``date_`` or up to ``lookback_days`` earlier (GBp handled as in
    ``_exact_fx_rate``). fx_rates holds trading days only and ``/fx/refresh`` writes today only, so a
    weekend cash flow or a not-yet-backfilled date would otherwise fail its import row."""
    pence = (currency or "").strip() == "GBp"
    normalized = "GBP" if pence else (currency or "TWD").strip().upper()
    if normalized == "TWD":
        return None
    rate = (
        db.query(FXRate.rate_to_twd)
        .filter(FXRate.currency == normalized)
        .filter(FXRate.date <= date_)
        .filter(FXRate.date >= date_ - timedelta(days=lookback_days))
        .order_by(FXRate.date.desc())
        .limit(1)
        .scalar()
    )
    if rate is None:
        return None
    return (Decimal(rate) / Decimal("100")).quantize(_FX_QUANT) if pence else Decimal(rate)


def _missing_fx_error(row: ParsedRow, date_: date_type, currency: str) -> ParseError:
    return ParseError(
        row_index=row.row_index,
        message=f"missing FX rate for {date_.isoformat()} {currency}",
        code=FX_MISSING,
    )


def _resolve_symbol_market(db: Session, symbol: str) -> str | None:
    """Return distinct ``symbol_map.market`` for ``symbol`` if exactly one mapping exists.

    Lets broker parsers override their heuristic market guess (e.g. IB strips
    ``.L`` so the parser can't tell ACWD-LSE from ACWD-US). Returns ``None`` when
    the symbol is unmapped or maps to multiple markets so the caller falls back
    to the heuristic.
    """
    from ..models.symbol_map import SymbolMap

    markets = {
        row[0]
        for row in db.query(SymbolMap.market)
        .filter(SymbolMap.symbol == symbol)
        .distinct()
        .all()
    }
    return markets.pop() if len(markets) == 1 else None


def apply_market_overrides(db: Session, parsed: ParseResult) -> None:
    # Override each transaction row's market via symbol_map when the symbol has
    # a single mapped market. Parsers that strip exchange suffixes (IB) misroute
    # otherwise. Done once per upload, then fingerprint is regenerated below.
    market_overrides: dict[str, str] = {}
    for row in parsed.rows:
        if row.payload.get("_kind", "transaction") != "transaction":
            continue
        symbol = row.payload.get("symbol")
        if not symbol or symbol in market_overrides:
            continue
        resolved = _resolve_symbol_market(db, symbol)
        if resolved is not None:
            market_overrides[symbol] = resolved
    if market_overrides:
        for row in parsed.rows:
            payload = row.payload
            if payload.get("_kind", "transaction") != "transaction":
                continue
            new_market = market_overrides.get(payload.get("symbol"))
            if new_market and payload.get("market") != new_market:
                payload["market"] = new_market
                row.fingerprint = _broker_transaction_fingerprint(
                    broker=payload["broker"],
                    symbol=payload["symbol"],
                    market=payload["market"],
                    type_=payload["type"],
                    quantity=payload["quantity"],
                    price=payload["price"],
                    trade_date=payload["trade_date"],
                    fee=payload["fee"],
                    tax=payload["tax"],
                    currency=payload["currency"],
                    note=payload.get("fingerprint_note", payload.get("name")),
                )


# Brokers whose rows are also matched against stored rows by content. Firstrade
# rows already in the database carry older fingerprints (security name in the
# hash, hand-entered fixes), so a re-import has to recognise them by what they are.
_CONTENT_MATCHED_BROKERS = (models.Broker.FIRSTRADE.value,)
# Price and amount columns are Numeric(_, 4). transactions.quantity is wider (Numeric(24, 8)),
# but file imports keep four decimals on purpose so stored fingerprints and content keys keep matching.
_AMOUNT_QUANT = Decimal("0.0001")


def _as_stored(value) -> Decimal:
    """Round half up to 4 decimals (price/amount column scale, and the fixed file-import quantity scale)."""
    return Decimal(value).quantize(_AMOUNT_QUANT, rounding=ROUND_HALF_UP)


def file_import_quantity(value) -> Decimal:
    """The share quantity a file import stores: four decimals, rounded half up.

    Until ``transactions.quantity`` was widened the Numeric(18, 4) column did this rounding on
    insert. File imports keep doing it, so a ledger rebuilt from the same files holds the same
    quantities as before. Call it only where the row is written: fingerprints are computed from
    the parsed value (``f"{quantity:.4f}"`` rounds half even), so rounding earlier would change them.
    """
    return _as_stored(value)


def _trade_content_key(broker, symbol, type_, quantity, price, trade_date) -> tuple:
    return (
        broker,
        symbol,
        models.TransactionType(type_).value,
        _as_stored(quantity),
        _as_stored(price),
        svc._trade_calendar_date(trade_date),
    )


def _cash_flow_content_key(broker, date_, type_, amount, currency, withholding: bool = False) -> tuple:
    """What two cash rows share when they are the same payment. Withheld tax is matched among the tax rows an
    import wrote only; see ``_is_stored_withholding``."""
    key = (broker, date_, type_, _as_stored(amount), currency.upper())
    return (*key, "withholding") if withholding else key


def _is_stored_withholding(type_, note) -> bool:
    """A stored fee that an import wrote as the tax of a dividend. Its note says so; no other wording is trusted."""
    return type_ == models.BrokerCashFlowType.FEE.value and (note or "").startswith(WITHHELD_NOTE_PREFIX)


def _stored_content_counts(db: Session) -> tuple[Counter, Counter]:
    """How many stored trades / cash flows share each content key. Each match
    absorbs one incoming row, so identical fills are counted, not collapsed."""
    trades = Counter(
        _trade_content_key(*values)
        for values in db.query(
            models.Transaction.broker,
            models.Transaction.symbol,
            models.Transaction.type,
            models.Transaction.quantity,
            models.Transaction.price,
            models.Transaction.trade_date,
        )
        .filter(models.Transaction.broker.in_(_CONTENT_MATCHED_BROKERS))
        .filter(models.Transaction.adjustment_kind.is_(None))  # an adjustment is no trade
    )
    flows = Counter(
        _cash_flow_content_key(broker, date_, type_, amount, currency, _is_stored_withholding(type_, note))
        for broker, date_, type_, amount, currency, note in db.query(
            models.BrokerCashFlow.broker,
            models.BrokerCashFlow.date,
            models.BrokerCashFlow.type,
            models.BrokerCashFlow.amount,
            models.BrokerCashFlow.currency,
            models.BrokerCashFlow.note,
        ).filter(models.BrokerCashFlow.broker.in_(_CONTENT_MATCHED_BROKERS))
    )
    return trades, flows


def _consume(counts: Counter, key: tuple) -> bool:
    if counts[key] <= 0:
        return False
    counts[key] -= 1
    return True


def _row_content_key(payload: dict) -> tuple:
    if payload.get("_kind") == "cash_flow":
        return _cash_flow_content_key(
            payload["broker"], payload["date"], payload["cash_flow_type"], payload["amount"], str(payload["currency"]),
            bool(payload.get("withholding")),
        )
    return _trade_content_key(
        payload["broker"],
        payload["symbol"],
        payload["type"],
        payload["quantity"],
        payload["price"],
        payload["trade_date"],
    )


def _claim_fingerprint_matches(
    db: Session,
    parsed: ParseResult,
    existing_transactions: set[str],
    stored_trades: Counter,
    stored_flows: Counter,
) -> set[int]:
    """Rows (by ``id``) whose fingerprint is already stored. Each takes its own stored row out of the content
    counts first, so content matching cannot hand that row to a different incoming row (AGENT-352)."""
    existing_flows = {
        fingerprint
        for (fingerprint,) in db.query(models.BrokerCashFlow.import_fingerprint)
        .filter(models.BrokerCashFlow.broker.in_(_CONTENT_MATCHED_BROKERS))
        .filter(models.BrokerCashFlow.import_fingerprint.is_not(None))
    }
    owned: set[int] = set()
    claimed: set[str] = set()
    for row in parsed.rows:
        payload = row.payload
        if payload.get("broker") not in _CONTENT_MATCHED_BROKERS:
            continue
        is_flow = payload.get("_kind") == "cash_flow"
        if row.fingerprint not in (existing_flows if is_flow else existing_transactions):
            continue
        owned.add(id(row))
        if row.fingerprint not in claimed:
            claimed.add(row.fingerprint)
            _consume(stored_flows if is_flow else stored_trades, _row_content_key(payload))
    return owned


# File-imported quantities are rounded half up to 4 decimals, so each row is within this much of the fill it records.
_ROUNDING_STEP = _AMOUNT_QUANT / 2


def _fill_group_key(content_key: tuple) -> tuple:
    """A trade content key without its quantity: the fills of one symbol and side at one price on one day."""
    broker, symbol, type_, _quantity, price, day = content_key
    return (broker, symbol, type_, price, day)


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _reshaped_fills(
    parsed: ParseResult,
    fingerprint_owned: set[int],
    existing_transactions: set[str],
    stored_trades: Counter,
) -> dict[int, str]:
    """Rows (by ``id``) that may be stored already in another shape, with the message to report for each.

    A broker export lists an order's partial fills as separate rows until the order settles, then as one row with
    the summed quantity. Row by row the two shapes never match (the quantity is part of the fingerprint and of the
    content key), so the later export would add the same shares again.

    The comparison is made per symbol, side, price and day, over what row-by-row matching leaves: the incoming rows
    no stored row answers, and the stored rows no incoming row answers. An export covers whole days, so a stored
    fill the file does not list as it is must be in the file in another shape. When a group has both, its incoming
    rows are not written and are reported as errors. Writing them would count the stored fills twice.

    They are never called duplicates either, whatever the totals say. File imports round to 4 decimals while the
    export has 5, and a stored row does not record whether it was rounded: 1.0000 may be a fill of 0.99996. So equal
    totals do not prove equal fills: stored 0.1112 + 0.2223 against a merged 0.33360 may be the same two fills, or
    those two and a new 0.00020 inside the merged row, and stored 1 + 2 against 3.00000 may hide a new 0.00008.
    Dropping the rows in silence could lose such a fill; an error leaves it to the user. The message says whether
    the totals agree to the stored precision (most likely the same fills) or differ (an export taken between two
    partial fills, or something else).

    A group with nothing stored left over is not in the result: its rows are new, as before.
    """
    remaining = Counter(stored_trades)
    seen: set[str] = set()
    unmatched: dict[tuple, list[ParsedRow]] = defaultdict(list)
    # The same walk as `_commit_broker_rows`, so "left over" means the same thing there.
    for row in parsed.rows:
        payload = row.payload
        if payload.get("_kind", "transaction") != "transaction":
            continue
        if payload.get("broker") not in _CONTENT_MATCHED_BROKERS or id(row) in fingerprint_owned:
            continue
        key = _row_content_key(payload)
        if _consume(remaining, key):
            continue
        if row.fingerprint in existing_transactions or row.fingerprint in seen:
            continue
        seen.add(row.fingerprint)
        unmatched[_fill_group_key(key)].append(row)

    stored_quantities: dict[tuple, list[Decimal]] = defaultdict(list)
    for key, count in remaining.items():
        if count > 0:
            stored_quantities[_fill_group_key(key)] += [key[3]] * count

    conflicts: dict[int, str] = {}
    for group, rows in unmatched.items():
        stored = stored_quantities.get(group)
        if not stored:
            continue
        stored_total = sum(stored, Decimal("0"))
        file_total = sum((_as_stored(row.payload["quantity"]) for row in rows), Decimal("0"))
        _broker, symbol, type_, price, day = group
        where = f"{symbol} {type_} {price} on {day.isoformat()}"
        if abs(file_total - stored_total) > _ROUNDING_STEP * (len(stored) + len(rows)):
            message = (
                f"{where}: stored quantity {_plain(stored_total)}, this file {_plain(file_total)} in rows that match "
                "no stored row. The same fill may be split differently in the two; not imported, compare by hand."
            )
        else:
            message = (
                f"{where}: stored quantity {_plain(stored_total)} and this file's {_plain(file_total)} agree to the "
                "4 decimals stored, in rows that do not match one to one. Probably the same fills listed in another "
                "shape, which rounded quantities cannot prove; not imported, compare by hand."
            )
        conflicts.update((id(row), message) for row in rows)
    return conflicts


def apply_stored_names(db: Session, parsed: ParseResult) -> None:
    """Reuse the name a content-matched broker's symbol already has, so one
    holding keeps one name whatever wording the broker export uses."""
    for broker in _CONTENT_MATCHED_BROKERS:
        symbols = {
            row.payload["symbol"]
            for row in parsed.rows
            if row.payload.get("_kind", "transaction") == "transaction"
            and row.payload.get("broker") == broker
        }
        if not symbols:
            continue
        names: dict[str, str] = {}
        for symbol, name in (
            db.query(models.Transaction.symbol, models.Transaction.name)
            .filter(models.Transaction.broker == broker)
            .filter(models.Transaction.symbol.in_(symbols))
            .filter(models.Transaction.name.is_not(None))
            .order_by(models.Transaction.trade_date.desc(), models.Transaction.id.desc())
        ):
            names.setdefault(symbol, name)
        for row in parsed.rows:
            payload = row.payload
            if payload.get("_kind", "transaction") != "transaction" or payload.get("broker") != broker:
                continue
            if payload["symbol"] in names:
                payload["name"] = names[payload["symbol"]]


# Brokers whose rows may borrow the latest rate up to _FX_LOOKBACK_DAYS earlier,
# and whose missing history is fetched once per import. IB keeps the exact-day
# rule: its daily Flex run retries a row once that day's rate lands (stale_fx).
_PRIOR_FX_BROKERS = (models.Broker.FIRSTRADE.value,)


def _broker_fx_rate(db: Session, broker: str, currency: str, date_: date_type) -> Decimal | None:
    if broker in _PRIOR_FX_BROKERS:
        return _fx_rate_on_or_before(db, currency, date_)
    return _exact_fx_rate(db, currency, date_)


def _yfinance_period_covering(earliest: date_type, today: date_type | None = None) -> str:
    days = ((today or date_type.today()) - earliest).days
    for limit, period in ((180, "6mo"), (365, "1y"), (730, "2y"), (1825, "5y"), (3650, "10y")):
        if days < limit:
            return period
    return "max"


def _fetch_fx_history(db: Session, period: str):
    from .quotes import fx_rate_service as quote_fx_rate_service

    return quote_fx_rate_service.backfill_range(db, period=period)


def _backfill_missing_fx(db: Session, parsed: ParseResult, *, today: date_type | None = None) -> None:
    """Fetch FX history once when a prior-FX broker row has no usable rate.

    ``/fx/refresh`` writes today's rate only, so a first upload of an older
    statement would otherwise fail every row until someone ran the backfill CLI.
    Rows still without a rate afterwards fail as before.
    """
    checked: set[tuple[str, date_type]] = set()
    missing: list[date_type] = []
    for row in parsed.rows:
        payload = row.payload
        if payload.get("broker") not in _PRIOR_FX_BROKERS:
            continue
        currency = normalize_currency(str(payload.get("currency", "TWD")))
        if currency == "TWD":
            continue
        day = payload["date"] if payload.get("_kind") == "cash_flow" else _row_date(payload["trade_date"])
        if (currency, day) in checked:
            continue
        checked.add((currency, day))
        if _fx_rate_on_or_before(db, currency, day) is None:
            missing.append(day)
    if not missing:
        return
    period = _yfinance_period_covering(min(missing), today)
    result = _fetch_fx_history(db, period)
    log.info(
        "import.fx_backfill",
        missing_days=len(missing),
        period=period,
        ok_count=result.ok_count,
        errors=len(result.errors),  # a count: the texts are in the rate service's own log line
    )


def broker_transaction(row: ParsedRow, fx_rate: Decimal | None) -> models.Transaction:
    """The ledger row a parsed broker trade becomes."""
    payload = row.payload
    return models.Transaction(
        symbol=payload["symbol"],
        market=payload["market"],
        name=payload.get("name"),
        type=models.TransactionType(payload["type"]),
        position_side=models.PositionSide(
            payload.get("position_side", models.PositionSide.LONG.value)
        ),
        quantity=file_import_quantity(payload["quantity"]),
        price=payload["price"],
        currency=normalize_currency(str(payload.get("currency", "TWD"))),
        fx_rate_to_twd=fx_rate,
        trade_date=payload["trade_date"],
        fee=payload["fee"],
        tax=payload["tax"],
        broker=payload["broker"],
        import_fingerprint=row.fingerprint,
    )


def broker_cash_flow(row: ParsedRow, fx_rate: Decimal | None) -> CashFlowRow:
    """The cash flow a parsed broker cash row becomes."""
    payload = row.payload
    return CashFlowRow(
        broker=payload["broker"],
        date=payload["date"],
        type=payload["cash_flow_type"],
        amount=payload["amount"],
        currency=str(payload["currency"]).upper(),
        fx_rate_to_twd=fx_rate,
        note=payload.get("note"),
        import_fingerprint=row.fingerprint,
        symbol=payload.get("symbol"),
    )


def _commit_broker_rows(
    db: Session, parsed: ParseResult, *, dry_run: bool
) -> ImportResult:
    """Write a broker file's rows one by one, or with ``dry_run`` only give each row its status.

    A dry run writes nothing and asks no rate source. A row whose rate the import would fetch first
    (``_PRIOR_FX_BROKERS``) is ``new`` and marked ``fx_pending`` instead of being reported as an error.
    """
    existing_transactions: set[str] = {
        fingerprint
        for (fingerprint,) in db.query(models.Transaction.import_fingerprint)
        .filter(models.Transaction.import_fingerprint.is_not(None))
        .all()
    }
    stored_trades, stored_flows = _stored_content_counts(db)
    apply_market_overrides(db, parsed)
    fingerprint_owned = _claim_fingerprint_matches(
        db, parsed, existing_transactions, stored_trades, stored_flows
    )
    reshape_conflicts = _reshaped_fills(parsed, fingerprint_owned, existing_transactions, stored_trades)
    apply_stored_names(db, parsed)
    if not dry_run:
        _backfill_missing_fx(db, parsed)
    seen_transactions: set[str] = set()
    seen_flows: set[str] = set()  # dry run only: a commit finds the file's earlier rows in the table
    created_ids: list[int] = []
    errors = list(parsed.errors)
    skipped = 0
    created = 0
    for row in parsed.rows:
        payload = row.payload
        kind = payload.get("_kind", "transaction")
        content_matched = (
            payload.get("broker") in _CONTENT_MATCHED_BROKERS and id(row) not in fingerprint_owned
        )
        if kind == "cash_flow":
            flow_date = payload["date"]
            currency = str(payload["currency"]).upper()
            if content_matched and _consume(stored_flows, _row_content_key(payload)):
                skipped += 1
                row.status = "duplicate"
                continue
            if content_matched and payload.get("withholding") and stored_flows[_row_content_key({**payload, "withholding": False})] > 0:
                # A fee of that day and amount that no import wrote as this tax: it may be the tax entered by hand,
                # or a fee of another kind. Neither is assumed.
                errors.append(
                    ParseError(
                        row_index=row.row_index,
                        message="the ledger has a fee of the same day and amount that no import wrote as this tax; "
                        "the tax row is not written",
                        code=TAX_CONFLICT,
                    )
                )
                row.status = "error"
                continue
            fx_rate = _broker_fx_rate(db, payload["broker"], currency, flow_date)
            fx_pending = currency != "TWD" and fx_rate is None
            if fx_pending and not (dry_run and payload["broker"] in _PRIOR_FX_BROKERS):
                errors.append(_missing_fx_error(row, flow_date, currency))
                row.status = "error"
                continue
            if row.fingerprint in seen_flows:
                skipped += 1
                row.status = "duplicate"
                continue
            if dry_run and payload["broker"] in _PRIOR_FX_BROKERS:
                # Only for the broker whose dry run must say exactly what the import writes. Other brokers'
                # dry runs report a cash row repeated in the file as they always did.
                seen_flows.add(row.fingerprint)
            result = write_cash_flows(db, [broker_cash_flow(row, fx_rate)], dry_run=dry_run)
            skipped += result.skipped_duplicates
            created += result.created
            row.status = "duplicate" if result.skipped_duplicates else "new"
            row.fx_pending = fx_pending and row.status == "new"
            continue

        if id(row) in reshape_conflicts:
            # Flagged as a group above. The fingerprint counts as seen, as in that walk: a later row carrying the
            # same one is the in-batch duplicate it would otherwise be.
            seen_transactions.add(row.fingerprint)
            errors.append(
                ParseError(row_index=row.row_index, message=reshape_conflicts[id(row)], code=RESHAPED_FILL)
            )
            row.status = "error"
            continue
        if content_matched and _consume(stored_trades, _row_content_key(payload)):
            skipped += 1
            row.status = "duplicate"
            continue
        if row.fingerprint in existing_transactions or row.fingerprint in seen_transactions:
            skipped += 1
            row.status = "duplicate"
            continue
        seen_transactions.add(row.fingerprint)
        trade_date = _row_date(payload["trade_date"])
        currency = normalize_currency(str(payload.get("currency", "TWD")))  # GBp (pence) keeps its token
        fx_rate = _broker_fx_rate(db, payload["broker"], currency, trade_date)
        fx_pending = currency != "TWD" and fx_rate is None
        if fx_pending and not (dry_run and payload["broker"] in _PRIOR_FX_BROKERS):
            errors.append(_missing_fx_error(row, trade_date, currency))
            row.status = "error"
            continue
        if dry_run:
            row.status = "new"
            row.fx_pending = fx_pending
            continue
        tx = broker_transaction(row, fx_rate)
        db.add(tx)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            skipped += 1
            row.status = "duplicate"
            continue
        svc._recompute_day_trade_flags(db, tx.symbol, svc._trade_calendar_date(tx.trade_date))
        db.commit()
        db.refresh(tx)
        created_ids.append(tx.id)
        created += 1
        row.status = "new"
    return ImportResult(
        parsed=len(parsed.rows),
        created=created,
        skipped_duplicates=skipped,
        errors=errors,
        dry_run=dry_run,
        created_ids=created_ids,
        rehashed=0,
        skipped_unresolved=0,
        skipped_unverified=0,
        override_validations=[],
    )


def _persist_dividend(db: Session, row: ParsedRow) -> models.Dividend:
    payload = row.payload
    from .dividend_receipt_service import prepare_manual
    values = prepare_manual(db, dict(symbol=payload["symbol"], amount=payload["amount"],
        ex_dividend_date=payload["ex_dividend_date"], received_date=payload.get("received_date"),
        import_fingerprint=row.fingerprint, source="csv"))
    db_div = models.Dividend(**values)
    db.add(db_div)
    db.flush()
    db.commit()
    db.refresh(db_div)
    return db_div


def commit_transactions(
    db: Session, parsed: ParseResult, *, dry_run: bool
) -> ImportResult:
    if any(row.payload.get("_kind") in {"transaction", "cash_flow"} for row in parsed.rows):
        return _commit_broker_rows(db, parsed, dry_run=dry_run)

    existing: set[str] = {
        fingerprint
        for (fingerprint,) in db.query(models.Transaction.import_fingerprint)
        .filter(models.Transaction.import_fingerprint.is_not(None))
        .all()
    }
    seen_in_batch: set[str] = set()
    created_ids: list[int] = []
    errors = list(parsed.errors)
    skipped = 0
    for row in parsed.rows:
        if row.fingerprint in existing or row.fingerprint in seen_in_batch:
            skipped += 1
            row.status = "duplicate"
            continue
        seen_in_batch.add(row.fingerprint)
        if dry_run:
            row.status = "new"
            continue
        try:
            db_tx = _persist_transaction(db, row)
        except IntegrityError:
            # Another request inserted the same fingerprint between snapshot
            # and our flush — treat as duplicate, keep session usable.
            db.rollback()
            skipped += 1
            row.status = "duplicate"
            continue
        except ValueError as exc:
            errors.append(ParseError(row_index=row.row_index, message=str(exc)))
            row.status = "error"
            continue
        row.status = "new"
        created_ids.append(db_tx.id)
    return ImportResult(
        parsed=len(parsed.rows),
        created=len(created_ids),
        skipped_duplicates=skipped,
        errors=errors,
        dry_run=dry_run,
        created_ids=created_ids,
        rehashed=0,
        skipped_unresolved=0,
        skipped_unverified=0,
        override_validations=[],
    )


def commit_dividends(
    db: Session, parsed: ParseResult, *, dry_run: bool
) -> ImportResult:
    existing: set[str] = {
        fingerprint
        for (fingerprint,) in db.query(models.Dividend.import_fingerprint)
        .filter(models.Dividend.import_fingerprint.is_not(None))
        .all()
    }
    seen_in_batch: set[str] = set()
    created_ids: list[int] = []
    errors = list(parsed.errors)
    skipped = 0
    for row in parsed.rows:
        if row.fingerprint in existing or row.fingerprint in seen_in_batch:
            skipped += 1
            row.status = "duplicate"
            continue
        seen_in_batch.add(row.fingerprint)
        if dry_run:
            row.status = "new"
            continue
        try:
            db_div = _persist_dividend(db, row)
        except IntegrityError:
            db.rollback()
            skipped += 1
            row.status = "duplicate"
            continue
        except ValueError as exc:
            db.rollback()
            errors.append(ParseError(row_index=row.row_index, message=str(exc)))
            row.status = "error"
            continue
        row.status = "new"
        created_ids.append(db_div.id)
    return ImportResult(
        parsed=len(parsed.rows),
        created=len(created_ids),
        skipped_duplicates=skipped,
        errors=errors,
        dry_run=dry_run,
        created_ids=created_ids,
        rehashed=0,
        skipped_unresolved=0,
        skipped_unverified=0,
        override_validations=[],
    )
