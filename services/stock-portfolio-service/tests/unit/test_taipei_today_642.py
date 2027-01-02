"""Regression tests for using Asia/Taipei calendar date everywhere (#642).

Every ticker, quantity, price, identifier and date here is invented.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import app.database
from app.models import portfolio as models
from app.models.broker_account import BrokerAccount, BrokerEnum
from app.models.cash_transaction import CashTransaction, CashTxnSource, CashTxnType
from app.models.portfolio_snapshot import PortfolioSnapshot
from app.models.price_history import PriceHistory
from app.services import (
    cash_account_service,
    cash_flow_service,
    import_service,
    networth_backfill_service,
    portfolio_service,
    portfolio_snapshot_service,
    realized_pnl_service,
)
from app.services.quotes import dispatcher

_FORBIDDEN_HOST_CLOCK = re.compile(
    r"\b(?:date|date_type|dt_date|datetime)\.today\(\s*\)|\bdatetime\.now\(\s*\)"
)


def test_today_tw_rolls_over_at_2330_utc(monkeypatch) -> None:
    utc_instant = datetime(2026, 12, 30, 23, 30, tzinfo=timezone.utc)

    class _FakeDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return utc_instant.astimezone(tz) if tz is not None else utc_instant

    monkeypatch.setattr(portfolio_snapshot_service, "datetime", _FakeDateTime)

    assert portfolio_snapshot_service._today_tw() == date(2026, 12, 31)


def test_today_tw_stays_same_day_at_1559_utc(monkeypatch) -> None:
    utc_instant = datetime(2026, 12, 30, 15, 59, tzinfo=timezone.utc)

    class _FakeDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return utc_instant.astimezone(tz) if tz is not None else utc_instant

    monkeypatch.setattr(portfolio_snapshot_service, "datetime", _FakeDateTime)

    assert portfolio_snapshot_service._today_tw() == date(2026, 12, 30)


def test_get_portfolio_summary_uses_taipei_date_for_windowed_xirr(
    db_session, monkeypatch
) -> None:
    taipei_today = date(2027, 1, 2)
    host_today = date(2027, 1, 1)

    class _HostDate(date):
        @classmethod
        def today(cls) -> date:
            return host_today

    # 00:30 Taipei: the summary windows must advance even while the UTC host is yesterday.
    instant = datetime(2027, 1, 1, 16, 30, tzinfo=timezone.utc)

    class _BoundaryDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is not None
            return instant.astimezone(tz)

    monkeypatch.setattr(portfolio_snapshot_service, "datetime", _BoundaryDateTime)
    assert portfolio_snapshot_service._today_tw() == taipei_today
    monkeypatch.setattr(portfolio_service, "date_type", _HostDate)

    db_session.add(
        models.Transaction(
            symbol="ZZA",
            market="TW",
            name="ZZA",
            type=models.TransactionType.BUY,
            position_side=models.PositionSide.LONG,
            quantity=Decimal("100"),
            price=Decimal("50"),
            currency="TWD",
            fx_rate_to_twd=Decimal("1"),
            fee=Decimal("0"),
            tax=Decimal("0"),
            trade_date=datetime(2025, 11, 3, tzinfo=timezone.utc),
        )
    )
    expected_starts = {
        date(2026, 12, 2),  # 1m
        date(2026, 10, 2),  # 3m
        date(2026, 1, 2),  # 1y
        date(2027, 1, 1),  # ytd
    }
    for window_date in expected_starts:
        db_session.add(
            PortfolioSnapshot(
                date=window_date,
                total_market_value=Decimal("5000"),
                total_cost=Decimal("5000"),
                total_unrealized_pnl=Decimal("0"),
                total_dividends=Decimal("0"),
                total_realized_pnl=Decimal("0"),
                portfolio_xirr=None,
            )
        )
        db_session.add(
            PriceHistory(
                symbol="ZZA",
                market="TW",
                date=window_date,
                close=Decimal("50"),
                currency="TWD",
                source="TWSE",
            )
        )
    db_session.commit()

    recorded: list[tuple[date, date, date | None]] = []
    orig_windowed = portfolio_service._calculate_windowed_xirr

    def spy_windowed(
        window_start,
        today,
        cashflows,
        opening_mv,
        closing_mv,
        *,
        opening_date=None,
    ):
        recorded.append((window_start, today, opening_date))
        return orig_windowed(
            window_start,
            today,
            cashflows,
            opening_mv,
            closing_mv,
            opening_date=opening_date,
        )

    monkeypatch.setattr(portfolio_service, "_calculate_windowed_xirr", spy_windowed)

    quotes = {
        "ZZA": {
            "symbol": "ZZA",
            "name": "ZZA",
            "current_price": Decimal("60"),
            "yesterday_close": Decimal("59"),
            "date": taipei_today,
        }
    }
    with patch.object(portfolio_service, "get_stock_quotes", return_value=quotes):
        portfolio_service.get_portfolio_summary(db_session)

    assert len(recorded) == 8
    assert {today_arg for _ws, today_arg, _od in recorded} == {taipei_today}
    recorded_starts = {ws for ws, _td, _od in recorded}
    assert date(2027, 1, 1) in recorded_starts
    assert date(2026, 12, 2) in recorded_starts
    assert recorded_starts == expected_starts


def test_realized_pnl_ytd_uses_taipei_year(db_session, monkeypatch) -> None:
    taipei_today = date(2027, 1, 1)
    host_today = date(2026, 12, 31)

    class _HostDate(date):
        @classmethod
        def today(cls) -> date:
            return host_today

    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", lambda: taipei_today)
    monkeypatch.setattr(realized_pnl_service, "date_type", _HostDate)

    db_session.add_all(
        [
            models.Transaction(
                symbol="ZZA",
                market="TW",
                name="ZZA",
                type=models.TransactionType.BUY,
                position_side=models.PositionSide.LONG,
                quantity=Decimal("200"),
                price=Decimal("100"),
                currency="TWD",
                fx_rate_to_twd=Decimal("1"),
                fee=Decimal("0"),
                tax=Decimal("0"),
                trade_date=datetime(2026, 12, 1, tzinfo=timezone.utc),
            ),
            models.Transaction(
                symbol="ZZA",
                market="TW",
                name="ZZA",
                type=models.TransactionType.SELL,
                position_side=models.PositionSide.LONG,
                quantity=Decimal("100"),
                price=Decimal("110"),
                currency="TWD",
                fx_rate_to_twd=Decimal("1"),
                fee=Decimal("0"),
                tax=Decimal("0"),
                trade_date=datetime(2026, 12, 31, tzinfo=timezone.utc),
            ),
            models.Transaction(
                symbol="ZZA",
                market="TW",
                name="ZZA",
                type=models.TransactionType.SELL,
                position_side=models.PositionSide.LONG,
                quantity=Decimal("100"),
                price=Decimal("125"),
                currency="TWD",
                fx_rate_to_twd=Decimal("1"),
                fee=Decimal("0"),
                tax=Decimal("0"),
                trade_date=datetime(2027, 1, 1, tzinfo=timezone.utc),
            ),
        ]
    )
    db_session.commit()

    filter_total, filter_count, ytd_total, ytd_count = realized_pnl_service.compute_summary(
        db_session, {}
    )

    assert filter_total == Decimal("3500.00")
    assert filter_count == 2
    assert ytd_total == Decimal("2500.00")
    assert ytd_count == 1


def test_cli_rebuild_uses_taipei_today_as_end_day(db_session, monkeypatch) -> None:
    taipei_today = date(2027, 1, 2)
    host_today = date(2027, 1, 1)

    class _HostDate(date):
        @classmethod
        def today(cls) -> date:
            return host_today

    trade_day = date(2026, 11, 2)
    db_session.add(
        models.Transaction(
            symbol="ZZB",
            market="TW",
            name="ZZB",
            type=models.TransactionType.BUY,
            position_side=models.PositionSide.LONG,
            quantity=Decimal("100"),
            price=Decimal("50"),
            currency="TWD",
            fx_rate_to_twd=Decimal("1"),
            fee=Decimal("0"),
            tax=Decimal("0"),
            trade_date=datetime(
                trade_day.year, trade_day.month, trade_day.day, tzinfo=timezone.utc
            ),
        )
    )
    db_session.commit()

    calls: list[tuple[date, date, bool]] = []
    monkeypatch.setattr(app.database, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)
    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", lambda: taipei_today)
    monkeypatch.setattr(networth_backfill_service, "dt_date", _HostDate)

    def capture_replay(_db, from_d, to_d, *, dry_run=False):
        calls.append((from_d, to_d, dry_run))
        return networth_backfill_service.SnapshotReplayResult()

    monkeypatch.setattr(networth_backfill_service, "replay_snapshots_range", capture_replay)

    assert networth_backfill_service._main(["--rebuild-all", "--dry-run"]) == 0
    assert calls == [(trade_day, taipei_today, True)]


def test_other_defaults_use_taipei_today_and_honor_explicit_date(
    client, db_session, monkeypatch
) -> None:
    taipei_today = date(2027, 1, 2)
    host_today = date(2027, 1, 1)

    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", lambda: taipei_today)

    # Cash account balance default vs explicit asof
    acct = BrokerAccount(
        broker=BrokerEnum.OTHER,
        nickname="0000 Taipei Cash",
        currency="TWD",
        opening_balance=Decimal("1000"),
        opening_date=date(2026, 1, 1),
        is_active=True,
    )
    db_session.add(acct)
    db_session.flush()
    db_session.add(
        CashTransaction(
            account_id=acct.id,
            txn_date=taipei_today,
            type=CashTxnType.DEPOSIT,
            amount=Decimal("500"),
            currency="TWD",
            source=CashTxnSource.MANUAL,
            import_fingerprint="0000-taipei-today-642-cash",
        )
    )
    db_session.add(
        models.BrokerCashFlow(
            broker=models.Broker.IB.value,
            date=taipei_today,
            type=models.BrokerCashFlowType.DEPOSIT.value,
            amount=Decimal("250"),
            currency="USD",
        )
    )
    db_session.commit()

    assert cash_account_service.get_balance(db_session, acct.id) == Decimal("1500")
    assert cash_account_service.get_balance(db_session, acct.id, asof=host_today) == Decimal("1000")

    default_balances = cash_flow_service.list_balances(db_session)
    assert len(default_balances) == 1
    assert default_balances[0]["as_of_date"] == taipei_today
    assert default_balances[0]["balance"] == Decimal("250")
    assert cash_flow_service.list_balances(db_session, as_of_date=host_today) == []

    # FX lookup endpoint default vs explicit `on`
    resp_default = client.get("/api/portfolio/fx/rate", params={"currency": "TWD"})
    assert resp_default.status_code == 200
    assert resp_default.json()["date"] == taipei_today.isoformat()

    resp_explicit = client.get(
        "/api/portfolio/fx/rate",
        params={"currency": "TWD", "on": host_today.isoformat()},
    )
    assert resp_explicit.status_code == 200
    assert resp_explicit.json()["date"] == host_today.isoformat()

    # Quote dispatcher TWSE backend default date
    backfill_calls: list[tuple[date, str]] = []

    def fake_backfill(_db, target_date, *, market="BOTH"):
        backfill_calls.append((target_date, market))
        return {"written": 1}

    monkeypatch.setattr(dispatcher.market_data_service, "backfill_date", fake_backfill)
    dispatcher.twse_backend.refresh_daily_ohlc(db_session, [("ZZA", "TW")])
    assert backfill_calls == [(taipei_today, "BOTH")]

    # Import service period lookback default vs explicit today
    earliest = taipei_today - timedelta(days=180)
    assert import_service._yfinance_period_covering(earliest) == "1y"
    assert import_service._yfinance_period_covering(earliest, today=host_today) == "6mo"


def test_no_host_clock_today_or_naive_now_in_app() -> None:
    app_root = Path(__file__).resolve().parents[2] / "app"
    assert app_root.is_dir()

    py_files = sorted(app_root.rglob("*.py"))
    assert py_files

    violations: list[str] = []
    for path in py_files:
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if _FORBIDDEN_HOST_CLOCK.search(line):
                violations.append(
                    f"{path.relative_to(app_root.parent)}:{lineno}: {line.strip()}"
                )

    assert not violations, "Host-clock date/datetime calls found:\n" + "\n".join(violations)
