"""yfinance daily OHLC fetcher for foreign markets."""

from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date as date_type, datetime
from decimal import Decimal, InvalidOperation
import logging
import threading
import math
import time
from typing import Iterable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd
import structlog
import yfinance as yf
from sqlalchemy import func, tuple_
from sqlalchemy.orm import Session, aliased

from ...models.price_history import PriceHistory
from .fx_rate_service import RefreshResult

log = structlog.get_logger(__name__)

_SYMBOL_SUFFIX = {"US": "", "LSE": ".L"}


@dataclass(frozen=True)
class QuoteRow:
    symbol: str
    market: str
    date: date_type
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal
    volume: int | None
    currency: str


def _normalize_items(items: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    normalized: list[tuple[str, str]] = []
    for symbol, market in items:
        canonical_symbol = str(symbol).strip().upper()
        canonical_market = str(market or "TW").strip().upper()
        suffix = _SYMBOL_SUFFIX.get(canonical_market, "")
        if suffix and canonical_symbol.endswith(suffix):
            canonical_symbol = canonical_symbol[: -len(suffix)]
        normalized.append((canonical_symbol, canonical_market))
    return normalized


def _yf_symbol(symbol: str, market: str) -> str:
    suffix = _SYMBOL_SUFFIX[market]
    return f"{symbol}{suffix}" if suffix else symbol


def _decimal_or_none(raw: object) -> Decimal | None:
    if raw is None or pd.isna(raw):
        return None
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None


def _decimal_required(raw: object, field: str) -> Decimal:
    value = _decimal_or_none(raw)
    if value is None or value <= 0:
        raise ValueError(f"missing or invalid {field}")
    return value


def _regular_market_price(meta: dict[str, object]) -> Decimal:
    if "regularMarketPrice" not in meta:
        raise ValueError("missing regularMarketPrice")
    return _decimal_required(meta.get("regularMarketPrice"), "regularMarketPrice")


def _meta_for(yf_symbol: str) -> dict[str, object]:
    ticker = yf.Ticker(yf_symbol)
    meta = ticker.get_history_metadata()
    return meta if isinstance(meta, dict) else {}


def _frame_for_symbol(history: pd.DataFrame, yf_symbol: str, group_size: int) -> pd.DataFrame:
    if history.empty:
        return history
    if isinstance(history.columns, pd.MultiIndex):
        if yf_symbol not in history.columns.get_level_values(0):
            return pd.DataFrame()
        return history.xs(yf_symbol, axis=1, level=0, drop_level=True)
    if group_size == 1:
        return history
    return pd.DataFrame()


def _latest_ohlc_row(frame: pd.DataFrame) -> tuple[object, object]:
    if frame.empty or "Close" not in frame:
        raise ValueError("missing price history")
    valid = frame[frame["Close"].notna()]
    if valid.empty:
        raise ValueError("missing close")
    return valid.index[-1], valid.iloc[-1]


def _date_from_index(value: object) -> date_type:
    if hasattr(value, "date"):
        return value.date()
    return date_type.fromisoformat(str(value)[:10])


def _now_epoch() -> float:
    return time.time()


def _exchange_timezone(meta: dict[str, object]) -> ZoneInfo | None:
    raw_tz = meta.get("exchangeTimezoneName")
    if not isinstance(raw_tz, str) or not raw_tz.strip():
        return None
    try:
        return ZoneInfo(raw_tz.strip())
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return None


def _epoch_seconds(raw: object) -> float | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        value = float(raw)
        return value if math.isfinite(value) else None
    if hasattr(raw, "timestamp") and callable(raw.timestamp):
        try:
            value = float(raw.timestamp())
            return value if math.isfinite(value) else None
        except (TypeError, ValueError, OverflowError, OSError):
            return None
    return None


def _drop_unfinished_session(
    frame: pd.DataFrame,
    meta: dict[str, object],
    now_epoch: float,
) -> pd.DataFrame:
    """Drop bar(s) dated on the active regular trading session so intraday prices are not stored as closes."""
    if frame.empty:
        return frame

    periods = meta.get("currentTradingPeriod")
    if not isinstance(periods, dict):
        return frame
    regular = periods.get("regular")
    if not isinstance(regular, dict):
        return frame

    start = _epoch_seconds(regular.get("start"))
    end = _epoch_seconds(regular.get("end"))
    if start is None or end is None or end <= start:
        return frame
    if not (start <= now_epoch < end):
        return frame

    tz = _exchange_timezone(meta)
    if tz is None:
        return frame

    try:
        session_date = datetime.fromtimestamp(start, tz=tz).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return frame

    keep_mask = [_date_from_index(idx) != session_date for idx in frame.index]
    if all(keep_mask):
        return frame
    return frame.loc[keep_mask].copy()


def _fill_close_from_quote(
    frame: pd.DataFrame,
    meta: dict[str, object],
    price: Decimal,
) -> pd.DataFrame:
    """Fill an empty Close on the quote-date bar from regularMarketPrice.

    For hours after a session ends, yfinance may return the session's daily bar
    with OHLCV populated except an empty Close while ticker metadata already
    carries regularMarketPrice for that session.
    """
    if frame.empty or "Close" not in frame:
        return frame

    tz = _exchange_timezone(meta)
    if tz is None:
        return frame

    epoch = _epoch_seconds(meta.get("regularMarketTime"))
    if epoch is None:
        return frame

    try:
        quote_date = datetime.fromtimestamp(epoch, tz=tz).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return frame

    mask = [
        _date_from_index(idx) == quote_date and pd.isna(close_val)
        for idx, close_val in zip(frame.index, frame["Close"])
    ]
    if not any(mask):
        return frame

    filled = frame.copy()
    filled["Close"] = filled["Close"].astype(object)
    filled.loc[mask, "Close"] = price
    return filled


def _skip(symbol: str, reason: str, errors: list[str]) -> None:
    error = f"{symbol}: {reason}"
    errors.append(error)
    log.warning("quotes.yfinance.skip", symbol=symbol, reason=reason)


def fetch(items: list[tuple[str, str]]) -> tuple[list[QuoteRow], list[str]]:
    rows: list[QuoteRow] = []
    errors: list[str] = []

    grouped: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for symbol, market in _normalize_items(items):
        if market not in _SYMBOL_SUFFIX:
            _skip(symbol, f"unsupported market {market}", errors)
            continue
        grouped[market].append((symbol, market, _yf_symbol(symbol, market)))

    for market_items in grouped.values():
        yf_symbols = [yf_symbol for _symbol, _market, yf_symbol in market_items]
        try:
            history = yf.download(
                yf_symbols,
                period="7d",
                interval="1d",
                group_by="ticker",
                auto_adjust=False,
                progress=False,
                threads=True,
            )
        except Exception as exc:  # noqa: BLE001
            for symbol, _market, yf_symbol in market_items:
                _skip(symbol, f"{yf_symbol} download failed: {exc}", errors)
            continue

        for symbol, market, yf_symbol in market_items:
            try:
                meta = _meta_for(yf_symbol)
                currency = meta.get("currency")
                if not isinstance(currency, str) or not currency.strip():
                    raise ValueError("missing currency")
                market_price = _regular_market_price(meta)
                frame = _frame_for_symbol(history, yf_symbol, len(market_items))
                frame = _drop_unfinished_session(frame, meta, _now_epoch())
                frame = _fill_close_from_quote(frame, meta, market_price)
                row_date_raw, row = _latest_ohlc_row(frame)
                close = _decimal_required(row.get("Close"), "close")
                rows.append(
                    QuoteRow(
                        symbol=symbol,
                        market=market,
                        date=_date_from_index(row_date_raw),
                        open=_decimal_or_none(row.get("Open")),
                        high=_decimal_or_none(row.get("High")),
                        low=_decimal_or_none(row.get("Low")),
                        close=close,
                        volume=(
                            int(row.get("Volume"))
                            if row.get("Volume") is not None and not pd.isna(row.get("Volume"))
                            else None
                        ),
                        currency=currency.strip(),
                    )
                )
            except Exception as exc:  # noqa: BLE001 - per-ticker isolation
                _skip(symbol, str(exc), errors)

    return rows, errors


def get_quotes(db: Session, items: list[tuple[str, str]]) -> dict[tuple[str, str], dict]:
    """Return latest persisted yfinance quotes keyed by canonical (symbol, market).

    Issues a single batched query that selects the latest `date` row per
    `(symbol, market)` pair. Missing or unsupported items are omitted.
    """
    keys = [
        (symbol, market)
        for symbol, market in _normalize_items(items)
        if market in _SYMBOL_SUFFIX
    ]
    if not keys:
        return {}

    latest_subq = (
        db.query(
            PriceHistory.symbol.label("symbol"),
            PriceHistory.market.label("market"),
            func.max(PriceHistory.date).label("max_date"),
        )
        .filter(tuple_(PriceHistory.symbol, PriceHistory.market).in_(keys))
        .group_by(PriceHistory.symbol, PriceHistory.market)
        .subquery()
    )
    ph = aliased(PriceHistory)
    rows = (
        db.query(ph)
        .join(
            latest_subq,
            (ph.symbol == latest_subq.c.symbol)
            & (ph.market == latest_subq.c.market)
            & (ph.date == latest_subq.c.max_date),
        )
        .all()
    )
    return {
        (row.symbol, row.market): {
            "close": Decimal(row.close),
            "date": row.date,
            "currency": row.currency,
            "source": row.source,
        }
        for row in rows
    }


def refresh_daily_ohlc(db: Session, items: list[tuple[str, str]]) -> RefreshResult:
    rows, errors = fetch(items)
    for row in rows:
        db.merge(
            PriceHistory(
                symbol=row.symbol,
                market=row.market,
                date=row.date,
                open=row.open,
                high=row.high,
                low=row.low,
                close=row.close,
                volume=row.volume,
                turnover=None,
                currency=row.currency,
                source="yfinance",
            )
        )
    db.commit()
    return RefreshResult(ok_count=len(rows), skipped_count=len(errors), errors=errors)


_quiet_calls = 0  # quiet history calls running in this process right now
_quiet_lock = threading.Lock()


class _DropWhileQuiet(logging.Filter):
    """Drops the yfinance library's own lines while any quiet call runs: they name the ticker and repeat the
    source's message."""

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003 - the name logging gives it
        return _quiet_calls == 0


_drop_while_quiet = _DropWhileQuiet()


@contextmanager
def _library_log_muted(muted: bool):
    """While at least one ``muted`` block is open, the yfinance library's logger handles nothing.

    The blocks are counted, so overlapping quiet calls may end in any order: the library's lines come back when
    the last of them has ended, and a call that is not quiet changes nothing. The logger's own settings
    (``disabled``, level, handlers) are never touched. The library logs from its own threads, so the mute is the
    process's, not the caller's: another fetch running in the same process loses the library's lines for as long
    as a quiet call runs.
    """
    global _quiet_calls
    if not muted:
        yield
        return
    library = logging.getLogger("yfinance")
    with _quiet_lock:
        if _drop_while_quiet not in library.filters:
            library.addFilter(_drop_while_quiet)
        _quiet_calls += 1
    try:
        yield
    finally:
        with _quiet_lock:
            _quiet_calls -= 1


def fetch_history(
    items: list[tuple[str, str]],
    period: str = "1mo",
    *,
    quiet: bool = False,
) -> tuple[list[QuoteRow], list[str]]:
    """Fetch every available daily OHLC row over ``period`` for each (symbol, market).

    Same dispatch + per-ticker isolation as :func:`fetch`, but emits one
    :class:`QuoteRow` per trading day instead of only the latest.

    ``quiet`` is for a caller whose log may name no holding: a skipped symbol is then neither logged nor
    returned by name or with the source's message. Each entry of the returned errors is the kind of the failure
    only (an exception class, or ``UnsupportedMarket``), one line ``quotes.yfinance.history_skipped`` carries
    their count and kinds, and the yfinance library's own logger is muted for the duration of the call.
    """
    rows: list[QuoteRow] = []
    errors: list[str] = []

    def skip(symbol: str, reason: str, kind: str) -> None:
        if quiet:
            errors.append(kind)
        else:
            _skip(symbol, reason, errors)

    grouped: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for symbol, market in _normalize_items(items):
        if market not in _SYMBOL_SUFFIX:
            skip(symbol, f"unsupported market {market}", "UnsupportedMarket")
            continue
        grouped[market].append((symbol, market, _yf_symbol(symbol, market)))

    with _library_log_muted(quiet):
        _fetch_history_groups(grouped, period, rows, skip)

    if quiet and errors:
        log.warning("quotes.yfinance.history_skipped", count=len(errors), kinds=sorted(set(errors)))
    return rows, errors


def _fetch_history_groups(grouped, period: str, rows: list[QuoteRow], skip) -> None:
    for market_items in grouped.values():
        yf_symbols = [yf_symbol for _symbol, _market, yf_symbol in market_items]
        try:
            history = yf.download(
                yf_symbols,
                period=period,
                interval="1d",
                group_by="ticker",
                auto_adjust=False,
                progress=False,
                threads=True,
            )
        except Exception as exc:  # noqa: BLE001
            for symbol, _market, yf_symbol in market_items:
                skip(symbol, f"{yf_symbol} download failed: {exc}", type(exc).__name__)
            continue

        for symbol, market, yf_symbol in market_items:
            try:
                meta = _meta_for(yf_symbol)
                currency = meta.get("currency")
                if not isinstance(currency, str) or not currency.strip():
                    raise ValueError("missing currency")
                frame = _frame_for_symbol(history, yf_symbol, len(market_items))
                frame = _drop_unfinished_session(frame, meta, _now_epoch())
                if frame.empty:
                    raise ValueError("missing price history")
                for row_index, row in frame.iterrows():
                    close_raw = row.get("Close")
                    if close_raw is None or pd.isna(close_raw):
                        continue
                    rows.append(
                        QuoteRow(
                            symbol=symbol,
                            market=market,
                            date=_date_from_index(row_index),
                            open=_decimal_or_none(row.get("Open")),
                            high=_decimal_or_none(row.get("High")),
                            low=_decimal_or_none(row.get("Low")),
                            close=_decimal_required(close_raw, "close"),
                            volume=(
                                int(row.get("Volume"))
                                if row.get("Volume") is not None and not pd.isna(row.get("Volume"))
                                else None
                            ),
                            currency=currency.strip(),
                        )
                    )
            except Exception as exc:  # noqa: BLE001 - per-ticker isolation
                skip(symbol, str(exc), type(exc).__name__)


@dataclass(frozen=True)
class SymbolHistory:
    """Daily bars of one symbol and the splits of the same period.

    ``rows``: the prices are the source's ``Open``/``High``/``Low``/``Close`` of a request with
    ``auto_adjust=False``. The source restates those for every split that came later and does not adjust them
    for dividends; the dividend-adjusted series is ``Adj Close``, which is never read here.

    ``splits``: ``(day, ratio)`` per split of the period, oldest first, from the ``Stock Splits`` column: ``day``
    is the first day traded at the new share count and ``ratio`` the new shares per old share (2 for a
    two-for-one split, 0.2 for a one-for-five reverse split). The price of a day before ``day`` as it was
    quoted then is that day's ``Close`` times ``ratio``.
    """

    rows: list[QuoteRow]
    splits: list[tuple[date_type, Decimal]]


class AmbiguousHistory(ValueError):
    """The source's answer for one symbol cannot be read one way only. The message is a fixed reason: it names
    no symbol and carries no value."""


# Where a market's trading day is read when the source stamps its bars with a time zone.
_EXCHANGE_ZONE = {"US": "America/New_York", "LSE": "Europe/London"}


def _finite_or_none(raw: object) -> Decimal | None:
    """A number of the source; None when there is none or it is not finite (NaN, an infinity)."""
    value = _decimal_or_none(raw)
    return value if value is not None and value.is_finite() else None


def fetch_history_with_splits(
    symbol: str,
    market: str,
    period: str = "1mo",
    *,
    quiet: bool = False,
) -> SymbolHistory | None:
    """One symbol's daily bars over ``period`` with the splits of that period, in one history request.

    ``None``: the source does not know the symbol, or has no bar in the period. Any other failure is raised, so
    that the caller can tell "not found" from "could not be asked" (the exception's message may name the
    symbol): a transport error, a rate limit, and an answer that carries an HTTP status instead of prices. A
    market the source does not serve raises ``ValueError``. One case cannot be told apart: for the period
    ``max`` the library looks the symbol's time zone up first and reports a lookup that failed like a symbol it
    does not know; that reads as ``None`` here.

    The bar of a session that is still open is dropped as in :func:`fetch_history`; a split dated on it is
    kept, because it changes how every earlier day reads. ``quiet`` mutes the yfinance library's own logger
    for the call.

    The day of a bar is the exchange's trading day: an index that carries a time zone is read in the market's
    own zone first (a bar stamped in UTC would otherwise fall on the day before or after); an index without
    one is taken as it is. A price or a volume that is not a finite number is a missing value; a bar without a
    finite close above zero is left out. ``AmbiguousHistory`` is raised, and nothing returned, when the answer
    cannot be read one way only: a split whose ratio is not a finite number above zero, a split date that is
    there twice, or a bar date that is there twice. A ratio is never multiplied twice. In the ``Stock Splits``
    column only an exact 0 means "no split that day" (what the library fills ordinary days with); a NaN there
    is refused like an infinity, because a split that is not undone restores every earlier day wrongly.
    """
    from yfinance.exceptions import YFTickerMissingError

    [(symbol, market)] = _normalize_items([(symbol, market)])
    if market not in _SYMBOL_SUFFIX:
        raise ValueError(f"unsupported market {market}")
    yf_symbol = _yf_symbol(symbol, market)

    with _library_log_muted(quiet):
        ticker = yf.Ticker(yf_symbol)
        try:
            frame = ticker.history(
                period=period, interval="1d", auto_adjust=False, actions=True, raise_errors=True
            )
        except YFTickerMissingError as exc:
            if "status_code" in str(getattr(exc, "debug_info", "")):
                raise  # the source answered with an error status, not with "no such symbol"
            return None
        if frame is None or frame.empty or "Close" not in frame:
            return None
        meta = ticker.get_history_metadata()
    meta = meta if isinstance(meta, dict) else {}
    currency = meta.get("currency")
    if not isinstance(currency, str) or not currency.strip():
        raise ValueError("missing currency")

    if getattr(frame.index, "tz", None) is not None:
        frame = frame.tz_convert(_EXCHANGE_ZONE[market])

    splits: list[tuple[date_type, Decimal]] = []
    if "Stock Splits" in frame:
        for row_index, raw in frame["Stock Splits"].items():
            ratio = _finite_or_none(raw)
            if ratio is not None and ratio == 0:
                continue  # the library fills the days without a split with 0, and with nothing else
            if ratio is None or ratio < 0:  # NaN too: "no number" is not "no split"
                raise AmbiguousHistory("split ratio is not a finite number above zero")
            day = _date_from_index(row_index)
            if any(day == other for other, _ratio in splits):
                raise AmbiguousHistory("duplicate split date")
            splits.append((day, ratio))
    splits.sort()

    rows: list[QuoteRow] = []
    days: set[date_type] = set()
    for row_index, row in _drop_unfinished_session(frame, meta, _now_epoch()).iterrows():
        day = _date_from_index(row_index)
        if day in days:
            raise AmbiguousHistory("duplicate bar date")
        days.add(day)
        close = _finite_or_none(row.get("Close"))
        if close is None or close <= 0:
            continue
        volume = _finite_or_none(row.get("Volume"))
        rows.append(
            QuoteRow(
                symbol=symbol,
                market=market,
                date=day,
                open=_finite_or_none(row.get("Open")),
                high=_finite_or_none(row.get("High")),
                low=_finite_or_none(row.get("Low")),
                close=close,
                volume=int(volume) if volume is not None else None,
                currency=currency.strip(),
            )
        )
    if not rows:
        return None
    return SymbolHistory(rows=rows, splits=splits)


def backfill_range(
    db: Session,
    items: list[tuple[str, str]],
    period: str = "1mo",
) -> RefreshResult:
    """Backfill ``price_history`` with ``period`` of daily OHLC per item."""
    rows, errors = fetch_history(items, period=period)
    for row in rows:
        db.merge(
            PriceHistory(
                symbol=row.symbol,
                market=row.market,
                date=row.date,
                open=row.open,
                high=row.high,
                low=row.low,
                close=row.close,
                volume=row.volume,
                turnover=None,
                currency=row.currency,
                source="yfinance",
            )
        )
    db.commit()
    return RefreshResult(ok_count=len(rows), skipped_count=len(errors), errors=errors)
