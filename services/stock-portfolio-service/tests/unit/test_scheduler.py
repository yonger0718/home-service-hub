"""Scheduler boot, gate logic, and job callable wiring."""

from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
import json
from unittest.mock import MagicMock, call, patch

import pytest
import requests

from app.services import market_data_service
from app.services import scheduler as sched

TW = timezone(timedelta(hours=8))


# ---------------- market-hours gate ----------------

@pytest.mark.parametrize(
    "now, expected",
    [
        (datetime(2026, 5, 14, 10, 0, tzinfo=TW), True),    # Thu 10:00 in
        (datetime(2026, 5, 14, 9, 0, tzinfo=TW), True),     # open boundary inclusive
        (datetime(2026, 5, 14, 13, 29, tzinfo=TW), True),   # last minute in
        (datetime(2026, 5, 14, 13, 30, tzinfo=TW), False),  # close boundary exclusive
        (datetime(2026, 5, 14, 8, 59, tzinfo=TW), False),   # pre-open
        (datetime(2026, 5, 14, 14, 0, tzinfo=TW), False),   # post-close
        (datetime(2026, 5, 16, 10, 0, tzinfo=TW), False),   # Saturday
        (datetime(2026, 5, 17, 10, 0, tzinfo=TW), False),   # Sunday
    ],
)
def test_is_tw_market_session(now, expected):
    assert sched.is_tw_market_session(now) is expected


# ---------------- scheduler construction ----------------

def test_build_scheduler_registers_three_jobs():
    factory = MagicMock()
    scheduler = sched.build_scheduler(factory)
    job_ids = {job.id for job in scheduler.get_jobs()}
    assert job_ids == {
        "tw_daily_prices",
        "quote_refresh",
        "portfolio_snapshot",
        "symbol_map_refresh",
        "dividend_auto_record",
        "fx_rate_daily",
    }


def test_dividend_auto_record_uses_18_00_weekdays():
    factory = MagicMock()
    scheduler = sched.build_scheduler(factory)
    job = scheduler.get_job("dividend_auto_record")
    assert job is not None
    fields = {f.name: str(f) for f in job.trigger.fields}
    assert fields["hour"] == "18"
    assert fields["minute"] == "0"
    assert fields["day_of_week"] == "mon-fri"


def test_scheduler_jobs_use_tw_timezone():
    factory = MagicMock()
    scheduler = sched.build_scheduler(factory)
    for job in scheduler.get_jobs():
        assert str(job.trigger.timezone) == "Asia/Taipei"


def test_scheduler_cron_fields_match_spec():
    factory = MagicMock()
    scheduler = sched.build_scheduler(factory)
    by_id = {job.id: job for job in scheduler.get_jobs()}
    daily = {f.name: str(f) for f in by_id["tw_daily_prices"].trigger.fields}
    assert daily["hour"] == "17" and daily["minute"] == "0"
    assert daily["day_of_week"] == "mon-fri"
    quote = {f.name: str(f) for f in by_id["quote_refresh"].trigger.fields}
    assert quote["minute"] == "*/15"
    assert quote["hour"] == "9-13"
    assert quote["day_of_week"] == "mon-fri"
    snap = {f.name: str(f) for f in by_id["portfolio_snapshot"].trigger.fields}
    assert snap["hour"] == "15" and snap["minute"] == "30"


# ---------------- job callables ----------------

def test_run_tw_daily_prices_calls_backfill_with_both():
    db = MagicMock()
    factory = MagicMock()
    factory.return_value.__enter__.return_value = db
    factory.return_value.__exit__.return_value = False
    with patch.object(sched.market_data_service, "backfill_date") as backfill:
        backfill.return_value = {"date": "2026-05-14", "twse_rows": 1, "tpex_rows": 2, "written": 3, "market": "BOTH"}
        result = sched.run_tw_daily_prices(factory)
    backfill.assert_called_once()
    args, kwargs = backfill.call_args
    assert args[0] is db
    assert kwargs["market"] == "BOTH"
    assert result["written"] == 3


def _ok_json_response(payload: dict) -> requests.Response:
    response = requests.Response()
    response.status_code = 200
    response.reason = "OK"
    response.url = "https://example.test/daily"
    response._content = json.dumps(payload).encode("utf-8")
    return response


def test_run_tw_daily_prices_logs_partial_and_error_when_tpex_exhausts_retries(
    db_session, rendered_log_lines
):
    twse_body = {
        "tables": [
            {
                "fields": [
                    "證券代號",
                    "證券名稱",
                    "成交股數",
                    "成交筆數",
                    "成交金額",
                    "開盤價",
                    "最高價",
                    "最低價",
                    "收盤價",
                ],
                "data": [
                    ["2330", "台積電", "12,345,678", "9,000", "8,500,000,000", "600.00", "612.00", "599.00", "610.00"],
                ],
            }
        ]
    }

    @contextmanager
    def _factory():
        yield db_session

    def _fake_get(url, **kwargs):
        if url == market_data_service.TWSE_MI_INDEX_URL:
            return _ok_json_response(twse_body)
        if url == market_data_service.TPEX_DAILY_URL:
            raise requests.exceptions.ReadTimeout("tpex read timed out")
        raise AssertionError(f"Unexpected URL: {url}")

    with (
        patch.object(sched, "_today_tw", return_value=date(2026, 5, 14)),
        patch.object(market_data_service.requests, "get", side_effect=_fake_get) as mock_get,
        patch.object(market_data_service, "_sleep") as mock_sleep,
    ):
        result = sched.run_tw_daily_prices(_factory)

    assert result["date"] == "2026-05-14"
    assert result["twse_rows"] == 1
    assert result["tpex_rows"] == 0
    assert result["written"] == 1
    assert mock_get.call_count == 4  # 1 TWSE + 3 TPEx attempts
    assert mock_sleep.call_args_list == [call(5.0), call(15.0)]

    (partial,) = rendered_log_lines("scheduler.tw_daily_prices.partial")
    assert partial["level"] == "warning"
    assert partial["exchange"] == "TPEx"
    assert partial["date"] == "2026-05-14"
    assert len(rendered_log_lines("scheduler.tw_daily_prices.done")) == 1
    errors = [
        line for line in rendered_log_lines()
        if line.get("logger") == "app.services.market_data_service" and line["level"] == "error"
    ]
    assert len(errors) == 1


