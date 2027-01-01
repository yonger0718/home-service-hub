from sqlalchemy.orm import Session
from sqlalchemy import Column, func
from typing import Dict, Iterable, List, Literal, Optional, Tuple
from datetime import date as date_type, datetime, timedelta, timezone
from dataclasses import dataclass, field

_ONE_DAY = timedelta(days=1)
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
import logging
import math
import os
from dateutil.relativedelta import relativedelta
from ..models.cash_transaction import CashTxnSource, CashTransaction
from ..models import portfolio as models
from ..models.corporate_action import CorporateAction
from ..models.portfolio_snapshot import PortfolioSnapshot
from ..models.price_history import PriceHistory
from ..schemas import portfolio as schemas
from .twse_service import get_stock_quotes
from . import symbol_map_service
from . import cash_account_service
from . import dividend_match_service
from . import sinopac_futures_series
from . import unpriced_holdings
from .quotes import fx_rate_service as live_fx_rate_service
from shared_lib import get_tracer
tracer = get_tracer("stock-portfolio-service")
logger = logging.getLogger(__name__)

_XIRR_WINDOWS: Tuple[Literal["1m", "3m", "1y", "ytd"], ...] = (
    "1m",
    "3m",
    "1y",
    "ytd",
)
_PERIOD_RETURN_WINDOWS: Tuple[Literal["1m", "3m", "ytd"], ...] = (
    "1m",
    "3m",
    "ytd",
)


class _AdjustedTransaction:
    """Read-only view of a Transaction with a corporate-action factor applied.

    The view duck-types ``models.Transaction`` over the fields the
    aggregation logic touches. ``quantity`` is multiplied by ``factor`` and
    ``price`` is divided by it; cost basis (qty * price) is preserved.
    Fees and taxes stay nominal.
    """

    __slots__ = ("_base", "_factor")

    def __init__(self, base: models.Transaction, factor: Decimal):
        self._base = base
        self._factor = factor

    @property
    def id(self):
        return self._base.id

    @property
    def symbol(self):
        return self._base.symbol

    @property
    def market(self):
        return getattr(self._base, "market", "TW")

    @property
    def name(self):
        return self._base.name

    @property
    def type(self):
        return self._base.type

    @property
    def trade_date(self):
        return self._base.trade_date

    @property
    def quantity(self):
        if self._factor == 1:
            return self._base.quantity
        return Decimal(self._base.quantity) * self._factor

    @property
    def price(self):
        if self._factor == 1:
            return self._base.price
        return self._base.price / self._factor

    @property
    def currency(self):
        return getattr(self._base, "currency", "TWD")

    @property
    def fx_rate_to_twd(self):
        return getattr(self._base, "fx_rate_to_twd", None)

    @property
    def fee(self):
        return self._base.fee

    @property
    def tax(self):
        return self._base.tax

    @property
    def position_side(self):
        return getattr(self._base, "position_side", models.PositionSide.LONG)

    @property
    def is_day_trade(self):
        return getattr(self._base, "is_day_trade", False)

    @property
    def broker(self):
        return getattr(self._base, "broker", None)


def _factor_for_trade(actions: List[CorporateAction], trade_date) -> Decimal:
    """Cumulative product of every action strictly AFTER trade_date."""
    target = trade_date.date() if hasattr(trade_date, "date") else trade_date
    factor = Decimal(1)
    for action in actions:
        if action.effective_date > target:
            factor *= action.ratio
    return factor


def _row_market(row: object) -> str:
    return str(getattr(row, "market", "TW") or "TW").strip().upper()


def _normalize_symbol_for_market(symbol: str, market: Optional[str] = None) -> str:
    return schemas._normalize_symbol(symbol, market)


def _symbol_market_key(row: object) -> tuple[str, str]:
    market = _row_market(row)
    return (_normalize_symbol_for_market(str(getattr(row, "symbol", "")), market), market)


def _apply_corp_action_factors(
    transactions: List[models.Transaction],
    actions_by_symbol: Optional[Dict[tuple[str, str], List[CorporateAction]]],
) -> List:
    """Return transactions (or adjusted views) with factor applied."""
    if not actions_by_symbol:
        return list(transactions)
    adjusted: list = []
    for txn in transactions:
        sym_actions = actions_by_symbol.get(_symbol_market_key(txn), None)
        if not sym_actions:
            adjusted.append(txn)
            continue
        factor = _factor_for_trade(sym_actions, txn.trade_date)
        if factor == 1:
            adjusted.append(txn)
        else:
            adjusted.append(_AdjustedTransaction(txn, factor))
    return adjusted


def _load_corp_actions_by_symbol(db: Session) -> Dict[tuple[str, str], List[CorporateAction]]:
    rows = (
        db.query(CorporateAction)
        .order_by(CorporateAction.effective_date.asc(), CorporateAction.id.asc())
        .all()
    )
    grouped: Dict[tuple[str, str], List[CorporateAction]] = {}
    for row in rows:
        grouped.setdefault(_symbol_market_key(row), []).append(row)
    return grouped


def _load_adjusted_transactions(db: Session) -> List:
    """Load transactions in the portfolio-summary order with split factors applied."""
    transactions = (
        db.query(models.Transaction)
        .order_by(
            models.Transaction.trade_date,
            models.Transaction.type.asc(),
            models.Transaction.id,
        )
        .all()
    )
    return _apply_corp_action_factors(transactions, _load_corp_actions_by_symbol(db))


def _calculate_xirr(cash_flows: List[Tuple[date_type, Decimal]]) -> Optional[Decimal]:
    """
    Compute XIRR from a list of (date, amount) pairs.
    Returns None if calculation is impossible or fails.
    - amounts < 0: outflows (buy)
    - amounts > 0: inflows (sell, dividend, terminal market value)

    Decimal/float boundary: ``pyxirr`` requires IEEE-754 ``float`` inputs and
    returns a ``float``. We coerce here with ``float(cf[1])`` and convert
    back via ``Decimal(str(round(result, 6)))``. For portfolio values within
    ~15 significant digits this is safe; the round at 6 decimal places is
    the canonical XIRR display precision (annualised return).
    """
    if len(cash_flows) < 2:
        return None

    dates = [cf[0] for cf in cash_flows]
    if len(set(dates)) < 2:
        return None

    if cash_flows[-1][1] <= Decimal("0"):
        return None

    try:
        from pyxirr import xirr as _xirr
        result = _xirr(
            [cf[0] for cf in cash_flows],
            [float(cf[1]) for cf in cash_flows],  # required: pyxirr is float-only
        )
        if result is None or not isinstance(result, float):
            return None
        if math.isnan(result) or math.isinf(result):
            return None
        return Decimal(str(round(result, 6)))
    except Exception:
        return None


def _window_start(
    today: date_type,
    window: Literal["1m", "3m", "1y", "ytd"],
) -> date_type:
    if window == "1m":
        return today - relativedelta(months=1)
    if window == "3m":
        return today - relativedelta(months=3)
    if window == "1y":
        return today - relativedelta(years=1)
    return date_type(today.year, 1, 1)


def _windowed_flows(
    window_start: date_type,
    today: date_type,
    cashflows: List[Tuple[date_type, Decimal]],
    opening_mv: Optional[Decimal],
    closing_mv: Decimal,
    *,
    opening_date: Optional[date_type] = None,
) -> List[Tuple[date_type, Decimal]]:
    """Build the ordered cashflow series of a window: opening value, in-window flows, closing value."""
    windowed_flows: List[Tuple[date_type, Decimal]] = []
    opening_day = opening_date if opening_date is not None else window_start
    if opening_mv is not None and opening_mv > Decimal("0"):
        windowed_flows.append((opening_day, -opening_mv))

    windowed_flows.extend(
        sorted(
            [
                (cf_date, amount)
                for cf_date, amount in cashflows
                if (opening_date < cf_date if opening_date is not None else window_start <= cf_date)
                and cf_date <= today
            ],
            key=lambda item: item[0],
        )
    )
    windowed_flows.append((today, closing_mv))
    return windowed_flows


def _windowed_first_day(
    window_start: date_type,
    today: date_type,
    cashflows: List[Tuple[date_type, Decimal]],
    opening_mv: Optional[Decimal],
    *,
    opening_date: Optional[date_type] = None,
) -> date_type:
    """Date of the first flow in ``_windowed_flows`` without rebuilding or sorting the flow list."""
    opening_day = opening_date if opening_date is not None else window_start
    if opening_mv is not None and opening_mv > Decimal("0"):
        return opening_day
    in_window_dates = (
        cf_date
        for cf_date, _ in cashflows
        if (opening_date < cf_date if opening_date is not None else window_start <= cf_date)
        and cf_date <= today
    )
    return min(in_window_dates, default=today)


def _period_return(
    xirr: Optional[Decimal],
    first_day: date_type,
    last_day: date_type,
) -> Optional[Decimal]:
    """Un-annualise ``xirr`` over ``[first_day, last_day]``: ``(1 + xirr) ** (days / 365) - 1``.

    Returns ``None`` when ``xirr`` is ``None``, ``days <= 0``, or the result is not finite.
    """
    if xirr is None:
        return None
    days = (last_day - first_day).days
    if days <= 0:
        return None
    base = 1.0 + float(xirr)
    if base < 0.0:
        return None
    try:
        result = base ** (days / 365.0) - 1.0
    except (OverflowError, ValueError):
        return None
    if math.isnan(result) or math.isinf(result):
        return None
    return Decimal(str(round(result, 6)))


def _calculate_windowed_xirr(
    window_start: date_type,
    today: date_type,
    cashflows: List[Tuple[date_type, Decimal]],
    opening_mv: Optional[Decimal],
    closing_mv: Decimal,
    *,
    opening_date: Optional[date_type] = None,
) -> Optional[Decimal]:
    """XIRR of a window: the opening value put in, the flows of the window, ``closing_mv`` taken out today.

    Two ways to open, and in both every flow is counted once:

    - ``opening_date`` not given (a holding's window): ``opening_mv`` is the position held before
      ``window_start`` (``_quantity_at_window_start``) and the flows are those of ``window_start`` to today,
      the first day included.
    - ``opening_date`` given (the portfolio's window): ``opening_mv`` is an end-of-day figure of that day, a
      snapshot row's market value. What was traded or paid on that day is in it or behind it, so the value is
      dated that day and the flows are those after it, up to today (#608). The day may lie before
      ``window_start`` when no row exists for the first day; the flows in between then count too.
    """
    return _calculate_xirr(
        _windowed_flows(
            window_start,
            today,
            cashflows,
            opening_mv,
            closing_mv,
            opening_date=opening_date,
        )
    )


