"""Window XIRR is not shown when its opening snapshot row was written while a held symbol had no price (#604):
the row is too low and the figure built on it too high. Every figure here is invented."""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from app.models.fx_rate import FXRate
from app.models.price_history import PriceHistory
from app.services import portfolio_service, portfolio_snapshot_service

from .test_windowed_xirr import FrozenDate, _buy, _price, _quote, _sell, _snapshot

# FrozenDate.today() is 2026-05-29.
OPEN_1M, OPEN_3M, OPEN_YTD, OPEN_1Y = date(2026, 4, 29), date(2026, 2, 28), date(2026, 1, 1), date(2025, 5, 29)


def _summary(db_session, mock_get_quotes, monkeypatch):
    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", FrozenDate.today)
    mock_get_quotes.return_value = _quote()
    return portfolio_service.get_portfolio_summary(db_session)


def _seed_snapshots_and_0050(db_session) -> None:
    db_session.add(_buy("0050", date(2025, 1, 10), qty=100))
    for opening in (OPEN_1M, OPEN_3M, OPEN_YTD, OPEN_1Y):
        db_session.add(_snapshot(opening))
        db_session.add(_price("0050", opening))


@patch("app.services.portfolio_service.get_stock_quotes")
def test_a_window_whose_opening_day_has_an_unpriced_holding_shows_no_figure(mock_get_quotes, db_session, monkeypatch):
    _seed_snapshots_and_0050(db_session)
    # Held from February to the middle of April, never priced: on the opening day of the 3-month window only.
    db_session.add(_buy("033747", date(2026, 2, 2), qty=1000))
    db_session.add(_sell("033747", date(2026, 4, 15), qty=1000, price=Decimal("1")))
    db_session.commit()

    summary = _summary(db_session, mock_get_quotes, monkeypatch)

    assert summary.portfolio_xirr_3m is None
    assert set(summary.portfolio_xirr_incomplete) == {"3m"}
    incomplete = summary.portfolio_xirr_incomplete["3m"]
    assert incomplete.opening_date == OPEN_3M
    assert [(u.symbol, u.market, u.reason) for u in incomplete.unpriced] == [("033747", "TW", "no_close_yet")]
    # The other windows, the lifetime figure and the holding's own windows are as before.
    assert summary.portfolio_xirr_1m is not None
    assert summary.portfolio_xirr_ytd is not None
    assert summary.portfolio_xirr_1y is not None
    assert summary.portfolio_xirr is not None
    assert summary.holdings[0].xirr_3m is not None


@patch("app.services.portfolio_service.get_stock_quotes")
def test_a_holding_whose_closes_switched_currency_and_back_withholds_the_window(
    mock_get_quotes, db_session, monkeypatch
):
    """Dollar closes, a pound close in between, dollar closes again before the opening day, and only the pound
    has a rate: the opening row counts the holding 0, so the window is withheld."""
    _seed_snapshots_and_0050(db_session)
    foreign = _buy("UUUU", date(2026, 2, 2), qty=5)
    foreign.market, foreign.currency, foreign.fx_rate_to_twd = "US", "USD", Decimal("30")
    db_session.add(foreign)
    for close_date, currency in ((date(2026, 2, 2), "USD"), (date(2026, 2, 10), "GBP"), (date(2026, 2, 20), "USD")):
        db_session.add(
            PriceHistory(
                symbol="UUUU", market="US", date=close_date, close=Decimal("12"), currency=currency, source="yfinance"
            )
        )
    db_session.add(FXRate(currency="GBP", date=date(2026, 2, 2), rate_to_twd=Decimal("40"), source="test"))
    db_session.commit()

    summary = _summary(db_session, mock_get_quotes, monkeypatch)

    assert summary.portfolio_xirr_3m is None and summary.portfolio_xirr_1m is None
    assert set(summary.portfolio_xirr_incomplete) == {"1m", "3m"}
    assert [(u.symbol, u.market, u.reason) for u in summary.portfolio_xirr_incomplete["3m"].unpriced] == [
        ("UUUU", "US", "no_fx_rate")
    ]
    assert summary.portfolio_xirr_ytd is not None and summary.portfolio_xirr_1y is not None


@patch("app.services.portfolio_service.get_stock_quotes")
def test_the_day_of_the_row_actually_used_decides_not_the_window_start(mock_get_quotes, db_session, monkeypatch):
    db_session.add(_buy("0050", date(2025, 1, 10), qty=100))
    db_session.add(_price("0050", date(2025, 1, 10)))
    # The latest row on or before the 1-month window start is three days earlier; the unpriced symbol was
    # bought the day after that row.
    db_session.add(_snapshot(date(2026, 4, 26)))
    db_session.add(_buy("033747", date(2026, 4, 27), qty=1000))
    db_session.commit()
    # Quoted today, so today's value holds it: its buy after the row's day is a flow of the window (#608).
    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", FrozenDate.today)
    mock_get_quotes.return_value = {
        **_quote(),
        "033747": {
            "symbol": "033747",
            "name": "033747",
            "current_price": Decimal("10.5"),
            "yesterday_close": Decimal("10.5"),
            "time": "13:30:00",
        },
    }

    summary = portfolio_service.get_portfolio_summary(db_session)

    assert summary.portfolio_xirr_1m is not None
    assert summary.portfolio_xirr_incomplete == {}


@patch("app.services.portfolio_service.get_stock_quotes")
def test_a_window_with_no_opening_row_is_none_and_not_listed(mock_get_quotes, db_session, monkeypatch):
    db_session.add(_buy("0050", date(2025, 1, 10), qty=100))
    db_session.add(_buy("033747", date(2025, 1, 10), qty=1000))
    db_session.add(_snapshot(OPEN_1M))
    db_session.add(_price("0050", OPEN_1M))
    db_session.commit()

    summary = _summary(db_session, mock_get_quotes, monkeypatch)

    assert summary.portfolio_xirr_3m is None and summary.portfolio_xirr_1y is None
    assert summary.portfolio_xirr_1m is None
    assert set(summary.portfolio_xirr_incomplete) == {"1m"}


@patch("app.services.portfolio_service.get_stock_quotes")
def test_everything_priced_lists_nothing(mock_get_quotes, db_session, monkeypatch):
    _seed_snapshots_and_0050(db_session)
    db_session.commit()

    summary = _summary(db_session, mock_get_quotes, monkeypatch)

    assert summary.portfolio_xirr_incomplete == {}
    assert None not in (
        summary.portfolio_xirr_1m, summary.portfolio_xirr_3m, summary.portfolio_xirr_ytd, summary.portfolio_xirr_1y,
    )
    assert summary.model_dump(mode="json")["portfolio_xirr_incomplete"] == {}


@patch("app.services.portfolio_service.get_stock_quotes")
def test_the_listing_is_serialised_for_the_client(mock_get_quotes, db_session, monkeypatch):
    _seed_snapshots_and_0050(db_session)
    db_session.add(_buy("033747", date(2025, 1, 10), qty=1000))
    db_session.commit()

    body = _summary(db_session, mock_get_quotes, monkeypatch).model_dump(mode="json")

    assert set(body["portfolio_xirr_incomplete"]) == {"1m", "3m", "ytd", "1y"}
    assert body["portfolio_xirr_incomplete"]["1y"] == {
        "opening_date": "2025-05-29",
        "unpriced": [{"symbol": "033747", "market": "TW", "reason": "no_close_yet"}],
    }
    assert [body[f"portfolio_xirr_{w}"] for w in ("1m", "3m", "ytd", "1y")] == [None, None, None, None]
