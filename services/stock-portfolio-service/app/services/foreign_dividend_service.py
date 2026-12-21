from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation

import structlog
import yfinance as yf
from sqlalchemy.orm import Session

from ..models import portfolio as models
from ..models.fx_rate import FXRate
from .quotes.yfinance_fetcher import _SYMBOL_SUFFIX

log = structlog.get_logger(__name__)

_FOREIGN_MARKETS = frozenset({"US", "LSE"})
_FX_LOOKBACK_DAYS = 7
_TW = timezone(timedelta(hours=8))


def _day(value: object) -> date:
    """The calendar day a stored trade or ex-dividend timestamp stands for.

    Importers and this job store a day as midnight UTC, hand-entered rows as
    midnight Taipei; read in Taipei time both give the intended day, whatever
    time zone the database session returns them in.
    """
    if isinstance(value, datetime):
        return value.astimezone(_TW).date() if value.tzinfo else value.date()
    return value


def _to_yfinance_symbol(symbol: str, market: str) -> str:
    """Reproduce the quote-fetcher convention: append .L for LSE, no suffix for US.

    Canonical symbols in this codebase strip the .L suffix; the quote and
    dividend fetchers add it back before calling yf.Ticker.
    """
    suffix = _SYMBOL_SUFFIX.get(market, "")
    return f"{symbol}{suffix}"


def _split_factor(splits: list[tuple[date, Decimal]], after: date, until: date | None = None) -> Decimal:
    """Product of the split ratios dated after ``after`` and, when given, on or before ``until``."""
    factor = Decimal("1")
    for split_date, ratio in splits:
        if split_date > after and (until is None or split_date <= until):
            factor *= ratio
    return factor


def _quantity_held_at(
    transactions: list, symbol: str, market: str, ex_date: date,
    splits: list[tuple[date, Decimal]] | None = None,
) -> Decimal:
    """Shares of (symbol, market) held before ex_date, in the share count of ex_date.

    Only trades with ``trade_date < ex_date`` count toward entitlement: a buy
    on the ex-date earns nothing for that dividend, while a sell on the
    ex-date still earns it. A trade made before a split is carried through
    every split up to the ex-date; ``transactions`` are the stored rows, not
    the corporate-action-adjusted views (that table has no foreign splits).
    """
    total = Decimal("0")
    for txn in transactions:
        if txn.symbol != symbol or (txn.market or "") != market:
            continue
        trade_day = _day(txn.trade_date)
        if trade_day >= ex_date:
            continue
        qty = Decimal(str(txn.quantity or 0)) * _split_factor(splits or [], trade_day, ex_date)
        if txn.type == models.TransactionType.BUY:
            total += qty
        elif txn.type == models.TransactionType.SELL:
            total -= qty
    return total


def _splits(ticker: object) -> list[tuple[date, Decimal]]:
    """The ticker's split history as (date, ratio), oldest first."""
    series = getattr(ticker, "splits", None)
    if series is None:
        return []
    out = []
    for index, ratio in series.items():
        value = _decimal_amount(ratio)
        out.append((index.date() if hasattr(index, "date") else index, value))
    return sorted(out)


def _foreign_symbols(transactions: list) -> list[tuple[str, str]]:
    """Return sorted distinct (symbol, market) pairs for US / LSE transactions."""
    return sorted(
        {
            (txn.symbol, txn.market or "")
            for txn in transactions
            if (txn.market or "") in _FOREIGN_MARKETS
        }
    )


def _fast_info_currency(ticker: object) -> str:
    fast_info = getattr(ticker, "fast_info", {})
    if hasattr(fast_info, "get"):
        raw = fast_info.get("currency")
    else:
        raw = getattr(fast_info, "currency", None)
    currency = (raw or "").strip()
    if not currency:
        raise ValueError("missing yfinance fast_info.currency")
    return currency


def _fx_lookup_currency(currency: str) -> str:
    return "GBP" if currency == "GBp" else currency.upper()


def _fx_rate_on_or_before(
    db: Session, currency: str, ex_date: date
) -> Decimal | None:
    base = _fx_lookup_currency(currency)
    if base == "TWD":
        return None
    earliest = ex_date - timedelta(days=_FX_LOOKBACK_DAYS)
    row = (
        db.query(FXRate.rate_to_twd)
        .filter(FXRate.currency == base)
        .filter(FXRate.date >= earliest)
        .filter(FXRate.date <= ex_date)
        .order_by(FXRate.date.desc())
        .limit(1)
        .scalar()
    )
    return Decimal(row) if row is not None else None