def _quantity_at_window_start(
    transactions: List[models.Transaction],
    symbol: str,
    market: str | date_type,
    window_start: Optional[date_type] = None,
) -> Decimal:
    if window_start is None:
        window_start = market  # type: ignore[assignment]
        market = "TW"
    normalized = _normalize_symbol_for_market(symbol, market)
    normalized_market = (market or "TW").strip().upper()
    quantity = Decimal("0")
    for transaction in transactions:
        t_side = getattr(transaction, "position_side", None) or models.PositionSide.LONG
        if not isinstance(t_side, models.PositionSide):
            t_side = models.PositionSide(t_side)
        if t_side is not models.PositionSide.LONG:
            continue

        if _symbol_market_key(transaction) != (normalized, normalized_market):
            continue

        trade_date = (
            transaction.trade_date.date()
            if hasattr(transaction.trade_date, "date")
            else transaction.trade_date
        )
        if trade_date >= window_start:
            continue

        signed_quantity = Decimal(transaction.quantity)
        if transaction.type == models.TransactionType.BUY:
            quantity += signed_quantity
        elif transaction.type == models.TransactionType.SELL:
            quantity -= signed_quantity
    return quantity


def _lookup_window_open_price(
    db: Session,
    symbol: str,
    market: str | date_type,
    window_start: Optional[date_type] = None,
) -> Optional[Decimal]:
    if window_start is None:
        window_start = market  # type: ignore[assignment]
        market = "TW"
    row = (
        db.query(PriceHistory)
        .filter(PriceHistory.symbol == _normalize_symbol_for_market(symbol, market))
        .filter(PriceHistory.market == (market or "TW").upper())
        .filter(PriceHistory.date <= window_start)
        .filter(PriceHistory.date >= window_start - timedelta(days=7))
        .order_by(PriceHistory.date.desc())
        .first()
    )
    return row.close if row is not None else None


@dataclass
class TwCloseCarry:
    """Asks ``get_portfolio_summary`` to value a TW holding that has no live quote at its last stored close on or
    before ``as_of``. ``used`` then holds ``(symbol, market, close_date)`` of each holding it valued that way.

    Only the daily snapshot asks (#604): its row is read for years, the dashboard is read now and keeps showing
    such a holding as not quoted."""

    as_of: date_type
    used: List[Tuple[str, str, date_type]] = field(default_factory=list)


def _last_stored_close(
    db: Session, symbol: str, market: str, as_of: date_type
) -> Optional[Tuple[Decimal, date_type]]:
    """The symbol's latest close above zero on or before ``as_of`` with its date, however old: the close the
    snapshot replay values the same day at."""
    row = (
        db.query(PriceHistory.close, PriceHistory.date)
        .filter(PriceHistory.symbol == _normalize_symbol_for_market(symbol, market))
        .filter(PriceHistory.market == (market or "TW").upper())
        .filter(PriceHistory.date <= as_of)
        .filter(PriceHistory.close > 0)
        .order_by(PriceHistory.date.desc())
        .first()
    )
    return (Decimal(row.close), row.date) if row is not None else None


def sanitize_symbol(symbol: str) -> str:
    """
    清理股票代碼：移除 .TW, .TWO (不分大小寫) 並轉為大寫，只保留前面的代碼。
    例如: 0050.TW -> 0050
    """
    if not symbol:
        return ""
    return symbol.split('.')[0].upper().strip()


def _escape_like_prefix(value: str) -> str:
    """Escape SQL LIKE wildcards so user input is matched literally.

    Without this, a ``%`` or ``_`` in the input would silently turn into
    wildcards in the ILIKE pattern. Backslash is escaped first so it
    cannot consume the escapes added afterwards.
    """
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _resolve_sort_trade_date(
    trade_date: datetime,
) -> datetime:
    if trade_date.tzinfo is None:
        return trade_date
    return trade_date.astimezone(timezone.utc).replace(tzinfo=None)


def _trade_calendar_date(trade_date: datetime) -> date_type:
    """Calendar date used for day-trade bucketing.

    Normalises to UTC date (matches ``_resolve_sort_trade_date``). TW trading
    hours run 01:00-05:30 UTC, so the UTC date matches the TW market date.
    """

    return _resolve_sort_trade_date(trade_date).date()


def _is_odd_lot(quantity: object) -> bool:
    quantity_dec = Decimal(quantity)
    return quantity_dec < Decimal("1000") or quantity_dec % Decimal("1000") != 0


def _recompute_day_trade_flags(
    db: Session, symbol: str, calendar_date: date_type
) -> None:
    """Flip ``is_day_trade`` for every transaction in the (symbol, date) bucket.

    A transaction is a day-trade when the same TW-market symbol has BOTH a
    BUY and a SELL on the same calendar trade date. Foreign-market rows in
    the same symbol/date bucket are always cleared. Caller commits.
    """

    normalized = sanitize_symbol(symbol)
    day_start = datetime.combine(calendar_date, datetime.min.time(), tzinfo=timezone.utc)
    day_end = day_start + _ONE_DAY
    rows = (
        db.query(models.Transaction)
        .filter(models.Transaction.symbol == normalized)
        .filter(models.Transaction.trade_date >= day_start)
        .filter(models.Transaction.trade_date < day_end)
        .all()
    )
    # _trade_calendar_date normalises to UTC date; rows already bounded above.
    bucket = [
        row for row in rows
        if _trade_calendar_date(row.trade_date) == calendar_date
    ]
    tw_bucket = [
        row for row in bucket
        if (getattr(row, "market", "TW") or "TW").upper() == "TW"
    ]
    board_lot = [row for row in tw_bucket if not _is_odd_lot(row.quantity)]
    has_buy = any(row.type == models.TransactionType.BUY for row in board_lot)
    has_sell = any(row.type == models.TransactionType.SELL for row in board_lot)
    marker_present = any(
        getattr(row, "broker_day_trade_marker", None) in {"沖買", "沖賣"}
        for row in board_lot
    )
    if marker_present:
        board_flag = all(
            symbol_map_service.is_day_trade_eligible(
                db, normalized, getattr(row, "instrument_type", None)
            )
            for row in board_lot
        )
    elif has_buy and has_sell:
        board_flag = all(
            symbol_map_service.is_day_trade_eligible(
                db, normalized, getattr(row, "instrument_type", None)
            )
            for row in board_lot
        )
    else:
        board_flag = False
    for row in bucket:
        is_tw = (getattr(row, "market", "TW") or "TW").upper() == "TW"
        new_flag = is_tw and not _is_odd_lot(row.quantity) and board_flag
        if row.is_day_trade != new_flag:
            row.is_day_trade = new_flag


def _ledger_guard_order(entry: Dict[str, object]) -> tuple:
    """LONG rows as ``_load_adjusted_transactions`` reads them: time, buys first, id. SHORT rows: time, id."""
    long_buy = (
        models.PositionSide(entry.get("position_side", models.PositionSide.LONG)) is models.PositionSide.LONG
        and entry["type"] == models.TransactionType.BUY
    )
    return (entry["sort_trade_date"], 0 if long_buy else 1, entry["sort_id"])


def _validate_symbol_ledger(
    symbol: str, ledger_entries: List[Dict[str, object]], *, long_tolerance: Decimal = Decimal("0")
) -> None:
    """Raise when a row sells or covers more than is open; LONG may end below zero by less than the tolerance."""
    long_qty = Decimal("0")
    short_qty = Decimal("0")

    for entry in sorted(ledger_entries, key=_ledger_guard_order):
        quantity = Decimal(entry["quantity"])
        side = entry.get("position_side", models.PositionSide.LONG)
        if not isinstance(side, models.PositionSide):
            side = models.PositionSide(side)
        is_buy = entry["type"] == models.TransactionType.BUY

        if side is models.PositionSide.LONG and is_buy:
            long_qty += quantity
            continue
        if side is models.PositionSide.SHORT and not is_buy:
            short_qty += quantity
            continue

        if side is models.PositionSide.LONG:
            available = long_qty
            long_qty -= quantity
            if long_qty >= 0 or -long_qty < long_tolerance:
                continue
            if available <= 0:
                raise ValueError(
                    f"Cannot sell {_display_quantity(quantity)} shares of {symbol} without holdings"
                )
            raise ValueError(
                f"Cannot sell {_display_quantity(quantity)} shares of {symbol}; "
                f"only {_display_quantity(available)} available"
            )

        available = short_qty
        short_qty -= quantity
        if short_qty >= 0:
            continue
        if available <= 0:
            raise ValueError(
                f"Cannot cover {_display_quantity(quantity)} shares of {symbol} without open short"
            )
        raise ValueError(
            f"Cannot cover {_display_quantity(quantity)} shares of {symbol}; "
            f"only {_display_quantity(available)} open short"
        )


def _display_quantity(value: Decimal) -> str:
    if value == value.to_integral_value():
        return str(value.to_integral_value())
    return format(value.normalize(), "f")


def _validate_transaction_ledger(
    db: Session,
    transaction_data: Dict[str, object],
    existing_transaction: Optional[models.Transaction] = None,
) -> None:
    proposed_market = str(transaction_data.get("market", "TW") or "TW").upper()
    proposed_symbol = _normalize_symbol_for_market(
        str(transaction_data["symbol"]), proposed_market
    )
    keys_to_validate = {(proposed_symbol, proposed_market)}
    if existing_transaction is not None:
        keys_to_validate.add(
            (
                _normalize_symbol_for_market(
                    existing_transaction.symbol,
                    getattr(existing_transaction, "market", "TW"),
                ),
                _row_market(existing_transaction),
            )
        )

    ledger_map: Dict[tuple[str, str], List[Dict[str, object]]] = {
        key: [] for key in keys_to_validate
    }
    persisted_transactions = (
        db.query(models.Transaction)
        .order_by(models.Transaction.trade_date, models.Transaction.id)
        .all()
    )

    for transaction in persisted_transactions:
        if existing_transaction is not None and transaction.id == existing_transaction.id:
            continue

        key = _symbol_market_key(transaction)
        if key not in keys_to_validate:
            continue

        ledger_map[key].append(
            {
                "sort_trade_date": _resolve_sort_trade_date(transaction.trade_date),
                "sort_id": transaction.id,
                "type": transaction.type,
                "position_side": getattr(
                    transaction, "position_side", models.PositionSide.LONG
                ),
                "quantity": transaction.quantity,
            }
        )

    proposed_side_raw = transaction_data.get("position_side", models.PositionSide.LONG)
    proposed_side = (
        proposed_side_raw
        if isinstance(proposed_side_raw, models.PositionSide)
        else models.PositionSide(
            getattr(proposed_side_raw, "value", proposed_side_raw)
        )
    )
    ledger_map[(proposed_symbol, proposed_market)].append(
        {
            "sort_trade_date": _resolve_sort_trade_date(transaction_data["trade_date"]),
            "sort_id": existing_transaction.id if existing_transaction is not None else float("inf"),
            "type": models.TransactionType(
                getattr(transaction_data["type"], "value", transaction_data["type"])
            ),
            "position_side": proposed_side,
            "quantity": transaction_data["quantity"],
        }
    )

    for (symbol, _market), entries in ledger_map.items():
        _validate_symbol_ledger(symbol, entries)


