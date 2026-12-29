import itertools
from datetime import date, datetime, timezone
from decimal import Decimal

from app.models.broker_account import BrokerAccount, BrokerEnum
from app.models.cash_transaction import CashTransaction, CashTxnSource, CashTxnType
from app.models.portfolio_snapshot import PortfolioSnapshot
from app.models.sinopac_futures_statement import (
    DAY_AMOUNTS,
    MONTH_AMOUNTS,
    FuturesStatementDay,
    FuturesStatementMonth,
)
from sqlalchemy import text

from app.services import net_flow_service, portfolio_snapshot_service, sinopac_futures_series


def test_history_endpoint_items_include_cash_and_total_assets(client, db_session) -> None:
    db_session.add(
        PortfolioSnapshot(
            date=date(2026, 1, 1),
            total_market_value=Decimal("500000"),
            total_cost=Decimal("400000"),
            total_unrealized_pnl=Decimal("100000"),
            total_dividends=Decimal("0"),
            total_realized_pnl=Decimal("0"),
            total_cash_twd=Decimal("100000"),
            portfolio_xirr=None,
        )
    )
    db_session.commit()

    response = client.get(
        "/api/portfolio/history",
        params={"from": "2026-01-01", "to": "2026-06-03"},
    )

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert Decimal(body[0]["total_cash_twd"]) == Decimal("100000")
    assert Decimal(body[0]["total_assets_twd"]) == Decimal("600000")


def test_price_history_endpoint_rejects_unknown_market(client) -> None:
    response = client.get(
        "/api/portfolio/price-history",
        params={
            "symbol": "2330",
            "market": "XYZ",
            "from": "2026-01-01",
            "to": "2026-01-02",
        },
    )

    assert response.status_code == 422


# ---- D3 Task 2: cumulative net flow on history points (fictional round amounts) ----

OLD_KEYS = {
    "date", "total_market_value", "total_cash_twd", "futures_equity_twd", "total_assets_twd", "total_cost",
    "total_unrealized_pnl", "total_dividends", "total_realized_pnl", "portfolio_xirr",
    "valuation_incomplete", "unpriced",
}
# Every point says whether its day had a held symbol with no price (#604); OLD_KEYS below includes the two fields.
# The snapshot trigger's answer also says what the row could not value.
GAP_KEYS = {"not_valued", "stale_prices", "carried_prices"}
NO_GAPS = portfolio_snapshot_service.ValuationGaps()
NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)


def _snap(db, d):
    row = PortfolioSnapshot(
        date=d, total_market_value=Decimal("1000"), total_cost=Decimal("900"), total_unrealized_pnl=Decimal("100"),
        total_dividends=Decimal("0"), total_realized_pnl=Decimal("0"), total_cash_twd=Decimal("0"),
        portfolio_xirr=None,
    )
    db.add(row)
    db.commit()
    return row


_deposit_seq = itertools.count(1)


def _deposit(db, d, amount):
    acct = db.query(BrokerAccount).first()
    if acct is None:
        acct = BrokerAccount(
            broker=BrokerEnum.CATHAY, nickname="Main", currency="TWD", opening_balance=Decimal(0),
            opening_date=date(2026, 1, 1), is_active=True,
        )
        db.add(acct)
        db.commit()
    db.add(CashTransaction(
        account_id=acct.id, txn_date=d, type=CashTxnType.DEPOSIT, amount=Decimal(amount), currency="TWD",
        source=CashTxnSource.MANUAL, import_fingerprint=f"hist{next(_deposit_seq)}",
    ))
    db.commit()


def _month(db, month_end, a, b):
    m = FuturesStatementMonth(
        month=month_end.replace(day=1), month_end=month_end, accepted_sha256="b" * 64, accepted_at=NOW,
        open_positions=0, **{c: Decimal(0) for c in MONTH_AMOUNTS},
    )
    m.a, m.b, m.m, m.total_equity = Decimal(a), Decimal(b), Decimal(a) + Decimal(b), Decimal(a) + Decimal(b)
    db.add(m)
    db.commit()


def _daily(db, d, prev, bal):
    row = FuturesStatementDay(
        statement_date=d, accepted_sha256="a" * 64, accepted_at=NOW, open_positions=0,
        **{k: Decimal(0) for k in DAY_AMOUNTS},
    )
    row.prev_balance, row.balance, row.deposits_net, row.total_equity = Decimal(prev), Decimal(bal), Decimal(0), Decimal(bal)
    db.add(row)
    db.commit()


