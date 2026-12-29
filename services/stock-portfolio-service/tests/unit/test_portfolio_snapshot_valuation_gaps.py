"""Daily snapshot: a holding the live summary could not value is listed, never left out without a word (#604).
The row's totals stay the summary's; its XIRR is stored only when nothing is left out. Every figure here is
invented."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.models.portfolio_snapshot import PortfolioSnapshot
from app.services import portfolio_snapshot_service as snap_svc
from app.services import scheduler as sched

TODAY = date(2026, 3, 13)


@pytest.fixture(autouse=True)
def _stub_cash_service():
    with patch.object(snap_svc.cash_account_service, "get_total_balance_in", return_value=(Decimal("0"), [])):
        yield


def _tw(symbol: str, price: str | None = "100"):
    current = Decimal(price) if price is not None else Decimal("0.0")
    return SimpleNamespace(
        symbol=symbol, market="TW", current_price=current, market_value=current * 10, native_close=None,
        live_fx_rate_to_twd=None, price_date=TODAY,
    )


def _foreign(symbol: str, market: str = "US", *, close: str | None = "10", fx: str | None = "30",
             price_date: date | None = TODAY):
    valued = close is not None and fx is not None
    return SimpleNamespace(
        symbol=symbol, market=market, current_price=Decimal(close) * Decimal(fx) if valued else None,
        market_value=Decimal(close) * Decimal(fx) * 5 if valued else None,
        native_close=Decimal(close) if close is not None else None,
        live_fx_rate_to_twd=Decimal(fx) if valued else None,
        price_date=price_date if close is not None else None,
    )


def _summary(*holdings):
    return SimpleNamespace(
        total_market_value=Decimal("1000"), total_cost=Decimal("800"), total_unrealized_pnl=Decimal("200"),
        total_dividends=Decimal("0"), total_realized_pnl=Decimal("0"), portfolio_xirr=Decimal("0.12"),
        holdings=list(holdings),
    )


def _write(db, summary):
    with patch.object(snap_svc.portfolio_service, "get_portfolio_summary", return_value=summary):
        return snap_svc.write_today_snapshot_with_gaps(db, today=TODAY)


def test_each_reason_a_holding_is_not_valued_is_listed(db_session, rendered_log_lines):
    summary = _summary(
        _tw("2330"),
        _tw("033747", price=None),
        _foreign("UUUU"),
        _foreign("XMHQ", close=None),
        _foreign("VALU", market="LSE", fx=None),
    )

    row, gaps = _write(db_session, summary)

    assert gaps.not_valued == [
        {"symbol": "033747", "market": "TW", "reason": "no_quote"},
        {"symbol": "XMHQ", "market": "US", "reason": "no_stored_close"},
        {"symbol": "VALU", "market": "LSE", "reason": "no_fx_rate"},
    ]
    assert gaps.stale_prices == []
    # The line as the service writes it names every holding: the 15:30 job has no other place to say it.
    (line,) = rendered_log_lines("portfolio_snapshot.holdings_not_valued")
    assert line["level"] == "warning"
    assert line["holdings"] == gaps.not_valued and line["date"] == "2026-03-13"
    assert not rendered_log_lines("portfolio_snapshot.stale_prices")
    # The totals are the summary's, as before. The rate is not stored: the value leaves holdings out.
    assert (row.total_market_value, row.total_cost) == (Decimal("1000"), Decimal("800"))
    assert row.portfolio_xirr is None


def test_a_foreign_close_older_than_seven_days_is_listed_as_a_stale_price(db_session, rendered_log_lines):
    summary = _summary(
        _foreign("UUUU", price_date=date(2026, 3, 6)),  # 7 days: not stale
        _foreign("LEU", price_date=date(2026, 3, 5)),  # 8 days
    )

    _row, gaps = _write(db_session, summary)

    assert gaps.not_valued == [] and gaps.carried_prices == []
    assert gaps.stale_prices == [{"symbol": "LEU", "market": "US", "price_date": "2026-03-05", "age_days": 8}]
    # An old price is a price: the holding is in the value and the rate is stored.
    assert _row.portfolio_xirr == Decimal("0.12")
    (line,) = rendered_log_lines("portfolio_snapshot.stale_prices")
    assert line["level"] == "warning"
    assert line["holdings"] == gaps.stale_prices and line["date"] == "2026-03-13"
    assert not rendered_log_lines("portfolio_snapshot.holdings_not_valued")


def test_everything_valued_gives_empty_lists_and_no_warning(db_session, rendered_log_lines):
    _row, gaps = _write(db_session, _summary(_tw("2330"), _foreign("UUUU")))

    assert gaps.not_valued == [] and gaps.stale_prices == [] and gaps.carried_prices == []
    assert _row.portfolio_xirr == Decimal("0.12")
    assert not [line for line in rendered_log_lines() if line["event"].startswith("portfolio_snapshot.")]


def test_write_today_snapshot_still_answers_with_the_row(db_session):
    with patch.object(
        snap_svc.portfolio_service, "get_portfolio_summary", return_value=_summary(_tw("033747", price=None))
    ):
        row = snap_svc.write_today_snapshot(db_session, today=TODAY)

    assert isinstance(row, PortfolioSnapshot) and row.date == TODAY
    assert row.total_market_value == Decimal("1000")


def test_snapshot_endpoint_answers_with_the_lists(client, db_session):
    summary = _summary(_tw("2330"), _foreign("XMHQ", close=None), _foreign("LEU", price_date=date(2026, 3, 1)))
    with (
        patch.object(snap_svc.portfolio_service, "get_portfolio_summary", return_value=summary),
        patch.object(snap_svc, "_today_tw", return_value=TODAY),
    ):
        res = client.post("/api/portfolio/history/snapshot")

    assert res.status_code == 200
    body = res.json()
    assert body["date"] == "2026-03-13" and Decimal(body["total_market_value"]) == Decimal("1000")
    assert body["not_valued"] == [{"symbol": "XMHQ", "market": "US", "reason": "no_stored_close"}]
    assert body["stale_prices"] == [{"symbol": "LEU", "market": "US", "price_date": "2026-03-01", "age_days": 12}]
    assert body["carried_prices"] == [] and body["portfolio_xirr"] is None


def _run_job(gaps):
    factory = MagicMock()
    factory.return_value.__enter__.return_value = MagicMock()
    factory.return_value.__exit__.return_value = False
    snapshot = SimpleNamespace(date=TODAY, total_market_value=Decimal("1000"), total_cost=Decimal("800"))
    with patch.object(
        sched.portfolio_snapshot_service, "write_today_snapshot_with_gaps", return_value=(snapshot, gaps)
    ):
        return sched.run_portfolio_snapshot(factory)


def test_scheduler_job_logs_nothing_about_gaps_when_there_are_none(rendered_log_lines):
    result = _run_job(snap_svc.ValuationGaps(not_valued=[], stale_prices=[]))

    assert result == {
        "status": "ok", "date": "2026-03-13", "not_valued": [], "stale_prices": [], "carried_prices": [],
    }
    assert [line["event"] for line in rendered_log_lines()] == ["scheduler.portfolio_snapshot.done"]


def test_scheduler_job_reports_the_lists(rendered_log_lines):
    db = MagicMock()
    factory = MagicMock()
    factory.return_value.__enter__.return_value = db
    factory.return_value.__exit__.return_value = False
    snapshot = SimpleNamespace(date=TODAY, total_market_value=Decimal("1000"), total_cost=Decimal("800"))
    gaps = snap_svc.ValuationGaps(
        not_valued=[{"symbol": "XMHQ", "market": "US", "reason": "no_stored_close"}],
        stale_prices=[{"symbol": "LEU", "market": "US", "price_date": "2026-03-01", "age_days": 12}],
    )
    with patch.object(
        sched.portfolio_snapshot_service, "write_today_snapshot_with_gaps", return_value=(snapshot, gaps)
    ):
        result = sched.run_portfolio_snapshot(factory)

    assert result == {
        "status": "ok", "date": "2026-03-13", "not_valued": gaps.not_valued, "stale_prices": gaps.stale_prices,
        "carried_prices": [],
    }
    (line,) = rendered_log_lines("scheduler.portfolio_snapshot.gaps")
    assert line["level"] == "warning" and line["date"] == "2026-03-13"
    assert line["not_valued"] == gaps.not_valued and line["stale_prices"] == gaps.stale_prices
    assert line["carried_prices"] == []
    assert len(rendered_log_lines("scheduler.portfolio_snapshot.done")) == 1