def _aggregate_active_holdings(
    transactions: List[models.Transaction],
    actions_by_symbol: Optional[Dict[tuple[str, str], List[CorporateAction]]] = None,
) -> Dict[tuple[str, str], Dict[str, object]]:
    holdings: Dict[tuple[str, str], Dict[str, object]] = {}

    adjusted = _apply_corp_action_factors(transactions, actions_by_symbol)

    for transaction in sorted(
        adjusted,
        key=lambda item: (_resolve_sort_trade_date(item.trade_date), item.id or float("inf")),
    ):
        t_side = getattr(transaction, "position_side", None) or models.PositionSide.LONG
        if not isinstance(t_side, models.PositionSide):
            t_side = models.PositionSide(t_side)
        if t_side is not models.PositionSide.LONG:
            continue

        key = _symbol_market_key(transaction)
        symbol, market = key
        if key not in holdings:
            holdings[key] = {
                "symbol": symbol,
                "market": market,
                "name": transaction.name,
                "total_quantity": Decimal("0"),
            }

        holdings[key]["total_quantity"] += (
            Decimal(transaction.quantity)
            if transaction.type == models.TransactionType.BUY
            else -Decimal(transaction.quantity)
        )
        if transaction.name and not holdings[key]["name"]:
            holdings[key]["name"] = transaction.name

    return {
        key: holding
        for key, holding in holdings.items()
        if Decimal(holding["total_quantity"]) > 0
    }


def get_active_holdings(db: Session) -> Dict[str, Dict[str, object]]:
    transactions = (
        db.query(models.Transaction)
        .order_by(models.Transaction.trade_date, models.Transaction.id)
        .all()
    )
    active = _aggregate_active_holdings(transactions, _load_corp_actions_by_symbol(db))
    return {
        symbol: holding
        for (symbol, market), holding in active.items()
        if market == "TW"
    }


def _get_quote_status(active_symbols: List[str], quotes: Dict[str, Dict]) -> str:
    if not active_symbols:
        return "ok"
    if not quotes:
        return "unavailable"
    if len(quotes) < len(active_symbols):
        return "partial"
    return "ok"


LIFETIME_XIRR_NOTE_ENV = "PORTFOLIO_LIFETIME_XIRR_NOTE"
LIFETIME_XIRR_NOTE_MAX_CHARS = 200


def lifetime_xirr_note() -> Optional[str]:
    """The remark shown beside the lifetime XIRR, from the setting ``PORTFOLIO_LIFETIME_XIRR_NOTE``.

    The setting is free text the owner writes on the host; nothing in the service depends on what it says. It is
    read each time, so a change needs a restart only as far as the process environment does. Every run of white
    space, line breaks included, becomes one space and the ends are trimmed, so the note is one line. Unset,
    empty or only white space: no note (``None``). Longer than ``LIFETIME_XIRR_NOTE_MAX_CHARS`` characters: cut
    to that length, the last character an ellipsis, so a reader can tell it was cut.
    """
    text = " ".join((os.getenv(LIFETIME_XIRR_NOTE_ENV) or "").split())
    if not text:
        return None
    if len(text) > LIFETIME_XIRR_NOTE_MAX_CHARS:
        return text[: LIFETIME_XIRR_NOTE_MAX_CHARS - 1].rstrip() + "…"
    return text


def _env_decimal(name: str, default: str) -> Decimal:
    val = os.getenv(name)
    if not val:
        return Decimal(default)
    try:
        return Decimal(str(val))
    except Exception:
        return Decimal(default)


def _estimate_sell_costs(gross_market_value: Decimal) -> Decimal:
    """
    估算券商賣出成本（手續費 + 證交稅），預設口徑:
    - 手續費: 0.1425% * 2.8折 = 0.0399%
    - 證交稅: 0.1% (ETF 常見口徑)
    - 成本採整數元無條件捨去
    - 最低手續費: 1 元（國泰證券 2.8 折期間電子下單低消 1 元；
      若實際扣費為 0 元的小額部位，估算仍保留 1 元偏保守）
    可用環境變數覆蓋:
    PORTFOLIO_SELL_FEE_RATE_BASE, PORTFOLIO_SELL_FEE_DISCOUNT,
    PORTFOLIO_SELL_TAX_RATE, PORTFOLIO_SELL_MIN_FEE
    """
    fee_rate_base = _env_decimal("PORTFOLIO_SELL_FEE_RATE_BASE", "0.001425")
    fee_discount = _env_decimal("PORTFOLIO_SELL_FEE_DISCOUNT", "0.28")
    tax_rate = _env_decimal("PORTFOLIO_SELL_TAX_RATE", "0.001")
    min_fee = _env_decimal("PORTFOLIO_SELL_MIN_FEE", "1")
    fee = (gross_market_value * fee_rate_base * fee_discount).quantize(Decimal("1"), rounding=ROUND_DOWN)
    if gross_market_value > 0:
        fee = max(fee, min_fee)
    tax = (gross_market_value * tax_rate).quantize(Decimal("1"), rounding=ROUND_DOWN)
    return fee + tax


_CENT = Decimal("0.01")
_PRICE_TWD_QUANT = Decimal("0.00000001")


def holding_market_value(
    market: Optional[str],
    qty: Decimal,
    close: Decimal,
    fx: Decimal = Decimal("1"),
) -> Tuple[Decimal, Decimal, Decimal]:
    """Value one holding in TWD as ``(gross, sell_costs, net)``.

    Shared by ``get_portfolio_summary`` (live dashboard and daily snapshot) and
    ``networth_backfill_service.replay_snapshots_range`` so every snapshot writer
    uses the same market-value definition (#628):
    - Taiwan (``TW``): ``gross = (qty * close * fx).quantize(0.01, ROUND_HALF_UP)``,
      ``sell_costs = _estimate_sell_costs(gross)``,
      ``net = (gross - sell_costs).quantize(0.01, ROUND_HALF_UP)``.
    - Foreign (non-``TW``): converts native unit close to TWD at 8 decimal places
      (``(close * fx).quantize(0.00000001, ROUND_HALF_UP)``), then
      ``gross = (qty * unit_price_twd).quantize(0.01, ROUND_HALF_UP)``,
      ``sell_costs = Decimal("0")``, ``net = gross``.
    """
    normalized_market = (market or "TW").strip().upper()
    qty_dec = Decimal(qty)
    close_dec = Decimal(close)
    fx_dec = Decimal(fx)
    if normalized_market == "TW":
        gross = (qty_dec * close_dec * fx_dec).quantize(
            _CENT, rounding=ROUND_HALF_UP
        )
        sell_costs = _estimate_sell_costs(gross)
        net = (gross - sell_costs).quantize(_CENT, rounding=ROUND_HALF_UP)
        return gross, sell_costs, net

    unit_price_twd = (close_dec * fx_dec).quantize(
        _PRICE_TWD_QUANT, rounding=ROUND_HALF_UP
    )
    gross = (qty_dec * unit_price_twd).quantize(_CENT, rounding=ROUND_HALF_UP)
    return gross, Decimal("0"), gross


def _pence_divisor(currency: Optional[str]) -> Decimal:
    """Minor-unit divisor for a stored amount: 100 for LSE pence, else 1.

    Only the exact (stripped) token ``'GBp'`` means pence — ``'GBP'`` is
    pounds and must never be divided. Canonical helper for every TWD
    valuation of a dividend (#115).

    Unit asymmetry — dividends ONLY: GBp dividend rows store
    ``fx_rate_to_twd`` per POUND (``foreign_dividend_service._fx_rate_on_or_before``
    looks up the GBP rate), so their pence amount must be ÷100 first. GBp
    transactions instead store ``fx_rate_to_twd`` per PENNY (the fx lookup
    router divides the GBP rate by 100), so ``_row_price_twd``, transaction
    cost basis and market-value paths must never use this divisor.
    """
    return Decimal("100") if (currency or "").strip() == "GBp" else Decimal("1")


def _dividend_amount_twd(row: models.Dividend) -> Decimal:
    raw_currency = (getattr(row, "currency", "TWD") or "TWD").strip()
    fx_rate = getattr(row, "fx_rate_to_twd", None)
    if raw_currency.upper() != "TWD" and fx_rate is None:
        raise ValueError(
            f"missing fx_rate_to_twd for dividend "
            f"(id={getattr(row, 'id', None)!r}, symbol={row.symbol!r}, "
            f"ex_dividend_date={row.ex_dividend_date!r})"
        )
    # Stored GBp rows stay in pence; value them in pounds before the GBP rate.
    amount = Decimal(row.amount) / _pence_divisor(raw_currency)
    if fx_rate is None:
        return amount
    return amount * Decimal(fx_rate)


def _row_price_twd(row: object) -> Decimal:
    # GBp transactions store fx_rate_to_twd per penny; never apply _pence_divisor here.
    price = Decimal(getattr(row, "price"))
    fx_rate = getattr(row, "fx_rate_to_twd", None)
    if fx_rate is None:
        return price
    return price * Decimal(fx_rate)


def _row_money_twd(row: object, raw_value: object) -> Decimal:
    value = Decimal(raw_value or "0")
    fx_rate = getattr(row, "fx_rate_to_twd", None)
    if fx_rate is None:
        return value
    return value * Decimal(fx_rate)


