"""GET /api/portfolio/futures/cumulative (spec 2026-11-28 Part 1, builder's call 4). Fictional round amounts."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from app.models.sinopac_futures_statement import (
    DAY_AMOUNTS,
    MONTH_AMOUNTS,
    FuturesStatementDay,
    FuturesStatementMonth,
)
from app.services import futures_cumulative_service

URL = "/api/portfolio/futures/cumulative"
NOW = datetime(2026, 4, 1, tzinfo=timezone.utc)


def _day(db, d, prev, bal, *, dep="0", equity=None):
    row = FuturesStatementDay(
        statement_date=d, accepted_sha256="a" * 64, accepted_at=NOW, open_positions=0,
        **{k: Decimal("0") for k in DAY_AMOUNTS},
    )
    row.prev_balance, row.balance, row.deposits_net = Decimal(prev), Decimal(bal), Decimal(dep)
    row.total_equity = Decimal(bal if equity is None else equity)
    db.add(row)
    db.commit()


def _month(db, month_end, a, b, m, *, equity=None):
    row = FuturesStatementMonth(
        month=month_end.replace(day=1), month_end=month_end, accepted_sha256="b" * 64, accepted_at=NOW,
        open_positions=0, **{c: Decimal("0") for c in MONTH_AMOUNTS},
    )
    row.a, row.b, row.m = Decimal(a), Decimal(b), Decimal(m)
    row.total_equity = Decimal(m if equity is None else equity)
    db.add(row)
    db.commit()


def test_cumulative_empty(client):
    response = client.get(URL)
    assert response.status_code == 200
    assert response.json() == {"start": None, "points": [], "latest": None, "ends_early": None}


def test_cumulative_shape_and_order(client, db_session):
    _month(db_session, date(2026, 2, 27), "0", "100000", "100000", equity="102000")
    _day(db_session, date(2026, 2, 5), "0", "100000", dep="100000")
    _day(db_session, date(2026, 3, 5), "100000", "99000", equity="99000")
    body = client.get(URL).json()
    assert body["start"] == "2026-02"
    assert body["points"] == [
        {"date": "2026-02-05", "pnl": "0.0000"},
        {"date": "2026-02-27", "pnl": "2000.0000"},
        {"date": "2026-03-05", "pnl": "-1000.0000"},
    ]
    assert all(set(p) == {"date", "pnl"} for p in body["points"])
    assert body["latest"] == body["points"][-1]
    assert body["ends_early"] is None


def test_cumulative_ends_early_month_key(client, db_session):
    _month(db_session, date(2026, 8, 28), "0", "100000", "100000")
    _month(db_session, date(2026, 10, 30), "100000", "0", "100000")  # September has no monthly row
    body = client.get(URL).json()
    assert body["ends_early"] == "2026-09"
    assert [p["date"] for p in body["points"]] == ["2026-08-28"]


def test_cumulative_response_model_drops_extra_keys(client, db_session, monkeypatch):
    _month(db_session, date(2026, 2, 27), "0", "100000", "100000")
    real = futures_cumulative_service.response

    def noisy(s):
        out = real(s)
        out["debug"] = "x"
        out["points"] = [{**p, "net_in": "1"} for p in out["points"]]
        return out

    monkeypatch.setattr(futures_cumulative_service, "response", noisy)
    body = client.get(URL).json()
    assert "debug" not in body
    assert body["points"] == [{"date": "2026-02-27", "pnl": "0.0000"}]


def test_cumulative_links_after_db_round_trip(client, db_session):
    # Stored balance "1234.5600" and the next prev_balance "1234.56" link after the DB round trip.
    _day(db_session, date(2026, 3, 5), "0", "1234.5600", dep="1234.56", equity="1234.5600")
    _day(db_session, date(2026, 3, 9), "1234.56", "1300", equity="1300")
    body = client.get(URL).json()
    assert [p["date"] for p in body["points"]] == ["2026-03-05", "2026-03-09"]
