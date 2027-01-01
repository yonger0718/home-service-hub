from pydantic import BaseModel, ConfigDict, Field, field_serializer, model_validator
from datetime import datetime, date
from typing import List, Literal, Optional, Self
from enum import Enum
from decimal import Decimal


def _normalize_symbol(value: str, market: Optional[str] = None) -> str:
    if not isinstance(value, str):
        raise ValueError("symbol must be a string")

    normalized = value.strip().upper()
    normalized_market = (market or "TW").strip().upper()
    if normalized_market == "TW":
        for suffix in (".TWO", ".TW"):
            if normalized.endswith(suffix):
                normalized = normalized[: -len(suffix)]
                break
    if not normalized:
        raise ValueError("symbol must not be blank")

    return normalized


def normalize_currency(currency: Optional[str]) -> str:
    """LSE pence keep the exact ``GBp`` token (``GBP`` = pounds); every other code is upper-cased (#115, #124)."""
    stripped = (currency or "TWD").strip()
    return stripped if stripped == "GBp" else stripped.upper()


def _require_fx_rate_for_foreign_currency(currency: str, fx_rate_to_twd: Optional[Decimal]) -> None:
    normalized_currency = (currency or "TWD").strip().upper()
    if normalized_currency != "TWD":
        if fx_rate_to_twd is None:
            raise ValueError(
                f"fx_rate_to_twd required when currency='{normalized_currency}'"
            )
        if fx_rate_to_twd <= 0:
            raise ValueError(
                f"fx_rate_to_twd must be > 0 when currency='{normalized_currency}'"
            )