def long_trade_flows(
    adjusted_transactions: Iterable[object],
) -> List[Tuple[Tuple[str, str], date_type, Decimal]]:
    """Return long-side XIRR trade flows in ledger order as ``((symbol, market), day, amount_twd)``.

    Matches the summary's long-position trade-flow rule:
    - SHORT rows emit nothing and leave long running quantity unchanged.
    - BUY emits ``-(quantity * _row_price_twd(t) + fee_twd + tax_twd)`` and
      adds ``quantity`` to the key's running quantity.
    - SELL emits ``quantity * _row_price_twd(t) - fee_twd - tax_twd`` and
      subtracts the full ``quantity`` only when the key's running quantity is
      above 0 beforehand; otherwise it emits nothing and changes nothing.
    """
    running_qty: Dict[Tuple[str, str], Decimal] = {}
    flows: List[Tuple[Tuple[str, str], date_type, Decimal]] = []

    for t in adjusted_transactions:
        t_side = getattr(t, "position_side", None) or models.PositionSide.LONG
        if not isinstance(t_side, models.PositionSide):
            t_side = models.PositionSide(t_side)
        if t_side is not models.PositionSide.LONG:
            continue

        key = _symbol_market_key(t)
        price_twd = _row_price_twd(t)
        fee_twd = _row_money_twd(t, t.fee)
        tax_twd = _row_money_twd(t, t.tax)
        tx_qty = Decimal(t.quantity)
        cf_date = (
            t.trade_date.date() if hasattr(t.trade_date, "date") else t.trade_date
        )

        if t.type == models.TransactionType.BUY:
            running_qty[key] = running_qty.get(key, Decimal("0")) + tx_qty
            outflow = -((tx_qty * price_twd) + fee_twd + tax_twd)
            flows.append((key, cf_date, outflow))
        elif t.type == models.TransactionType.SELL:
            if running_qty.get(key, Decimal("0")) > 0:
                running_qty[key] -= tx_qty
                inflow = (tx_qty * price_twd) - fee_twd - tax_twd
                flows.append((key, cf_date, inflow))

    return flows


@dataclass(frozen=True)
class _ForeignRevalue:
    market_value_twd: Optional[Decimal]
    current_price_twd: Optional[Decimal]
    native_close: Optional[Decimal]
    native_currency: Optional[str]
    live_fx_rate_to_twd: Optional[Decimal]
    prev_close_twd: Optional[Decimal] = None
    prev_native_close: Optional[Decimal] = None
    price_date: Optional[date_type] = None

    @property
    def available(self) -> bool:
        return self.market_value_twd is not None


def _revalue_foreign_holding(db: Session, holding: Dict[str, object]) -> _ForeignRevalue:
    symbol = str(holding["symbol"])
    market = str(holding["market"])
    rows = (
        db.query(PriceHistory)
        .filter(PriceHistory.symbol == symbol)
        .filter(PriceHistory.market == market)
        .order_by(PriceHistory.date.desc())
        .limit(2)
        .all()
    )
    if not rows or rows[0].close is None:
        return _ForeignRevalue(
            market_value_twd=None,
            current_price_twd=None,
            native_close=None,
            native_currency=None,
            live_fx_rate_to_twd=None,
        )

    row = rows[0]
    native_close = Decimal(row.close)
    price_date = row.date
    native_currency = str(getattr(row, "currency", "TWD") or "TWD").strip()
    if native_currency == "GBp":
        native_close_in_base = native_close / Decimal("100")
        base_currency = "GBP"
    else:
        native_close_in_base = native_close
        base_currency = native_currency.upper()

    from . import portfolio_snapshot_service

    live_fx = live_fx_rate_service.get_rate(db, base_currency, portfolio_snapshot_service._today_tw())
    if live_fx is None:
        return _ForeignRevalue(
            market_value_twd=None,
            current_price_twd=None,
            native_close=native_close,
            native_currency=native_currency,
            live_fx_rate_to_twd=None,
            price_date=price_date,
        )

    current_price_twd = (native_close_in_base * live_fx).quantize(
        _PRICE_TWD_QUANT, rounding=ROUND_HALF_UP
    )
    _gross, _sell_costs, market_value_twd = holding_market_value(
        market, Decimal(holding["total_quantity"]), native_close_in_base, live_fx
    )

    prev_close_twd: Optional[Decimal] = None
    prev_native_close: Optional[Decimal] = None
    if len(rows) > 1 and rows[1].close is not None:
        prev_native_close = Decimal(rows[1].close)
        prev_in_base = prev_native_close / Decimal("100") if native_currency == "GBp" else prev_native_close
        prev_close_twd = (prev_in_base * live_fx).quantize(
            Decimal("0.00000001"), rounding=ROUND_HALF_UP
        )

    return _ForeignRevalue(
        market_value_twd=market_value_twd,
        current_price_twd=current_price_twd,
        native_close=native_close,
        native_currency=native_currency,
        live_fx_rate_to_twd=live_fx,
        prev_close_twd=prev_close_twd,
        prev_native_close=prev_native_close,
        price_date=price_date,
    )


def _sync_transaction_cash_legs_if_twd(
    db: Session,
    transaction: models.Transaction,
) -> None:
    if not cash_account_service.cash_leg_enabled():
        return
    currency = (getattr(transaction, "currency", "TWD") or "TWD").strip().upper()
    if currency != "TWD":
        deleted_count = cash_account_service.delete_auto_derived_transaction_cash_legs(
            db,
            transaction.id,
        )
        # TODO Phase 2: route multi-currency cash legs to matching currency accounts.
        logger.info(
            "portfolio.cash_sync.skipped_non_twd_transaction",
            extra={
                "transaction_id": transaction.id,
                "currency": currency,
                "deleted_auto_derived_cash_legs": deleted_count,
            },
        )
        return
    try:
        account = cash_account_service.resolve_default_cathay_twd_account(db)
        cash_account_service.sync_transaction_cash_legs(
            db,
            transaction,
            account.id,
            CashTxnSource.AUTO_DERIVE,
        )
    except (
        cash_account_service.CashAccountNotFound,
        cash_account_service.CashAccountAmbiguous,
    ):
        raise


def _sync_dividend_cash_leg_if_twd(
    db: Session,
    dividend: models.Dividend,
) -> None:
    if dividend.market == "TW" and dividend.receipt_status != "confirmed":
        return
    if not cash_account_service.cash_leg_enabled():
        return
    currency = (getattr(dividend, "currency", "TWD") or "TWD").strip().upper()
    if currency != "TWD":
        deleted_count = cash_account_service.delete_auto_derived_dividend_cash_leg(
            db,
            dividend.id,
        )
        # TODO Phase 2: route multi-currency cash legs to matching currency accounts.
        logger.info(
            "portfolio.cash_sync.skipped_non_twd_dividend",
            extra={
                "dividend_id": dividend.id,
                "currency": currency,
                "deleted_auto_derived_cash_legs": deleted_count,
            },
        )
        return
    account = cash_account_service.resolve_default_cathay_twd_account(db)
    cash_account_service.sync_dividend_cash_leg(
        db,
        dividend,
        account.id,
        CashTxnSource.AUTO_DERIVE,
    )


def _pending_dividend_totals(db, dividends, transactions):
    """Read-only TW cash entitlement projection; manual/CSV remains a declaration.

    Group every status by Taiwan event day before selecting pending rows, so a
    legacy/confirmed/conflicting peer cannot be added again as an estimate.
    Automatic eligibility uses the same pre-ex-date rule as confirmation, not
    today's position. A legitimate later sale therefore leaves the right intact.
    """
    from .dividend_receipt_service import TW, ex_day
    from .dividend_reconciliation_service import _eligible_qty
    from ..models.symbol_map import SymbolMap

    events = {}
    for row in dividends:
        if row.market == 'TW':
            events.setdefault((row.symbol, ex_day(row.ex_dividend_date)), []).append(row)
    trades_by_symbol = {}
    for tx in transactions:
        if tx.market == 'TW':
            trades_by_symbol.setdefault(tx.symbol, []).append(tx)
    automatic_symbols = {row.symbol for row in dividends
                         if row.market == 'TW' and row.receipt_status == 'pending'
                         and (row.source or '').startswith('auto:')}
    types_by_symbol = {}
    if automatic_symbols:
        for mapping in db.query(SymbolMap).filter(SymbolMap.market == 'TW', SymbolMap.symbol.in_(automatic_symbols)).all():
            types_by_symbol.setdefault(mapping.symbol, []).append(mapping.type)
    pending_ids = [row.id for row in dividends if row.market == 'TW' and row.receipt_status == 'pending']
    linked_cash = {leg.related_dividend_id for leg in db.query(CashTransaction).filter(
        CashTransaction.related_dividend_id.in_(pending_ids)).all()} if pending_ids else set()
    totals = {}
    today_tw = datetime.now(TW).date()
    for (symbol, ex_date), peers in events.items():
        if len(peers) != 1 or ex_date > today_tw:
            continue
        row = peers[0]
        if (row.receipt_status != 'pending' or row.currency != 'TWD'
                or row.amount <= 0 or row.review_reason or row.source_correction is not None
                or row.id in linked_cash):
            continue
        if (row.source or '').startswith('auto:'):
            qty = _eligible_qty(trades_by_symbol.get(symbol, []), ex_date, types_by_symbol.get(symbol, []))
            if qty <= 0 or qty != row.quantity_at_record_date:
                continue
        key = (symbol, 'TW')
        totals[key] = totals.get(key, Decimal(0)) + row.amount
    return totals


def _estimated_ratio(amount, cost):
    return ((amount / cost) * 100).quantize(Decimal('.01'), rounding=ROUND_HALF_UP) if amount is not None and cost > 0 else None


