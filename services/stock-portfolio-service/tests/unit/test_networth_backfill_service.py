"""Networth backfill — driver + replay correctness and idempotency."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
import threading
from types import SimpleNamespace
from typing import Any, Callable, List
from unittest.mock import patch

import pytest
import requests
from sqlalchemy import event

import app.database
from app.models.broker_account import BrokerAccount, BrokerEnum
from app.models.cash_transaction import CashTransaction, CashTxnSource, CashTxnType
from app.models.fx_rate import FXRate
from app.models import portfolio as portfolio_models
from app.models.portfolio_snapshot import PortfolioSnapshot
from app.models.price_history import PriceHistory
from app.services import networth_backfill_service as nbs
from app.services import portfolio_snapshot_service
from app.services.portfolio_service import _calculate_xirr, _load_adjusted_transactions
from app.services.realized_pnl_service import iter_realized_events


# ---------- Fixtures ----------


@dataclass
class _FakeRow:
    symbol: str
    date: date
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal
    volume: int | None
    turnover: Decimal | None
    source: str


def _row(symbol: str, d: date, close: str, src: str = "TWSE") -> _FakeRow:
    return _FakeRow(
        symbol=symbol,
        date=d,
        open=None,
        high=None,
        low=None,
        close=Decimal(close),
        volume=None,
        turnover=None,
        source=src,
    )


def _seed_tx(
    db,
    *,
    symbol: str,
    side: portfolio_models.TransactionType,
    qty: int,
    price: str,
    trade_date: date,
    fee: str = "0",
    tax: str = "0",
    position_side: portfolio_models.PositionSide = portfolio_models.PositionSide.LONG,
    is_day_trade: bool = False,
    hour: int = 0,
    market: str = "TW",
    currency: str = "TWD",
    fx_rate_to_twd: str | None = "1",
):
    tx = portfolio_models.Transaction(
        symbol=symbol,
        market=market,
        type=side,
        position_side=position_side,
        quantity=qty,
        price=Decimal(price),
        currency=currency,
        fx_rate_to_twd=(
            Decimal(fx_rate_to_twd) if fx_rate_to_twd is not None else None
        ),
        trade_date=datetime(
            trade_date.year,
            trade_date.month,
            trade_date.day,
            hour,
            tzinfo=timezone.utc,
        ),
        fee=Decimal(fee),
        tax=Decimal(tax),
        is_day_trade=is_day_trade,
    )
    db.add(tx)
    db.flush()
    return tx


def _seed_dividend(
    db,
    *,
    symbol: str,
    amount: str,
    ex_date: date,
    market: str = "TW",
    currency: str = "TWD",
    fx_rate_to_twd: str | None = "1",
):
    div = portfolio_models.Dividend(
        symbol=symbol,
        market=market,
        amount=Decimal(amount),
        currency=currency,
        fx_rate_to_twd=(
            Decimal(fx_rate_to_twd) if fx_rate_to_twd is not None else None
        ),
        ex_dividend_date=datetime.combine(ex_date, datetime.min.time(), tzinfo=timezone.utc),
        fee=Decimal("0"),
        tax=Decimal("0"),
        stock_dividend_shares=0,
        source="test",
    )
    db.add(div)
    db.flush()
    return div


def _seed_price(
    db,
    *,
    symbol: str,
    d: date,
    close: str,
    source: str = "TWSE",
    market: str = "TW",
    currency: str = "TWD",
):
    db.add(
        PriceHistory(
            symbol=symbol,
            market=market,
            date=d,
            close=Decimal(close),
            currency=currency,
            source=source,
        )
    )
    db.flush()


def _seed_fx(db, *, currency: str, d: date, rate: str):
    db.add(
        FXRate(
            currency=currency,
            date=d,
            rate_to_twd=Decimal(rate),
            source="test",
        )
    )
    db.flush()


def _seed_cash_account(
    db,
    *,
    currency: str = "TWD",
    opening_date: date = date(2025, 1, 1),
):
    account = BrokerAccount(
        broker=BrokerEnum.OTHER,
        nickname=f"Cash {currency}",
        currency=currency,
        opening_balance=Decimal("0"),
        opening_date=opening_date,
        is_active=True,
    )
    db.add(account)
    db.flush()
    return account


def _seed_cash_tx(
    db,
    *,
    account_id: int,
    txn_date: date,
    amount: str,
    type_: CashTxnType = CashTxnType.DEPOSIT,
):
    row = CashTransaction(
        account_id=account_id,
        txn_date=txn_date,
        type=type_,
        amount=Decimal(amount),
        currency="TWD",
        source=CashTxnSource.MANUAL,
        import_fingerprint=f"test-cash-{account_id}-{txn_date}-{amount}",
    )
    db.add(row)
    db.flush()
    return row


def _realized_total(db) -> Decimal:
    return sum(
        (
            event.realized_pnl
            for event in iter_realized_events(_load_adjusted_transactions(db))
        ),
        Decimal("0"),
    )


# ---------- _iter_trading_days ----------


def test_iter_trading_days_skips_weekend():
    days = list(nbs._iter_trading_days(date(2026, 5, 15), date(2026, 5, 18)))
    # Fri 5/15, Sat skip, Sun skip, Mon 5/18
    assert days == [date(2026, 5, 15), date(2026, 5, 18)]


# ---------- _fetch_with_retry ----------


def test_fetch_with_retry_returns_first_success():
    calls = []
    sleeps: List[float] = []

    def fetcher(d):
        calls.append(d)
        return [_row("2330", d, "600")]

    out = nbs._fetch_with_retry(fetcher, date(2026, 5, 14), sleep=sleeps.append)
    assert len(out) == 1
    assert calls == [date(2026, 5, 14)]
    assert sleeps == []


def test_fetch_with_retry_retries_then_succeeds():
    state = {"n": 0}
    sleeps: List[float] = []

    def fetcher(d):
        state["n"] += 1
        if state["n"] < 3:
            return []
        return [_row("2330", d, "600")]

    out = nbs._fetch_with_retry(
        fetcher, date(2026, 5, 14), delays=(0.1, 0.1), sleep=sleeps.append
    )
    assert len(out) == 1
    assert state["n"] == 3
    assert sleeps == [0.1, 0.1]


def test_fetch_with_retry_holiday_returns_empty():
    sleeps: List[float] = []
    out = nbs._fetch_with_retry(
        lambda d: [], date(2026, 5, 14), delays=(0.1, 0.1), sleep=sleeps.append
    )
    assert out == []
    assert sleeps == [0.1, 0.1]


# ---------- backfill_prices_range ----------


def test_backfill_prices_range_throttles_between_dates(db_session):
    sleeps: List[float] = []
    def twse(d):
        return [_row("2330", d, "600")]

    def tpex(d):
        return []
    result = nbs.backfill_prices_range(
        db_session,
        date(2026, 5, 14),
        date(2026, 5, 15),
        throttle_sec=1.5,
        sleep=sleeps.append,
        twse_fetcher=twse,
        tpex_fetcher=tpex,
    )
    assert result.dates_processed == 2
    # One throttle sleep between the two trading days (no sleep before first).
    assert 1.5 in sleeps


def test_backfill_prices_range_holiday_skip_no_rows(db_session):
    sleeps: List[float] = []
    result = nbs.backfill_prices_range(
        db_session,
        date(2026, 5, 14),
        date(2026, 5, 14),
        throttle_sec=0,
        sleep=sleeps.append,
        twse_fetcher=lambda d: [],
        tpex_fetcher=lambda d: [],
    )
    assert result.dates_processed == 0
    assert result.dates_skipped == 1
    assert db_session.query(PriceHistory).count() == 0


def test_backfill_prices_range_single_source_empty_is_failure_not_holiday(db_session):
    """When one source is cached and the other returns empty, treat the empty
    fetch as a failure (cached side proves the market was open), not a holiday."""
    _seed_price(db_session, symbol="2330", d=date(2026, 5, 14), close="600", source="TWSE")
    db_session.commit()
    result = nbs.backfill_prices_range(
        db_session,
        date(2026, 5, 14),
        date(2026, 5, 14),
        throttle_sec=0,
        sleep=lambda _s: None,
        twse_fetcher=lambda d: [_row("2330", d, "601")],
        tpex_fetcher=lambda d: [],
    )
    assert result.dates_skipped == 0
    assert len(result.errors) == 1
    assert result.errors[0].date == date(2026, 5, 14)
    assert "TPEx" in result.errors[0].reason


def test_backfill_prices_range_skips_already_fetched_dates(db_session):
    """If price_history has rows from BOTH sources for date D, no HTTP call fires."""
    _seed_price(db_session, symbol="2330", d=date(2026, 5, 14), close="600", source="TWSE")
    _seed_price(db_session, symbol="6488", d=date(2026, 5, 14), close="100", source="TPEx")
    db_session.commit()
    twse_calls: List[date] = []
    tpex_calls: List[date] = []

    def twse(d):
        twse_calls.append(d)
        return [_row("2330", d, "601")]

    def tpex(d):
        tpex_calls.append(d)
        return [_row("6488", d, "101")]

    result = nbs.backfill_prices_range(
        db_session,
        date(2026, 5, 14),
        date(2026, 5, 14),
        throttle_sec=0,
        sleep=lambda _s: None,
        twse_fetcher=twse,
        tpex_fetcher=tpex,
    )
    assert twse_calls == []
    assert tpex_calls == []
    assert result.dates_skipped == 1
    assert result.dates_processed == 0


def test_backfill_prices_range_skips_weekend(db_session):
    fetched: List[date] = []

    def twse(d):
        fetched.append(d)
        return [_row("2330", d, "600")]

    nbs.backfill_prices_range(
        db_session,
        date(2026, 5, 16),  # Sat
        date(2026, 5, 17),  # Sun
        throttle_sec=0,
        sleep=lambda _s: None,
        twse_fetcher=twse,
        tpex_fetcher=lambda d: [],
    )
    assert fetched == []


def test_backfill_prices_range_isolates_failures(db_session):
    def twse(d):
        if d == date(2026, 5, 14):
            raise RuntimeError("boom")
        return [_row("2330", d, "600")]

    result = nbs.backfill_prices_range(
        db_session,
        date(2026, 5, 14),
        date(2026, 5, 15),
        throttle_sec=0,
        sleep=lambda _s: None,
        twse_fetcher=twse,
        tpex_fetcher=lambda d: [],
    )
    assert result.dates_processed == 1
    assert len(result.errors) == 1
    assert result.errors[0].date == date(2026, 5, 14)


def test_backfill_prices_range_default_fetchers_do_not_retry_inside_helper(db_session):
    lock = threading.Lock()
    timeouts: List[Any] = []
    outer_sleeps: List[float] = []

    def _fake_get(url, **kwargs):
        with lock:
            timeouts.append(kwargs.get("timeout"))
        raise requests.exceptions.ReadTimeout("timed out")

    def _record_outer_sleep(seconds: float) -> None:
        with lock:
            outer_sleeps.append(seconds)

    with (
        patch.object(nbs.market_data_service.requests, "get", side_effect=_fake_get),
        patch.object(nbs.market_data_service, "_sleep") as mock_helper_sleep,
    ):
        result = nbs.backfill_prices_range(
            db_session,
            date(2026, 5, 14),
            date(2026, 5, 14),
            throttle_sec=0,
            sleep=_record_outer_sleep,
        )

    mock_helper_sleep.assert_not_called()
    assert timeouts == [20.0] * 6
    assert sorted(outer_sleeps) == [2.0, 2.0, 5.0, 5.0]
    assert result.dates_skipped == 1


# ---------- replay_snapshots_range ----------


def test_replay_simple_buy_and_close(db_session):
    sym = "2330"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=100,
        price="500",
        trade_date=date(2026, 5, 14),
        fee="20",
    )
    _seed_price(db_session, symbol=sym, d=date(2026, 5, 14), close="510")
    _seed_price(db_session, symbol=sym, d=date(2026, 5, 15), close="520")
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, date(2026, 5, 14), date(2026, 5, 15))
    assert result.snapshots_written == 2

    snaps = {
        s.date: s
        for s in db_session.query(PortfolioSnapshot).all()
    }
    # MV: 100*510=51000 less TW sell costs (20+51=71) = 50929; cost: 100*500 + 20 = 50020
    assert snaps[date(2026, 5, 14)].total_market_value == Decimal("50929")
    assert snaps[date(2026, 5, 14)].total_cost == Decimal("50020")
    assert snaps[date(2026, 5, 14)].total_unrealized_pnl == Decimal("909")
    # 100*520=52000 less TW sell costs (20+52=72) = 51928
    assert snaps[date(2026, 5, 15)].total_market_value == Decimal("51928")


def test_replay_includes_foreign_holdings(db_session):
    snapshot_date = date(2026, 5, 14)
    _seed_fx(db_session, currency="USD", d=snapshot_date, rate="31.5")
    _seed_price(
        db_session,
        symbol="2330",
        d=snapshot_date,
        close="600",
    )
    _seed_price(
        db_session,
        symbol="UUUU",
        d=snapshot_date,
        close="10",
        source="yfinance",
        market="US",
        currency="USD",
    )
    _seed_tx(
        db_session,
        symbol="2330",
        side=portfolio_models.TransactionType.BUY,
        qty=100,
        price="600",
        trade_date=snapshot_date,
    )
    _seed_tx(
        db_session,
        symbol="UUUU",
        side=portfolio_models.TransactionType.BUY,
        qty=50,
        price="10",
        trade_date=snapshot_date,
        market="US",
        currency="USD",
        fx_rate_to_twd="31.0",
    )
    db_session.commit()

    nbs.replay_snapshots_range(db_session, snapshot_date, snapshot_date)

    snap = db_session.query(PortfolioSnapshot).one()
    # TW 60000 less sell costs (23+60=83) = 59917 + US 50*10*31.5 = 15750 -> 75667
    assert snap.total_market_value == Decimal("75667")
    assert snap.total_cost == Decimal("75500")


def test_replay_forward_fills_foreign_close_on_us_holiday(db_session):
    """TW market open + US market closed (e.g. Memorial Day): foreign
    holding should revalue against its prior US close, not drop to 0
    cost-with-no-mv (which would crash the chart by total_cost amount).
    """
    prior_date = date(2026, 5, 22)
    holiday_date = date(2026, 5, 25)
    _seed_fx(db_session, currency="USD", d=prior_date, rate="31.5")
    _seed_fx(db_session, currency="USD", d=holiday_date, rate="31.5")
    # TW row exists for both dates → both are "trading days" overall;
    # US row only exists on prior_date.
    _seed_price(db_session, symbol="2330", d=prior_date, close="600")
    _seed_price(db_session, symbol="2330", d=holiday_date, close="600")
    _seed_price(
        db_session,
        symbol="UUUU",
        d=prior_date,
        close="10",
        source="yfinance",
        market="US",
        currency="USD",
    )
    _seed_tx(
        db_session,
        symbol="2330",
        side=portfolio_models.TransactionType.BUY,
        qty=100,
        price="600",
        trade_date=prior_date,
    )
    _seed_tx(
        db_session,
        symbol="UUUU",
        side=portfolio_models.TransactionType.BUY,
        qty=50,
        price="10",
        trade_date=prior_date,
        market="US",
        currency="USD",
        fx_rate_to_twd="31.0",
    )
    db_session.commit()

    nbs.replay_snapshots_range(db_session, prior_date, holiday_date)
    snaps = {s.date: s for s in db_session.query(PortfolioSnapshot).all()}

    # Prior date: TW (60000 - 83 = 59917) + US 50*10*31.5 = 75667
    assert snaps[prior_date].total_market_value == Decimal("75667")
    # Holiday date: TW 59917 + US forward-fill 50*10*31.5 = 75667
    assert snaps[holiday_date].total_market_value == Decimal("75667")
    # Cost stays frozen for both dates: TW 60000 + US 50*10*31.0 = 75500
    assert snaps[holiday_date].total_cost == Decimal("75500")


def test_replay_lse_gbp_uses_get_rate_divisor(db_session):
    snapshot_date = date(2026, 5, 14)
    _seed_fx(db_session, currency="GBP", d=snapshot_date, rate="41.0")
    _seed_price(
        db_session,
        symbol="VOD",
        d=snapshot_date,
        close="180",
        source="yfinance",
        market="LSE",
        currency="GBp",
    )
    _seed_tx(
        db_session,
        symbol="VOD",
        side=portfolio_models.TransactionType.BUY,
        qty=100,
        price="180",
        trade_date=snapshot_date,
        market="LSE",
        currency="GBp",
        fx_rate_to_twd="0.40",
    )
    db_session.commit()

    nbs.replay_snapshots_range(db_session, snapshot_date, snapshot_date)

    snap = db_session.query(PortfolioSnapshot).one()
    assert snap.total_market_value == Decimal("7380")
    assert snap.total_cost == Decimal("7200")


def test_replay_sell_reduces_holdings_and_cost(db_session):
    sym = "2330"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=100,
        price="500",
        trade_date=date(2026, 5, 14),
    )
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.SELL,
        qty=40,
        price="600",
        trade_date=date(2026, 5, 15),
    )
    _seed_price(db_session, symbol=sym, d=date(2026, 5, 14), close="500")
    _seed_price(db_session, symbol=sym, d=date(2026, 5, 15), close="600")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, date(2026, 5, 14), date(2026, 5, 15))
    snaps = {s.date: s for s in db_session.query(PortfolioSnapshot).all()}

    # After BUY 100 @ 500: qty=100, cost=50000
    # After SELL 40 @ 600: qty=60, cost reduced by 40*(50000/100)=20000 → cost=30000
    # 60*600 = 36000 less TW sell costs (14+36=50) = 35950
    assert snaps[date(2026, 5, 15)].total_market_value == Decimal("35950")
    assert snaps[date(2026, 5, 15)].total_cost == Decimal("30000")


def test_replay_accumulates_dividends_up_to_date(db_session):
    sym = "2330"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=date(2026, 5, 14),
    )
    _seed_dividend(db_session, symbol=sym, amount="100", ex_date=date(2026, 5, 14))
    _seed_dividend(db_session, symbol=sym, amount="200", ex_date=date(2026, 5, 15))
    _seed_price(db_session, symbol=sym, d=date(2026, 5, 14), close="500")
    _seed_price(db_session, symbol=sym, d=date(2026, 5, 15), close="500")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, date(2026, 5, 14), date(2026, 5, 15))
    snaps = {s.date: s for s in db_session.query(PortfolioSnapshot).all()}
    assert snaps[date(2026, 5, 14)].total_dividends == Decimal("100")
    assert snaps[date(2026, 5, 15)].total_dividends == Decimal("300")


def test_replay_skips_dates_with_no_price_history(db_session, caplog):
    """Full market-holiday dates (no price_history rows at all) must not
    produce a snapshot — otherwise MV=0 would render a spurious crash
    on the chart.
    """
    sym = "2330"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=date(2026, 5, 14),
    )
    db_session.commit()

    nbs.replay_snapshots_range(db_session, date(2026, 5, 14), date(2026, 5, 14))
    assert db_session.query(PortfolioSnapshot).count() == 0


def test_replay_foreign_only_missing_price_deletes_stale_snapshot(db_session):
    d = date(2026, 5, 14)
    tx = _seed_tx(
        db_session,
        symbol="AAPL",
        side=portfolio_models.TransactionType.BUY,
        qty=1,
        price="100",
        trade_date=d,
        market="US",
        currency="USD",
        fx_rate_to_twd="30",
    )
    _seed_price(db_session, symbol="2330", d=d, close="500")
    db_session.add(
        PortfolioSnapshot(
            date=d,
            total_market_value=Decimal("0"),
            total_cost=Decimal("100"),
            total_unrealized_pnl=Decimal("-100"),
            total_dividends=Decimal("0"),
            total_realized_pnl=Decimal("0"),
            total_cash_twd=Decimal("0"),
            portfolio_xirr=None,
        )
    )
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, d, d)

    assert tx.market == "US"
    assert result.stale_rows_deleted == 1
    assert db_session.get(PortfolioSnapshot, d) is None


def test_replay_missing_symbol_price_contributes_zero(db_session, caplog):
    """If the market is open and SOME held symbols have prices, a missing
    price for ONE holding contributes 0 to MV — snapshot is still written
    with the partial MV from the other holdings. Only when EVERY held
    symbol's price is missing (the data-gap case) does the date get
    skipped. "Missing" means no close on or before the day: a symbol with
    an earlier close is valued at it (#604), see
    ``test_networth_backfill_carried_prices``.
    """
    priced_sym = "2330"
    unpriced_sym = "0050"
    d = date(2026, 5, 14)
    _seed_tx(
        db_session,
        symbol=priced_sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=d,
    )
    _seed_tx(
        db_session,
        symbol=unpriced_sym,
        side=portfolio_models.TransactionType.BUY,
        qty=20,
        price="100",
        trade_date=d,
    )
    _seed_price(db_session, symbol=priced_sym, d=d, close="520")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, d, d)
    snap = db_session.query(PortfolioSnapshot).one()
    # Only the priced symbol contributes to MV (5200 less TW sell costs 7 = 5193); unpriced contributes 0.
    assert snap.total_market_value == Decimal("5193")
    # Cost still includes both symbols' basis.
    assert snap.total_cost == Decimal("7000")


def test_replay_idempotent(db_session):
    sym = "2330"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=date(2026, 5, 14),
    )
    _seed_price(db_session, symbol=sym, d=date(2026, 5, 14), close="600")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, date(2026, 5, 14), date(2026, 5, 14))
    nbs.replay_snapshots_range(db_session, date(2026, 5, 14), date(2026, 5, 14))
    assert db_session.query(PortfolioSnapshot).count() == 1
    snap = db_session.query(PortfolioSnapshot).one()
    # 10*600 = 6000 less TW sell costs (2+6=8) = 5992
    assert snap.total_market_value == Decimal("5992")


def test_replay_rebuild_updates_existing_snapshot_cash_total(db_session, monkeypatch):
    d = date(2026, 5, 14)
    sym = "2330"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=d,
    )
    _seed_price(db_session, symbol=sym, d=d, close="600")
    db_session.add(
        PortfolioSnapshot(
            date=d,
            total_market_value=Decimal("0"),
            total_cost=Decimal("0"),
            total_unrealized_pnl=Decimal("0"),
            total_dividends=Decimal("0"),
            total_realized_pnl=Decimal("0"),
            total_cash_twd=Decimal("0"),
            portfolio_xirr=None,
        )
    )
    db_session.commit()
    monkeypatch.setattr(
        nbs,
        "cash_account_service",
        SimpleNamespace(
            get_total_balance_in=lambda db, currency, asof=None: (
                Decimal("123456"),
                [],
            )
        ),
        raising=False,
    )

    result = nbs.replay_snapshots_range(db_session, d, d)

    assert result.snapshots_written == 1
    snap = db_session.get(PortfolioSnapshot, d)
    assert snap.total_market_value == Decimal("5992")
    assert snap.total_cash_twd == Decimal("123456")


def test_replay_skipped_cash_currency_writes_convertible_total(db_session, monkeypatch):
    d = date(2026, 5, 14)
    sym = "2330"
    calls: list[date | None] = []
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=d,
    )
    _seed_price(db_session, symbol=sym, d=d, close="600")
    db_session.commit()

    def cash_total(db, currency, asof=None):
        calls.append(asof)
        return Decimal("500"), ["JPY"]

    monkeypatch.setattr(
        nbs,
        "cash_account_service",
        SimpleNamespace(get_total_balance_in=cash_total),
        raising=False,
    )

    result = nbs.replay_snapshots_range(db_session, d, d)

    assert result.snapshots_written == 1
    snap = db_session.get(PortfolioSnapshot, d)
    assert snap.total_cash_twd == Decimal("500")
    assert calls == [d]


def test_replay_dry_run_does_not_update_cash_total(db_session, monkeypatch):
    d = date(2026, 5, 14)
    sym = "2330"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=d,
    )
    _seed_price(db_session, symbol=sym, d=d, close="600")
    db_session.add(
        PortfolioSnapshot(
            date=d,
            total_market_value=Decimal("0"),
            total_cost=Decimal("0"),
            total_unrealized_pnl=Decimal("0"),
            total_dividends=Decimal("0"),
            total_realized_pnl=Decimal("0"),
            total_cash_twd=Decimal("0"),
            portfolio_xirr=None,
        )
    )
    db_session.commit()
    monkeypatch.setattr(
        nbs,
        "cash_account_service",
        SimpleNamespace(
            get_total_balance_in=lambda db, currency, asof=None: (
                Decimal("999"),
                [],
            )
        ),
        raising=False,
    )

    result = nbs.replay_snapshots_range(db_session, d, d, dry_run=True)

    assert result.snapshots_written == 0
    snap = db_session.get(PortfolioSnapshot, d)
    assert snap.total_cash_twd == Decimal("0")


def test_replay_cash_only_user_gets_snapshot_row_on_cash_date(db_session):
    d = date(2025, 4, 1)
    account = _seed_cash_account(db_session)
    _seed_cash_tx(db_session, account_id=account.id, txn_date=d, amount="1000")
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, d, d)

    assert result.snapshots_written == 1
    snap = db_session.get(PortfolioSnapshot, d)
    assert snap is not None
    assert snap.total_cash_twd == Decimal("1000.0000")
    assert snap.total_market_value == Decimal("0")
    assert snap.total_cost == Decimal("0")


def test_replay_cash_only_period_after_liquidation_emits_cash_rows(db_session):
    sym = "2330"
    buy_date = date(2025, 9, 29)
    sell_date = date(2025, 9, 30)
    withdrawal_date = date(2025, 10, 15)
    later_withdrawal_date = date(2026, 1, 10)
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=buy_date,
    )
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.SELL,
        qty=10,
        price="510",
        trade_date=sell_date,
    )
    _seed_price(db_session, symbol=sym, d=buy_date, close="500")
    _seed_price(db_session, symbol=sym, d=sell_date, close="510")
    account = _seed_cash_account(db_session)
    _seed_cash_tx(db_session, account_id=account.id, txn_date=withdrawal_date, amount="1000")
    _seed_cash_tx(
        db_session,
        account_id=account.id,
        txn_date=later_withdrawal_date,
        amount="-200",
        type_=CashTxnType.WITHDRAW,
    )
    db_session.commit()

    nbs.replay_snapshots_range(db_session, buy_date, later_withdrawal_date)

    snaps = {s.date: s for s in db_session.query(PortfolioSnapshot).all()}
    assert snaps[withdrawal_date].total_market_value == Decimal("0")
    assert snaps[withdrawal_date].total_cost == Decimal("0")
    assert snaps[withdrawal_date].total_cash_twd == Decimal("1000.0000")
    assert snaps[later_withdrawal_date].total_market_value == Decimal("0")
    assert snaps[later_withdrawal_date].total_cost == Decimal("0")
    assert snaps[later_withdrawal_date].total_cash_twd == Decimal("800.0000")


def test_replay_overlapping_stock_and_cash_date_writes_one_snapshot(db_session):
    d = date(2025, 6, 20)
    sym = "2330"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=d,
    )
    _seed_price(db_session, symbol=sym, d=d, close="510")
    account = _seed_cash_account(db_session)
    _seed_cash_tx(db_session, account_id=account.id, txn_date=d, amount="2000")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, d, d)

    snaps = db_session.query(PortfolioSnapshot).filter(PortfolioSnapshot.date == d).all()
    assert len(snaps) == 1
    # 10*510 = 5100 less TW sell costs (2+5=7) = 5093
    assert snaps[0].total_market_value == Decimal("5093")
    assert snaps[0].total_cash_twd == Decimal("2000.0000")


def test_replay_empty_ledger_is_noop(db_session):
    result = nbs.replay_snapshots_range(
        db_session,
        date(2026, 6, 1),
        date(2026, 6, 1),
    )

    assert result.snapshots_written == 0
    assert db_session.query(PortfolioSnapshot).count() == 0


def test_replay_cash_only_dry_run_logs_without_writing(db_session, capsys):
    d = date(2025, 4, 1)
    account = _seed_cash_account(db_session)
    _seed_cash_tx(db_session, account_id=account.id, txn_date=d, amount="1000")
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, d, d, dry_run=True)

    out = capsys.readouterr().out
    assert f"{d} old=0 new=0 delta=0" in out
    assert result.snapshots_written == 0
    assert db_session.query(PortfolioSnapshot).count() == 0


def test_main_rebuild_all_uses_earliest_cash_date_when_no_stock(
    db_session,
    monkeypatch,
):
    cash_date = date(2025, 4, 1)
    account = _seed_cash_account(db_session)
    _seed_cash_tx(db_session, account_id=account.id, txn_date=cash_date, amount="1000")
    db_session.commit()
    calls: list[tuple[date, date, bool]] = []

    today = date(2026, 5, 18)
    monkeypatch.setattr(app.database, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)
    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", lambda: today)

    def capture_replay(_db, from_d, to_d, *, dry_run=False):
        calls.append((from_d, to_d, dry_run))
        return nbs.SnapshotReplayResult()

    monkeypatch.setattr(nbs, "replay_snapshots_range", capture_replay)

    assert nbs._main(["--rebuild-all", "--dry-run"]) == 0
    assert calls == [(cash_date, today, True)]


def test_replay_deletes_preexisting_all_zero_snapshot_on_gated_date(db_session):
    """`--rebuild-all` must clean up phantom all-zero rows left by prior
    backfill runs on dates the new gate now skips. Without this, the
    rollout step in the PR description does not actually repair history.
    Regression for CodeRabbit Major outside-diff on PR #24."""
    phantom_date = date(2025, 4, 2)
    db_session.add(
        PortfolioSnapshot(
            date=phantom_date,
            total_market_value=Decimal("0"),
            total_cost=Decimal("0"),
            total_unrealized_pnl=Decimal("0"),
            total_dividends=Decimal("0"),
            total_realized_pnl=Decimal("0"),
            total_cash_twd=Decimal("0"),
            portfolio_xirr=None,
        )
    )
    # Seed a price row so phantom_date hits the trading-day branch
    # (otherwise it lands in would_skip and the test wouldn't exercise
    # the new gate).
    _seed_price(db_session, symbol="2330", d=phantom_date, close="500")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, phantom_date, phantom_date)

    assert db_session.get(PortfolioSnapshot, phantom_date) is None