def _get(client, **params):
    r = client.get("/api/portfolio/history", params=params)
    assert r.status_code == 200
    return r.json()


def test_history_points_carry_cumulative_net_flow(client, db_session) -> None:
    for d in (date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4)):
        _snap(db_session, d)
    _deposit(db_session, date(2026, 3, 3), "10000")
    body = _get(client)
    assert [p["net_flow_twd"] for p in body] == ["0.0000", "10000.0000", "10000.0000"]
    assert all(p["net_flow_known"] is True for p in body)
    assert set(body[0]) == OLD_KEYS | {"net_flow_twd", "net_flow_known"}


def test_downsampling_keeps_the_kept_rows_own_cumulative_flow(client, db_session) -> None:
    days = [date(2026, 3, 30), date(2026, 3, 31), date(2026, 4, 1), date(2026, 4, 2), date(2026, 4, 7), date(2026, 4, 8)]
    for d in days:
        _snap(db_session, d)
    _deposit(db_session, date(2026, 3, 31), "1000")
    _deposit(db_session, date(2026, 4, 2), "2000")
    _deposit(db_session, date(2026, 4, 7), "4000")
    daily = {p["date"]: p["net_flow_twd"] for p in _get(client, interval="day")}
    assert daily["2026-04-08"] == "7000.0000"
    for interval in ("week", "month"):
        pts = _get(client, interval=interval)
        assert 1 < len(pts) < len(days)
        for p in pts:
            assert p["net_flow_twd"] == daily[p["date"]]


def test_unlinked_futures_source_marks_the_point_unknown(client, db_session) -> None:
    for d in (date(2026, 3, 31), date(2026, 4, 10), date(2026, 4, 11), date(2026, 4, 12), date(2026, 4, 30)):
        _snap(db_session, d)
    _month(db_session, date(2026, 3, 31), 50000, 20000)
    _daily(db_session, date(2026, 4, 10), 1, 2)  # prev_balance does not chain from the month's m
    _month(db_session, date(2026, 4, 30), 70000, 0)  # the month-end row chains from March's m again
    body = {p["date"]: p for p in _get(client)}
    assert body["2026-03-31"]["net_flow_known"] is True
    assert body["2026-03-31"]["net_flow_twd"] == "70000.0000"
    for d in ("2026-04-10", "2026-04-11", "2026-04-12"):
        assert body[d]["net_flow_known"] is False
    assert body["2026-04-30"]["net_flow_known"] is True


def test_range_starting_before_the_first_futures_statement(client, db_session) -> None:
    _snap(db_session, date(2026, 2, 1))
    _snap(db_session, date(2026, 3, 31))
    _deposit(db_session, date(2026, 1, 15), "5000")
    _month(db_session, date(2026, 3, 31), 50000, 20000)
    first, later = _get(client)
    assert first["net_flow_known"] is True and first["net_flow_twd"] == "5000.0000"
    assert later["net_flow_known"] is True and later["net_flow_twd"] == "75000.0000"


def test_snapshot_trigger_response_has_the_flow_fields(client, db_session, monkeypatch) -> None:
    _deposit(db_session, date(2026, 3, 2), "10000")
    monkeypatch.setattr(portfolio_snapshot_service, "write_today_snapshot_with_gaps", lambda db: (_snap(db, date(2026, 3, 3)), NO_GAPS))
    r = client.post("/api/portfolio/history/snapshot")
    assert r.status_code == 200
    body = r.json()
    assert body["net_flow_twd"] == "10000.0000" and body["net_flow_known"] is True
    assert set(body) == OLD_KEYS | GAP_KEYS | {"net_flow_twd", "net_flow_known"}
    assert body["not_valued"] == [] and body["stale_prices"] == [] and body["carried_prices"] == []


def _boom(*_a, **_k):
    raise RuntimeError("flow lookup exploded")


def test_history_still_answers_when_the_flow_computation_fails(client, db_session, monkeypatch) -> None:
    for d in (date(2026, 3, 2), date(2026, 3, 3)):
        _snap(db_session, d)
    expected = [p["date"] for p in _get(client)]
    monkeypatch.setattr(net_flow_service, "flows_at", _boom)
    body = _get(client)
    assert [p["date"] for p in body] == expected
    for p in body:
        assert set(p) == OLD_KEYS


