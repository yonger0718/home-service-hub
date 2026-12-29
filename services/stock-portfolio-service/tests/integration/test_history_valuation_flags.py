"""History points say when their row was written while a held symbol had no price (#604): computed when the
history is read, never stored. Every figure here is invented."""

from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import patch

from app.models import portfolio as portfolio_models
from app.models.fx_rate import FXRate
from app.models.portfolio_snapshot import PortfolioSnapshot
from app.models.price_history import PriceHistory
from sqlalchemy import text

from app.routers import history as history_router
from app.services import net_flow_service, networth_backfill_service, portfolio_snapshot_service

UNPRICED = [{"symbol": "033747", "market": "TW", "reason": "no_close_yet"}]


def _snap(db, d):
    db.add(
        PortfolioSnapshot(
            date=d, total_market_value=Decimal("1000"), total_cost=Decimal("900"),
            total_unrealized_pnl=Decimal("100"), total_dividends=Decimal("0"), total_realized_pnl=Decimal("0"),
            total_cash_twd=Decimal("0"), portfolio_xirr=None,
        )
    )


def _trade(db, symbol, side, qty, d, market="TW", currency="TWD", fx="1"):
    db.add(
        portfolio_models.Transaction(
            symbol=symbol, market=market, type=side, quantity=qty, price=Decimal("10"), currency=currency,
            fx_rate_to_twd=Decimal(fx), fee=Decimal("0"), tax=Decimal("0"),
            trade_date=datetime(d.year, d.month, d.day, tzinfo=timezone.utc),
        )
    )


def _price(db, symbol, d, market="TW", currency="TWD"):
    db.add(PriceHistory(symbol=symbol, market=market, date=d, close=Decimal("12"), currency=currency, source="test"))


def _get(client, **params):
    r = client.get("/api/portfolio/history", params=params)
    assert r.status_code == 200
    return {p["date"]: p for p in r.json()}


BUY, SELL = portfolio_models.TransactionType.BUY, portfolio_models.TransactionType.SELL


def _seed(db):
    """2330 priced throughout; 033747 held from 03-03 to 03-10 and never priced; UUUU bought 03-12 with a close
    and no USD rate until 03-16."""
    _trade(db, "2330", BUY, 10, date(2026, 3, 2))
    _price(db, "2330", date(2026, 3, 2))
    _trade(db, "033747", BUY, 1000, date(2026, 3, 3))
    _trade(db, "033747", SELL, 1000, date(2026, 3, 10))
    _trade(db, "UUUU", BUY, 5, date(2026, 3, 12), market="US", currency="USD", fx="30")
    _price(db, "UUUU", date(2026, 3, 12), market="US", currency="USD")
    db.add(FXRate(currency="USD", date=date(2026, 3, 16), rate_to_twd=Decimal("30"), source="test"))
    for d in (date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 9), date(2026, 3, 10), date(2026, 3, 13),
              date(2026, 3, 16), date(2026, 4, 1)):
        _snap(db, d)
    db.commit()


def test_each_point_says_whether_its_day_had_an_unpriced_holding(client, db_session):
    _seed(db_session)

    points = _get(client, **{"from": "2026-03-01", "to": "2026-04-30"})

    assert {d: p["valuation_incomplete"] for d, p in points.items()} == {
        "2026-03-02": False, "2026-03-03": True, "2026-03-09": True, "2026-03-10": False, "2026-03-13": True,
        "2026-03-16": False, "2026-04-01": False,
    }
    assert points["2026-03-02"]["unpriced"] == []
    assert points["2026-03-03"]["unpriced"] == UNPRICED
    assert points["2026-03-13"]["unpriced"] == [{"symbol": "UUUU", "market": "US", "reason": "no_fx_rate"}]


def test_downsampled_points_carry_the_flag_of_the_row_they_keep(client, db_session):
    _seed(db_session)

    weekly = _get(client, **{"from": "2026-03-01", "to": "2026-04-30", "interval": "week"})
    monthly = _get(client, **{"from": "2026-03-01", "to": "2026-04-30", "interval": "month"})

    assert {d: p["valuation_incomplete"] for d, p in weekly.items()} == {
        "2026-03-03": True, "2026-03-13": True, "2026-03-16": False, "2026-04-01": False,
    }
    assert weekly["2026-03-03"]["unpriced"] == UNPRICED
    assert {d: p["valuation_incomplete"] for d, p in monthly.items()} == {"2026-03-16": False, "2026-04-01": False}


def test_the_values_of_a_flagged_point_are_the_stored_ones(client, db_session):
    _seed(db_session)

    point = _get(client, **{"from": "2026-03-03", "to": "2026-03-03"})["2026-03-03"]

    assert Decimal(point["total_market_value"]) == Decimal("1000")
    assert Decimal(point["total_cost"]) == Decimal("900")


def test_the_snapshot_trigger_answers_with_the_flag(client, db_session):
    _trade(db_session, "033747", BUY, 1000, date(2026, 3, 3))
    _snap(db_session, date(2026, 3, 4))
    db_session.commit()
    row = db_session.get(PortfolioSnapshot, date(2026, 3, 4))

    with patch.object(
        portfolio_snapshot_service, "write_today_snapshot_with_gaps",
        return_value=(row, portfolio_snapshot_service.ValuationGaps()),
    ):
        body = client.post("/api/portfolio/history/snapshot").json()

    assert body["valuation_incomplete"] is True and body["unpriced"] == UNPRICED