def test_replay_skips_trading_days_without_cash_activity_for_cash_only_user(
    db_session,
):
    """Trading-day branch must also gate cash-only emits on cash_activity_dates.
    Without this gate a cash-only user inflates `portfolio_snapshot` by one
    row per trading day for which price_history rows exist (irrespective of
    their own activity).
    Regression for CodeRabbit Major outside-diff finding on PR #24."""
    activity_date = date(2025, 4, 1)
    trading_only_date = date(2025, 4, 2)
    account = _seed_cash_account(db_session)
    _seed_cash_tx(db_session, account_id=account.id, txn_date=activity_date, amount="1000")
    # Seed price rows for both dates so they enter the trading-day branch
    # (would_skip = False because is_holiday becomes False).
    _seed_price(db_session, symbol="2330", d=activity_date, close="500")
    _seed_price(db_session, symbol="2330", d=trading_only_date, close="510")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, activity_date, trading_only_date)

    written_dates = {row.date for row in db_session.query(PortfolioSnapshot).all()}
    assert written_dates == {activity_date}, (
        "trading-day cash-only emit must be gated on cash_activity_dates; "
        f"got {written_dates}"
    )


def test_replay_skips_calendar_days_without_cash_activity_between_two_cash_dates(
    db_session,
):
    """Cash-only emit must be gated on `cur in cash_activity_dates`. Without
    this gate, every skipped calendar day with a positive running cash
    balance would inflate `portfolio_snapshot` by hundreds of rows.
    Regression for Codex P2 finding on PR #24."""
    first = date(2025, 4, 1)
    last = date(2025, 4, 10)
    account = _seed_cash_account(db_session)
    _seed_cash_tx(db_session, account_id=account.id, txn_date=first, amount="1000")
    _seed_cash_tx(db_session, account_id=account.id, txn_date=last, amount="500")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, first, last)

    written_dates = {row.date for row in db_session.query(PortfolioSnapshot).all()}
    assert written_dates == {first, last}, (
        f"expected snapshot rows only on cash-activity dates; got {written_dates}"
    )