def _decimal_amount(raw: object) -> Decimal:
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"non-numeric dividend amount: {raw!r}") from exc
    if value <= 0:
        raise ValueError(f"invalid dividend amount: {raw!r}")
    return value


def refresh_today(db: Session) -> dict[str, object]:
    inserted = 0
    updated = 0
    kept = 0
    stale = 0
    skipped = 0
    errors: list[str] = []
    # Stored rows, not the adjusted views: splits come from the ticker itself (see _quantity_held_at).
    transactions = (
        db.query(models.Transaction)
        .filter(models.Transaction.market.in_(sorted(_FOREIGN_MARKETS)))
        .all()
    )
    positions = _foreign_symbols(transactions)
    for symbol, market in positions:
        # Counted per ticker and added only after its commit: a failed ticker is rolled back whole.
        t_inserted = t_updated = t_kept = t_stale = t_skipped = 0
        try:
            ticker = yf.Ticker(_to_yfinance_symbol(symbol, market))
            currency = _fast_info_currency(ticker)
            dividends = ticker.dividends
            splits = _splits(ticker)
            existing_rows = (
                db.query(models.Dividend)
                .filter(models.Dividend.symbol == symbol)
                .filter(models.Dividend.market == market)
                .all()
            )
            existing_by_date: dict[date, list[models.Dividend]] = {}
            for row in existing_rows:
                existing_by_date.setdefault(_day(row.ex_dividend_date), []).append(row)
            for index, raw_amount in dividends.items():
                ex_date = index.date() if hasattr(index, "date") else index
                matches = existing_by_date.get(ex_date, [])
                quantity = _quantity_held_at(transactions, symbol, market, ex_date, splits)
                if quantity <= 0:
                    if any(row.source == "yfinance" for row in matches):
                        t_stale += 1
                        log.warning(
                            "quotes.foreign_dividends.stale",
                            symbol=symbol,
                            market=market,
                            ex_dividend_date=ex_date.isoformat(),
                        )
                    continue
                if matches and (len(matches) > 1 or matches[0].source != "yfinance"):
                    t_kept += 1
                    continue
                fx_rate = _fx_rate_on_or_before(db, currency, ex_date)
                if _fx_lookup_currency(currency) != "TWD" and fx_rate is None:
                    t_skipped += 1
                    log.warning(
                        "quotes.foreign_dividends.skip",
                        symbol=symbol,
                        market=market,
                        ex_dividend_date=ex_date.isoformat(),
                        reason="missing_fx",
                    )
                    continue
                # yfinance quotes a dividend per share of TODAY's share count; put it back on the
                # share count of its ex-date so it matches the holding and the broker's statement.
                per_share = _decimal_amount(raw_amount) * _split_factor(splits, ex_date)
                amount = per_share * quantity
                if not matches:
                    ex_dt = datetime.combine(ex_date, time.min, tzinfo=timezone.utc)
                    new_row = models.Dividend(
                        symbol=symbol,
                        market=market,
                        amount=amount,
                        currency=currency,
                        fx_rate_to_twd=fx_rate,
                        ex_dividend_date=ex_dt,
                        received_date=ex_dt,
                        fee=Decimal("0"),
                        tax=Decimal("0"),
                        cash_dividend_per_share=per_share,
                        quantity_at_record_date=quantity,
                        source="yfinance",
                    )
                    db.add(new_row)
                    existing_by_date.setdefault(ex_date, []).append(new_row)
                    t_inserted += 1
                else:
                    existing = matches[0]
                    existing.amount = amount
                    existing.currency = currency
                    existing.fx_rate_to_twd = fx_rate
                    existing.cash_dividend_per_share = per_share
                    existing.quantity_at_record_date = quantity
                    t_updated += 1
            db.commit()
            inserted += t_inserted
            updated += t_updated
            kept += t_kept
            stale += t_stale
            skipped += t_skipped
        except Exception as exc:  # noqa: BLE001 - one bad ticker must not abort batch
            db.rollback()
            skipped += 1
            error = f"{symbol} ({market}): {exc}"
            errors.append(error)
            log.warning(
                "quotes.foreign_dividends.skip",
                symbol=symbol,
                market=market,
                reason=str(exc),
            )
    log.info(
        "quotes.foreign_dividends.done",
        requested=len(positions),
        inserted=inserted,
        updated=updated,
        kept=kept,
        stale=stale,
        skipped=skipped,
        errors=len(errors),
    )
    return {
        "requested": len(positions),
        "inserted": inserted,
        "updated": updated,
        "kept": kept,
        "stale": stale,
        "skipped": skipped,
        "errors": errors,
    }