def test_history_still_answers_when_the_lookup_fails(client, db_session, caplog):
    _seed(db_session)

    def boom(*_a, **_k):
        raise RuntimeError("lookup exploded")

    with patch.object(networth_backfill_service, "unpriced_holdings_on", boom):
        points = _get(client, **{"from": "2026-03-01", "to": "2026-04-30"})

    assert len(points) == 7
    for point in points.values():
        assert "valuation_incomplete" not in point and "unpriced" not in point
        assert "net_flow_twd" in point
    assert "unpriced-holdings lookup failed" in caplog.text


def _watch_the_transaction(monkeypatch):
    """Record the session's outer transaction where the lock is taken, where the lookup fails and where the flows
    are read, and every statement sent after the lookup failed."""
    seen: dict = {"after_failure": []}
    real_flows = net_flow_service.flows_at

    def lock(db, *, shared=False):
        db.execute(text("SELECT 1"))  # the real lock is a statement too: it opens the transaction it lives in
        seen["at_lock"] = db.get_transaction()

    def failing_lookup(db, _days):
        seen["at_lookup"] = db.get_transaction()
        seen["failed"] = True
        db.execute(text("SELECT no_such_column FROM price_history"))  # a statement the database refuses

    def flows(db, days):
        seen["at_flows"] = db.get_transaction()
        seen["active_at_flows"] = seen["at_flows"] is not None and seen["at_flows"].is_active
        return real_flows(db, days)

    monkeypatch.setattr(history_router.sinopac_futures_series, "futures_lock", lock)
    monkeypatch.setattr(networth_backfill_service, "unpriced_holdings_on", failing_lookup)
    monkeypatch.setattr(net_flow_service, "flows_at", flows)
    return seen


def test_a_failed_lookup_keeps_the_transaction_that_holds_the_futures_lock(client, db_session, monkeypatch):
    """The shared futures lock lives as long as the transaction it was taken in. A lookup that fails must not end
    that transaction: the flows are read after it, and without the lock a futures import could commit between
    the snapshot rows and the flows."""
    _seed(db_session)
    seen = _watch_the_transaction(monkeypatch)

    points = _get(client, **{"from": "2026-03-01", "to": "2026-04-30"})

    assert seen["at_lock"] is not None
    assert seen["at_lookup"] is seen["at_lock"]
    assert seen["at_flows"] is seen["at_lock"] and seen["active_at_flows"] is True
    assert len(points) == 7
    for point in points.values():
        assert "valuation_incomplete" not in point and "unpriced" not in point
        assert "net_flow_twd" in point and "net_flow_known" in point


def test_a_failed_lookup_on_the_snapshot_trigger_keeps_its_transaction_too(client, db_session, monkeypatch):
    _trade(db_session, "033747", BUY, 1000, date(2026, 3, 3))
    _snap(db_session, date(2026, 3, 4))
    db_session.commit()
    row = db_session.get(PortfolioSnapshot, date(2026, 3, 4))
    seen = _watch_the_transaction(monkeypatch)

    with patch.object(
        portfolio_snapshot_service, "write_today_snapshot_with_gaps",
        return_value=(row, portfolio_snapshot_service.ValuationGaps()),
    ):
        response = client.post("/api/portfolio/history/snapshot")

    assert response.status_code == 200
    body = response.json()
    assert seen["at_flows"] is seen["at_lock"] and seen["active_at_flows"] is True
    assert "valuation_incomplete" not in body and "unpriced" not in body
    assert body["date"] == "2026-03-04" and "net_flow_twd" in body
    assert body["not_valued"] == [] and body["stale_prices"] == []


def test_no_row_is_read_after_either_add_on(client, db_session, monkeypatch):
    """Both add-ons work from the days read beforehand: the net flow's own failure rolls the transaction back
    and expires the rows, and nothing may be loaded again after that without the lock."""
    _seed(db_session)
    statements_after_rollback: list[str] = []
    rolled_back = []

    def flows(_db, _days):
        raise RuntimeError("flows exploded")

    monkeypatch.setattr(net_flow_service, "flows_at", flows)
    from sqlalchemy import event

    engine = db_session.get_bind()

    def on_rollback(_session):
        rolled_back.append(True)

    def on_statement(_conn, _cursor, statement, *_rest):
        if rolled_back:
            statements_after_rollback.append(statement)

    event.listen(db_session, "after_rollback", on_rollback)
    event.listen(engine, "before_cursor_execute", on_statement)
    try:
        points = _get(client, **{"from": "2026-03-01", "to": "2026-04-30"})
    finally:
        event.remove(db_session, "after_rollback", on_rollback)
        event.remove(engine, "before_cursor_execute", on_statement)

    assert rolled_back and statements_after_rollback == []
    assert len(points) == 7
    assert all("valuation_incomplete" in point and "net_flow_twd" not in point for point in points.values())


def test_an_empty_range_asks_nothing(client, db_session):
    with patch.object(networth_backfill_service, "unpriced_holdings_on") as lookup:
        assert _get(client, **{"from": "2026-03-01", "to": "2026-03-31"}) == {}

    lookup.assert_not_called()