def test_main_rebuild_all_uses_opening_date_when_only_opening_balance(
    db_session,
    monkeypatch,
):
    """Account initialized with a non-zero opening_balance but zero
    cash_transaction rows MUST anchor the rebuild window at opening_date.
    Regression for Codex P2 finding on PR #24."""
    opening = date(2025, 2, 14)
    account = BrokerAccount(
        broker=BrokerEnum.OTHER,
        nickname="Opening Only",
        currency="TWD",
        opening_balance=Decimal("5000"),
        opening_date=opening,
        is_active=True,
    )
    db_session.add(account)
    db_session.commit()
    calls: list[tuple[date, date, bool]] = []

    today = date(2026, 5, 18)
    monkeypatch.setattr(app.database, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)
    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", lambda: today)

    def capture_replay(_db, from_d, to_d, *, dry_run=False):
        calls.append((from_d, to_d, dry_run))
        return nbs.SnapshotReplayResult()

    monkeypatch.setattr(nbs, "replay_snapshots_range", capture_replay)

    assert nbs._main(["--rebuild-all", "--dry-run"]) == 0
    assert calls == [(opening, today, True)]


def test_replay_handles_day_trade_with_sell_id_lower_than_buy(db_session):
    """SELL inserted with smaller id than BUY (e.g. CSV reorder) must still net to zero.

    Regression test: replay used to sort by (trade_date, id) only, so if SELL
    landed with a lower id it'd be processed first against qty=0, silently
    skipped, then BUY would inflate holdings forever.
    """
    sym = "2330"
    d = date(2026, 5, 14)
    # SELL first (smaller id), BUY second (larger id) — wrong chronological order.
    sell = portfolio_models.Transaction(
        symbol=sym,
        type=portfolio_models.TransactionType.SELL,
        quantity=100,
        price=Decimal("510"),
        trade_date=datetime.combine(d, datetime.min.time(), tzinfo=timezone.utc),
        fee=Decimal("0"),
        tax=Decimal("0"),
    )
    db_session.add(sell)
    db_session.flush()  # gets smaller id
    buy = portfolio_models.Transaction(
        symbol=sym,
        type=portfolio_models.TransactionType.BUY,
        quantity=100,
        price=Decimal("500"),
        trade_date=datetime.combine(d, datetime.min.time(), tzinfo=timezone.utc),
        fee=Decimal("0"),
        tax=Decimal("0"),
    )
    db_session.add(buy)
    db_session.flush()
    _seed_price(db_session, symbol=sym, d=d, close="505")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, d, d)
    snap = db_session.query(PortfolioSnapshot).one()
    # Net qty=0 → MV=0, cost=0; realised = (510-500)*100 = 1000
    assert snap.total_market_value == Decimal("0")
    assert snap.total_cost == Decimal("0")
    assert snap.total_realized_pnl == Decimal("1000")


