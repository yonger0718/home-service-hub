"""The portfolio's window XIRR counts every trade and dividend once (#608).

The window opens with a snapshot row, an end-of-day figure: what was traded or paid on the row's day is already in
it or behind it. The value is dated the row's day and the flows are those after it. Before, the flows began on the
window's first day whatever the row's day was: a trade on a first day that had a row was counted twice, and a
trade between an older row and the first day was not counted at all. Every figure here is invented.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest

from app.models import portfolio as models
from app.services import portfolio_service, portfolio_snapshot_service

from .test_windowed_xirr import _buy, _price, _quote, _sell, _snapshot

# FrozenDate.today() is 2026-05-29; the 1y window starts 365 days before it.
TODAY = date(2026, 5, 29)
OPEN_1Y = date(2025, 5, 29)
LONG_BEFORE = date(2025, 1, 10)


def _dividend(symbol: str, day: date, amount: str) -> models.Dividend:
    """A dividend whose flow is dated ``day`` (a row without a confirmed receipt counts on its ex-dividend day)."""
    return models.Dividend(
        symbol=symbol,
        market="TW",
        amount=Decimal(amount),
        ex_dividend_date=datetime.combine(day, datetime.min.time()),
    )


def _summary_and_window_flows(db_session, mock_get_quotes, monkeypatch, opening_day: date, opening_value: str):
    """The summary, and the flows the 1y window handed to the XIRR function (found by their opening flow)."""
    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", lambda: TODAY)
    mock_get_quotes.return_value = _quote()
    db_session.commit()
    with patch.object(portfolio_service, "_calculate_xirr", wraps=portfolio_service._calculate_xirr) as xirr:
        summary = portfolio_service.get_portfolio_summary(db_session)
    opening = (opening_day, -Decimal(opening_value))
    windows = [
        call.args[0]
        for call in xirr.call_args_list
        if call.args[0][0] == opening and call.args[0][-1] == (TODAY, summary.total_market_value)
    ]
    assert len(windows) == 1, "one portfolio window opens with that row"
    return summary, windows[0]


def _one_year_rate(opening_value: str, closing_value: Decimal) -> float:
    """Put in ``opening_value``, hold exactly 365 days, take out ``closing_value``: the rate is the plain ratio."""
    return float(closing_value) / float(opening_value) - 1


@patch("app.services.portfolio_service.get_stock_quotes")
def test_a_buy_on_the_first_day_is_in_the_rows_value_and_not_added_again(mock_get_quotes, db_session, monkeypatch):
    db_session.add(_buy("0050", LONG_BEFORE, qty=60))
    db_session.add(_buy("0050", OPEN_1Y, qty=40))  # 400 paid on the first day
    db_session.add(_snapshot(OPEN_1Y, market_value="1000"))  # the day's row: all 100 shares
    db_session.add(_price("0050", OPEN_1Y))

    summary, flows = _summary_and_window_flows(db_session, mock_get_quotes, monkeypatch, OPEN_1Y, "1000")

    assert flows == [(OPEN_1Y, Decimal("-1000")), (TODAY, summary.total_market_value)]
    assert float(summary.portfolio_xirr_1y) == pytest.approx(
        _one_year_rate("1000", summary.total_market_value), abs=1e-6
    )
    # Counted twice, 1,400 would have gone in for the same position: a loss instead of a gain.
    assert summary.portfolio_xirr_1y > 0
    assert _one_year_rate("1400", summary.total_market_value) < 0


@patch("app.services.portfolio_service.get_stock_quotes")
def test_a_sell_on_the_first_day_is_out_of_the_rows_value_and_not_added_as_an_inflow(
    mock_get_quotes, db_session, monkeypatch
):
    db_session.add(_buy("0050", LONG_BEFORE, qty=100))
    db_session.add(_sell("0050", OPEN_1Y, qty=20))  # 240 received on the first day
    db_session.add(_snapshot(OPEN_1Y, market_value="800"))  # the day's row: the 80 shares left
    db_session.add(_price("0050", OPEN_1Y))

    summary, flows = _summary_and_window_flows(db_session, mock_get_quotes, monkeypatch, OPEN_1Y, "800")

    assert flows == [(OPEN_1Y, Decimal("-800")), (TODAY, summary.total_market_value)]
    assert float(summary.portfolio_xirr_1y) == pytest.approx(
        _one_year_rate("800", summary.total_market_value), abs=1e-6
    )
    # With the 240 added on top, the same position would have shown a far higher rate.
    assert float(summary.portfolio_xirr_1y) < _one_year_rate("560", summary.total_market_value)


@patch("app.services.portfolio_service.get_stock_quotes")
def test_a_dividend_on_the_rows_day_belongs_to_the_time_before_the_window(mock_get_quotes, db_session, monkeypatch):
    db_session.add(_buy("0050", LONG_BEFORE, qty=100))
    db_session.add(_dividend("0050", OPEN_1Y, "50"))
    db_session.add(_dividend("0050", OPEN_1Y + timedelta(days=1), "30"))
    # 1,005 and not 1,000: the holding's own 1y window opens with 100 shares at 10.
    db_session.add(_snapshot(OPEN_1Y, market_value="1005"))
    db_session.add(_price("0050", OPEN_1Y))

    summary, flows = _summary_and_window_flows(db_session, mock_get_quotes, monkeypatch, OPEN_1Y, "1005")

    assert flows == [
        (OPEN_1Y, Decimal("-1005")),
        (OPEN_1Y + timedelta(days=1), Decimal("30")),
        (TODAY, summary.total_market_value),
    ]


@pytest.mark.parametrize("days_before", [1, 2, 3])
@patch("app.services.portfolio_service.get_stock_quotes")
def test_trades_between_an_older_row_and_the_first_day_are_counted(
    mock_get_quotes, db_session, monkeypatch, days_before
):
    """No row on the first day: the window opens with the row of ``days_before`` days earlier. The buy of the next
    day (the first day itself when the row is of the day before) is not in that row, so it is a flow."""
    row_day = OPEN_1Y - timedelta(days=days_before)
    buy_day = row_day + timedelta(days=1)
    db_session.add(_buy("0050", LONG_BEFORE, qty=60))
    db_session.add(_buy("0050", buy_day, qty=40))  # 400 paid after the row
    db_session.add(_snapshot(row_day, market_value="600"))
    db_session.add(_price("0050", row_day))

    summary, flows = _summary_and_window_flows(db_session, mock_get_quotes, monkeypatch, row_day, "600")

    assert flows == [(row_day, Decimal("-600")), (buy_day, Decimal("-400")), (TODAY, summary.total_market_value)]
    assert summary.portfolio_xirr_1y == portfolio_service._calculate_xirr(flows)
    # Roughly 1,000 in and the position of today out; without the 400 the rate would be far above this.
    assert float(summary.portfolio_xirr_1y) < _one_year_rate("600", summary.total_market_value) / 2


@patch("app.services.portfolio_service.get_stock_quotes")
def test_a_trade_on_the_day_of_an_older_row_is_in_that_row(mock_get_quotes, db_session, monkeypatch):
    row_day = OPEN_1Y - timedelta(days=2)
    db_session.add(_buy("0050", LONG_BEFORE, qty=60))
    db_session.add(_buy("0050", row_day, qty=40))
    db_session.add(_snapshot(row_day, market_value="1000"))
    db_session.add(_price("0050", row_day))

    summary, flows = _summary_and_window_flows(db_session, mock_get_quotes, monkeypatch, row_day, "1000")

    assert flows == [(row_day, Decimal("-1000")), (TODAY, summary.total_market_value)]


@patch("app.services.portfolio_service.get_stock_quotes")
def test_a_window_with_no_trade_near_its_start_is_as_before(mock_get_quotes, db_session, monkeypatch):
    db_session.add(_buy("0050", LONG_BEFORE, qty=100))
    db_session.add(_sell("0050", date(2025, 11, 3), qty=20))
    # 1,005 and not 1,000: the holding's own 1y window opens with 100 shares at 10 and would look the same.
    db_session.add(_snapshot(OPEN_1Y, market_value="1005"))
    db_session.add(_price("0050", OPEN_1Y))

    summary, flows = _summary_and_window_flows(db_session, mock_get_quotes, monkeypatch, OPEN_1Y, "1005")

    # The series the old rule gave (opening dated the first day, flows from the first day on): nothing changes
    # for a window with a row on its first day and no flow on that day.
    assert flows == [
        (OPEN_1Y, Decimal("-1005")),
        (date(2025, 11, 3), Decimal("240")),
        (TODAY, summary.total_market_value),
    ]
    assert summary.portfolio_xirr_1y == portfolio_service._calculate_xirr(flows)


@patch("app.services.portfolio_service.get_stock_quotes")
def test_a_holdings_own_window_still_counts_a_first_day_trade_as_a_flow(mock_get_quotes, db_session, monkeypatch):
    """Per holding the opening is the quantity held before the first day, so the first day's buy is a flow: once."""
    db_session.add(_buy("0050", LONG_BEFORE, qty=60))
    db_session.add(_buy("0050", OPEN_1Y, qty=40))
    db_session.add(_snapshot(OPEN_1Y, market_value="1000"))
    db_session.add(_price("0050", OPEN_1Y))
    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", lambda: TODAY)
    mock_get_quotes.return_value = _quote()
    db_session.commit()

    with patch.object(portfolio_service, "_calculate_xirr", wraps=portfolio_service._calculate_xirr) as xirr:
        summary = portfolio_service.get_portfolio_summary(db_session)

    holding_value = summary.holdings[0].market_value
    assert [
        (OPEN_1Y, Decimal("-600")),  # 60 shares held before the first day, at the first day's close
        (OPEN_1Y, Decimal("-400")),  # the first day's buy
        (TODAY, holding_value),
    ] in [call.args[0] for call in xirr.call_args_list]
    assert summary.holdings[0].xirr_1y is not None


