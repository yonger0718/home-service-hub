"""Daily snapshot: a TW holding without a live quote is counted at its last stored close and listed; the row's
XIRR is stored only when no holding is left out of the value (#604 follow-up).

The summary is the real one over an in-memory ledger; only the quote source is faked. Every symbol, quantity,
price and date here is invented.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.models import portfolio as models
from app.models.fx_rate import FXRate
from app.models.portfolio_snapshot import PortfolioSnapshot
from app.models.price_history import PriceHistory
from app.services import networth_backfill_service, portfolio_service
from app.services import portfolio_snapshot_service as snap_svc
from app.services import scheduler as sched

TODAY = date(2026, 3, 13)  # a Friday
QUOTED, UNQUOTED = "9801", "9802"


class FrozenDate(date):
    @classmethod
    def today(cls) -> date:
        return TODAY


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(portfolio_service, "date_type", FrozenDate)
    monkeypatch.setattr(snap_svc, "_today_tw", lambda: TODAY)


def _buy(symbol: str, market: str = "TW", *, qty: str, price: str, fx: str | None = None) -> models.Transaction:
    return models.Transaction(
        symbol=symbol,
        market=market,
        name=symbol,
        type=models.TransactionType.BUY,
        quantity=Decimal(qty),
        price=Decimal(price),
        currency="TWD" if market == "TW" else "USD",
        fx_rate_to_twd=Decimal(fx) if fx is not None else None,
        fee=Decimal("0"),
        tax=Decimal("0"),
        trade_date=datetime(2026, 1, 5),
    )


def _close(symbol: str, day: date, close: str, market: str = "TW", currency: str = "TWD") -> PriceHistory:
    return PriceHistory(
        symbol=symbol, market=market, date=day, close=Decimal(close), currency=currency, source="test"
    )


def _quote(price: str) -> dict:
    return {"current_price": Decimal(price), "yesterday_close": Decimal(price), "date": TODAY}


def _seed(db, *rows) -> None:
    db.add_all(rows)
    db.commit()


def _two_tw_holdings(db, *, unquoted_close_on: date | None = TODAY - timedelta(days=1)) -> None:
    rows = [_buy(QUOTED, qty="1000", price="50"), _buy(UNQUOTED, qty="2000", price="20")]
    if unquoted_close_on is not None:
        rows.append(_close(UNQUOTED, unquoted_close_on, "25"))
    _seed(db, *rows)


def _write(db, quotes: dict):
    with patch.object(portfolio_service, "get_stock_quotes", return_value=quotes):
        return snap_svc.write_today_snapshot_with_gaps(db, today=TODAY)


def _net(quantity: str, price: str) -> Decimal:
    """A TW holding's value as the summary counts it: quantity times price less the estimated selling costs."""
    gross = (Decimal(quantity) * Decimal(price)).quantize(Decimal("0.01"))
    return gross - portfolio_service._estimate_sell_costs(gross)


def _carried(close_date: date, *, stale: bool = False) -> dict:
    return {
        "symbol": UNQUOTED,
        "market": "TW",
        "close_date": close_date.isoformat(),
        "from": TODAY.isoformat(),
        "to": TODAY.isoformat(),
        "days": 1,
        "reason": "no_quote",
        "max_age_days": (TODAY - close_date).days,
        "price_stale": stale,
    }


def test_a_tw_holding_without_a_quote_is_counted_at_its_last_close_and_listed(db_session, rendered_log_lines):
    _two_tw_holdings(db_session)

    row, gaps = _write(db_session, {QUOTED: _quote("60")})

    assert gaps.carried_prices == [_carried(TODAY - timedelta(days=1))]
    assert gaps.not_valued == [] and gaps.stale_prices == []
    assert row.total_market_value == _net("1000", "60") + _net("2000", "25")
    assert row.total_cost == Decimal("90000")
    assert row.total_unrealized_pnl == row.total_market_value - row.total_cost
    (line,) = rendered_log_lines("portfolio_snapshot.carried_prices")
    assert line["level"] == "warning" and line["date"] == "2026-03-13"
    assert line["holdings"] == gaps.carried_prices
    # Symbols and dates, no amount.
    assert set(line["holdings"][0]) == {
        "symbol", "market", "close_date", "from", "to", "days", "reason", "max_age_days", "price_stale",
    }
    assert not rendered_log_lines("portfolio_snapshot.holdings_not_valued")
    assert not rendered_log_lines("portfolio_snapshot.stale_prices")