def test_replay_tracks_realized_pnl_day_trade(db_session):
    """Day-trade BUY+SELL same date contributes only to realized_pnl, not MV."""
    sym = "2330"
    d = date(2026, 5, 14)
    _seed_tx(db_session, symbol=sym, side=portfolio_models.TransactionType.BUY,
             qty=100, price="500", trade_date=d, fee="0")
    _seed_tx(db_session, symbol=sym, side=portfolio_models.TransactionType.SELL,
             qty=100, price="510", trade_date=d, fee="0")
    _seed_price(db_session, symbol=sym, d=d, close="505")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, d, d)
    snap = db_session.query(PortfolioSnapshot).one()
    # Held nothing overnight → MV = 0, cost = 0
    assert snap.total_market_value == Decimal("0")
    assert snap.total_cost == Decimal("0")
    # Realised gain: (100 * 510) - (100 * 500) = 1000
    assert snap.total_realized_pnl == Decimal("1000")


def test_replay_realized_pnl_cumulative_across_dates(db_session):
    sym = "2330"
    _seed_tx(db_session, symbol=sym, side=portfolio_models.TransactionType.BUY,
             qty=100, price="500", trade_date=date(2026, 5, 14))
    _seed_tx(db_session, symbol=sym, side=portfolio_models.TransactionType.SELL,
             qty=40, price="600", trade_date=date(2026, 5, 15))
    _seed_price(db_session, symbol=sym, d=date(2026, 5, 14), close="500")
    _seed_price(db_session, symbol=sym, d=date(2026, 5, 15), close="600")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, date(2026, 5, 14), date(2026, 5, 15))
    snaps = {s.date: s for s in db_session.query(PortfolioSnapshot).all()}
    # Day 1: only BUY, no realisation yet
    assert snaps[date(2026, 5, 14)].total_realized_pnl == Decimal("0")
    # Day 2: SELL 40 @ 600, avg cost 500 → (600-500) * 40 = 4000
    assert snaps[date(2026, 5, 15)].total_realized_pnl == Decimal("4000")