def get_portfolio_summary(
    db: Session, *, tw_close_carry: Optional[TwCloseCarry] = None
) -> schemas.PortfolioSummary:
    """
    計算投資組合總覽，包含未實現損益與單日損益

    ``tw_close_carry``: see ``TwCloseCarry``. Without it a TW holding that has no quote counts 0, as before.
    """
    with tracer.start_as_current_span("calculate_portfolio_summary") as span:
        # 1. 取得所有交易紀錄
        # Within the same trade_date, force BUY before SELL so a day-trade
        # whose SELL row has a lower id than its BUY cannot drop the SELL
        # silently against qty=0 and leave phantom holdings.
        transactions = (
            db.query(models.Transaction)
            .order_by(
                models.Transaction.trade_date,
                models.Transaction.type.asc(),  # BUY < SELL alphabetically
                models.Transaction.id,
            )
            .all()
        )
        # 2. 取得所有股利紀錄
        all_dividends = db.query(models.Dividend).all()
        pending_map = _pending_dividend_totals(db, all_dividends, transactions)
        dividends = [d for d in all_dividends if d.receipt_status not in {'pending', 'unresolved'}]
        actions_by_symbol = _load_corp_actions_by_symbol(db)
        adjusted_transactions = _apply_corp_action_factors(transactions, actions_by_symbol)
        from .realized_pnl_service import iter_realized_events
        realized_events = list(iter_realized_events(adjusted_transactions))
        realized_pnl_by_symbol: Dict[str, Decimal] = {}
        for event in realized_events:
            realized_pnl_by_symbol[event.symbol] = (
                realized_pnl_by_symbol.get(event.symbol, Decimal("0.0"))
                + event.realized_pnl
            )
        active_holdings = _aggregate_active_holdings(transactions, actions_by_symbol)
        active_keys = list(active_holdings.keys())
        active_key_set = set(active_keys)
        tw_active_keys = [
            key
            for key in active_keys
            if key[1] == "TW"
        ]
        foreign_active_keys = [
            key
            for key in active_keys
            if key[1] != "TW"
        ]
        active_symbols = [symbol for symbol, _market in tw_active_keys]
        from . import portfolio_snapshot_service

        today = portfolio_snapshot_service._today_tw()
        window_starts = {
            window: _window_start(today, window)
            for window in _XIRR_WINDOWS
        }

        span.set_attribute("portfolio.transaction_count", len(transactions))
        span.set_attribute("portfolio.dividend_count", len(dividends))
        span.set_attribute("portfolio.active_symbol_count", len(active_symbols))
        span.set_attribute("portfolio.corporate_action_symbol_count", len(actions_by_symbol))

        # 整理每檔股票的狀態
        holdings_map = {}
        cashflows_map: Dict[tuple[str, str], List[Tuple[date_type, Decimal]]] = {}

        # 股利統計
        dividend_map = {}
        # 原幣股利累計 (foreign only): {key: {currency: total_amount}}. Caller
        # picks the holding's native_currency entry; missing → KPI hidden.
        dividend_native_by_cur: dict[tuple[str, str], dict[str, Decimal]] = {}
        for d in dividends:
            key = _symbol_market_key(d)
            if key[1] != "TW":
                continue  # foreign rows are estimates: counted through the match below
            amount_twd = _dividend_amount_twd(d)
            dividend_map[key] = dividend_map.get(key, Decimal("0.0")) + amount_twd
            # XIRR: dividend inflow
            cf_date = d.receipt_date if d.receipt_status == 'confirmed' else (d.ex_dividend_date.date() if hasattr(d.ex_dividend_date, 'date') else d.ex_dividend_date)
            cashflows_map.setdefault(key, []).append((cf_date, amount_twd))
        # Foreign dividends: what the broker paid (less the tax withheld, on the broker's day) where a broker
        # row pairs with the estimate, the estimate elsewhere. Sold positions count too, as for TW. A line
        # whose market is not known has no holding to sit under and is in the totals only. Only lines dated up to
        # today are added, as a replay of today adds them.
        for line in dividend_match_service.counted_until(db, today):
            key = (
                _normalize_symbol_for_market(line.symbol, line.market) if line.market else line.symbol,
                line.market,
            )
            amount_twd = dividend_match_service.twd(line)
            dividend_map[key] = dividend_map.get(key, Decimal("0.0")) + amount_twd
            if line.currency:
                # Exact token (no upper()): keeps GBp distinct from GBP so the
                # lookup by revalue.native_currency finds pence rows (#115).
                by_cur = dividend_native_by_cur.setdefault(key, {})
                by_cur[line.currency] = by_cur.get(line.currency, Decimal("0.0")) + line.amount
            # XIRR: dividend inflow
            cashflows_map.setdefault(key, []).append((line.day, amount_twd))

        for key, cf_date, amount_twd in long_trade_flows(adjusted_transactions):
            cashflows_map.setdefault(key, []).append((cf_date, amount_twd))

        # 交易統計 (計算平均成本與持股數，採用 corporate-action 調整後的視圖)
        # SHORT rows are intentionally skipped here — long-side holdings_map only
        # tracks long inventory. Realized P&L for short closes is aggregated via
        # `realized_pnl_by_symbol` above (sourced from iter_realized_events).
        for t in adjusted_transactions:
            t_side = getattr(t, "position_side", None) or models.PositionSide.LONG
            if not isinstance(t_side, models.PositionSide):
                t_side = models.PositionSide(t_side)
            if t_side is not models.PositionSide.LONG:
                continue

            key = _symbol_market_key(t)
            symbol, market = key
            if key not in holdings_map:
                holdings_map[key] = {
                    "symbol": symbol,
                    "market": market,
                    "name": t.name,
                    "total_quantity": Decimal("0"),
                    "total_cost": Decimal("0.0"),
                    "total_cost_ex_fee": Decimal("0.0"),
                    "total_cost_native": Decimal("0.0"),
                    "cost_currencies": set(),
                }

            h = holdings_map[key]
            h["cost_currencies"].add(getattr(t, "currency", None))
            price_twd = _row_price_twd(t)
            fee_twd = _row_money_twd(t, t.fee)
            tax_twd = _row_money_twd(t, t.tax)
            native_price = Decimal(t.price)
            if t.type == models.TransactionType.BUY:
                h["total_quantity"] += Decimal(t.quantity)
                # 買入總成本 = (單價 * 股數) + 手續費
                h["total_cost"] += (Decimal(t.quantity) * price_twd) + fee_twd
                # 成交均價口徑(不含手續費)
                h["total_cost_ex_fee"] += (Decimal(t.quantity) * price_twd)
                # 原幣成本: 原幣單價 + 原幣手續費 (與 total_cost 同樣 frozen-FX 口徑)
                native_fee = Decimal(t.fee or "0")
                h["total_cost_native"] += (Decimal(t.quantity) * native_price) + native_fee
            elif t.type == models.TransactionType.SELL:
                if h["total_quantity"] > 0:
                    avg_unit_cost = h["total_cost"] / Decimal(h["total_quantity"])
                    avg_unit_cost_ex_fee = h["total_cost_ex_fee"] / Decimal(h["total_quantity"])
                    avg_unit_cost_native = h["total_cost_native"] / Decimal(h["total_quantity"])
                    h["total_quantity"] -= Decimal(t.quantity)
                    # 賣出時減少庫存成本 (簡易已實現計算方式)
                    h["total_cost"] -= (Decimal(t.quantity) * avg_unit_cost)
                    h["total_cost_ex_fee"] -= (Decimal(t.quantity) * avg_unit_cost_ex_fee)
                    h["total_cost_native"] -= (Decimal(t.quantity) * avg_unit_cost_native)
                else:
                    pass

        # 3. 取得即時報價
        quotes = get_stock_quotes(active_symbols)
        quote_status = _get_quote_status(active_symbols, quotes)
        span.set_attribute("portfolio.quote_count", len(quotes))
        span.set_attribute("portfolio.quote_status", quote_status)

        holdings_list = []
        total_market_value = Decimal("0.0")
        total_cost = Decimal("0.0")
        total_unrealized_pnl = Decimal("0.0")
        total_day_pnl = Decimal("0.0")
        total_dividends = sum(dividend_map.values(), Decimal("0.0"))

        foreign_available_count = 0

        for key in tw_active_keys:
            symbol, market = key
            h = holdings_map[key]
            quote = quotes.get(symbol, {})
            # 如果抓不到即時價格，暫以 0 處理，但在計算損益時應避免顯示全賠
            current_price = quote.get("current_price", Decimal("0.0"))
            yesterday_close = quote.get("yesterday_close", Decimal("0.0"))
            price_date = quote.get("date")
            if tw_close_carry is not None and not current_price > 0:
                known = _last_stored_close(db, symbol, market, tw_close_carry.as_of)
                if known is not None:
                    # Valued as if the quote were that close; no day change is known.
                    current_price, price_date = known
                    yesterday_close = current_price
                    tw_close_carry.used.append((symbol, market, price_date))

            total_qty_dec = Decimal(h["total_quantity"])
            
            # 平均成本計算（含手續費 / 交易稅口徑，與損益計算一致）
            avg_cost = (h["total_cost"] / total_qty_dec).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            
            # 市值與未實現損益（以券商口徑估算賣出後淨額）
            gross_market_value, estimated_sell_costs, market_value = holding_market_value(
                market, total_qty_dec, current_price
            )
            
            if current_price > 0:
                unrealized_pnl = (market_value - h["total_cost"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                pnl_percent = ((unrealized_pnl / h["total_cost"]) * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if h["total_cost"] > 0 else Decimal("0.0")
                
                day_change_amount = (current_price - yesterday_close).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                day_change_percent = ((day_change_amount / yesterday_close) * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if yesterday_close > 0 else Decimal("0.0")
                day_pnl = (day_change_amount * total_qty_dec).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            else:
                # 沒股價時損益先歸零，避免誤導
                unrealized_pnl = Decimal("0.0")
                pnl_percent = Decimal("0.0")
                day_change_amount = Decimal("0.0")
                day_change_percent = Decimal("0.0")
                day_pnl = Decimal("0.0")
            
            stock_div = dividend_map.get(key, Decimal("0.0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

            # Per-stock XIRR: append terminal market value at today
            stock_xirr: Optional[Decimal] = None
            if current_price > 0 and key in cashflows_map:
                stock_flows = sorted(cashflows_map.get(key, []), key=lambda x: x[0])
                stock_flows_with_terminal = stock_flows + [(today, market_value)]
                stock_xirr = _calculate_xirr(stock_flows_with_terminal)

            stock_windowed_xirr: Dict[str, Optional[Decimal]] = {
                window: None for window in _XIRR_WINDOWS
            }
            stock_period_return: Dict[str, Optional[Decimal]] = {
                window: None for window in _PERIOD_RETURN_WINDOWS
            }
            if current_price > 0 and key in cashflows_map:
                holding_cashflows = cashflows_map.get(key, [])
                for window, window_start in window_starts.items():
                    qty_at_window_start = _quantity_at_window_start(
                        adjusted_transactions,
                        symbol,
                        market,
                        window_start,
                    )
                    opening_mv: Optional[Decimal] = None
                    if qty_at_window_start > Decimal("0"):
                        opening_price = _lookup_window_open_price(
                            db,
                            symbol,
                            market,
                            window_start,
                        )
                        if opening_price is None:
                            continue
                        opening_mv = qty_at_window_start * opening_price
                    xirr_val = _calculate_windowed_xirr(
                        window_start,
                        today,
                        holding_cashflows,
                        opening_mv,
                        market_value,
                    )
                    stock_windowed_xirr[window] = xirr_val
                    if window in _PERIOD_RETURN_WINDOWS and xirr_val is not None:
                        first_day = _windowed_first_day(
                            window_start,
                            today,
                            holding_cashflows,
                            opening_mv,
                        )
                        stock_period_return[window] = _period_return(
                            xirr_val, first_day, today
                        )

            holdings_list.append(schemas.StockHolding(
                symbol=symbol,
                market=market,
                name=quote.get("name") or h["name"] or symbol,
                total_quantity=h["total_quantity"],
                avg_cost=avg_cost,
                current_price=current_price,
                market_value=market_value,
                unrealized_pnl=unrealized_pnl,
                unrealized_pnl_percent=pnl_percent,
                day_change_amount=day_change_amount,
                day_change_percent=day_change_percent,
                day_pnl=day_pnl,
                total_dividends=stock_div,
                pending_dividends_net=pending_map.get(key, Decimal(0)),
                estimated_pnl_with_dividends=(unrealized_pnl + stock_div + pending_map.get(key, Decimal(0))) if current_price > 0 else None,
                estimated_pnl_percent=_estimated_ratio(unrealized_pnl + stock_div + pending_map.get(key, Decimal(0)), h["total_cost"]) if current_price > 0 else None,
                total_pnl_with_dividend=(unrealized_pnl + stock_div).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
                xirr=stock_xirr,
                xirr_1m=stock_windowed_xirr["1m"],
                xirr_3m=stock_windowed_xirr["3m"],
                xirr_1y=stock_windowed_xirr["1y"],
                xirr_ytd=stock_windowed_xirr["ytd"],
                period_return_1m=stock_period_return["1m"],
                period_return_3m=stock_period_return["3m"],
                period_return_ytd=stock_period_return["ytd"],
                price_date=price_date,
            ))

            if current_price > 0:
                total_market_value += market_value
                total_unrealized_pnl += unrealized_pnl
                total_day_pnl += day_pnl
            
            total_cost += h["total_cost"]

        for key in foreign_active_keys:
            symbol, market = key
            h = holdings_map[key]
            total_qty_dec = Decimal(h["total_quantity"])
            avg_cost = (h["total_cost"] / total_qty_dec).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            revalue = _revalue_foreign_holding(db, h)

            current_price = revalue.current_price_twd or Decimal("0.0")
            market_value = revalue.market_value_twd
            if market_value is not None:
                foreign_available_count += 1
                unrealized_pnl = (market_value - h["total_cost"]).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                pnl_percent = (
                    ((unrealized_pnl / h["total_cost"]) * Decimal("100")).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    if h["total_cost"] > 0
                    else Decimal("0.0")
                )
            else:
                unrealized_pnl = Decimal("0.0")
                pnl_percent = Decimal("0.0")

            stock_div = dividend_map.get(key, Decimal("0.0")).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )

            stock_xirr: Optional[Decimal] = None
            if market_value is not None and market_value > 0 and key in cashflows_map:
                stock_flows = sorted(cashflows_map.get(key, []), key=lambda x: x[0])
                stock_xirr = _calculate_xirr(stock_flows + [(today, market_value)])

            day_change_amount = Decimal("0.0")
            day_change_percent = Decimal("0.0")
            day_pnl = Decimal("0.0")
            if (
                market_value is not None
                and revalue.native_close is not None
                and revalue.prev_native_close is not None
                and revalue.prev_native_close > 0
                and revalue.current_price_twd is not None
                and revalue.prev_close_twd is not None
            ):
                native_quant = Decimal("0.0001") if revalue.native_currency == "GBp" else Decimal("0.01")
                day_change_amount = (revalue.native_close - revalue.prev_native_close).quantize(
                    native_quant, rounding=ROUND_HALF_UP
                )
                day_change_percent = (
                    ((revalue.native_close - revalue.prev_native_close) / revalue.prev_native_close)
                    * Decimal("100")
                ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                day_pnl = (
                    (revalue.current_price_twd - revalue.prev_close_twd) * total_qty_dec
                ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                total_day_pnl += day_pnl

            native_quant = Decimal("0.0001") if revalue.native_currency == "GBp" else Decimal("0.01")
            total_cost_native = Decimal(h.get("total_cost_native") or "0")
            avg_cost_native: Optional[Decimal] = None
            market_value_native: Optional[Decimal] = None
            unrealized_pnl_native: Optional[Decimal] = None
            unrealized_pnl_percent_native: Optional[Decimal] = None
            total_dividends_native: Optional[Decimal] = None
            total_pnl_with_dividend_native: Optional[Decimal] = None
            if total_qty_dec > 0:
                avg_cost_native = (total_cost_native / total_qty_dec).quantize(
                    native_quant, rounding=ROUND_HALF_UP
                )
            if revalue.native_close is not None:
                market_value_native = (total_qty_dec * revalue.native_close).quantize(
                    native_quant, rounding=ROUND_HALF_UP
                )
                if total_cost_native > 0:
                    pnl_n = market_value_native - total_cost_native
                    unrealized_pnl_native = pnl_n.quantize(native_quant, rounding=ROUND_HALF_UP)
                    unrealized_pnl_percent_native = (
                        (pnl_n / total_cost_native) * Decimal("100")
                    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            by_cur = dividend_native_by_cur.get(key)
            if by_cur and revalue.native_currency:
                native_div = by_cur.get(revalue.native_currency)
                if native_div is not None and len(by_cur) == 1:
                    total_dividends_native = native_div.quantize(native_quant, rounding=ROUND_HALF_UP)
                    if unrealized_pnl_native is not None:
                        total_pnl_with_dividend_native = (
                            unrealized_pnl_native + total_dividends_native
                        ).quantize(native_quant, rounding=ROUND_HALF_UP)

            # No dividend rows is known zero; mismatched native currencies are unknown.
            estimated_native_div = Decimal(0) if not by_cur else total_dividends_native
            estimated_native = (unrealized_pnl_native + estimated_native_div
                                if unrealized_pnl_native is not None and estimated_native_div is not None
                                and revalue.native_currency
                                and h["cost_currencies"] == {revalue.native_currency} else None)
            holdings_list.append(schemas.StockHolding(
                symbol=symbol,
                market=market,
                name=h["name"] or symbol,
                estimated_pnl_with_dividends=(unrealized_pnl + stock_div) if market_value is not None else None,
                estimated_pnl_percent=_estimated_ratio(unrealized_pnl + stock_div, h["total_cost"]) if market_value is not None else None,
                estimated_pnl_with_dividends_native=estimated_native,
                estimated_pnl_percent_native=_estimated_ratio(estimated_native, total_cost_native),
                total_quantity=h["total_quantity"],
                avg_cost=avg_cost,
                current_price=current_price if market_value is not None else None,
                market_value=market_value,
                unrealized_pnl=unrealized_pnl,
                unrealized_pnl_percent=pnl_percent,
                day_change_amount=day_change_amount,
                day_change_percent=day_change_percent,
                day_pnl=day_pnl,
                total_dividends=stock_div,
                total_pnl_with_dividend=(unrealized_pnl + stock_div).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                ),
                avg_cost_native=avg_cost_native,
                market_value_native=market_value_native,
                unrealized_pnl_native=unrealized_pnl_native,
                unrealized_pnl_percent_native=unrealized_pnl_percent_native,
                total_dividends_native=total_dividends_native,
                total_pnl_with_dividend_native=total_pnl_with_dividend_native,
                xirr=stock_xirr,
                xirr_1m=None,
                xirr_3m=None,
                xirr_1y=None,
                xirr_ytd=None,
                period_return_1m=None,
                period_return_3m=None,
                period_return_ytd=None,
                native_close=revalue.native_close,
                native_currency=revalue.native_currency,
                live_fx_rate_to_twd=revalue.live_fx_rate_to_twd,
                price_date=revalue.price_date,
            ))

            if market_value is not None:
                total_market_value += market_value
                total_unrealized_pnl += unrealized_pnl

            total_cost += h["total_cost"]

        if foreign_active_keys:
            available_count = min(len(quotes), len(tw_active_keys)) + foreign_available_count
            total_requested = len(tw_active_keys) + len(foreign_active_keys)
            if total_requested == 0:
                quote_status = "ok"
            elif available_count == 0:
                quote_status = "unavailable"
            elif available_count < total_requested:
                quote_status = "partial"
            else:
                quote_status = "ok"

        total_pnl_percent = ((total_unrealized_pnl / total_cost) * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if total_cost > 0 else Decimal("0.0")

        # Portfolio XIRR: aggregate all cash flows, including closed positions.
        all_cashflows: List[Tuple[date_type, Decimal]] = [
            flow for flows in cashflows_map.values() for flow in flows
        ]
        all_cashflows.sort(key=lambda x: x[0])
        portfolio_xirr: Optional[Decimal] = None
        if total_market_value > 0 and all_cashflows:
            all_cashflows_with_terminal = all_cashflows + [(today, total_market_value)]
            portfolio_xirr = _calculate_xirr(all_cashflows_with_terminal)

        portfolio_windowed_xirr: Dict[str, Optional[Decimal]] = {
            window: None for window in _XIRR_WINDOWS
        }
        portfolio_period_return: Dict[str, Optional[Decimal]] = {
            window: None for window in _PERIOD_RETURN_WINDOWS
        }
        portfolio_period_return_start: Dict[str, Optional[date_type]] = {
            window: None for window in _PERIOD_RETURN_WINDOWS
        }
        # A window whose opening row was written while a held symbol had no price is not computed: the row is
        # too low by that holding, so the figure would come out too high (#604). The window is listed instead.
        portfolio_xirr_incomplete: Dict[str, schemas.IncompleteXirrWindow] = {}
        if total_market_value > 0:
            opening_rows = {
                window: (
                    db.query(PortfolioSnapshot)
                    .filter(PortfolioSnapshot.date <= window_start)
                    .filter(PortfolioSnapshot.date >= window_start - timedelta(days=7))
                    .order_by(PortfolioSnapshot.date.desc())
                    .first()
                )
                for window, window_start in window_starts.items()
            }
            unpriced_by_day = unpriced_holdings.unpriced_on(
                db,
                {row.date for row in opening_rows.values() if row is not None},
                adjusted_transactions,
            )
            for window, window_start in window_starts.items():
                snapshot = opening_rows[window]
                if snapshot is None:
                    continue
                unpriced = unpriced_by_day[snapshot.date]
                if unpriced:
                    portfolio_xirr_incomplete[window] = schemas.IncompleteXirrWindow(
                        opening_date=snapshot.date,
                        unpriced=[schemas.UnpricedHolding(**holding.as_dict()) for holding in unpriced],
                    )
                    continue
                # The row is the end of its own day: dated that day, with the flows after it (#608).
                xirr_val = _calculate_windowed_xirr(
                    window_start,
                    today,
                    all_cashflows,
                    snapshot.total_market_value,
                    total_market_value,
                    opening_date=snapshot.date,
                )
                portfolio_windowed_xirr[window] = xirr_val
                if window in _PERIOD_RETURN_WINDOWS and xirr_val is not None:
                    first_day = _windowed_first_day(
                        window_start,
                        today,
                        all_cashflows,
                        snapshot.total_market_value,
                        opening_date=snapshot.date,
                    )
                    period_ret = _period_return(xirr_val, first_day, today)
                    portfolio_period_return[window] = period_ret
                    portfolio_period_return_start[window] = (
                        first_day if period_ret is not None else None
                    )

        # Sum realised P&L across every symbol with realized events (long close +
        # short cover + no-inventory anomalies). Sourced from iter_realized_events
        # so the per-event sum invariant holds vs the realized-pnl endpoint.
        total_realized_pnl = sum(
            realized_pnl_by_symbol.values(),
            Decimal("0.0"),
        )
        total_market_value_twd = total_market_value.quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        total_cash_twd, _skipped = cash_account_service.get_total_balance_in(db, "TWD", asof=today)
        futures_value = sinopac_futures_series.equity_at(db, today)
        futures_equity_twd = futures_value.total_equity if futures_value is not None else Decimal("0")

        total_pending = sum(pending_map.values(), Decimal(0))
        complete = all(h.estimated_pnl_with_dividends is not None for h in holdings_list)
        estimated = total_unrealized_pnl + total_dividends + total_pending if complete else None
        market_totals = {}
        # TW keeps the established recorded scope, including historical closed
        # positions. Foreign scope stays active holdings only, in native units.
        markets = ({h.market for h in holdings_list} | {key[1] for key in pending_map}
                   | {key[1] for key in dividend_map if key[1] == 'TW' or key in active_key_set})
        for market in sorted(markets):
            rows = [h for h in holdings_list if h.market == market]
            pending = sum((v for k, v in pending_map.items() if k[1] == market), Decimal(0))
            if market == 'TW':
                currency = 'TWD'
                cost = sum((holdings_map[(h.symbol, market)]["total_cost"] for h in rows), Decimal(0))
                valued = all(h.estimated_pnl_with_dividends is not None for h in rows)
                mv = sum((h.market_value for h in rows), Decimal(0)) if valued else None
                price_pnl = sum((h.unrealized_pnl for h in rows), Decimal(0)) if valued else None
                recorded = sum((v for k, v in dividend_map.items() if k[1] == market), Decimal(0))
            else:
                currencies = {h.native_currency for h in rows}
                currency = next(iter(currencies)) if len(currencies) == 1 and None not in currencies else None
                matching_cost = currency and all(holdings_map[(h.symbol, market)]["cost_currencies"] == {currency} for h in rows)
                cost = sum((holdings_map[(h.symbol, market)]["total_cost_native"] for h in rows), Decimal(0)) if matching_cost else None
                mv = sum((h.market_value_native for h in rows), Decimal(0)) if currency and all(h.market_value_native is not None for h in rows) else None
                price_pnl = sum((h.unrealized_pnl_native for h in rows), Decimal(0)) if matching_cost and all(h.unrealized_pnl_native is not None for h in rows) else None
                native_divs = [dividend_native_by_cur.get((h.symbol, market), {}) for h in rows]
                recorded = sum((d.get(currency, Decimal(0)) for d in native_divs), Decimal(0)) if currency and all(not d or set(d) == {currency} for d in native_divs) else None
            combined = price_pnl + recorded + pending if price_pnl is not None and recorded is not None else None
            market_totals[market] = schemas.EstimatedMarketTotals(currency=currency, market_value=mv, cost=cost,
                unrealized_pnl=price_pnl, recorded_dividends=recorded, pending_dividends_net=pending,
                estimated_pnl_with_dividends=combined, estimated_pnl_percent=_estimated_ratio(combined, cost or Decimal(0)))

        return schemas.PortfolioSummary(
            total_pending_dividends_net=total_pending,
            estimated_pnl_with_dividends=estimated,
            estimated_pnl_percent=_estimated_ratio(estimated, total_cost),
            market_totals=market_totals,
            total_market_value=total_market_value_twd,
            total_cost=total_cost.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            total_unrealized_pnl=total_unrealized_pnl.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            total_unrealized_pnl_percent=total_pnl_percent,
            total_day_pnl=total_day_pnl.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            total_dividends=total_dividends.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            total_realized_pnl=total_realized_pnl.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            total_cash_twd=total_cash_twd,
            futures_equity_twd=futures_equity_twd,
            total_assets_twd=total_market_value_twd + total_cash_twd + futures_equity_twd,
            holdings=holdings_list,
            portfolio_xirr=portfolio_xirr,
            portfolio_xirr_1m=portfolio_windowed_xirr["1m"],
            portfolio_xirr_3m=portfolio_windowed_xirr["3m"],
            portfolio_xirr_1y=portfolio_windowed_xirr["1y"],
            portfolio_xirr_ytd=portfolio_windowed_xirr["ytd"],
            portfolio_period_return_1m=portfolio_period_return["1m"],
            portfolio_period_return_3m=portfolio_period_return["3m"],
            portfolio_period_return_ytd=portfolio_period_return["ytd"],
            portfolio_period_return_start_1m=portfolio_period_return_start["1m"],
            portfolio_period_return_start_3m=portfolio_period_return_start["3m"],
            portfolio_period_return_start_ytd=portfolio_period_return_start["ytd"],
            portfolio_xirr_incomplete=portfolio_xirr_incomplete,
            portfolio_xirr_note=lifetime_xirr_note(),
            quotes_status=quote_status,
        )

def create_transaction(db: Session, transaction: schemas.TransactionCreate):
    # Task 2: 清理 symbol
    transaction_data = transaction.model_dump()
    transaction_data["symbol"] = _normalize_symbol_for_market(
        transaction_data["symbol"],
        transaction_data.get("market", "TW"),
    )
    transaction_data["trade_date"] = transaction_data.get("trade_date") or datetime.now(timezone.utc)
    transaction_data["broker"] = (
        transaction_data.get("broker")
        or (
            models.Broker.TW_MANUAL.value
            if (transaction_data.get("market") or "TW").upper() == "TW"
            else models.Broker.FOREIGN_MANUAL.value
        )
    )
    transaction_data["instrument_type"] = symbol_map_service.lookup_warrant_type(
        db, transaction_data["symbol"]
    )

    _validate_transaction_ledger(db, transaction_data)

    db_transaction = models.Transaction(**transaction_data)
    db.add(db_transaction)
    db.flush()
    _sync_transaction_cash_legs_if_twd(db, db_transaction)
    _recompute_day_trade_flags(
        db,
        db_transaction.symbol,
        _trade_calendar_date(db_transaction.trade_date),
    )
    db.commit()
    db.refresh(db_transaction)
    return db_transaction

def _hand_written_source(source: Optional[str]) -> Optional[str]:
    """``yfinance`` marks a row the daily foreign dividend job owns and rewrites (#537). A row created
    or edited through the API is the user's: it must not carry that mark, or the next run would
    overwrite what they typed."""
    return "manual" if (source or "").strip().lower() == "yfinance" else source


def create_dividend(db: Session, dividend: schemas.DividendCreate):
    # Task 2: 清理 symbol
    dividend_data = dividend.model_dump()
    dividend_data["symbol"] = _normalize_symbol_for_market(
        dividend_data["symbol"],
        dividend_data.get("market", "TW"),
    )
    dividend_data["source"] = _hand_written_source(dividend_data.get("source"))

    from . import dividend_receipt_service
    dividend_data = dividend_receipt_service.prepare_manual(db, dividend_data)
    db_dividend = models.Dividend(**dividend_data)
    db.add(db_dividend)
    db.flush()
    _sync_dividend_cash_leg_if_twd(db, db_dividend)
    db.commit()
    db.refresh(db_dividend)
    return db_dividend


_TRANSACTION_SORT_FIELDS: Dict[str, Column] = {
    "trade_date": models.Transaction.trade_date,
    "symbol": models.Transaction.symbol,
    "type": models.Transaction.type,
    "price": models.Transaction.price,
    "quantity": models.Transaction.quantity,
}

_DIVIDEND_SORT_FIELDS: Dict[str, Column] = {
    "ex_dividend_date": models.Dividend.ex_dividend_date,
    "symbol": models.Dividend.symbol,
    "amount": models.Dividend.amount,
    "source": models.Dividend.source,
}


def _parse_sort(value: str, allowlist: Dict[str, Column]) -> Tuple[str, str]:
    """Split ``"field:direction"`` and validate against ``allowlist``.

    Raises ``ValueError`` on bad syntax or unknown field. Caller maps that
    to HTTP 422.
    """
    if not value or ":" not in value:
        raise ValueError(f"sort must be '<field>:<asc|desc>', got '{value}'")
    field, _, direction = value.partition(":")
    field = field.strip()
    direction = direction.strip().lower()
    if direction not in ("asc", "desc"):
        raise ValueError(f"sort direction must be 'asc' or 'desc', got '{direction}'")
    if field not in allowlist:
        raise ValueError(f"sort field '{field}' not allowed; choose one of {sorted(allowlist)}")
    return field, direction


def list_transactions(
    db: Session,
    *,
    symbol: Optional[str] = None,
    date_from: Optional[date_type] = None,
    date_to: Optional[date_type] = None,
    side: Optional[str] = None,
    broker: Optional[str] = None,
    sort_field: str = "trade_date",
    sort_dir: str = "desc",
    offset: int = 0,
    limit: int = 25,
) -> Tuple[List[models.Transaction], int]:
    """Return ``(items, total)`` paged + filtered transactions.

    ``date_from`` / ``date_to`` are inclusive bounds on ``trade_date``.
    ``id desc`` is always appended as tie-breaker so pages stay stable.
    """
    if sort_field not in _TRANSACTION_SORT_FIELDS:
        raise ValueError(f"sort field '{sort_field}' not allowed")

    base = db.query(models.Transaction)
    if symbol:
        # Prefix match so typing "0" shows every 0xxx ETF, "00" narrows to
        # 00xxx, etc. Sanitize first to keep casing/whitespace consistent;
        # only apply the filter if a non-empty stem remains so a
        # whitespace-only input does not degenerate into ILIKE '%' and
        # silently bypass filtering.
        stem = sanitize_symbol(symbol)
        if stem:
            base = base.filter(
                models.Transaction.symbol.ilike(
                    f"{_escape_like_prefix(stem)}%", escape="\\"
                )
            )
    if date_from is not None:
        base = base.filter(
            models.Transaction.trade_date
            >= datetime.combine(date_from, datetime.min.time(), tzinfo=timezone.utc)
        )
    if date_to is not None:
        # date_to inclusive — use < (next day midnight)
        end_exclusive = (
            datetime.combine(date_to, datetime.min.time(), tzinfo=timezone.utc) + _ONE_DAY
        )
        base = base.filter(models.Transaction.trade_date < end_exclusive)
    if side:
        base = base.filter(models.Transaction.type == side)
    if broker:
        base = base.filter(models.Transaction.broker == broker)

    total = base.with_entities(func.count(models.Transaction.id)).scalar() or 0

    sort_col = _TRANSACTION_SORT_FIELDS[sort_field]
    order = sort_col.desc() if sort_dir == "desc" else sort_col.asc()
    rows = (
        base.order_by(order, models.Transaction.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return rows, int(total)

def _refuse_adjustment_row(transaction: models.Transaction) -> None:
    """An adjustment row belongs to ``broker-sync``: it is written by ``confirm-residue`` or ``declare-holding``
    and removed by ``remove-residue-adjustment`` only."""
    if transaction.adjustment_kind is not None:
        raise ValueError("this row is a rounding adjustment of the broker sync; it cannot be changed or deleted here")


def update_transaction(db: Session, transaction_id: int, transaction_update: schemas.TransactionCreate):
    db_transaction = db.query(models.Transaction).filter(models.Transaction.id == transaction_id).first()
    if not db_transaction:
        return None
    _refuse_adjustment_row(db_transaction)

    old_symbol = _normalize_symbol_for_market(
        db_transaction.symbol,
        getattr(db_transaction, "market", "TW"),
    )
    old_calendar = _trade_calendar_date(db_transaction.trade_date)
    old_points = db_transaction.paid_with_points
    old_leg_date = cash_account_service._transaction_trade_date(db_transaction)

    update_data = transaction_update.model_dump(exclude_unset=True)
    update_data["symbol"] = _normalize_symbol_for_market(
        update_data["symbol"],
        update_data.get("market", getattr(db_transaction, "market", "TW")),
    )
    if "trade_date" in update_data:
        update_data["trade_date"] = update_data["trade_date"] or db_transaction.trade_date
    else:
        update_data["trade_date"] = db_transaction.trade_date
    resolved_market = (
        update_data.get("market") or getattr(db_transaction, "market", "TW") or "TW"
    ).upper()
    update_data["broker"] = (
        update_data.get("broker")
        or getattr(db_transaction, "broker", None)
        or (
            models.Broker.TW_MANUAL.value
            if resolved_market == "TW"
            else models.Broker.FOREIGN_MANUAL.value
        )
    )

    if update_data["symbol"] != old_symbol or db_transaction.instrument_type is None:
        update_data["instrument_type"] = symbol_map_service.lookup_warrant_type(
            db, update_data["symbol"]
        )

    _validate_transaction_ledger(db, update_data, existing_transaction=db_transaction)

    for key, value in update_data.items():
        setattr(db_transaction, key, value)
    # An omitted flag keeps its stored value, but only a buy can be paid with points.
    if db_transaction.type != models.TransactionType.BUY:
        db_transaction.paid_with_points = False

    db.flush()
    _sync_transaction_cash_legs_if_twd(db, db_transaction)

    new_symbol = _normalize_symbol_for_market(
        db_transaction.symbol,
        getattr(db_transaction, "market", "TW"),
    )
    new_calendar = _trade_calendar_date(db_transaction.trade_date)
    _recompute_day_trade_flags(db, old_symbol, old_calendar)
    if (new_symbol, new_calendar) != (old_symbol, old_calendar):
        _recompute_day_trade_flags(db, new_symbol, new_calendar)

    db.commit()
    db.refresh(db_transaction)
    if db_transaction.paid_with_points != old_points and cash_account_service.cash_leg_enabled():
        # The cash legs appeared or vanished, so the cash history from that day changed.
        from . import portfolio_snapshot_service

        today = portfolio_snapshot_service._today_tw()
        leg_date = cash_account_service._transaction_trade_date(db_transaction)
        start = min(old_leg_date, leg_date, today)
        cash_account_service._refresh_snapshot_cash_range(db, start, today)
        db.refresh(db_transaction)
    return db_transaction

def delete_transaction(db: Session, transaction_id: int):
    db_transaction = db.query(models.Transaction).filter(models.Transaction.id == transaction_id).first()
    if not db_transaction:
        return False
    _refuse_adjustment_row(db_transaction)

    symbol = _normalize_symbol_for_market(
        db_transaction.symbol,
        getattr(db_transaction, "market", "TW"),
    )
    calendar = _trade_calendar_date(db_transaction.trade_date)

    # Delete linked cash before PostgreSQL ON DELETE SET NULL clears the link.
    if cash_account_service.cash_leg_enabled():
        cash_account_service.delete_transaction_cash_legs(db, transaction_id)
    db.delete(db_transaction)
    db.flush()
    _recompute_day_trade_flags(db, symbol, calendar)
    db.commit()
    return True


def list_dividends(
    db: Session,
    *,
    symbol: Optional[str] = None,
    date_from: Optional[date_type] = None,
    date_to: Optional[date_type] = None,
    source: Optional[str] = None,
    sort_field: str = "ex_dividend_date",
    sort_dir: str = "desc",
    offset: int = 0,
    limit: int = 25,
) -> Tuple[List[models.Dividend], int]:
    """Return ``(items, total)`` paged + filtered dividends."""
    if sort_field not in _DIVIDEND_SORT_FIELDS:
        raise ValueError(f"sort field '{sort_field}' not allowed")

    base = db.query(models.Dividend)
    if symbol:
        # Prefix match — same UX as transactions list.
        stem = sanitize_symbol(symbol)
        if stem:
            base = base.filter(
                models.Dividend.symbol.ilike(
                    f"{_escape_like_prefix(stem)}%", escape="\\"
                )
            )
    if date_from is not None:
        base = base.filter(
            models.Dividend.ex_dividend_date
            >= datetime.combine(date_from, datetime.min.time(), tzinfo=timezone.utc)
        )
    if date_to is not None:
        end_exclusive = (
            datetime.combine(date_to, datetime.min.time(), tzinfo=timezone.utc) + _ONE_DAY
        )
        base = base.filter(models.Dividend.ex_dividend_date < end_exclusive)
    if source is not None:
        base = base.filter(models.Dividend.source == source)

    total = base.with_entities(func.count(models.Dividend.id)).scalar() or 0

    sort_col = _DIVIDEND_SORT_FIELDS[sort_field]
    order = sort_col.desc() if sort_dir == "desc" else sort_col.asc()
    # Rows alike in the sort column follow by what they show, so a page holds the same rows whichever of them was
    # stored first; ids order only rows that show the same.
    dividend = models.Dividend
    shown = (
        dividend.ex_dividend_date.desc(), dividend.symbol, dividend.market, dividend.currency, dividend.amount,
        dividend.source,
    )
    rows = (
        base.order_by(order, *shown, dividend.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return rows, int(total)

def update_dividend(db: Session, dividend_id: int, dividend_update: schemas.DividendCreate):
    db_dividend = db.query(models.Dividend).filter(models.Dividend.id == dividend_id).first()
    if not db_dividend:
        return None
    
    from .dividend_receipt_service import ReceiptConflict, ex_day
    if db_dividend.market == 'TW':
        if db_dividend.receipt_status != 'pending':
            raise ReceiptConflict('confirmed/legacy/unresolved dividend is immutable; explicit resolution required')
        if dividend_update.symbol != db_dividend.symbol or ex_day(dividend_update.ex_dividend_date) != ex_day(db_dividend.ex_dividend_date) or dividend_update.market != db_dividend.market:
            raise ReceiptConflict('entitlement identity cannot be edited')
    update_data = dividend_update.model_dump(exclude_unset=True)
    update_data["symbol"] = _normalize_symbol_for_market(
        update_data["symbol"],
        update_data.get("market", getattr(db_dividend, "market", "TW")),
    )
    
    if db_dividend.market == 'TW':
        from sqlalchemy import update
        revision = db_dividend.revision
        update_data.pop('received_date', None)
        changed = db.execute(update(models.Dividend).where(models.Dividend.id == dividend_id,
            models.Dividend.receipt_status == 'pending', models.Dividend.revision == revision)
            .values(**update_data, revision=revision + 1).execution_options(synchronize_session=False))
        if changed.rowcount != 1:
            db.rollback()
            raise ReceiptConflict('entitlement changed concurrently; reload')
        db.commit()
        db.refresh(db_dividend)
        return db_dividend

    for key, value in update_data.items():
        setattr(db_dividend, key, value)
    db_dividend.source = _hand_written_source(db_dividend.source)

    db.flush()
    _sync_dividend_cash_leg_if_twd(db, db_dividend)
    db.commit()
    db.refresh(db_dividend)
    return db_dividend

def delete_dividend(db: Session, dividend_id: int):
    db_dividend = db.query(models.Dividend).filter(models.Dividend.id == dividend_id).first()
    if not db_dividend:
        return False
    if db_dividend.market == 'TW':
        from .dividend_receipt_service import ReceiptConflict
        if db_dividend.receipt_status != 'pending':
            raise ReceiptConflict('confirmed/legacy/unresolved dividend deletion requires explicit resolution')
        from ..models.cash_transaction import CashTransaction
        if db.query(CashTransaction).filter(CashTransaction.related_dividend_id == dividend_id).first():
            raise ReceiptConflict('pre-existing cash leg requires explicit resolution')
        from sqlalchemy import delete
        deleted = db.execute(delete(models.Dividend).where(models.Dividend.id == dividend_id,
            models.Dividend.receipt_status == 'pending', models.Dividend.revision == db_dividend.revision)
            .execution_options(synchronize_session=False))
        if deleted.rowcount != 1:
            db.rollback()
            raise ReceiptConflict('entitlement changed concurrently; reload')
        db.commit()
        return True
    if cash_account_service.cash_leg_enabled():
        cash_account_service.delete_dividend_cash_leg(db, dividend_id)
    db.delete(db_dividend)
    db.commit()
    return True