class TransactionType(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class PositionSide(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"


class Broker(str, Enum):
    TW_CATHAY = "TW_CATHAY"
    TW_SINOPAC = "TW_SINOPAC"
    TW_MANUAL = "TW_MANUAL"
    IB = "IB"
    FIRSTRADE = "FIRSTRADE"
    SCHWAB = "SCHWAB"
    FOREIGN_MANUAL = "FOREIGN_MANUAL"


class BrokerCashFlowType(str, Enum):
    DEPOSIT = "deposit"
    WITHDRAWAL = "withdrawal"
    INTEREST = "interest"
    DIVIDEND_CASH = "dividend_cash"
    FEE = "fee"


class TransactionBase(BaseModel):
    """Shared fields for transaction read/write.

    NOTE: ``decimal_places`` is intentionally NOT enforced here. Pydantic
    *rejects* Decimals with more than the declared precision rather than
    rounding them, which would crash the GET response if a high-precision
    value ever reached this layer. Strict precision is enforced on
    ``TransactionCreate`` (the input edge) and at the DB layer via
    ``NUMERIC(24, 8)`` (quantity) / ``NUMERIC(18, 4)`` (price). This class
    stays permissive on output.
    """

    symbol: str
    market: str = "TW"
    name: Optional[str] = None
    type: TransactionType
    position_side: PositionSide = PositionSide.LONG
    quantity: Decimal
    price: Decimal
    currency: str = "TWD"
    fx_rate_to_twd: Optional[Decimal] = None
    trade_date: Optional[datetime] = None
    fee: Decimal = Decimal("0.0")
    tax: Decimal = Decimal("0.0")
    broker: Optional[Broker] = None
    paid_with_points: bool = False

    @model_validator(mode="after")
    def normalize_symbol(self) -> Self:
        self.symbol = _normalize_symbol(self.symbol, self.market)
        self.market = (self.market or "TW").strip().upper()
        self.currency = normalize_currency(self.currency)
        if self.broker is None:
            self.broker = Broker.TW_MANUAL if self.market == "TW" else Broker.FOREIGN_MANUAL
        return self

class TransactionCreate(TransactionBase):
    quantity: Decimal = Field(..., gt=0, decimal_places=8)
    price: Decimal = Field(..., gt=Decimal("0"), decimal_places=4)
    fee: Decimal = Field(default=Decimal("0.0"), ge=Decimal("0"), decimal_places=2)
    tax: Decimal = Field(default=Decimal("0.0"), ge=Decimal("0"), decimal_places=2)

    @model_validator(mode="after")
    def require_fx_rate_for_foreign_currency(self) -> Self:
        _require_fx_rate_for_foreign_currency(self.currency, self.fx_rate_to_twd)
        return self

    @model_validator(mode="after")
    def points_only_on_buy(self) -> Self:
        if self.paid_with_points and self.type != TransactionType.BUY:
            raise ValueError("paid_with_points is only valid on a buy")
        return self

class Transaction(TransactionBase):
    id: int
    is_day_trade: bool = False
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


TransactionUpdate = TransactionCreate
TransactionResponse = Transaction

class DividendBase(BaseModel):
    """Shared fields for dividend read/write.

    See ``TransactionBase`` for the rationale on omitting ``decimal_places``.
    """

    symbol: str
    market: str = "TW"
    amount: Decimal
    currency: str = "TWD"
    fx_rate_to_twd: Optional[Decimal] = None
    ex_dividend_date: datetime
    received_date: Optional[datetime] = None
    fee: Decimal = Decimal("0")
    tax: Decimal = Decimal("0")
    cash_dividend_per_share: Optional[Decimal] = None
    stock_dividend_shares: int = 0
    source: Optional[str] = None
    quantity_at_record_date: Optional[Decimal] = None

    @model_validator(mode="after")
    def normalize_symbol(self) -> Self:
        self.symbol = _normalize_symbol(self.symbol, self.market)
        self.market = (self.market or "TW").strip().upper()
        self.currency = normalize_currency(self.currency)
        return self

# A GBp dividend's fx_rate_to_twd is per POUND (the read path divides the pence amount by 100), while /fx-rates and
# GBp transactions use the per-PENNY rate. GBP/TWD has stayed far above 1 and its per-penny rate far below it (#127).
GBP_DIVIDEND_FX_MIN = Decimal("1")


def _reject_per_penny_gbp_dividend_fx(currency: str, fx_rate_to_twd: Optional[Decimal]) -> None:
    if currency == "GBp" and fx_rate_to_twd is not None and fx_rate_to_twd < GBP_DIVIDEND_FX_MIN:
        raise ValueError(
            f"fx_rate_to_twd for a GBp dividend is TWD per pound (GBP/TWD), not per penny; "
            f"got {fx_rate_to_twd}, expected at least {GBP_DIVIDEND_FX_MIN} (multiply a per-penny rate by 100)"
        )


class DividendCreate(DividendBase):
    amount: Decimal = Field(..., gt=Decimal("0"), decimal_places=4)
    fee: Decimal = Field(default=Decimal("0"), ge=Decimal("0"), decimal_places=2)
    tax: Decimal = Field(default=Decimal("0"), ge=Decimal("0"), decimal_places=2)
    stock_dividend_shares: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def require_fx_rate_for_foreign_currency(self) -> Self:
        _require_fx_rate_for_foreign_currency(self.currency, self.fx_rate_to_twd)
        _reject_per_penny_gbp_dividend_fx(self.currency, self.fx_rate_to_twd)
        return self

class ReceiptConfirmation(BaseModel):
    receipt_date: date
    account_id: int = Field(gt=0)
    revision: int = Field(ge=1)


class DeductionsUpdate(BaseModel):
    fee: Decimal = Field(ge=Decimal("0"), decimal_places=2)
    tax: Decimal = Field(ge=Decimal("0"), decimal_places=2)
    revision: int = Field(ge=1)


class DividendMatchLine(BaseModel):
    """One line of ``dividend_match_service.match``: a share of a foreign estimate, a broker dividend row, or the
    pair of them. ``amount`` (in ``currency``) is added to the dividend totals on ``day`` only when ``counted``."""

    state: str  # matched | estimated | overdue | received_no_estimate | ambiguous | no_symbol | tax_without_dividend
    # ambiguous: several_candidates | amount_mismatch | currency_mismatch | payment_may_be_among_later_rows |
    # holder_unknown; tax_without_dividend: no_dividend_row | several_dividend_rows
    reason: Optional[str] = None
    counted: bool  # never true without a rate
    rate_source: str  # broker | estimate | dividend_row | none: whose exchange rate the line counts at
    broker: Optional[str] = None
    symbol: Optional[str] = None
    market: Optional[str] = None
    currency: str
    day: date
    amount: Decimal
    fx_rate_to_twd: Optional[Decimal] = None
    amount_twd: Optional[Decimal] = None
    broker_currency: Optional[str] = None
    dividend_id: Optional[int] = None
    ex_date: Optional[date] = None
    estimate: Optional[Decimal] = None  # this broker's share of the estimate, before tax
    cash_flow_id: Optional[int] = None
    paid_date: Optional[date] = None
    gross: Optional[Decimal] = None
    tax: Optional[Decimal] = None
    net: Optional[Decimal] = None
    tax_row_ids: List[int] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)


class Dividend(DividendBase):
    # Only GET /dividends fills it, and only for a foreign row: its shares, one per broker that held the symbol.
    match_lines: List[DividendMatchLine] = Field(default_factory=list)
    receipt_status: str = "legacy_unknown"
    payment_date: Optional[date] = None
    payment_date_source: Optional[str] = None
    receipt_date: Optional[date] = None
    receipt_account_id: Optional[int] = None
    revision: int = 1
    source_correction: Optional[dict] = None
    review_reason: Optional[str] = None
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


DividendUpdate = DividendCreate
DividendResponse = Dividend

# --- 計算後的模型 ---

class StockHolding(BaseModel):
    symbol: str
    market: str = "TW"
    name: Optional[str] = None
    total_quantity: Decimal
    avg_cost: Decimal
    current_price: Optional[Decimal]
    market_value: Optional[Decimal]
    unrealized_pnl: Decimal
    unrealized_pnl_percent: Decimal
    day_change_amount: Decimal = Decimal("0.0")      # 單日漲跌金額
    day_change_percent: Decimal = Decimal("0.0")     # 單日漲跌幅(%)
    day_pnl: Decimal = Decimal("0.0")                # 單日損益
    total_dividends: Decimal = Decimal("0.0")
    pending_dividends_net: Decimal = Decimal("0")
    estimated_pnl_with_dividends: Optional[Decimal] = None
    estimated_pnl_percent: Optional[Decimal] = None
    estimated_pnl_with_dividends_native: Optional[Decimal] = None
    estimated_pnl_percent_native: Optional[Decimal] = None
    total_pnl_with_dividend: Decimal # preserved recorded-only scope
    xirr: Optional[Decimal] = None   # 年化報酬率，如 0.1523 = 15.23%
    xirr_1m: Optional[Decimal] = None
    xirr_3m: Optional[Decimal] = None
    xirr_1y: Optional[Decimal] = None
    xirr_ytd: Optional[Decimal] = None
    period_return_1m: Optional[Decimal] = None
    period_return_3m: Optional[Decimal] = None
    period_return_ytd: Optional[Decimal] = None
    # TW rows intentionally leave native_* and live_fx_rate_to_twd as None; foreign rows carry yfinance native data.
    native_close: Optional[Decimal] = None
    native_currency: Optional[str] = None
    live_fx_rate_to_twd: Optional[Decimal] = None
    price_date: date | None = None
    # Native KPIs (foreign rows only). avg_cost_native: cost basis in native currency.
    avg_cost_native: Optional[Decimal] = None
    market_value_native: Optional[Decimal] = None
    unrealized_pnl_native: Optional[Decimal] = None
    unrealized_pnl_percent_native: Optional[Decimal] = None
    total_dividends_native: Optional[Decimal] = None
    total_pnl_with_dividend_native: Optional[Decimal] = None

class EstimatedMarketTotals(BaseModel):
    currency: Optional[str] = None
    market_value: Optional[Decimal] = None
    cost: Optional[Decimal] = None
    unrealized_pnl: Optional[Decimal] = None
    recorded_dividends: Optional[Decimal] = None
    pending_dividends_net: Decimal = Decimal("0")
    estimated_pnl_with_dividends: Optional[Decimal] = None
    estimated_pnl_percent: Optional[Decimal] = None


class UnpricedHolding(BaseModel):
    """A symbol held on a day with no price to value it at: no close on or before the day, or a close in a
    currency with no FX rate on or before the day. The snapshot row of that day counts it as 0."""

    symbol: str
    market: str
    reason: Literal["no_close_yet", "no_fx_rate"]


class IncompleteXirrWindow(BaseModel):
    """Why a window XIRR is withheld: its opening snapshot row, of ``opening_date``, left these holdings out."""

    opening_date: date
    unpriced: List[UnpricedHolding]


class PortfolioSummary(BaseModel):
    total_pending_dividends_net: Decimal = Decimal("0")
    estimated_pnl_with_dividends: Optional[Decimal] = None
    estimated_pnl_percent: Optional[Decimal] = None
    market_totals: dict[str, EstimatedMarketTotals] = Field(default_factory=dict)
    total_market_value: Decimal
    total_cost: Decimal
    total_unrealized_pnl: Decimal
    total_unrealized_pnl_percent: Decimal
    total_day_pnl: Decimal = Decimal("0.0")          # 投資組合今日總損益
    total_dividends: Decimal
    total_realized_pnl: Decimal = Decimal("0.0")     # 累積已實現損益（含當沖）
    total_cash_twd: Decimal = Decimal("0")
    futures_equity_twd: Decimal = Decimal("0")       # 永豐期貨權益 at today (spec §6.3); 0 before the first statement
    total_assets_twd: Decimal = Decimal("0")          # market value + cash + futures equity
    holdings: List[StockHolding]
    portfolio_xirr: Optional[Decimal] = None          # 整體投資組合年化報酬率
    portfolio_xirr_1m: Optional[Decimal] = None
    portfolio_xirr_3m: Optional[Decimal] = None
    portfolio_xirr_1y: Optional[Decimal] = None
    portfolio_xirr_ytd: Optional[Decimal] = None
    portfolio_period_return_1m: Optional[Decimal] = None
    portfolio_period_return_3m: Optional[Decimal] = None
    portfolio_period_return_ytd: Optional[Decimal] = None
    portfolio_period_return_start_1m: Optional[date] = None
    portfolio_period_return_start_3m: Optional[date] = None
    portfolio_period_return_start_ytd: Optional[date] = None
    # Windows whose figure above is withheld (None) because the opening row is too low; a window that merely has
    # no opening row is None and not listed here. Empty when nothing is withheld.
    portfolio_xirr_incomplete: dict[Literal["1m", "3m", "1y", "ytd"], IncompleteXirrWindow] = Field(
        default_factory=dict
    )
    # The owner's own remark on the lifetime figure (``portfolio_xirr``), from the setting
    # ``PORTFOLIO_LIFETIME_XIRR_NOTE``; None when the setting is empty. Plain text, one line.
    portfolio_xirr_note: Optional[str] = None
    quotes_status: Literal["ok", "partial", "unavailable"] = "ok"


class ExDividendRecord(BaseModel):
    symbol: str
    name: str
    ex_dividend_date: Optional[date] = None     # 除息日
    ex_rights_date: Optional[date] = None       # 除權日
    cash_dividend: Optional[str] = None         # 現金股利（字串保留原始精度）
    stock_dividend: Optional[str] = None        # 股票股利


# Sort field allowlists for paginated list endpoints. Server validates the
# `sort` query param against these; UI option keys must be a subset.
TransactionSortField = Literal["trade_date", "symbol", "type", "price", "quantity"]
DividendSortField = Literal["ex_dividend_date", "symbol", "amount", "source"]


class PagedTransactions(BaseModel):
    items: List[Transaction]
    total: int


class PagedDividends(BaseModel):
    items: List[Dividend]
    total: int
    # Broker dividend and tax rows that are on no item: received without an estimate, ambiguous, without a
    # symbol, or tax no dividend row answers for. All of them, whatever the filters and the page.
    broker_only_lines: List[DividendMatchLine] = Field(default_factory=list)


class BrokerCashFlowIn(BaseModel):
    broker: Broker
    date: date
    type: BrokerCashFlowType
    amount: Decimal
    currency: str
    fx_rate_to_twd: Optional[Decimal] = None
    note: Optional[str] = None
    import_fingerprint: Optional[str] = None
    # The security the row is about; optional. Stored for a foreign broker's row, upper case.
    symbol: Optional[str] = Field(default=None, max_length=32)

    @model_validator(mode="after")
    def normalize_currency(self) -> Self:
        self.currency = (self.currency or "TWD").strip().upper()
        return self


class BrokerCashFlowOut(BrokerCashFlowIn):
    id: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class BrokerCashFlowRow(BaseModel):
    """One stored broker cash row as ``GET /broker-cash-flows/rows`` lists it. The import fingerprint and the
    rate columns are left out on purpose."""

    id: int
    broker: Broker
    date: date
    type: BrokerCashFlowType
    amount: Decimal
    currency: str
    note: Optional[str] = None
    symbol: Optional[str] = None  # the security the row is about, as stored; null when the row has none
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("amount")
    def _amount_as_stored(self, value: Decimal) -> str:
        # Signed, with the four decimals of the column, whatever the database driver hands back.
        return format(value.quantize(Decimal("0.0001")), "f")


class BrokerCashFlowRowsPage(BaseModel):
    items: List[BrokerCashFlowRow]
    total: int
    offset: int
    limit: int


class BrokerCashBalance(BaseModel):
    broker: Broker
    currency: str
    balance: Decimal
    as_of_date: date