def test_short_only_history_zero_mv_realized_matches_engine(db_session):
    sym = "6488"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.SELL,
        qty=100,
        price="100",
        trade_date=date(2026, 5, 14),
        position_side=portfolio_models.PositionSide.SHORT,
    )
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=100,
        price="80",
        trade_date=date(2026, 5, 15),
        position_side=portfolio_models.PositionSide.SHORT,
    )
    _seed_price(db_session, symbol=sym, d=date(2026, 5, 14), close="100")
    _seed_price(db_session, symbol=sym, d=date(2026, 5, 15), close="80")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, date(2026, 5, 14), date(2026, 5, 15))

    snap = (
        db_session.query(PortfolioSnapshot)
        .filter(PortfolioSnapshot.date == date(2026, 5, 15))
        .one()
    )
    assert snap.total_market_value == Decimal("0")
    assert snap.total_realized_pnl == _realized_total(db_session)


def test_mixed_long_short_same_symbol_same_day(db_session):
    sym = "2330"
    d = date(2026, 5, 14)
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=100,
        price="10",
        trade_date=d,
        hour=9,
    )
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.SELL,
        qty=40,
        price="15",
        trade_date=d,
        hour=10,
    )
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.SELL,
        qty=50,
        price="20",
        trade_date=d,
        position_side=portfolio_models.PositionSide.SHORT,
        hour=11,
    )
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=50,
        price="18",
        trade_date=d,
        position_side=portfolio_models.PositionSide.SHORT,
        hour=12,
    )
    _seed_price(db_session, symbol=sym, d=d, close="16")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, d, d)

    snap = db_session.query(PortfolioSnapshot).one()
    # 60*16 = 960 less TW sell costs (min_fee 1 + tax 0 = 1) = 959
    assert snap.total_market_value == Decimal("959")
    assert snap.total_cost == Decimal("600")
    assert snap.total_realized_pnl == _realized_total(db_session)


