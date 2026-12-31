"""Parity between dashboard summary, daily snapshot job, and snapshot replay (#628).

Every ticker, quantity, price, rate and date here is invented.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import patch

import pytest

from app.models import portfolio as models
from app.models.fx_rate import FXRate
from app.models.portfolio_snapshot import PortfolioSnapshot
from app.models.price_history import PriceHistory
from app.services import networth_backfill_service as nbs
from app.services import portfolio_service
from app.services import portfolio_snapshot_service as snap_svc
from app.services.portfolio_service import _calculate_xirr, holding_market_value

BUY_DAY = date(2025, 1, 6)  # Monday
TODAY = date(2025, 6, 9)  # Monday


class _FrozenDate(date):
    @classmethod
    def today(cls) -> date:
        return TODAY


@pytest.fixture(autouse=True)
def _freeze_today(monkeypatch):
    monkeypatch.setattr(portfolio_service, "date_type", _FrozenDate)
    monkeypatch.setattr(snap_svc, "_today_tw", lambda: TODAY)


def _buy(
    db,
    *,
    symbol: str,
    market: str = "TW",
    qty: str,
    price: str,
    trade_date: date = BUY_DAY,
    currency: str = "TWD",
    fx: str | None = "1",
    fee: str = "0",
) -> models.Transaction:
    tx = models.Transaction(
        symbol=symbol,
        market=market,
        name=symbol,
        type=models.TransactionType.BUY,
        position_side=models.PositionSide.LONG,
        quantity=Decimal(qty),
        price=Decimal(price),
        currency=currency,
        fx_rate_to_twd=Decimal(fx) if fx is not None else None,
        fee=Decimal(fee),
        tax=Decimal("0"),
        trade_date=datetime(
            trade_date.year, trade_date.month, trade_date.day, tzinfo=timezone.utc
        ),
    )
    db.add(tx)
    db.flush()
    return tx


def _close(
    db,
    *,
    symbol: str,
    day: date,
    close: str,
    market: str = "TW",
    currency: str = "TWD",
    source: str = "TWSE",
) -> None:
    db.add(
        PriceHistory(
            symbol=symbol,
            market=market,
            date=day,
            close=Decimal(close),
            currency=currency,
            source=source,
        )
    )
    db.flush()


def _fx(db, *, currency: str, day: date, rate: str) -> None:
    db.add(
        FXRate(
            currency=currency,
            date=day,
            rate_to_twd=Decimal(rate),
            source="test",
        )
    )
    db.flush()


def _quote(price: str, day: date = TODAY) -> dict:
    return {
        "current_price": Decimal(price),
        "yesterday_close": Decimal(price),
        "date": day,
    }


def _snapshot_tuple(row: PortfolioSnapshot) -> tuple:
    return (
        row.total_market_value,
        row.total_cost,
        row.total_unrealized_pnl,
        row.portfolio_xirr,
    )


# ---------- holding_market_value helper ----------


def test_holding_market_value_tw_normal_and_minimum_fee():
    # Normal: 1000 * 100 = 100000; fee floor(39.9)=39, tax floor(100)=100 -> costs 139, net 99861.
    assert holding_market_value("TW", Decimal("1000"), Decimal("100")) == (
        Decimal("100000.00"),
        Decimal("139"),
        Decimal("99861.00"),
    )
    # Small holding hits minimum fee of 1 NTD: 10 * 10 = 100; fee max(0, 1)=1, tax 0 -> net 99.
    assert holding_market_value("TW", Decimal("10"), Decimal("10")) == (
        Decimal("100.00"),
        Decimal("1"),
        Decimal("99.00"),
    )
    # Zero price: zero gross, zero sell costs, zero net.
    assert holding_market_value("TW", Decimal("100"), Decimal("0")) == (
        Decimal("0.00"),
        Decimal("0"),
        Decimal("0.00"),
    )
    # Gross quantizes to 0.01 ROUND_HALF_UP before sell costs: 1.5 * 33.337 = 50.0055 -> 50.01.
    assert holding_market_value("TW", Decimal("1.5"), Decimal("33.337")) == (
        Decimal("50.01"),
        Decimal("1"),
        Decimal("49.01"),
    )


def test_holding_market_value_foreign_gross_and_quantize():
    # Foreign holding has zero sell costs.
    assert holding_market_value("US", Decimal("10"), Decimal("110"), Decimal("32")) == (
        Decimal("35200.00"),
        Decimal("0"),
        Decimal("35200.00"),
    )
    # Half-tie at cent scale rounds HALF_UP: 1 * 10 * 30.0005 = 300.005 -> 300.01.
    assert holding_market_value("US", Decimal("1"), Decimal("10"), Decimal("30.0005")) == (
        Decimal("300.01"),
        Decimal("0"),
        Decimal("300.01"),
    )
    # Unit TWD price quantizes to 8 decimal places before multiplying by qty (matches _revalue_foreign_holding).
    assert holding_market_value(
        "US", Decimal("10000000"), Decimal("1"), Decimal("0.000000004")
    ) == (
        Decimal("0.00"),
        Decimal("0"),
        Decimal("0.00"),
    )


def test_holding_market_value_env_overrides_apply_only_to_tw(monkeypatch):
    monkeypatch.setenv("PORTFOLIO_SELL_FEE_RATE_BASE", "0.002")
    monkeypatch.setenv("PORTFOLIO_SELL_FEE_DISCOUNT", "0.5")
    monkeypatch.setenv("PORTFOLIO_SELL_TAX_RATE", "0.003")
    monkeypatch.setenv("PORTFOLIO_SELL_MIN_FEE", "20")

    # TW normal: 100000 -> fee 100 + tax 300 = 400 -> net 99600.
    assert holding_market_value("TW", Decimal("1000"), Decimal("100")) == (
        Decimal("100000.00"),
        Decimal("400"),
        Decimal("99600.00"),
    )
    # TW small: 500 -> fee max(0, 20)=20 + tax floor(1.5)=1 = 21 -> net 479.
    assert holding_market_value("TW", Decimal("10"), Decimal("50")) == (
        Decimal("500.00"),
        Decimal("21"),
        Decimal("479.00"),
    )
    # Foreign unchanged: zero sell costs regardless of env overrides.
    assert holding_market_value("US", Decimal("10"), Decimal("50"), Decimal("30")) == (
        Decimal("15000.00"),
        Decimal("0"),
        Decimal("15000.00"),
    )


# ---------- Summary refactor pin (mixed TW + US + LSE GBp) ----------


def test_summary_outputs_pinned_for_mixed_tw_and_foreign_portfolio(db_session):
    _buy(db_session, symbol="ZZA", market="TW", qty="1000", price="50", fee="0")
    _buy(db_session, symbol="ZZB", market="TW", qty="10", price="10", fee="0")
    _buy(
        db_session,
        symbol="ZZUS",
        market="US",
        qty="5",
        price="100",
        trade_date=date(2025, 2, 3),
        currency="USD",
        fx="30",
    )
    _buy(
        db_session,
        symbol="ZZUK",
        market="LSE",
        qty="100",
        price="200",
        trade_date=date(2025, 3, 3),
        currency="GBp",
        fx="0.40",
    )
    _close(db_session, symbol="ZZUS", day=TODAY, close="112", market="US", currency="USD", source="yfinance")
    _close(db_session, symbol="ZZUK", day=TODAY, close="210", market="LSE", currency="GBp", source="yfinance")
    _fx(db_session, currency="USD", day=TODAY, rate="32")
    _fx(db_session, currency="GBP", day=TODAY, rate="41")
    db_session.commit()

    quotes = {"ZZA": _quote("60"), "ZZB": _quote("12")}
    with patch.object(portfolio_service, "get_stock_quotes", return_value=quotes):
        summary = portfolio_service.get_portfolio_summary(db_session)

    by_key = {(h.symbol, h.market): h for h in summary.holdings}
    # ZZA: gross 60000 - (fee 23 + tax 60 = 83) = 59917; cost 50000; pnl 9917.
    assert by_key[("ZZA", "TW")].market_value == Decimal("59917.00")
    assert by_key[("ZZA", "TW")].unrealized_pnl == Decimal("9917.00")
    # ZZB: gross 120 - (min_fee 1 + tax 0 = 1) = 119; cost 100; pnl 19.
    assert by_key[("ZZB", "TW")].market_value == Decimal("119.00")
    assert by_key[("ZZB", "TW")].unrealized_pnl == Decimal("19.00")
    # ZZUS: gross 5 * 112 * 32 = 17920 (no deduction); cost 15000; pnl 2920.
    assert by_key[("ZZUS", "US")].market_value == Decimal("17920.00")
    assert by_key[("ZZUS", "US")].unrealized_pnl == Decimal("2920.00")
    # ZZUK: gross 100 * (210/100) * 41 = 8610 (no deduction); cost 8000; pnl 610.
    assert by_key[("ZZUK", "LSE")].market_value == Decimal("8610.00")
    assert by_key[("ZZUK", "LSE")].unrealized_pnl == Decimal("610.00")

    assert summary.total_market_value == Decimal("86566.00")
    assert summary.total_cost == Decimal("73100.00")
    assert summary.total_unrealized_pnl == Decimal("13466.00")
    expected_xirr = _calculate_xirr(
        [
            (BUY_DAY, Decimal("-50000")),
            (BUY_DAY, Decimal("-100")),
            (date(2025, 2, 3), Decimal("-15000")),
            (date(2025, 3, 3), Decimal("-8000")),
            (TODAY, Decimal("86566.00")),
        ]
    )
    assert expected_xirr is not None
    assert summary.portfolio_xirr == expected_xirr


# ---------- Replay vs daily snapshot job parity ----------


@pytest.mark.parametrize("mix", ["tw_only", "foreign_only", "mixed"])
def test_replay_equals_daily_snapshot_for_tw_foreign_and_mixed(db_session, mix):
    quotes: dict[str, dict] = {}
    gross_total = Decimal("0")

    if mix in ("tw_only", "mixed"):
        _buy(db_session, symbol="ZZA", market="TW", qty="1000", price="50", fee="20")
        _buy(db_session, symbol="ZZB", market="TW", qty="10", price="10")
        _close(db_session, symbol="ZZA", day=TODAY, close="60", market="TW", currency="TWD", source="TWSE")
        _close(db_session, symbol="ZZB", day=TODAY, close="12", market="TW", currency="TWD", source="TWSE")
        quotes["ZZA"] = _quote("60")
        quotes["ZZB"] = _quote("12")
        gross_total += Decimal("60000") + Decimal("120")

    if mix in ("foreign_only", "mixed"):
        _buy(
            db_session,
            symbol="ZZUS",
            market="US",
            qty="5",
            price="100",
            trade_date=date(2025, 2, 3),
            currency="USD",
            fx="30",
        )
        _buy(
            db_session,
            symbol="ZZUK",
            market="LSE",
            qty="100",
            price="200",
            trade_date=date(2025, 3, 3),
            currency="GBp",
            fx="0.40",
        )
        _close(db_session, symbol="ZZUS", day=TODAY, close="112", market="US", currency="USD", source="yfinance")
        _close(db_session, symbol="ZZUK", day=TODAY, close="210", market="LSE", currency="GBp", source="yfinance")
        _fx(db_session, currency="USD", day=TODAY, rate="32")
        _fx(db_session, currency="GBP", day=TODAY, rate="41")
        gross_total += Decimal("17920") + Decimal("8610")

    db_session.commit()

    with patch.object(portfolio_service, "get_stock_quotes", return_value=quotes):
        daily_row = snap_svc.write_today_snapshot(db_session, today=TODAY)
    daily = _snapshot_tuple(daily_row)

    db_session.query(PortfolioSnapshot).delete()
    db_session.commit()

    nbs.replay_snapshots_range(db_session, TODAY, TODAY)
    db_session.expire_all()
    replayed_row = db_session.get(PortfolioSnapshot, TODAY)
    assert replayed_row is not None
    replayed = _snapshot_tuple(replayed_row)

    assert replayed == daily
    assert replayed_row.portfolio_xirr is not None
    if mix == "foreign_only":
        assert replayed_row.total_market_value == gross_total
    else:
        assert replayed_row.total_market_value < gross_total


def test_sale_costs_computed_per_holding_not_on_total(db_session):
    # Two small TW holdings, each gross 1000:
    # Per-holding: each deducts min_fee(1) + tax(1) = 2 -> 998 + 998 = 1996.
    # On combined gross 2000: min_fee(1) + tax(2) = 3 -> 1997 (would differ by 1).
    _buy(db_session, symbol="ZZA", market="TW", qty="10", price="90")
    _buy(db_session, symbol="ZZB", market="TW", qty="10", price="90")
    _close(db_session, symbol="ZZA", day=TODAY, close="100")
    _close(db_session, symbol="ZZB", day=TODAY, close="100")
    db_session.commit()

    quotes = {"ZZA": _quote("100"), "ZZB": _quote("100")}
    with patch.object(portfolio_service, "get_stock_quotes", return_value=quotes):
        daily = _snapshot_tuple(snap_svc.write_today_snapshot(db_session, today=TODAY))

    db_session.query(PortfolioSnapshot).delete()
    db_session.commit()

    nbs.replay_snapshots_range(db_session, TODAY, TODAY)
    db_session.expire_all()
    replayed_row = db_session.get(PortfolioSnapshot, TODAY)
    assert replayed_row is not None

    assert replayed_row.total_market_value == Decimal("1996")
    assert replayed_row.total_unrealized_pnl == Decimal("196")
    assert _snapshot_tuple(replayed_row) == daily


def test_env_overrides_apply_identically_to_daily_snapshot_and_replay(db_session, monkeypatch):
    monkeypatch.setenv("PORTFOLIO_SELL_FEE_RATE_BASE", "0.002")
    monkeypatch.setenv("PORTFOLIO_SELL_FEE_DISCOUNT", "0.5")
    monkeypatch.setenv("PORTFOLIO_SELL_TAX_RATE", "0.003")
    monkeypatch.setenv("PORTFOLIO_SELL_MIN_FEE", "20")

    _buy(db_session, symbol="ZZA", market="TW", qty="1000", price="90")
    _buy(db_session, symbol="ZZB", market="TW", qty="10", price="40")
    _buy(
        db_session,
        symbol="ZZUS",
        market="US",
        qty="10",
        price="45",
        currency="USD",
        fx="30",
    )
    _close(db_session, symbol="ZZA", day=TODAY, close="100")
    _close(db_session, symbol="ZZB", day=TODAY, close="50")
    _close(db_session, symbol="ZZUS", day=TODAY, close="50", market="US", currency="USD", source="yfinance")
    _fx(db_session, currency="USD", day=TODAY, rate="30")
    db_session.commit()

    quotes = {"ZZA": _quote("100"), "ZZB": _quote("50")}
    with patch.object(portfolio_service, "get_stock_quotes", return_value=quotes):
        daily = _snapshot_tuple(snap_svc.write_today_snapshot(db_session, today=TODAY))

    db_session.query(PortfolioSnapshot).delete()
    db_session.commit()

    nbs.replay_snapshots_range(db_session, TODAY, TODAY)
    db_session.expire_all()
    replayed_row = db_session.get(PortfolioSnapshot, TODAY)
    assert replayed_row is not None

    # ZZA: 100000 - 400 = 99600; ZZB: 500 - 21 = 479; ZZUS: 15000 (unchanged) -> 115079.
    assert replayed_row.total_market_value == Decimal("115079")
    assert replayed_row.total_cost == Decimal("103900")
    assert replayed_row.total_unrealized_pnl == Decimal("11179")
    assert _snapshot_tuple(replayed_row) == daily


def test_minimum_fee_small_holding_parity(db_session):
    _buy(db_session, symbol="ZZA", market="TW", qty="5", price="10")
    _close(db_session, symbol="ZZA", day=TODAY, close="20")
    db_session.commit()

    with patch.object(portfolio_service, "get_stock_quotes", return_value={"ZZA": _quote("20")}):
        daily = _snapshot_tuple(snap_svc.write_today_snapshot(db_session, today=TODAY))

    db_session.query(PortfolioSnapshot).delete()
    db_session.commit()

    nbs.replay_snapshots_range(db_session, TODAY, TODAY)
    db_session.expire_all()
    replayed_row = db_session.get(PortfolioSnapshot, TODAY)
    assert replayed_row is not None

    # 5 * 20 = 100 less min_fee 1 = 99; cost = 50; pnl = 49.
    assert replayed_row.total_market_value == Decimal("99")
    assert replayed_row.total_unrealized_pnl == Decimal("49")
    assert _snapshot_tuple(replayed_row) == daily


def test_tw_carried_close_and_weekend_carry_rows_keep_net_value_without_double_deduction(
    db_session, monkeypatch
):
    thu = date(2025, 6, 12)
    fri = date(2025, 6, 13)
    sat = date(2025, 6, 14)

    class _FriDate(date):
        @classmethod
        def today(cls) -> date:
            return fri

    monkeypatch.setattr(portfolio_service, "date_type", _FriDate)
    monkeypatch.setattr(snap_svc, "_today_tw", lambda: fri)

    _buy(db_session, symbol="ZZA", market="TW", qty="1000", price="50")
    _buy(db_session, symbol="ZZB", market="TW", qty="2000", price="20")
    # ZZA has Friday's close; ZZB only has Thursday's close (carried on Friday).
    _close(db_session, symbol="ZZA", day=fri, close="60")
    _close(db_session, symbol="ZZB", day=thu, close="25")
    db_session.commit()

    # Daily snapshot on Friday: ZZA live quoted, ZZB carried from Thursday's close.
    with patch.object(portfolio_service, "get_stock_quotes", return_value={"ZZA": _quote("60", day=fri)}):
        daily_fri = _snapshot_tuple(snap_svc.write_today_snapshot(db_session, today=fri))

    db_session.query(PortfolioSnapshot).delete()
    db_session.commit()

    # Replay Fri..Sat: Friday carries ZZB from Thu; Saturday forward-fills Friday's net value.
    nbs.replay_snapshots_range(db_session, fri, sat)
    db_session.expire_all()
    fri_row = db_session.get(PortfolioSnapshot, fri)
    sat_row = db_session.get(PortfolioSnapshot, sat)
    assert fri_row is not None and sat_row is not None

    # ZZA: 60000 - 83 = 59917; ZZB: 50000 - (19 + 50 = 69) = 49931; total = 109848.
    expected_net = Decimal("59917") + Decimal("49931")
    assert fri_row.total_market_value == expected_net
    assert _snapshot_tuple(fri_row) == daily_fri
    assert sat_row.total_market_value == expected_net
    assert sat_row.total_unrealized_pnl == expected_net - Decimal("90000")

    # Separate Saturday-only replay seeded from stored Friday row copies stored value verbatim.
    db_session.delete(sat_row)
    db_session.commit()
    nbs.replay_snapshots_range(db_session, sat, sat)
    db_session.expire_all()
    sat_seeded = db_session.get(PortfolioSnapshot, sat)
    assert sat_seeded is not None
    assert sat_seeded.total_market_value == expected_net
    assert sat_seeded.portfolio_xirr == _calculate_xirr(
        [
            (BUY_DAY, Decimal("-50000")),
            (BUY_DAY, Decimal("-40000")),
            (sat, expected_net),
        ]
    )


def test_documented_unrealized_pnl_cost_rounding_difference_preserves_market_value_and_xirr_parity(
    db_session,
):
    """Documented residual (#628 review): daily rounds each holding's cost to the cent
    while replay subtracts unrounded total cost; market value and XIRR closing value match.
    A future P&L alignment must update this test on purpose."""
    _buy(
        db_session,
        symbol="ZZUS",
        market="US",
        qty="1",
        price="10",
        trade_date=BUY_DAY,
        currency="USD",
        fx="30.0004",
        fee="0",
    )
    _close(
        db_session,
        symbol="ZZUS",
        day=TODAY,
        close="11",
        market="US",
        currency="USD",
        source="yfinance",
    )
    _fx(db_session, currency="USD", day=TODAY, rate="30")
    db_session.commit()

    with patch.object(portfolio_service, "get_stock_quotes", return_value={}):
        daily_row = snap_svc.write_today_snapshot(db_session, today=TODAY)
    daily_mv = daily_row.total_market_value
    daily_pnl = daily_row.total_unrealized_pnl
    daily_xirr = daily_row.portfolio_xirr

    db_session.query(PortfolioSnapshot).delete()
    db_session.commit()

    nbs.replay_snapshots_range(db_session, TODAY, TODAY)
    db_session.expire_all()
    replayed_row = db_session.get(PortfolioSnapshot, TODAY)
    assert replayed_row is not None

    # Market value and XIRR closing value agree across both writers.
    assert daily_mv == Decimal("330")
    assert replayed_row.total_market_value == Decimal("330")
    expected_xirr = _calculate_xirr(
        [
            (BUY_DAY, Decimal("-300.0040")),
            (TODAY, Decimal("330")),
        ]
    )
    assert expected_xirr is not None
    assert daily_xirr == expected_xirr
    assert replayed_row.portfolio_xirr == expected_xirr

    # Documented residual: daily rounds per-holding P&L to the cent (30.0000),
    # while replay subtracts unrounded total cost 300.0040 (29.9960).
    assert daily_pnl == Decimal("30.0000")
    assert replayed_row.total_unrealized_pnl == Decimal("29.9960")


def test_replay_strips_padded_gbp_pence_currency_before_pence_check(db_session):
    """A stored ``price_history.currency`` with trailing whitespace (``'GBp '``)
    must still be treated as pence (÷100 into GBP), not pounds (100x inflated)."""
    _buy(
        db_session,
        symbol="ZZUK",
        market="LSE",
        qty="100",
        price="200",
        trade_date=BUY_DAY,
        currency="GBp",
        fx="0.40",
        fee="0",
    )
    _close(
        db_session,
        symbol="ZZUK",
        day=TODAY,
        close="210",
        market="LSE",
        currency="GBp ",
        source="yfinance",
    )
    _fx(db_session, currency="GBP", day=TODAY, rate="41")
    db_session.commit()

    with patch.object(portfolio_service, "get_stock_quotes", return_value={}):
        daily_row = snap_svc.write_today_snapshot(db_session, today=TODAY)
    daily = _snapshot_tuple(daily_row)

    db_session.query(PortfolioSnapshot).delete()
    db_session.commit()

    nbs.replay_snapshots_range(db_session, TODAY, TODAY)
    db_session.expire_all()
    replayed_row = db_session.get(PortfolioSnapshot, TODAY)
    assert replayed_row is not None

    # 100 * (210 / 100) * 41 = 8610 (not 861000).
    assert replayed_row.total_market_value == Decimal("8610")
    assert replayed_row.total_unrealized_pnl == Decimal("610")
    assert replayed_row.portfolio_xirr is not None
    assert _snapshot_tuple(replayed_row) == daily