def test_run_tw_daily_prices_does_not_log_partial_on_weekend(rendered_log_lines):
    db = MagicMock()
    factory = MagicMock()
    factory.return_value.__enter__.return_value = db
    factory.return_value.__exit__.return_value = False
    with (
        patch.object(sched, "_today_tw", return_value=date(2026, 5, 16)),  # Saturday
        patch.object(
            sched.market_data_service,
            "backfill_date",
            return_value={"date": "2026-05-16", "twse_rows": 0, "tpex_rows": 0, "written": 0, "market": "BOTH"},
        ),
    ):
        sched.run_tw_daily_prices(factory)

    assert rendered_log_lines("scheduler.tw_daily_prices.partial") == []
    assert len(rendered_log_lines("scheduler.tw_daily_prices.done")) == 1


def test_run_quote_refresh_skips_outside_session():
    factory = MagicMock()
    with patch.object(sched, "_now_tw", return_value=datetime(2026, 5, 14, 14, 0, tzinfo=TW)):
        with patch.object(sched.twse_service, "get_stock_quotes") as quotes:
            result = sched.run_quote_refresh(factory)
    quotes.assert_not_called()
    assert result == {"skipped": True, "reason": "outside_session"}


def test_run_quote_refresh_skips_when_no_active_symbols():
    db = MagicMock()
    factory = MagicMock()
    factory.return_value.__enter__.return_value = db
    factory.return_value.__exit__.return_value = False
    with patch.object(sched, "_now_tw", return_value=datetime(2026, 5, 14, 10, 0, tzinfo=TW)), \
         patch.object(sched.portfolio_service, "get_active_holdings", return_value={}), \
         patch.object(sched.twse_service, "get_stock_quotes") as quotes:
        result = sched.run_quote_refresh(factory)
    quotes.assert_not_called()
    assert result == {"skipped": True, "reason": "no_active_symbols"}


def test_run_quote_refresh_fetches_when_in_session():
    db = MagicMock()
    factory = MagicMock()
    factory.return_value.__enter__.return_value = db
    factory.return_value.__exit__.return_value = False
    holdings = {"2330": {}, "0050": {}}
    with patch.object(sched, "_now_tw", return_value=datetime(2026, 5, 14, 10, 0, tzinfo=TW)), \
         patch.object(sched.portfolio_service, "get_active_holdings", return_value=holdings), \
         patch.object(sched.twse_service, "get_stock_quotes", return_value={"2330": {}, "0050": {}}) as quotes:
        result = sched.run_quote_refresh(factory)
    quotes.assert_called_once_with(["0050", "2330"])
    assert result == {"requested": 2, "received": 2}


def test_run_portfolio_snapshot_persists_and_returns_ok():
    db = MagicMock()
    factory = MagicMock()
    factory.return_value.__enter__.return_value = db
    factory.return_value.__exit__.return_value = False
    snapshot = MagicMock(date=type("D", (), {"isoformat": lambda self: "2026-05-15"})(),
                         total_market_value="100", total_cost="80")
    gaps = sched.portfolio_snapshot_service.ValuationGaps()
    with patch.object(sched.portfolio_snapshot_service, "write_today_snapshot_with_gaps",
                      return_value=(snapshot, gaps)) as writer:
        result = sched.run_portfolio_snapshot(factory)
    writer.assert_called_once_with(db)
    assert result == {
        "status": "ok", "date": "2026-05-15", "not_valued": [], "stale_prices": [], "carried_prices": [],
    }


def test_run_portfolio_snapshot_swallows_exceptions():
    db = MagicMock()
    factory = MagicMock()
    factory.return_value.__enter__.return_value = db
    factory.return_value.__exit__.return_value = False
    with patch.object(sched.portfolio_snapshot_service, "write_today_snapshot_with_gaps",
                      side_effect=RuntimeError("twse down")):
        result = sched.run_portfolio_snapshot(factory)
    assert result["status"] == "failed"
    assert "twse down" in result["error"]


# ---------------- env gate ----------------

@pytest.mark.parametrize(
    "value, expected",
    [
        ("true", True),
        ("True", True),
        ("1", True),
        (None, True),
        ("false", False),
        ("False", False),
        ("0", False),
        ("no", False),
    ],
)
def test_is_enabled_env_parsing(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("SCHEDULER_ENABLED", raising=False)
    else:
        monkeypatch.setenv("SCHEDULER_ENABLED", value)
    assert sched.is_enabled() is expected