def test_day_trade_pair_applies_taiwan_tax_rule(db_session):
    sym = "3034"
    d = date(2026, 5, 14)
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.SELL,
        qty=100,
        price="100",
        trade_date=d,
        tax="15",
        position_side=portfolio_models.PositionSide.SHORT,
        is_day_trade=True,
        hour=9,
    )
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=100,
        price="90",
        trade_date=d,
        position_side=portfolio_models.PositionSide.SHORT,
        is_day_trade=True,
        hour=10,
    )
    _seed_price(db_session, symbol=sym, d=d, close="95")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, d, d)

    snap = db_session.query(PortfolioSnapshot).one()
    assert snap.total_realized_pnl == _realized_total(db_session)


def test_oversell_realized_matches_engine_no_silent_drop(db_session):
    sym = "0050"
    d = date(2026, 5, 14)
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=100,
        price="10",
        trade_date=d,
        hour=9,
    )
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.SELL,
        qty=150,
        price="20",
        trade_date=d,
        fee="15",
        hour=10,
    )
    _seed_price(db_session, symbol=sym, d=d, close="20")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, d, d)

    snap = db_session.query(PortfolioSnapshot).one()
    assert snap.total_market_value == Decimal("0")
    assert snap.total_cost == Decimal("0")
    assert snap.total_realized_pnl == _realized_total(db_session)


def test_replay_idempotent_same_range_same_rows(db_session):
    sym = "2330"
    d = date(2026, 5, 14)
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=d,
    )
    _seed_price(db_session, symbol=sym, d=d, close="600")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, d, d)
    first = [
        (
            row.date,
            row.total_market_value,
            row.total_cost,
            row.total_unrealized_pnl,
            row.total_dividends,
            row.total_realized_pnl,
            row.portfolio_xirr,
        )
        for row in db_session.query(PortfolioSnapshot).order_by(PortfolioSnapshot.date)
    ]

    nbs.replay_snapshots_range(db_session, d, d)
    second = [
        (
            row.date,
            row.total_market_value,
            row.total_cost,
            row.total_unrealized_pnl,
            row.total_dividends,
            row.total_realized_pnl,
            row.portfolio_xirr,
        )
        for row in db_session.query(PortfolioSnapshot).order_by(PortfolioSnapshot.date)
    ]

    assert second == first


def test_replay_dry_run_prints_diff_without_writing(db_session, capsys):
    sym = "2330"
    d = date(2026, 5, 14)
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=100,
        price="10",
        trade_date=d,
        hour=9,
    )
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.SELL,
        qty=100,
        price="12",
        trade_date=d,
        hour=10,
    )
    _seed_price(db_session, symbol=sym, d=d, close="12")
    db_session.add(
        PortfolioSnapshot(
            date=d,
            total_market_value=Decimal("0"),
            total_cost=Decimal("0"),
            total_unrealized_pnl=Decimal("0"),
            total_dividends=Decimal("0"),
            total_realized_pnl=Decimal("0"),
            portfolio_xirr=None,
        )
    )
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, d, d, dry_run=True)

    out = capsys.readouterr().out
    assert f"{d} old=0.0000 new=200.00 delta=200.0000" in out
    assert result.snapshots_written == 0
    snap = db_session.get(PortfolioSnapshot, d)
    assert snap.total_realized_pnl == Decimal("0")