def test_the_carried_row_is_the_row_a_quote_at_that_close_gives_xirr_included(db_session):
    _two_tw_holdings(db_session)

    carried_row, gaps = _write(db_session, {QUOTED: _quote("60")})
    carried = (
        carried_row.total_market_value, carried_row.total_cost, carried_row.total_unrealized_pnl,
        carried_row.portfolio_xirr,
    )
    quoted_row, quoted_gaps = _write(db_session, {QUOTED: _quote("60"), UNQUOTED: _quote("25")})

    assert gaps.carried_prices and not quoted_gaps.carried_prices
    assert carried == (
        quoted_row.total_market_value, quoted_row.total_cost, quoted_row.total_unrealized_pnl,
        quoted_row.portfolio_xirr,
    )
    # A carried close is a price: the rate is worked out from the whole value and stored.
    assert carried_row.portfolio_xirr is not None and carried_row.portfolio_xirr > 0


def test_the_carried_daily_row_equals_the_replayed_row(db_session):
    """Both the daily snapshot and the replay value every TW holding through ``holding_market_value`` (net of
    estimated selling costs), so for a carried holding and a quoted holding at the same closes the two rows
    match across market value, unrealized P&L and XIRR (#628)."""
    _two_tw_holdings(db_session)
    _seed(db_session, _close(QUOTED, TODAY, "60"))  # the day's own close of the quoted holding, for the replay

    daily, _gaps = _write(db_session, {QUOTED: _quote("60")})
    daily_totals = (
        daily.total_market_value,
        daily.total_cost,
        daily.total_unrealized_pnl,
        daily.portfolio_xirr,
    )
    networth_backfill_service.replay_snapshots_range(db_session, TODAY, TODAY)
    db_session.expire_all()
    replayed = db_session.get(PortfolioSnapshot, TODAY)

    expected_net = _net("1000", "60") + _net("2000", "25")
    assert replayed.total_market_value == expected_net
    assert (
        replayed.total_market_value,
        replayed.total_cost,
        replayed.total_unrealized_pnl,
        replayed.portfolio_xirr,
    ) == daily_totals


@pytest.mark.parametrize("age_days, stale", [(7, False), (8, True)])
def test_a_carried_close_older_than_seven_days_is_marked_stale(db_session, rendered_log_lines, age_days, stale):
    close_date = TODAY - timedelta(days=age_days)
    _two_tw_holdings(db_session, unquoted_close_on=close_date)

    row, gaps = _write(db_session, {QUOTED: _quote("60")})

    assert gaps.carried_prices == [_carried(close_date, stale=stale)]
    expected_stale = (
        [{"symbol": UNQUOTED, "market": "TW", "price_date": close_date.isoformat(), "age_days": 8}] if stale else []
    )
    assert gaps.stale_prices == expected_stale
    assert [line["holdings"] for line in rendered_log_lines("portfolio_snapshot.stale_prices")] == (
        [expected_stale] if stale else []
    )
    # Old or not, the holding is in the value and the rate is stored.
    assert row.total_market_value == _net("1000", "60") + _net("2000", "25")
    assert row.portfolio_xirr is not None


def test_the_latest_close_on_or_before_the_day_is_the_one_carried(db_session):
    _two_tw_holdings(db_session, unquoted_close_on=TODAY - timedelta(days=3))
    _seed(
        db_session,
        _close(UNQUOTED, TODAY - timedelta(days=10), "21"),
        _close(UNQUOTED, TODAY + timedelta(days=1), "99"),  # a row dated after the day is not the day's price
    )

    row, gaps = _write(db_session, {QUOTED: _quote("60")})

    assert gaps.carried_prices == [_carried(TODAY - timedelta(days=3))]
    assert row.total_market_value == _net("1000", "60") + _net("2000", "25")


def _seed_zero_close(db, symbol: str, day: date) -> None:
    """A close of 0, which the table refuses (``ck_price_history_close_positive``): stored with the check switched
    off for the one statement, to show the carry does not lean on the check."""
    with pytest.raises(IntegrityError):
        _seed(db, _close(symbol, day, "0"))
    db.rollback()
    db.execute(text("PRAGMA ignore_check_constraints = ON"))
    try:
        _seed(db, _close(symbol, day, "0"))
    finally:
        db.execute(text("PRAGMA ignore_check_constraints = OFF"))
    assert db.get(PriceHistory, (symbol, "TW", day)).close == 0