def test_snapshot_trigger_still_answers_when_the_flow_computation_fails(client, db_session, monkeypatch) -> None:
    monkeypatch.setattr(portfolio_snapshot_service, "write_today_snapshot_with_gaps", lambda db: (_snap(db, date(2026, 3, 3)), NO_GAPS))
    monkeypatch.setattr(net_flow_service, "flows_at", _boom)
    r = client.post("/api/portfolio/history/snapshot")
    assert r.status_code == 200
    assert set(r.json()) == OLD_KEYS | GAP_KEYS


def test_flows_are_computed_once_per_request_and_not_for_an_empty_range(client, db_session, monkeypatch) -> None:
    for d in (date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 10)):
        _snap(db_session, d)
    calls = []
    real = net_flow_service.flows_at

    def counting(db, dates):
        calls.append(list(dates))
        return real(db, dates)

    monkeypatch.setattr(net_flow_service, "flows_at", counting)
    _get(client)
    assert len(calls) == 1
    calls.clear()
    _get(client, interval="week")
    assert len(calls) == 1
    calls.clear()
    assert _get(client, **{"from": "2027-01-01", "to": "2027-01-31"}) == []
    assert calls == []


def _record_lock(monkeypatch, order):
    def fake_lock(db, *, shared=False):
        order.append("lock:shared" if shared else "lock:exclusive")

    monkeypatch.setattr(sinopac_futures_series, "futures_lock", fake_lock)


def test_history_takes_the_shared_futures_lock_before_reading_snapshots(client, db_session, monkeypatch) -> None:
    _snap(db_session, date(2026, 3, 2))
    order: list[str] = []
    _record_lock(monkeypatch, order)
    real_list = portfolio_snapshot_service.list_snapshots
    real_flows = net_flow_service.flows_at

    def list_snapshots(*a, **k):
        order.append("list_snapshots")
        return real_list(*a, **k)

    def flows_at(*a, **k):
        order.append("flows_at")
        return real_flows(*a, **k)

    monkeypatch.setattr(portfolio_snapshot_service, "list_snapshots", list_snapshots)
    monkeypatch.setattr(net_flow_service, "flows_at", flows_at)
    _get(client)
    assert order == ["lock:shared", "list_snapshots", "flows_at"]


def test_snapshot_trigger_relocks_and_refreshes_before_the_flow_read(client, db_session, monkeypatch) -> None:
    order: list[str] = []
    _record_lock(monkeypatch, order)

    def write(db):
        order.append("write_today_snapshot")
        return _snap(db, date(2026, 3, 3)), NO_GAPS

    real_flows = net_flow_service.flows_at

    def flows_at(*a, **k):
        order.append("flows_at")
        return real_flows(*a, **k)

    real_refresh = db_session.refresh

    def refresh(*a, **k):
        order.append("refresh")
        return real_refresh(*a, **k)

    monkeypatch.setattr(portfolio_snapshot_service, "write_today_snapshot_with_gaps", write)
    monkeypatch.setattr(net_flow_service, "flows_at", flows_at)
    monkeypatch.setattr(db_session, "refresh", refresh)
    r = client.post("/api/portfolio/history/snapshot")
    assert r.status_code == 200
    assert order == ["write_today_snapshot", "lock:shared", "refresh", "flows_at"]
    body = r.json()
    assert body["date"] == "2026-03-03" and Decimal(body["total_market_value"]) == Decimal("1000")


def _failing_sql_flows(db, dates):
    db.execute(text("SELECT * FROM no_such_table_for_this_test"))


def test_history_still_answers_after_a_failed_sql_statement_in_the_flow_read(client, db_session, monkeypatch) -> None:
    for d in (date(2026, 3, 2), date(2026, 3, 3)):
        _snap(db_session, d)
    expected = [p["date"] for p in _get(client)]
    monkeypatch.setattr(net_flow_service, "flows_at", _failing_sql_flows)
    body = _get(client)
    assert [p["date"] for p in body] == expected
    for p in body:
        assert set(p) == OLD_KEYS

    monkeypatch.setattr(portfolio_snapshot_service, "write_today_snapshot_with_gaps", lambda db: (_snap(db, date(2026, 3, 4)), NO_GAPS))
    r = client.post("/api/portfolio/history/snapshot")
    assert r.status_code == 200
    assert set(r.json()) == OLD_KEYS | GAP_KEYS
    assert db_session.query(PortfolioSnapshot).filter_by(date=date(2026, 3, 4)).count() == 1