def test_replay_forward_fills_held_weekend(db_session: Any) -> None:
    sym = "2330"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=date(2024, 9, 13),  # Fri
    )
    _seed_price(db_session, symbol=sym, d=date(2024, 9, 13), close="510")
    _seed_price(db_session, symbol=sym, d=date(2024, 9, 16), close="520")
    db_session.commit()

    result = nbs.replay_snapshots_range(
        db_session, date(2024, 9, 13), date(2024, 9, 16)
    )

    assert result.snapshots_written == 4
    snaps = {s.date: s for s in db_session.query(PortfolioSnapshot).all()}
    assert set(snaps) == {
        date(2024, 9, 13),
        date(2024, 9, 14),
        date(2024, 9, 15),
        date(2024, 9, 16),
    }
    assert snaps[date(2024, 9, 14)].total_market_value == Decimal("5093")
    assert snaps[date(2024, 9, 15)].total_market_value == Decimal("5093")
    assert snaps[date(2024, 9, 14)].total_cost == Decimal("5000")
    assert snaps[date(2024, 9, 15)].total_cost == Decimal("5000")


def test_replay_forward_fills_lny_cluster(db_session: Any) -> None:
    sym = "2330"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=date(2023, 1, 17),
    )
    _seed_price(db_session, symbol=sym, d=date(2023, 1, 17), close="510")
    _seed_price(db_session, symbol=sym, d=date(2023, 1, 30), close="520")
    db_session.commit()

    result = nbs.replay_snapshots_range(
        db_session, date(2023, 1, 17), date(2023, 1, 30)
    )

    snaps = {s.date: s for s in db_session.query(PortfolioSnapshot).all()}
    assert result.snapshots_written == 14
    assert set(snaps) == {
        date(2023, 1, day) for day in range(17, 31)
    }
    for day in range(18, 30):
        assert snaps[date(2023, 1, day)].total_market_value == Decimal("5093")
        assert snaps[date(2023, 1, day)].total_cost == Decimal("5000")


def test_replay_does_not_forward_fill_after_closing_sell(db_session: Any) -> None:
    sym = "2330"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=date(2024, 9, 12),
    )
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.SELL,
        qty=10,
        price="510",
        trade_date=date(2024, 9, 13),
    )
    _seed_price(db_session, symbol=sym, d=date(2024, 9, 12), close="500")
    _seed_price(db_session, symbol=sym, d=date(2024, 9, 13), close="510")
    _seed_price(db_session, symbol=sym, d=date(2024, 9, 16), close="520")
    db_session.commit()

    nbs.replay_snapshots_range(
        db_session,
        date(2024, 9, 13),
        date(2024, 9, 16),
        active_dates={date(2024, 9, 13)},
    )

    assert {s.date for s in db_session.query(PortfolioSnapshot).all()} == {
        date(2024, 9, 13)
    }


def test_replay_seeds_forward_fill_from_prior_snapshot(db_session: Any) -> None:
    sym = "2330"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=date(2023, 1, 17),
    )
    db_session.add(
        PortfolioSnapshot(
            date=date(2023, 1, 17),
            total_market_value=Decimal("5100"),
            total_cost=Decimal("5000"),
            total_unrealized_pnl=Decimal("100"),
            total_dividends=Decimal("0"),
            total_realized_pnl=Decimal("0"),
            portfolio_xirr=None,
        )
    )
    db_session.commit()

    result = nbs.replay_snapshots_range(
        db_session, date(2023, 1, 21), date(2023, 1, 25)
    )

    snaps = {s.date: s for s in db_session.query(PortfolioSnapshot).all()}
    assert result.snapshots_written == 5
    for day in range(21, 26):
        assert snaps[date(2023, 1, day)].total_market_value == Decimal("5100")
        assert snaps[date(2023, 1, day)].total_cost == Decimal("5000")


def test_replay_forward_fill_advances_saturday_dividend(db_session: Any) -> None:
    sym = "2330"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=date(2024, 9, 13),
    )
    _seed_dividend(db_session, symbol=sym, amount="100", ex_date=date(2024, 9, 14))
    _seed_price(db_session, symbol=sym, d=date(2024, 9, 13), close="510")
    db_session.commit()

    nbs.replay_snapshots_range(
        db_session, date(2024, 9, 13), date(2024, 9, 14)
    )

    snaps = {s.date: s for s in db_session.query(PortfolioSnapshot).all()}
    assert snaps[date(2024, 9, 13)].total_dividends == Decimal("0")
    assert snaps[date(2024, 9, 14)].total_dividends == Decimal("100")
    assert snaps[date(2024, 9, 14)].portfolio_xirr == _calculate_xirr(
        [
            (date(2024, 9, 13), Decimal("-5000")),
            (date(2024, 9, 14), Decimal("100")),
            (date(2024, 9, 14), Decimal("5093")),
        ]
    )


def test_replay_values_a_day_without_the_held_symbols_row_at_its_last_close(
    db_session: Any,
) -> None:
    """A trading day where the held symbol's own row is missing is valued
    at the symbol's last close (#604): the day gets its row, a stale
    ``mv=0 cost>0`` row on it is overwritten, and the next days are not
    affected. Before #604 such a day was skipped as a data gap; that still
    holds when no held symbol can be valued at all, see
    ``test_every_held_symbol_unpriced_is_still_a_data_gap_day``.
    """
    sym = "2330"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=date(2024, 9, 11),  # Wed
    )
    _seed_price(db_session, symbol=sym, d=date(2024, 9, 11), close="510")
    _seed_price(db_session, symbol=sym, d=date(2024, 9, 13), close="520")
    # 2024-09-12 (Thu) — price_history has SOMEONE else's row so it
    # passes the `trading_dates` membership check, but no row for 2330.
    _seed_price(db_session, symbol="0050", d=date(2024, 9, 12), close="170")
    # Pre-seed a stale `MV=0 cost>0` row on that day.
    db_session.add(
        PortfolioSnapshot(
            date=date(2024, 9, 12),
            total_market_value=Decimal("0"),
            total_cost=Decimal("5000"),
            total_unrealized_pnl=Decimal("-5000"),
            total_dividends=Decimal("0"),
            total_realized_pnl=Decimal("0"),
            portfolio_xirr=None,
        )
    )
    db_session.commit()

    result = nbs.replay_snapshots_range(
        db_session, date(2024, 9, 11), date(2024, 9, 13)
    )

    snaps = {s.date: s for s in db_session.query(PortfolioSnapshot).all()}
    assert snaps[date(2024, 9, 11)].total_market_value == Decimal("5093")
    assert snaps[date(2024, 9, 12)].total_market_value == Decimal("5093")
    assert snaps[date(2024, 9, 12)].total_cost == Decimal("5000")
    assert snaps[date(2024, 9, 13)].total_market_value == Decimal("5193")
    # The stale row was rewritten, not deleted.
    assert result.stale_rows_deleted == 0
    assert [(c.symbol, c.from_date, c.to_date) for c in result.carried_prices] == [
        (sym, date(2024, 9, 12), date(2024, 9, 12))
    ]