def test_a_later_close_of_zero_is_not_a_price_the_older_close_above_zero_is_carried(db_session):
    _two_tw_holdings(db_session, unquoted_close_on=TODAY - timedelta(days=3))
    _seed_zero_close(db_session, UNQUOTED, TODAY - timedelta(days=1))

    row, gaps = _write(db_session, {QUOTED: _quote("60")})

    assert gaps.carried_prices == [_carried(TODAY - timedelta(days=3))]
    assert gaps.not_valued == []
    assert row.total_market_value == _net("1000", "60") + _net("2000", "25")


def test_only_closes_of_zero_stored_is_no_close_to_carry(db_session):
    _two_tw_holdings(db_session, unquoted_close_on=None)
    _seed_zero_close(db_session, UNQUOTED, TODAY - timedelta(days=1))

    row, gaps = _write(db_session, {QUOTED: _quote("60")})

    assert gaps.carried_prices == []
    assert gaps.not_valued == [{"symbol": UNQUOTED, "market": "TW", "reason": "no_quote"}]
    assert row.portfolio_xirr is None


def test_a_quote_wins_over_a_stored_close(db_session):
    _two_tw_holdings(db_session)

    row, gaps = _write(db_session, {QUOTED: _quote("60"), UNQUOTED: _quote("30")})

    assert gaps.carried_prices == [] and gaps.not_valued == []
    assert row.total_market_value == _net("1000", "60") + _net("2000", "30")


def test_no_quote_and_no_stored_close_is_not_valued_and_no_xirr_is_stored(db_session, rendered_log_lines):
    _two_tw_holdings(db_session, unquoted_close_on=None)

    row, gaps = _write(db_session, {QUOTED: _quote("60")})

    assert gaps.not_valued == [{"symbol": UNQUOTED, "market": "TW", "reason": "no_quote"}]
    assert gaps.carried_prices == []
    # Out of the value, in the cost: as before.
    assert row.total_market_value == _net("1000", "60") and row.total_cost == Decimal("90000")
    assert row.portfolio_xirr is None
    (line,) = rendered_log_lines("portfolio_snapshot.holdings_not_valued")
    assert line["holdings"] == gaps.not_valued and line["date"] == "2026-03-13"
    assert not rendered_log_lines("portfolio_snapshot.carried_prices")


def test_a_foreign_holding_without_a_rate_is_not_valued_and_no_xirr_is_stored(db_session):
    _seed(
        db_session,
        _buy(QUOTED, qty="1000", price="50"),
        _buy("ZZUS", "US", qty="10", price="100", fx="30"),
        _close("ZZUS", TODAY - timedelta(days=1), "120", market="US", currency="USD"),
    )

    row, gaps = _write(db_session, {QUOTED: _quote("60")})

    assert gaps.not_valued == [{"symbol": "ZZUS", "market": "US", "reason": "no_fx_rate"}]
    assert row.total_market_value == _net("1000", "60")
    assert row.portfolio_xirr is None


def test_a_foreign_holding_without_a_stored_close_is_not_valued_and_no_xirr_is_stored(db_session):
    _seed(
        db_session,
        _buy(QUOTED, qty="1000", price="50"),
        _buy("ZZUS", "US", qty="10", price="100", fx="30"),
        FXRate(currency="USD", date=TODAY, rate_to_twd=Decimal("31"), source="test"),
    )

    row, gaps = _write(db_session, {QUOTED: _quote("60")})

    assert gaps.not_valued == [{"symbol": "ZZUS", "market": "US", "reason": "no_stored_close"}]
    assert row.portfolio_xirr is None


def test_everything_priced_stores_the_summarys_row_and_xirr(db_session, rendered_log_lines):
    _seed(
        db_session,
        _buy(QUOTED, qty="1000", price="50"),
        _buy("ZZUS", "US", qty="10", price="100", fx="30"),
        _close("ZZUS", TODAY - timedelta(days=1), "120", market="US", currency="USD"),
        FXRate(currency="USD", date=TODAY, rate_to_twd=Decimal("31"), source="test"),
    )
    quotes = {QUOTED: _quote("60")}
    with patch.object(portfolio_service, "get_stock_quotes", return_value=quotes):
        summary = portfolio_service.get_portfolio_summary(db_session)

    row, gaps = _write(db_session, quotes)

    assert gaps == snap_svc.ValuationGaps()
    assert (row.total_market_value, row.total_cost, row.total_unrealized_pnl) == (
        summary.total_market_value, summary.total_cost, summary.total_unrealized_pnl,
    )
    assert summary.portfolio_xirr is not None
    assert row.portfolio_xirr == summary.portfolio_xirr.quantize(Decimal("0.000001"))
    assert not [line for line in rendered_log_lines() if line["event"].startswith("portfolio_snapshot.")]