def test_with_an_opening_day_the_flows_are_those_after_it_up_to_today() -> None:
    window_start, row_day = date(2026, 4, 29), date(2026, 4, 27)
    today = date(2026, 5, 29)
    cashflows = [
        (date(2026, 4, 26), Decimal("-999")),  # before the row
        (row_day, Decimal("-10")),  # the row's own day: in the row
        (date(2026, 4, 28), Decimal("-20")),  # after the row, before the first day
        (window_start, Decimal("-30")),
        (today, Decimal("5")),
        (date(2026, 5, 30), Decimal("999")),  # after today
    ]
    captured = {}

    def fake_xirr(flows):
        captured["flows"] = flows
        return Decimal("0.5")

    with patch.object(portfolio_service, "_calculate_xirr", side_effect=fake_xirr):
        result = portfolio_service._calculate_windowed_xirr(
            window_start, today, cashflows, Decimal("1000"), Decimal("1100"), opening_date=row_day
        )

    assert result == Decimal("0.5")
    assert captured["flows"] == [
        (row_day, Decimal("-1000")),
        (date(2026, 4, 28), Decimal("-20")),
        (window_start, Decimal("-30")),
        (today, Decimal("5")),
        (today, Decimal("1100")),
    ]


def test_an_opening_day_equal_to_the_first_day_leaves_the_first_days_flows_out() -> None:
    window_start, today = date(2026, 4, 29), date(2026, 5, 29)
    cashflows = [(window_start, Decimal("-10")), (date(2026, 4, 30), Decimal("-20"))]
    captured = {}

    def fake_xirr(flows):
        captured["flows"] = flows
        return Decimal("0.5")

    with patch.object(portfolio_service, "_calculate_xirr", side_effect=fake_xirr):
        portfolio_service._calculate_windowed_xirr(
            window_start, today, cashflows, Decimal("1000"), Decimal("1100"), opening_date=window_start
        )

    assert captured["flows"] == [
        (window_start, Decimal("-1000")),
        (date(2026, 4, 30), Decimal("-20")),
        (today, Decimal("1100")),
    ]


def test_an_opening_row_worth_nothing_adds_no_opening_flow_and_still_starts_after_its_day() -> None:
    window_start, today = date(2026, 4, 29), date(2026, 5, 29)
    cashflows = [(window_start, Decimal("-10")), (date(2026, 4, 30), Decimal("-20"))]
    captured = {}

    def fake_xirr(flows):
        captured["flows"] = flows
        return None

    with patch.object(portfolio_service, "_calculate_xirr", side_effect=fake_xirr):
        portfolio_service._calculate_windowed_xirr(
            window_start, today, cashflows, Decimal("0"), Decimal("1100"), opening_date=window_start
        )

    assert captured["flows"] == [(date(2026, 4, 30), Decimal("-20")), (today, Decimal("1100"))]