def test_replay_deletes_stale_zero_mv_positive_cost_row_on_skipped_date(
    db_session: Any,
) -> None:
    db_session.add(
        PortfolioSnapshot(
            date=date(2023, 1, 23),
            total_market_value=Decimal("0"),
            total_cost=Decimal("437912.6150"),
            total_unrealized_pnl=Decimal("-437912.6150"),
            total_dividends=Decimal("0"),
            total_realized_pnl=Decimal("0"),
            portfolio_xirr=None,
        )
    )
    db_session.commit()

    result = nbs.replay_snapshots_range(
        db_session, date(2023, 1, 23), date(2023, 1, 23)
    )

    assert result.stale_rows_deleted == 1
    assert db_session.query(PortfolioSnapshot).count() == 0


def test_replay_preserves_legit_zero_holding_row_on_skipped_date(
    db_session: Any,
) -> None:
    db_session.add(
        PortfolioSnapshot(
            date=date(2024, 5, 1),
            total_market_value=Decimal("0"),
            total_cost=Decimal("0"),
            total_unrealized_pnl=Decimal("0"),
            total_dividends=Decimal("0"),
            total_realized_pnl=Decimal("0"),
            portfolio_xirr=None,
        )
    )
    db_session.commit()

    result = nbs.replay_snapshots_range(
        db_session, date(2024, 5, 1), date(2024, 5, 1)
    )

    assert result.stale_rows_deleted == 0
    assert db_session.query(PortfolioSnapshot).count() == 1


def test_replay_bulk_deletes_stale_candidates_once(db_session: Any) -> None:
    start = date(2024, 1, 1)
    for offset in range(50):
        d = start.fromordinal(start.toordinal() + offset)
        db_session.add(
            PortfolioSnapshot(
                date=d,
                total_market_value=Decimal("0"),
                total_cost=Decimal("1"),
                total_unrealized_pnl=Decimal("-1"),
                total_dividends=Decimal("0"),
                total_realized_pnl=Decimal("0"),
                portfolio_xirr=None,
            )
        )
    db_session.commit()

    delete_statements: list[str] = []

    def _capture_delete(
        _conn: Any,
        _cursor: Any,
        statement: str,
        _params: Any,
        _context: Any,
        _executemany: Any,
    ) -> None:
        if statement.lstrip().upper().startswith("DELETE FROM PORTFOLIO_SNAPSHOT"):
            delete_statements.append(statement)

    event.listen(db_session.bind, "before_cursor_execute", _capture_delete)
    try:
        result = nbs.replay_snapshots_range(
            db_session, start, start.fromordinal(start.toordinal() + 49)
        )
    finally:
        event.remove(db_session.bind, "before_cursor_execute", _capture_delete)

    assert result.stale_rows_deleted == 50
    assert len(delete_statements) == 1


def test_replay_xirr_null_on_backfilled_rows(db_session):
    sym = "2330"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=date(2026, 5, 14),
    )
    _seed_price(db_session, symbol=sym, d=date(2026, 5, 14), close="500")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, date(2026, 5, 14), date(2026, 5, 14))
    snap = db_session.query(PortfolioSnapshot).one()
    assert snap.portfolio_xirr is None


def test_replay_per_date_failure_preserves_earlier_snapshots(db_session, monkeypatch):
    """A failure on one date must rollback only that date's SAVEPOINT,
    not wipe previously persisted snapshots in the same run."""
    sym = "2330"
    _seed_tx(
        db_session,
        symbol=sym,
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="500",
        trade_date=date(2026, 5, 14),
    )
    _seed_price(db_session, symbol=sym, d=date(2026, 5, 14), close="500")
    _seed_price(db_session, symbol=sym, d=date(2026, 5, 15), close="510")
    db_session.commit()

    real_merge = db_session.merge

    def flaky_merge(obj, *args, **kwargs):
        if getattr(obj, "date", None) == date(2026, 5, 15):
            raise RuntimeError("boom on 5/15")
        return real_merge(obj, *args, **kwargs)

    monkeypatch.setattr(db_session, "merge", flaky_merge)

    result = nbs.replay_snapshots_range(
        db_session, date(2026, 5, 14), date(2026, 5, 15)
    )

    assert result.snapshots_written == 1
    assert len(result.errors) == 1
    assert result.errors[0].date == date(2026, 5, 15)

    snaps = {s.date for s in db_session.query(PortfolioSnapshot).all()}
    assert date(2026, 5, 14) in snaps  # earlier date survived the later failure
    assert date(2026, 5, 15) not in snaps


# ---------- run_backfill dispatcher ----------


def test_run_backfill_rejects_unknown_phase(db_session):
    with pytest.raises(ValueError):
        nbs.run_backfill(db_session, date(2026, 5, 14), date(2026, 5, 14), phase="weird")


def test_run_backfill_snapshots_only_does_not_fetch(db_session, monkeypatch):
    called = {"n": 0}

    def _no(_d):
        called["n"] += 1
        return []

    monkeypatch.setattr(nbs.market_data_service, "fetch_twse_date", _no)
    monkeypatch.setattr(nbs.market_data_service, "fetch_tpex_date", _no)
    nbs.run_backfill(
        db_session, date(2026, 5, 14), date(2026, 5, 14), phase="snapshots"
    )
    assert called["n"] == 0


def test_run_backfill_aggregates_stale_rows_deleted(
    db_session: Any, monkeypatch: Any
) -> None:
    monkeypatch.setattr(
        nbs,
        "replay_snapshots_range",
        lambda *_args, **_kwargs: nbs.SnapshotReplayResult(stale_rows_deleted=3),
    )

    result = nbs.run_backfill(
        db_session, date(2026, 5, 14), date(2026, 5, 14), phase="snapshots"
    )

    assert result.stale_rows_deleted == 3


# ---------- Router smoke ----------


def test_endpoint_rejects_inverted_range(client):
    res = client.post(
        "/api/portfolio/history/backfill-networth",
        json={"from": "2026-05-15", "to": "2026-05-14", "phase": "snapshots"},
    )
    assert res.status_code == 400


def test_endpoint_runs_snapshots_phase(client, db_session, monkeypatch):
    # Avoid hitting the network in phase=snapshots
    monkeypatch.setattr(nbs.market_data_service, "fetch_twse_date", lambda d: [])
    monkeypatch.setattr(nbs.market_data_service, "fetch_tpex_date", lambda d: [])
    # Seed a price row and a cash transaction so the date has real
    # activity. Without holdings, dividends, realized PnL, OR cash
    # activity the new gate (PR #24) intentionally skips writing an
    # all-zero row.
    _seed_price(db_session, symbol="ANY", d=date(2026, 5, 14), close="1")
    account = _seed_cash_account(db_session)
    _seed_cash_tx(
        db_session,
        account_id=account.id,
        txn_date=date(2026, 5, 14),
        amount="1000",
    )
    db_session.commit()
    res = client.post(
        "/api/portfolio/history/backfill-networth",
        json={"from": "2026-05-14", "to": "2026-05-14", "phase": "snapshots"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["phase"] == "snapshots"
    assert body["snapshots_written"] == 1
