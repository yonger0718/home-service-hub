"""GET /api/portfolio/futures/summary (spec §9)."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from app.models.price_history import PriceHistory
from app.models.sinopac_futures_statement import (
    DAY_AMOUNTS,
    MONTH_AMOUNTS,
    FuturesStatementDay,
    FuturesStatementMonth,
)

URL = "/api/portfolio/futures/summary"
NOW = datetime(2026, 4, 1, tzinfo=timezone.utc)


def _day(db, d, total, *, deposits="0", realized="0", balance=None, open_positions=0, findings=None, **extra):
    row = FuturesStatementDay(
        statement_date=d, accepted_sha256="a" * 64, accepted_at=NOW, open_positions=open_positions,
        findings=findings, **{k: Decimal("0") for k in DAY_AMOUNTS},
    )
    row.total_equity = Decimal(total)
    row.balance = Decimal(balance if balance is not None else total)
    row.deposits_net = Decimal(deposits)
    row.futures_realized = Decimal(realized)
    for k, v in extra.items():
        setattr(row, k, Decimal(v))
    db.add(row)
    db.commit()


def _month(db, month_end, total, *, b="0", k="0", findings=None):
    row = FuturesStatementMonth(
        month=month_end.replace(day=1), month_end=month_end, accepted_sha256="b" * 64, accepted_at=NOW,
        open_positions=0, findings=findings, **{c: Decimal("0") for c in MONTH_AMOUNTS},
    )
    row.total_equity = Decimal(total)
    row.m = Decimal(total)
    row.b = Decimal(b)
    row.k = Decimal(k)
    db.add(row)
    db.commit()


def get(client, as_of="2026-03-20"):
    response = client.get(URL, params={"as_of": as_of})
    assert response.status_code == 200
    return response.json()


def test_summary_empty(client):
    assert get(client) == {"as_of": "2026-03-20", "prev_trading_day": None, "value": None, "latest_daily": None,
                           "month": None, "cumulative": None}


def test_summary_no_baseline_pnl_null(client, db_session):
    _day(db_session, date(2026, 3, 5), "100", deposits="100", realized="7")
    month = get(client)["month"]
    assert month["month"] == "2026-03"
    assert month["pnl"] is None
    assert month["pnl_complete"] is False
    assert month["pnl_reason"] == "no_baseline"
    assert month["futures_realized"] == "7.0000"


def test_summary_month_pnl_daily_only(client, db_session):
    _day(db_session, date(2026, 2, 27), "1000")
    _day(db_session, date(2026, 3, 5), "1300", deposits="200", realized="30")
    _day(db_session, date(2026, 3, 9), "1350", deposits="0", realized="20")
    body = get(client)
    assert body["month"] == {
        "month": "2026-03", "pnl": "150.0000", "pnl_complete": True, "pnl_reason": None,
        "futures_realized": "50.0000",
    }
    assert body["value"]["total_equity"] == "1350.0000"
    assert body["value"]["source_date"] == "2026-03-09"
    assert body["value"]["source_kind"] == "daily"
    assert body["latest_daily"]["statement_date"] == "2026-03-09"


def test_summary_findings_marks_incomplete(client, db_session):
    _day(db_session, date(2026, 2, 27), "1000")
    _day(db_session, date(2026, 3, 5), "1300", deposits="200")
    _day(db_session, date(2026, 3, 9), "1350", findings=[{"code": "prev", "dates": ["2026-03-05"], "letters": []}])
    month = get(client)["month"]
    assert month["pnl"] == "150.0000"
    assert month["pnl_complete"] is False
    assert month["pnl_reason"] == "findings"


def test_summary_month_pnl_with_monthly(client, db_session):
    _month(db_session, date(2026, 2, 28), "1000")
    _month(db_session, date(2026, 3, 31), "1500", b="300", k="40")
    body = get(client, "2026-04-02")
    assert body["month"]["month"] == "2026-04"
    body = get(client, "2026-03-31")
    assert body["month"] == {
        "month": "2026-03", "pnl": "200.0000", "pnl_complete": True, "pnl_reason": None,
        "futures_realized": "40.0000",
    }
    assert body["value"]["source_kind"] == "monthly"
    assert body["latest_daily"] is None


def test_summary_monthly_row_complete(client, db_session):
    _day(db_session, date(2026, 2, 27), "1000")
    _day(db_session, date(2026, 3, 5), "1200", findings=[{"code": "prev", "dates": [], "letters": []}])
    _month(db_session, date(2026, 3, 31), "1500", b="300")
    month = get(client, "2026-03-31")["month"]
    assert month["pnl"] == "200.0000"
    assert month["pnl_complete"] is True
    assert month["pnl_reason"] is None


def test_summary_month_row_findings_do_not_count_when_b_used(client, db_session):
    _day(db_session, date(2026, 2, 27), "1000")
    _day(db_session, date(2026, 3, 5), "1200", deposits="100")
    _month(db_session, date(2026, 3, 31), "1500", b="300", findings=[{"code": "gap", "dates": [], "letters": []}])
    month = get(client, "2026-03-31")["month"]
    assert month["pnl_complete"] is True  # the month row's b is used


def test_summary_frozen(client, db_session):
    _day(db_session, date(2026, 3, 5), "1300", open_positions=2, initial_margin="10", withdrawable="5")
    value = get(client, "2026-03-09")["value"]
    assert value["frozen"] is True
    assert value["positions_open"] is True
    latest = get(client, "2026-03-09")["latest_daily"]
    assert latest["initial_margin"] == "10.0000"
    assert latest["withdrawable"] == "5.0000"
    assert get(client, "2026-03-05")["value"]["frozen"] is False


# --- prev_trading_day: the latest TW exchange close strictly before as_of (owner ruling 2026-11-28) -------------------


def _close(db, d, *, market="TW", source="TWSE", symbol="9999"):
    db.add(PriceHistory(symbol=symbol, market=market, date=d, close=Decimal("12.3"), currency="TWD", source=source))
    db.commit()


def test_prev_trading_day_is_the_latest_tw_close_before_as_of(client, db_session):
    _close(db_session, date(2026, 10, 22))
    _close(db_session, date(2026, 10, 23), source="TPEx", symbol="9998")
    _close(db_session, date(2026, 10, 23))
    assert get(client, "2026-10-24")["prev_trading_day"] == "2026-10-23"
    assert get(client, "2026-10-23")["prev_trading_day"] == "2026-10-22"  # today's close does not count


def test_prev_trading_day_ignores_foreign_and_yfinance_rows(client, db_session):
    _close(db_session, date(2026, 10, 23), market="US", source="yfinance", symbol="VT")
    _close(db_session, date(2026, 10, 23), source="yfinance", symbol="0050.TW")
    assert get(client, "2026-10-24")["prev_trading_day"] is None
    _close(db_session, date(2026, 10, 21))
    assert get(client, "2026-10-24")["prev_trading_day"] == "2026-10-21"


def test_prev_trading_day_is_in_every_branch(client, db_session):
    _close(db_session, date(2026, 3, 19))
    assert get(client)["prev_trading_day"] == "2026-03-19"  # no futures data: value None
    _day(db_session, date(2026, 3, 18), "100")
    body = get(client)
    assert body["value"] is not None and body["prev_trading_day"] == "2026-03-19"


def _linked(db, d, prev, bal, *, dep="0"):
    """A daily with explicit link fields (the cumulative rule reads prev_balance / balance / deposits_net)."""
    _day(db, d, bal, deposits=dep, balance=bal)
    row = db.get(FuturesStatementDay, d)
    row.prev_balance = Decimal(prev)
    db.commit()


def _linked_month(db, month_end, a, b, m):
    _month(db, month_end, m, b=b)
    row = db.get(FuturesStatementMonth, month_end.replace(day=1))
    row.a, row.m = Decimal(a), Decimal(m)
    db.commit()


def test_summary_cumulative_latest(client, db_session):
    _linked(db_session, date(2026, 3, 5), "0", "100000", dep="100000")
    _linked(db_session, date(2026, 3, 9), "100000", "101500")
    _linked(db_session, date(2026, 3, 12), "999", "101700")  # broken link: skipped, but still the value source
    body = get(client, "2026-03-20")
    assert body["value"]["source_date"] == "2026-03-12"
    assert body["cumulative"] == {"date": "2026-03-09", "pnl": "1500.0000"}


def test_summary_cumulative_as_of_uses_sources_up_to_it(client, db_session):
    _linked(db_session, date(2026, 3, 5), "0", "100000", dep="100000")
    _linked(db_session, date(2026, 3, 9), "100000", "101500")
    _linked(db_session, date(2026, 3, 12), "101500", "101700")
    assert get(client, "2026-03-10")["cumulative"] == {"date": "2026-03-09", "pnl": "1500.0000"}
    assert get(client, "2026-03-12")["cumulative"] == {"date": "2026-03-12", "pnl": "1700.0000"}
    assert get(client, "2026-03-04")["cumulative"] is None


def test_summary_cumulative_as_of_inside_bridge(client, db_session):
    _linked_month(db_session, date(2026, 1, 30), "0", "100000", "100000")
    _linked(db_session, date(2026, 2, 5), "100000", "100200")  # L+1, no monthly row
    _linked(db_session, date(2026, 2, 20), "100200", "100300")
    _linked(db_session, date(2026, 3, 4), "100300", "100400")  # L+2, bridged from L+1's last daily
    assert get(client, "2026-03-10")["cumulative"] == {"date": "2026-03-04", "pnl": "400.0000"}
    _linked(db_session, date(2026, 4, 3), "100400", "100500")  # L+3 daily: the bridge no longer applies
    assert get(client, "2026-04-10")["cumulative"] == {"date": "2026-02-20", "pnl": "300.0000"}
    assert get(client, "2026-03-10")["cumulative"] == {"date": "2026-03-04", "pnl": "400.0000"}