def test_a_quoted_holding_with_no_stored_close_gets_a_rate_while_history_marks_the_day(client, db_session):
    """The two tests are not the same (see ``write_today_snapshot_with_gaps``). The row is written from the live
    summary: both holdings are quoted, nothing is left out, the rate is stored. The history point is judged from
    the stored closes: one symbol has none yet, so the day is marked incomplete until its close is stored."""
    _two_tw_holdings(db_session, unquoted_close_on=None)
    _seed(db_session, _close(QUOTED, TODAY - timedelta(days=1), "59"))
    quotes = {QUOTED: _quote("60"), UNQUOTED: _quote("30")}

    with patch.object(portfolio_service, "get_stock_quotes", return_value=quotes):
        written = client.post("/api/portfolio/history/snapshot")
    assert written.status_code == 200
    body = written.json()

    assert body["not_valued"] == [] and body["carried_prices"] == []
    assert Decimal(body["total_market_value"]) == _net("1000", "60") + _net("2000", "30")
    assert body["portfolio_xirr"] is not None
    assert db_session.get(PortfolioSnapshot, TODAY).portfolio_xirr is not None

    listed = [{"symbol": UNQUOTED, "market": "TW", "reason": "no_close_yet"}]
    assert body["valuation_incomplete"] is True and body["unpriced"] == listed
    history = client.get(f"/api/portfolio/history?from={TODAY.isoformat()}&to={TODAY.isoformat()}&interval=day")
    assert history.status_code == 200
    (point,) = history.json()
    assert point["valuation_incomplete"] is True and point["unpriced"] == listed
    assert point["portfolio_xirr"] is not None

    # Once the day's close is stored the same row reads as complete; nothing about the row changed.
    _seed(db_session, _close(UNQUOTED, TODAY, "30"))
    (point,) = client.get(
        f"/api/portfolio/history?from={TODAY.isoformat()}&to={TODAY.isoformat()}&interval=day"
    ).json()
    assert point["valuation_incomplete"] is False and point["unpriced"] == []


def test_the_dashboard_summary_does_not_carry(db_session):
    """Only the daily snapshot asks for the carry: the summary the dashboard reads still shows the holding as not
    quoted."""
    _two_tw_holdings(db_session)

    with patch.object(portfolio_service, "get_stock_quotes", return_value={QUOTED: _quote("60")}):
        summary = portfolio_service.get_portfolio_summary(db_session)

    unquoted = next(holding for holding in summary.holdings if holding.symbol == UNQUOTED)
    assert unquoted.current_price == 0 and unquoted.price_date is None
    assert summary.total_market_value == _net("1000", "60")
    assert summary.quotes_status == "partial"


def test_the_scheduler_job_and_the_manual_route_agree(client, db_session, rendered_log_lines):
    _two_tw_holdings(db_session, unquoted_close_on=TODAY - timedelta(days=9))
    _seed(db_session, _buy("9803", qty="100", price="10"))  # no quote and no stored close

    @contextmanager
    def factory():
        yield db_session

    with patch.object(portfolio_service, "get_stock_quotes", return_value={QUOTED: _quote("60")}):
        job = sched.run_portfolio_snapshot(factory)
        job_row = db_session.get(PortfolioSnapshot, TODAY)
        job_value, job_xirr = job_row.total_market_value, job_row.portfolio_xirr
        response = client.post("/api/portfolio/history/snapshot")

    assert response.status_code == 200
    body = response.json()
    assert job["status"] == "ok" and job["date"] == body["date"] == "2026-03-13"
    for name in ("not_valued", "stale_prices", "carried_prices"):
        assert job[name] == body[name], name
    assert job["carried_prices"] == [_carried(TODAY - timedelta(days=9), stale=True)]
    assert job["not_valued"] == [{"symbol": "9803", "market": "TW", "reason": "no_quote"}]
    assert job["stale_prices"] == [
        {"symbol": UNQUOTED, "market": "TW", "price_date": "2026-03-04", "age_days": 9}
    ]
    assert Decimal(body["total_market_value"]) == job_value == _net("1000", "60") + _net("2000", "25")
    # One holding has no price at all: neither path stores a rate.
    assert job_xirr is None and body["portfolio_xirr"] is None
    (line,) = rendered_log_lines("scheduler.portfolio_snapshot.gaps")
    assert line["carried_prices"] == job["carried_prices"] and line["not_valued"] == job["not_valued"]
    assert line["stale_prices"] == job["stale_prices"]
    # The manual route writes the service's lines only, each list once per run.
    assert len(rendered_log_lines("portfolio_snapshot.carried_prices")) == 2
