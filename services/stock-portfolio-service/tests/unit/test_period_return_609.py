"""Short windows (1m, 3m, ytd) expose un-annualised period returns alongside XIRR (#609).

Every symbol, date and figure here is invented.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest

from app.models import portfolio as models
from app.models.portfolio_snapshot import PortfolioSnapshot
from app.models.price_history import PriceHistory
from app.services import portfolio_service, portfolio_snapshot_service

TODAY = date(2026, 5, 29)
NOMINAL_3M = date(2026, 2, 28)


def _dt(value: date) -> datetime:
    return datetime.combine(value, datetime.min.time())


def _buy(symbol: str, trade_date: date, qty: int = 100, price: str = "10") -> models.Transaction:
    return models.Transaction(
        symbol=symbol,
        name=symbol,
        type=models.TransactionType.BUY,
        quantity=qty,
        price=Decimal(price),
        fee=Decimal("0"),
        tax=Decimal("0"),
        trade_date=_dt(trade_date),
    )


def _sell(symbol: str, trade_date: date, qty: int = 100, price: str = "10") -> models.Transaction:
    return models.Transaction(
        symbol=symbol,
        name=symbol,
        type=models.TransactionType.SELL,
        quantity=qty,
        price=Decimal(price),
        fee=Decimal("0"),
        tax=Decimal("0"),
        trade_date=_dt(trade_date),
    )


def _snapshot(snapshot_date: date, market_value: str = "1000") -> PortfolioSnapshot:
    return PortfolioSnapshot(
        date=snapshot_date,
        total_market_value=Decimal(market_value),
        total_cost=Decimal("1000"),
        total_unrealized_pnl=Decimal("0"),
        total_dividends=Decimal("0"),
        total_realized_pnl=Decimal("0"),
        portfolio_xirr=None,
    )


def _price(symbol: str, price_date: date, close: str = "10") -> PriceHistory:
    return PriceHistory(
        symbol=symbol,
        date=price_date,
        close=Decimal(close),
        source="TWSE",
    )


def _quote(symbol: str, current_price: str = "12") -> dict[str, dict[str, Decimal | str]]:
    return {
        symbol: {
            "symbol": symbol,
            "name": symbol,
            "current_price": Decimal(current_price),
            "yesterday_close": Decimal("11"),
            "time": "13:30:00",
        }
    }


def test_period_return_full_year_matches_annualised_rate() -> None:
    first_day = date(2025, 5, 29)
    last_day = date(2026, 5, 29)
    assert (last_day - first_day).days == 365
    assert portfolio_service._period_return(Decimal("0.10"), first_day, last_day) == Decimal("0.10")


def test_period_return_unannualises_short_span() -> None:
    last_day = TODAY
    first_day = last_day - timedelta(days=92)
    xirr = Decimal("-0.469049")
    expected = (1.0 + float(xirr)) ** (92 / 365.0) - 1.0

    result = portfolio_service._period_return(xirr, first_day, last_day)

    assert result is not None
    assert float(result) == pytest.approx(expected, abs=1e-4)
    assert float(result) == pytest.approx(-0.1475, abs=1e-3)


def test_period_return_returns_none_for_zero_days_or_missing_xirr() -> None:
    assert portfolio_service._period_return(Decimal("0.10"), date(2027, 1, 1), date(2027, 1, 1)) is None
    assert portfolio_service._period_return(None, NOMINAL_3M, TODAY) is None


@patch("app.services.portfolio_service.get_stock_quotes")
def test_summary_period_return_uses_opening_row_date_and_keeps_xirr_unchanged(
    mock_get_quotes, db_session, monkeypatch
) -> None:
    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", lambda: TODAY)
    row_date = NOMINAL_3M - timedelta(days=2)
    db_session.add(_buy("ZZA", date(2025, 1, 10), qty=100, price="10"))
    db_session.add(_snapshot(row_date, market_value="1000"))
    db_session.add(_price("ZZA", row_date, close="10"))
    db_session.commit()
    mock_get_quotes.return_value = _quote("ZZA", current_price="12")

    summary = portfolio_service.get_portfolio_summary(db_session)

    expected_xirr_3m = portfolio_service._calculate_windowed_xirr(
        NOMINAL_3M,
        TODAY,
        [(date(2025, 1, 10), Decimal("-1000"))],
        Decimal("1000"),
        summary.total_market_value,
        opening_date=row_date,
    )
    assert summary.portfolio_xirr_3m is not None
    assert summary.portfolio_xirr_3m == expected_xirr_3m
    assert summary.portfolio_period_return_start_3m == row_date
    assert summary.portfolio_period_return_3m == portfolio_service._period_return(
        summary.portfolio_xirr_3m, row_date, TODAY
    )
    assert summary.portfolio_period_return_3m != portfolio_service._period_return(
        summary.portfolio_xirr_3m, NOMINAL_3M, TODAY
    )


@patch("app.services.portfolio_service.get_stock_quotes")
def test_incomplete_window_withholds_period_return_and_start(
    mock_get_quotes, db_session, monkeypatch
) -> None:
    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", lambda: TODAY)
    db_session.add(_buy("ZZA", date(2025, 1, 10), qty=100, price="10"))
    db_session.add(_price("ZZA", NOMINAL_3M, close="10"))
    # Held on NOMINAL_3M with no price history, making the 3m opening row incomplete.
    db_session.add(_buy("ZZB", date(2026, 2, 2), qty=100, price="10"))
    db_session.add(_sell("ZZB", date(2026, 4, 15), qty=100, price="10"))
    db_session.add(_snapshot(NOMINAL_3M, market_value="1000"))
    db_session.commit()
    mock_get_quotes.return_value = _quote("ZZA", current_price="12")

    summary = portfolio_service.get_portfolio_summary(db_session)

    assert "3m" in summary.portfolio_xirr_incomplete
    assert summary.portfolio_xirr_3m is None
    assert summary.portfolio_period_return_3m is None
    assert summary.portfolio_period_return_start_3m is None


@patch("app.services.portfolio_service.get_stock_quotes")
def test_ytd_on_january_first_returns_none_period_return(
    mock_get_quotes, db_session, monkeypatch
) -> None:
    jan_1 = date(2027, 1, 1)
    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", lambda: jan_1)
    db_session.add(_buy("ZZA", date(2026, 6, 1), qty=100, price="10"))
    db_session.add(_snapshot(jan_1, market_value="1000"))
    db_session.add(_price("ZZA", jan_1, close="10"))
    db_session.commit()
    mock_get_quotes.return_value = _quote("ZZA", current_price="12")

    summary = portfolio_service.get_portfolio_summary(db_session)

    assert summary.portfolio_xirr_ytd is None
    assert summary.portfolio_period_return_ytd is None
    assert summary.portfolio_period_return_start_ytd is None
    assert summary.holdings[0].period_return_ytd is None


@patch("app.services.portfolio_service.get_stock_quotes")
def test_holding_bought_inside_window_uses_days_from_first_buy(
    mock_get_quotes, db_session, monkeypatch
) -> None:
    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", lambda: TODAY)
    first_buy_date = date(2026, 4, 20)
    db_session.add(_buy("ZZB", first_buy_date, qty=100, price="10"))
    db_session.commit()
    mock_get_quotes.return_value = _quote("ZZB", current_price="12")

    summary = portfolio_service.get_portfolio_summary(db_session)
    holding = summary.holdings[0]

    assert holding.xirr_3m is not None
    expected_from_buy = portfolio_service._period_return(holding.xirr_3m, first_buy_date, TODAY)
    from_window_start = portfolio_service._period_return(holding.xirr_3m, NOMINAL_3M, TODAY)
    assert holding.period_return_3m == expected_from_buy
    assert holding.period_return_3m != from_window_start
