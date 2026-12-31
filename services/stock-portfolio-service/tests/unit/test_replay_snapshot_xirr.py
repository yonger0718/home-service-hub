"""Tests for long_trade_flows and snapshot-replay portfolio_xirr (#615).

Every ticker, amount, date and identifier here is invented.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import portfolio as portfolio_models
from app.models.broker_account import BrokerAccount, BrokerEnum
from app.models.cash_transaction import CashTransaction, CashTxnSource, CashTxnType
from app.models.fx_rate import FXRate
from app.models.portfolio_snapshot import PortfolioSnapshot
from app.models.price_history import PriceHistory
from app.models.sinopac_futures_statement import DAY_AMOUNTS, FuturesStatementDay
from app.services import networth_backfill_service as nbs
from app.services import portfolio_service
from app.services import portfolio_snapshot_service
from app.services import post_import_orchestrator
from app.services.portfolio_service import _calculate_xirr, long_trade_flows


def _tx_row(
    *,
    symbol: str = "ZZA",
    market: str = "TW",
    side: portfolio_models.TransactionType,
    qty: str,
    price: str,
    trade_date: date,
    fee: str = "0",
    tax: str = "0",
    currency: str = "TWD",
    fx_rate_to_twd: str | None = None,
    position_side: portfolio_models.PositionSide | str = portfolio_models.PositionSide.LONG,
) -> SimpleNamespace:
    return SimpleNamespace(
        symbol=symbol,
        market=market,
        type=side,
        position_side=position_side,
        quantity=Decimal(qty),
        price=Decimal(price),
        currency=currency,
        fx_rate_to_twd=Decimal(fx_rate_to_twd) if fx_rate_to_twd is not None else None,
        trade_date=datetime(
            trade_date.year, trade_date.month, trade_date.day, tzinfo=timezone.utc
        ),
        fee=Decimal(fee),
        tax=Decimal(tax),
    )


def _seed_tx(
    db,
    *,
    symbol: str,
    side: portfolio_models.TransactionType,
    qty: int | str,
    price: str,
    trade_date: date,
    fee: str = "0",
    tax: str = "0",
    position_side: portfolio_models.PositionSide = portfolio_models.PositionSide.LONG,
    market: str = "TW",
    currency: str = "TWD",
    fx_rate_to_twd: str | None = "1",
):
    tx = portfolio_models.Transaction(
        symbol=symbol,
        market=market,
        name=symbol,
        type=side,
        position_side=position_side,
        quantity=Decimal(str(qty)),
        price=Decimal(price),
        currency=currency,
        fx_rate_to_twd=(
            Decimal(fx_rate_to_twd) if fx_rate_to_twd is not None else None
        ),
        trade_date=datetime(
            trade_date.year, trade_date.month, trade_date.day, tzinfo=timezone.utc
        ),
        fee=Decimal(fee),
        tax=Decimal(tax),
    )
    db.add(tx)
    db.flush()
    return tx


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
    opening_balance: str = "0",
):
    account = BrokerAccount(
        broker=BrokerEnum.OTHER,
        nickname=f"0000-cash-{currency}",
        currency=currency,
        opening_balance=Decimal(opening_balance),
        opening_date=opening_date,
        is_active=True,
    )
    db.add(account)
    db.flush()
    return account


def _seed_confirmed_tw_dividend(
    db,
    *,
    symbol: str,
    amount: str,
    ex_date: date,
    receipt_date: date,
    account_id: int,
):
    div = portfolio_models.Dividend(
        symbol=symbol,
        market="TW",
        amount=Decimal(amount),
        currency="TWD",
        fx_rate_to_twd=Decimal("1"),
        ex_dividend_date=datetime.combine(
            ex_date, datetime.min.time(), tzinfo=timezone.utc
        ),
        receipt_status="confirmed",
        receipt_date=receipt_date,
        receipt_account_id=account_id,
        receipt_confirmed_at=datetime.combine(
            receipt_date, datetime.min.time(), tzinfo=timezone.utc
        ),
        fee=Decimal("0"),
        tax=Decimal("0"),
        stock_dividend_shares=0,
        source="test",
    )
    db.add(div)
    db.flush()
    return div


def _seed_snapshot(
    db,
    d: date,
    *,
    mv: str,
    cost: str,
    xirr: str | None = None,
    cash: str = "0",
    futures: str = "0",
):
    db.add(
        PortfolioSnapshot(
            date=d,
            total_market_value=Decimal(mv),
            total_cost=Decimal(cost),
            total_unrealized_pnl=Decimal(mv) - Decimal(cost),
            total_dividends=Decimal("0"),
            total_realized_pnl=Decimal("0"),
            total_cash_twd=Decimal(cash),
            futures_equity_twd=Decimal(futures),
            portfolio_xirr=Decimal(xirr) if xirr is not None else None,
        )
    )
    db.flush()


def _seed_futures_day(db, d: date, total: str):
    row = FuturesStatementDay(
        statement_date=d,
        accepted_sha256="0000" + "a" * 60,
        accepted_at=datetime(2025, 6, 1, tzinfo=timezone.utc),
        open_positions=0,
        **{k: Decimal("0") for k in DAY_AMOUNTS},
    )
    row.total_equity = Decimal(total)
    row.balance = Decimal(total)
    db.add(row)
    db.flush()


# ---------- long_trade_flows ----------


def test_long_trade_flows_buy_and_partial_sell_include_fee_and_tax():
    rows = [
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.BUY,
            qty="10",
            price="100",
            fee="20",
            tax="5",
            trade_date=date(2025, 1, 10),
        ),
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.SELL,
            qty="4",
            price="120",
            fee="10",
            tax="15",
            trade_date=date(2025, 2, 10),
        ),
    ]

    assert long_trade_flows(rows) == [
        (("ZZA", "TW"), date(2025, 1, 10), Decimal("-1025")),
        (("ZZA", "TW"), date(2025, 2, 10), Decimal("455")),
    ]


def test_long_trade_flows_skips_short_rows_without_changing_long_qty():
    rows = [
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.SELL,
            qty="10",
            price="100",
            trade_date=date(2025, 1, 10),
            position_side=portfolio_models.PositionSide.SHORT,
        ),
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.BUY,
            qty="10",
            price="90",
            trade_date=date(2025, 1, 12),
            position_side="SHORT",
        ),
        # No long quantity was ever opened, so this LONG SELL emits nothing.
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.SELL,
            qty="5",
            price="95",
            trade_date=date(2025, 1, 15),
        ),
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.BUY,
            qty="5",
            price="100",
            trade_date=date(2025, 1, 20),
        ),
    ]

    assert long_trade_flows(rows) == [
        (("ZZA", "TW"), date(2025, 1, 20), Decimal("-500")),
    ]


def test_long_trade_flows_sell_without_holdings_emits_nothing_and_leaves_qty_unchanged():
    rows = [
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.SELL,
            qty="10",
            price="100",
            trade_date=date(2025, 1, 5),
        ),
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.BUY,
            qty="5",
            price="100",
            trade_date=date(2025, 1, 10),
        ),
        # Running qty is 5 (not -5), so this SELL is counted.
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.SELL,
            qty="5",
            price="110",
            trade_date=date(2025, 1, 20),
        ),
        # Running qty is now 0, so a second SELL emits nothing.
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.SELL,
            qty="1",
            price="115",
            trade_date=date(2025, 1, 21),
        ),
    ]

    assert long_trade_flows(rows) == [
        (("ZZA", "TW"), date(2025, 1, 10), Decimal("-500")),
        (("ZZA", "TW"), date(2025, 1, 20), Decimal("550")),
    ]


def test_long_trade_flows_oversell_subtracts_full_qty():
    rows = [
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.BUY,
            qty="5",
            price="100",
            trade_date=date(2025, 1, 10),
        ),
        # Running qty is 5 > 0: emits full 8-share SELL and drops running qty to -3.
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.SELL,
            qty="8",
            price="110",
            trade_date=date(2025, 1, 15),
        ),
        # Running qty is -3 <= 0: emits nothing.
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.SELL,
            qty="1",
            price="120",
            trade_date=date(2025, 1, 16),
        ),
        # BUY of 2 brings running qty to -1 (still <= 0).
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.BUY,
            qty="2",
            price="100",
            trade_date=date(2025, 1, 20),
        ),
        # Still <= 0, so this SELL emits nothing.
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.SELL,
            qty="1",
            price="120",
            trade_date=date(2025, 1, 21),
        ),
        # BUY of 2 brings running qty to +1 > 0.
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.BUY,
            qty="2",
            price="100",
            trade_date=date(2025, 1, 25),
        ),
        _tx_row(
            symbol="ZZA",
            side=portfolio_models.TransactionType.SELL,
            qty="1",
            price="130",
            trade_date=date(2025, 1, 26),
        ),
    ]

    assert long_trade_flows(rows) == [
        (("ZZA", "TW"), date(2025, 1, 10), Decimal("-500")),
        (("ZZA", "TW"), date(2025, 1, 15), Decimal("880")),
        (("ZZA", "TW"), date(2025, 1, 20), Decimal("-200")),
        (("ZZA", "TW"), date(2025, 1, 25), Decimal("-200")),
        (("ZZA", "TW"), date(2025, 1, 26), Decimal("130")),
    ]


def test_long_trade_flows_converts_foreign_amounts_and_isolates_keys():
    rows = [
        _tx_row(
            symbol="ZZB",
            market="US",
            side=portfolio_models.TransactionType.BUY,
            qty="2",
            price="50",
            fee="1",
            tax="0.5",
            currency="USD",
            fx_rate_to_twd="30",
            trade_date=date(2025, 3, 1),
        ),
        # Same symbol in a different market has its own running quantity (0), so SELL is ignored.
        _tx_row(
            symbol="ZZB",
            market="TW",
            side=portfolio_models.TransactionType.SELL,
            qty="1",
            price="100",
            trade_date=date(2025, 3, 2),
        ),
        _tx_row(
            symbol="ZZB",
            market="US",
            side=portfolio_models.TransactionType.SELL,
            qty="1",
            price="60",
            fee="1",
            tax="0",
            currency="USD",
            fx_rate_to_twd="31",
            trade_date=date(2025, 3, 10),
        ),
    ]

    assert long_trade_flows(rows) == [
        (("ZZB", "US"), date(2025, 3, 1), Decimal("-3045.0")),
        (("ZZB", "US"), date(2025, 3, 10), Decimal("1829")),
    ]


# ---------- replay_snapshots_range: portfolio_xirr ----------


def test_replay_stores_known_one_year_ten_percent_xirr(db_session):
    buy_day = date(2025, 1, 6)  # Monday
    val_day = date(2026, 1, 6)  # Tuesday, exactly 365 days later
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=buy_day,
    )
    _seed_price(db_session, symbol="ZZA", d=val_day, close="110")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, val_day, val_day)

    snap = db_session.get(PortfolioSnapshot, val_day)
    assert snap is not None
    # Gross 10*110 = 1100; TW sell costs = min_fee(1) + floor(1.1)=1 -> net 1098.
    # 365 days later: (1098/1000) - 1 = 0.098000.
    assert snap.total_market_value == Decimal("1098")
    assert snap.portfolio_xirr == Decimal("0.098000")


def test_replay_xirr_matches_calculate_xirr_for_mixed_ledger(db_session):
    val_day = date(2025, 6, 9)  # Monday
    acct = _seed_cash_account(db_session, currency="TWD", opening_date=date(2025, 1, 1))

    # SELL with nothing held: contributes no flow.
    _seed_tx(
        db_session,
        symbol="ZZC",
        side=portfolio_models.TransactionType.SELL,
        qty=5,
        price="80",
        trade_date=date(2025, 1, 6),
    )
    # Long BUY with fee: -2020.
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=20,
        price="100",
        fee="20",
        tax="0",
        trade_date=date(2025, 1, 6),
    )
    # SHORT pair: contributes no flow.
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.SELL,
        qty=10,
        price="110",
        fee="10",
        tax="3",
        position_side=portfolio_models.PositionSide.SHORT,
        trade_date=date(2025, 2, 3),
    )
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="105",
        fee="10",
        tax="0",
        position_side=portfolio_models.PositionSide.SHORT,
        trade_date=date(2025, 2, 5),
    )
    # Partial long SELL with fee and tax: 5 * 120 - 10 - 18 = +572.
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.SELL,
        qty=5,
        price="120",
        fee="10",
        tax="18",
        trade_date=date(2025, 3, 3),
    )
    # Confirmed Taiwan dividend counted on receipt_date: +150.
    _seed_confirmed_tw_dividend(
        db_session,
        symbol="ZZA",
        amount="150",
        ex_date=date(2025, 3, 20),
        receipt_date=date(2025, 4, 7),
        account_id=acct.id,
    )
    # Foreign BUY with fee and FX rate: -((4 * 50 + 2) * 30) = -6060.
    _seed_tx(
        db_session,
        symbol="ZZB",
        market="US",
        side=portfolio_models.TransactionType.BUY,
        qty=4,
        price="50",
        fee="2",
        tax="0",
        currency="USD",
        fx_rate_to_twd="30",
        trade_date=date(2025, 5, 5),
    )
    # Prices on val_day: ZZA 15 * 130 = 1950 less TW sell costs 2 = 1948; ZZB 4 * 60 * 31 = 7440; total = 9388.
    _seed_price(db_session, symbol="ZZA", d=val_day, close="130")
    _seed_price(
        db_session,
        symbol="ZZB",
        market="US",
        d=val_day,
        close="60",
        currency="USD",
        source="YFINANCE",
    )
    _seed_fx(db_session, currency="USD", d=val_day, rate="31")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, val_day, val_day)

    snap = db_session.get(PortfolioSnapshot, val_day)
    expected = _calculate_xirr(
        [
            (date(2025, 1, 6), Decimal("-2020")),
            (date(2025, 3, 3), Decimal("572")),
            (date(2025, 4, 7), Decimal("150")),
            (date(2025, 5, 5), Decimal("-6060")),
            (val_day, Decimal("9388")),
        ]
    )
    assert snap is not None
    assert snap.total_market_value == Decimal("9388")
    assert expected is not None
    assert snap.portfolio_xirr == expected


def test_replay_xirr_matches_summary_when_sell_costs_zero_and_quote_equals_close(
    db_session, monkeypatch
):
    today = date(2025, 6, 9)  # Monday

    class _FrozenDate(date):
        @classmethod
        def today(cls) -> date:
            return today

    acct = _seed_cash_account(db_session, currency="TWD", opening_date=date(2025, 1, 1))
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=20,
        price="100",
        fee="20",
        trade_date=date(2025, 1, 6),
    )
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.SELL,
        qty=5,
        price="120",
        fee="10",
        tax="15",
        trade_date=date(2025, 3, 3),
    )
    _seed_confirmed_tw_dividend(
        db_session,
        symbol="ZZA",
        amount="120",
        ex_date=date(2025, 3, 20),
        receipt_date=date(2025, 4, 7),
        account_id=acct.id,
    )
    _seed_tx(
        db_session,
        symbol="ZZB",
        market="US",
        side=portfolio_models.TransactionType.BUY,
        qty=4,
        price="50",
        fee="2",
        currency="USD",
        fx_rate_to_twd="30",
        trade_date=date(2025, 5, 5),
    )
    _seed_price(db_session, symbol="ZZA", d=today, close="130")
    _seed_price(
        db_session,
        symbol="ZZB",
        market="US",
        d=today,
        close="60",
        currency="USD",
        source="YFINANCE",
    )
    _seed_fx(db_session, currency="USD", d=today, rate="31")
    db_session.commit()

    monkeypatch.setattr(portfolio_service, "date_type", _FrozenDate)
    monkeypatch.setattr(
        portfolio_service, "_estimate_sell_costs", lambda _gross: Decimal("0")
    )
    quotes = {
        "ZZA": {
            "current_price": Decimal("130"),
            "yesterday_close": Decimal("130"),
            "date": today,
        }
    }
    with patch.object(portfolio_service, "get_stock_quotes", return_value=quotes):
        summary = portfolio_service.get_portfolio_summary(db_session)

    nbs.replay_snapshots_range(db_session, today, today)
    snap = db_session.get(PortfolioSnapshot, today)

    assert summary.portfolio_xirr is not None
    assert snap is not None
    assert snap.portfolio_xirr == summary.portfolio_xirr


def test_replay_overwrites_seeded_xirr_in_range_and_leaves_outside_untouched(db_session):
    in_range = date(2025, 6, 9)  # Monday
    outside = date(2025, 6, 10)  # Tuesday
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=date(2025, 1, 6),
    )
    _seed_price(db_session, symbol="ZZA", d=in_range, close="120")
    _seed_price(db_session, symbol="ZZA", d=outside, close="125")
    _seed_snapshot(db_session, in_range, mv="1200", cost="1000", xirr="0.999999")
    _seed_snapshot(db_session, outside, mv="1250", cost="1000", xirr="0.777777")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, in_range, in_range)
    db_session.expire_all()

    row_in = db_session.get(PortfolioSnapshot, in_range)
    row_out = db_session.get(PortfolioSnapshot, outside)
    expected = _calculate_xirr(
        [(date(2025, 1, 6), Decimal("-1000")), (in_range, Decimal("1198"))]
    )
    assert row_in is not None and expected is not None
    assert row_in.portfolio_xirr == expected
    assert row_in.portfolio_xirr != Decimal("0.999999")
    assert row_out is not None
    assert row_out.portfolio_xirr == Decimal("0.777777")


def test_replay_xirr_null_for_cash_only_row_and_keeps_cash_only_shape(db_session):
    day = date(2025, 6, 9)  # Monday
    acct = _seed_cash_account(db_session, currency="TWD", opening_date=date(2025, 1, 1))
    db_session.add(
        CashTransaction(
            account_id=acct.id,
            txn_date=day,
            type=CashTxnType.DEPOSIT,
            amount=Decimal("5000"),
            currency="TWD",
            source=CashTxnSource.MANUAL,
            import_fingerprint="0000-cash-only-deposit",
        )
    )
    _seed_price(db_session, symbol="ZZC", d=day, close="50")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, day, day)

    snap = db_session.get(PortfolioSnapshot, day)
    assert snap is not None
    assert snap.total_market_value == Decimal("0")
    assert snap.total_cash_twd == Decimal("5000")
    assert snap.portfolio_xirr is None
    assert portfolio_snapshot_service._is_cash_only_row(snap)


def test_replay_xirr_null_when_market_value_zero_after_full_exit(db_session):
    exit_day = date(2025, 6, 9)  # Monday
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=date(2025, 1, 6),
    )
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.SELL,
        qty=10,
        price="120",
        trade_date=exit_day,
    )
    _seed_price(db_session, symbol="ZZA", d=exit_day, close="120")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, exit_day, exit_day)

    snap = db_session.get(PortfolioSnapshot, exit_day)
    assert snap is not None
    assert snap.total_market_value == Decimal("0")
    assert snap.portfolio_xirr is None


def test_replay_xirr_null_when_any_held_symbol_has_no_close(db_session):
    val_day = date(2025, 6, 9)  # Monday
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=date(2025, 1, 6),
    )
    _seed_tx(
        db_session,
        symbol="ZZB",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="50",
        trade_date=date(2025, 1, 6),
    )
    _seed_price(db_session, symbol="ZZA", d=val_day, close="120")
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, val_day, val_day)

    snap = db_session.get(PortfolioSnapshot, val_day)
    assert snap is not None
    assert snap.total_market_value == Decimal("1198")
    assert snap.portfolio_xirr is None
    assert [u.symbol for u in result.unpriced] == ["ZZB"]


def test_replay_xirr_null_when_foreign_holding_has_no_fx_rate(db_session):
    val_day = date(2025, 6, 9)  # Monday
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=date(2025, 1, 6),
    )
    _seed_tx(
        db_session,
        symbol="ZZB",
        market="US",
        side=portfolio_models.TransactionType.BUY,
        qty=5,
        price="50",
        currency="USD",
        fx_rate_to_twd="30",
        trade_date=date(2025, 1, 6),
    )
    _seed_price(db_session, symbol="ZZA", d=val_day, close="120")
    _seed_price(
        db_session,
        symbol="ZZB",
        market="US",
        d=val_day,
        close="60",
        currency="USD",
        source="YFINANCE",
    )
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, val_day, val_day)

    snap = db_session.get(PortfolioSnapshot, val_day)
    assert snap is not None
    assert snap.total_market_value == Decimal("1198")
    assert snap.portfolio_xirr is None
    assert [m.symbol for m in result.missing_fx] == ["ZZB"]


def test_replay_xirr_null_for_carried_gap_row(db_session):
    prior_day = date(2025, 6, 9)  # Monday
    gap_day = date(2025, 6, 10)  # Tuesday
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=date(2025, 1, 6),
    )
    # Only another symbol has a close on gap_day; ZZA has no close at all, so gap_day is a data gap.
    _seed_price(db_session, symbol="ZZC", d=gap_day, close="50")
    _seed_snapshot(db_session, prior_day, mv="1200", cost="1000", xirr="0.200000")
    _seed_futures_day(db_session, gap_day, "300")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, gap_day, gap_day)

    snap = db_session.get(PortfolioSnapshot, gap_day)
    assert snap is not None
    assert snap.total_market_value == Decimal("1200")
    assert snap.futures_equity_twd == Decimal("300")
    assert snap.portfolio_xirr is None


def test_replay_xirr_null_for_single_date_history(db_session):
    day = date(2025, 6, 9)  # Monday
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=day,
    )
    _seed_price(db_session, symbol="ZZA", d=day, close="110")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, day, day)

    snap = db_session.get(PortfolioSnapshot, day)
    assert snap is not None
    assert snap.portfolio_xirr is None


# ---------- forward fill ----------


def test_replay_forward_fill_saturday_after_complete_friday_stores_xirr(db_session):
    fri = date(2025, 6, 13)
    sat = date(2025, 6, 14)
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=date(2025, 1, 6),
    )
    _seed_price(db_session, symbol="ZZA", d=fri, close="120")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, fri, sat)

    fri_snap = db_session.get(PortfolioSnapshot, fri)
    sat_snap = db_session.get(PortfolioSnapshot, sat)
    assert fri_snap is not None and sat_snap is not None
    assert fri_snap.portfolio_xirr == _calculate_xirr(
        [(date(2025, 1, 6), Decimal("-1000")), (fri, Decimal("1198"))]
    )
    assert sat_snap.portfolio_xirr == _calculate_xirr(
        [(date(2025, 1, 6), Decimal("-1000")), (sat, Decimal("1198"))]
    )


def test_replay_forward_fill_saturday_counts_saturday_dividend(db_session):
    fri = date(2025, 6, 13)
    sat = date(2025, 6, 14)
    acct = _seed_cash_account(db_session, currency="TWD", opening_date=date(2025, 1, 1))
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=date(2025, 1, 6),
    )
    _seed_price(db_session, symbol="ZZA", d=fri, close="120")
    _seed_confirmed_tw_dividend(
        db_session,
        symbol="ZZA",
        amount="50",
        ex_date=date(2025, 6, 2),
        receipt_date=sat,
        account_id=acct.id,
    )
    db_session.commit()

    nbs.replay_snapshots_range(db_session, fri, sat)

    sat_snap = db_session.get(PortfolioSnapshot, sat)
    expected = _calculate_xirr(
        [
            (date(2025, 1, 6), Decimal("-1000")),
            (sat, Decimal("50")),
            (sat, Decimal("1198")),
        ]
    )
    assert sat_snap is not None and expected is not None
    assert sat_snap.portfolio_xirr == expected


def test_replay_forward_fill_saturday_null_after_incomplete_friday(db_session):
    fri = date(2025, 6, 13)
    sat = date(2025, 6, 14)
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=date(2025, 1, 6),
    )
    _seed_tx(
        db_session,
        symbol="ZZB",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="50",
        trade_date=date(2025, 1, 6),
    )
    _seed_price(db_session, symbol="ZZA", d=fri, close="120")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, fri, sat)

    fri_snap = db_session.get(PortfolioSnapshot, fri)
    sat_snap = db_session.get(PortfolioSnapshot, sat)
    assert fri_snap is not None and sat_snap is not None
    assert fri_snap.portfolio_xirr is None
    assert sat_snap.portfolio_xirr is None


def test_replay_forward_fill_saturday_null_when_trade_dated_on_saturday(db_session):
    fri = date(2025, 6, 13)
    sat = date(2025, 6, 14)
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=date(2025, 1, 6),
    )
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=5,
        price="120",
        trade_date=sat,
    )
    _seed_price(db_session, symbol="ZZA", d=fri, close="120")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, fri, sat)

    fri_snap = db_session.get(PortfolioSnapshot, fri)
    sat_snap = db_session.get(PortfolioSnapshot, sat)
    assert fri_snap is not None and sat_snap is not None
    assert fri_snap.portfolio_xirr == _calculate_xirr(
        [(date(2025, 1, 6), Decimal("-1000")), (fri, Decimal("1198"))]
    )
    assert sat_snap.portfolio_xirr is None


def test_replay_range_starting_on_saturday_uses_prior_snapshot_completeness(db_session):
    fri = date(2025, 6, 13)
    sat = date(2025, 6, 14)
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=date(2025, 1, 6),
    )
    _seed_price(db_session, symbol="ZZA", d=fri, close="120")
    _seed_snapshot(db_session, fri, mv="1200", cost="1000")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, sat, sat)

    sat_snap = db_session.get(PortfolioSnapshot, sat)
    assert sat_snap is not None
    assert sat_snap.portfolio_xirr == _calculate_xirr(
        [(date(2025, 1, 6), Decimal("-1000")), (sat, Decimal("1200"))]
    )


def test_replay_range_starting_on_saturday_null_when_prior_day_unpriced_or_trade_on_saturday(
    db_session,
):
    fri = date(2025, 6, 13)
    sat = date(2025, 6, 14)
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=date(2025, 1, 6),
    )
    # ZZB has no price on or before Friday, so prior Friday was incomplete.
    _seed_tx(
        db_session,
        symbol="ZZB",
        side=portfolio_models.TransactionType.BUY,
        qty=5,
        price="50",
        trade_date=date(2025, 1, 6),
    )
    _seed_price(db_session, symbol="ZZA", d=fri, close="120")
    _seed_snapshot(db_session, fri, mv="1200", cost="1250")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, sat, sat)
    sat_snap = db_session.get(PortfolioSnapshot, sat)
    assert sat_snap is not None
    assert sat_snap.portfolio_xirr is None

    # Now price ZZB on Friday (so prior Friday is complete) but add a Saturday trade.
    _seed_price(db_session, symbol="ZZB", d=fri, close="60")
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=2,
        price="120",
        trade_date=sat,
    )
    db_session.commit()

    nbs.replay_snapshots_range(db_session, sat, sat)
    db_session.expire_all()
    sat_snap = db_session.get(PortfolioSnapshot, sat)
    assert sat_snap is not None
    assert sat_snap.portfolio_xirr is None


def test_replay_split_sunday_after_saturday_trade_is_null(db_session):
    buy_day = date(2025, 1, 6)
    fri = date(2025, 6, 13)
    sat = date(2025, 6, 14)
    sun = date(2025, 6, 15)
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=buy_day,
    )
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=5,
        price="120",
        trade_date=sat,
    )
    _seed_price(db_session, symbol="ZZA", d=fri, close="120")
    db_session.commit()

    # Replay Fri-Sat first: Friday valued at 1198 (1200 less TW sell costs 2), Saturday carries 1198 with NULL XIRR.
    nbs.replay_snapshots_range(db_session, fri, sat)
    db_session.expire_all()
    fri_snap = db_session.get(PortfolioSnapshot, fri)
    sat_snap = db_session.get(PortfolioSnapshot, sat)
    assert fri_snap is not None and sat_snap is not None
    assert fri_snap.total_market_value == Decimal("1198")
    assert fri_snap.portfolio_xirr == _calculate_xirr(
        [(buy_day, Decimal("-1000")), (fri, Decimal("1198"))]
    )
    assert sat_snap.total_market_value == Decimal("1198")
    assert sat_snap.portfolio_xirr is None

    # Separate Sunday-only replay must use Friday (the valuation day), not Saturday,
    # so Saturday's BUY still invalidates Sunday's XIRR.
    nbs.replay_snapshots_range(db_session, sun, sun)
    db_session.expire_all()
    sun_snap = db_session.get(PortfolioSnapshot, sun)
    assert sun_snap is not None
    assert sun_snap.total_market_value == Decimal("1198")
    assert sun_snap.portfolio_xirr is None


def test_replay_continuous_friday_to_sunday_with_saturday_trade_matches_split(
    db_session,
):
    buy_day = date(2025, 1, 6)
    fri = date(2025, 6, 13)
    sat = date(2025, 6, 14)
    sun = date(2025, 6, 15)
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=buy_day,
    )
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=5,
        price="120",
        trade_date=sat,
    )
    _seed_price(db_session, symbol="ZZA", d=fri, close="120")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, fri, sun)
    db_session.expire_all()

    fri_snap = db_session.get(PortfolioSnapshot, fri)
    sat_snap = db_session.get(PortfolioSnapshot, sat)
    sun_snap = db_session.get(PortfolioSnapshot, sun)
    assert fri_snap is not None and sat_snap is not None and sun_snap is not None
    assert fri_snap.portfolio_xirr == _calculate_xirr(
        [(buy_day, Decimal("-1000")), (fri, Decimal("1198"))]
    )
    assert sat_snap.portfolio_xirr is None
    assert sun_snap.total_market_value == Decimal("1198")
    assert sun_snap.portfolio_xirr is None


def test_replay_split_sunday_without_saturday_trade_matches_continuous(db_session):
    buy_day = date(2025, 1, 6)
    fri = date(2025, 6, 13)
    sat = date(2025, 6, 14)
    sun = date(2025, 6, 15)
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=buy_day,
    )
    _seed_price(db_session, symbol="ZZA", d=fri, close="120")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, fri, sat)
    nbs.replay_snapshots_range(db_session, sun, sun)
    db_session.expire_all()
    split_sun_snap = db_session.get(PortfolioSnapshot, sun)
    assert split_sun_snap is not None
    split_sun_xirr = split_sun_snap.portfolio_xirr

    expected = _calculate_xirr(
        [(buy_day, Decimal("-1000")), (sun, Decimal("1198"))]
    )
    assert expected is not None
    assert split_sun_xirr == expected

    db_session.query(PortfolioSnapshot).delete()
    db_session.commit()
    nbs.replay_snapshots_range(db_session, fri, sun)
    db_session.expire_all()
    continuous_sun_snap = db_session.get(PortfolioSnapshot, sun)
    assert continuous_sun_snap is not None
    assert continuous_sun_snap.portfolio_xirr == split_sun_xirr


def test_replay_range_seeded_by_prior_snapshot_without_price_history_is_null(
    db_session,
):
    fri = date(2025, 6, 13)
    sat = date(2025, 6, 14)
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=date(2025, 1, 6),
    )
    _seed_snapshot(db_session, fri, mv="1200", cost="1000")
    db_session.commit()

    nbs.replay_snapshots_range(db_session, sat, sat)

    sat_snap = db_session.get(PortfolioSnapshot, sat)
    assert sat_snap is not None
    assert sat_snap.total_market_value == Decimal("1200")
    assert sat_snap.portfolio_xirr is None


# ---------- idempotency, dry run, and today-only orchestrator step ----------


def test_replay_second_run_identical_and_dry_run_writes_nothing(db_session):
    fri = date(2025, 6, 13)
    sat = date(2025, 6, 14)
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=date(2025, 1, 6),
    )
    _seed_price(db_session, symbol="ZZA", d=fri, close="120")
    db_session.commit()

    dry = nbs.replay_snapshots_range(db_session, fri, sat, dry_run=True)
    assert dry.snapshots_written == 0
    assert db_session.query(PortfolioSnapshot).count() == 0

    def _snapshot_rows():
        db_session.expire_all()
        return [
            (
                row.date,
                row.total_market_value,
                row.total_cost,
                row.total_unrealized_pnl,
                row.total_dividends,
                row.total_realized_pnl,
                row.total_cash_twd,
                row.futures_equity_twd,
                row.portfolio_xirr,
            )
            for row in db_session.query(PortfolioSnapshot).order_by(
                PortfolioSnapshot.date
            )
        ]

    nbs.replay_snapshots_range(db_session, fri, sat)
    first = _snapshot_rows()
    assert len(first) == 2
    assert all(row[-1] is not None for row in first)

    nbs.replay_snapshots_range(db_session, fri, sat)
    second = _snapshot_rows()
    assert second == first


def test_step_networth_backfill_today_only_keeps_xirr_on_today_row(
    db_session, monkeypatch
):
    today = date(2025, 6, 13)  # Friday
    _seed_tx(
        db_session,
        symbol="ZZA",
        side=portfolio_models.TransactionType.BUY,
        qty=10,
        price="100",
        trade_date=date(2025, 1, 6),
    )
    # Seed both TWSE and TPEx rows for today so phase="both" skips external fetches.
    _seed_price(db_session, symbol="ZZA", d=today, close="120", source="TWSE")
    _seed_price(db_session, symbol="ZZC", d=today, close="50", source="TPEx")
    _seed_snapshot(db_session, today, mv="1200", cost="1000", xirr="0.555555")
    db_session.commit()

    monkeypatch.setattr(nbs.market_data_service, "fetch_twse_date", lambda _d: [])
    monkeypatch.setattr(nbs.market_data_service, "fetch_tpex_date", lambda _d: [])

    @contextmanager
    def _session_factory():
        yield db_session

    step = post_import_orchestrator._step_networth_backfill(
        _session_factory, today, today
    )
    db_session.expire_all()
    row = db_session.get(PortfolioSnapshot, today)

    expected = _calculate_xirr(
        [(date(2025, 1, 6), Decimal("-1000")), (today, Decimal("1198"))]
    )
    assert step.status == "ok"
    assert row is not None and expected is not None
    assert row.portfolio_xirr == expected


@contextmanager
def _fresh_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    session_local = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    db = session_local()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.mark.parametrize(
    ("d0", "start_day", "prices_by_day", "buy_day_before", "expect_start_xirr_null"),
    [
        # 1. Start day S is a Saturday (2025-06-14); D0 = Thu 2025-06-12, S-1 = Fri, S+2 = Mon.
        pytest.param(
            date(2025, 6, 12),
            date(2025, 6, 14),
            {
                date(2025, 6, 12): ("118", "58", "31"),
                date(2025, 6, 13): ("120", "60", "31"),
                date(2025, 6, 16): ("122", "61", "31.2"),
            },
            False,
            False,
            id="saturday",
        ),
        pytest.param(
            date(2025, 6, 12),
            date(2025, 6, 14),
            {
                date(2025, 6, 12): ("118", "58", "31"),
                date(2025, 6, 13): ("120", "60", "31"),
                date(2025, 6, 16): ("122", "61", "31.2"),
            },
            True,
            False,
            id="saturday_with_prior_day_buy",
        ),
        # 2. Start day S is a Sunday (2025-06-15); D0 = Fri 2025-06-13, S-1 = Sat, S+2 = Tue.
        pytest.param(
            date(2025, 6, 13),
            date(2025, 6, 15),
            {
                date(2025, 6, 13): ("120", "60", "31"),
                date(2025, 6, 16): ("122", "61", "31.2"),
                date(2025, 6, 17): ("124", "62", "31.4"),
            },
            False,
            False,
            id="sunday",
        ),
        pytest.param(
            date(2025, 6, 13),
            date(2025, 6, 15),
            {
                date(2025, 6, 13): ("120", "60", "31"),
                date(2025, 6, 16): ("122", "61", "31.2"),
                date(2025, 6, 17): ("124", "62", "31.4"),
            },
            True,
            True,
            id="sunday_with_prior_day_buy",
        ),
        # 3. Start day S is a weekday when TW is closed but US trades (Wed 2025-06-18);
        #    D0 = Mon 2025-06-16, S-1 = Tue, S+2 = Fri.
        pytest.param(
            date(2025, 6, 16),
            date(2025, 6, 18),
            {
                date(2025, 6, 16): ("118", "58", "31"),
                date(2025, 6, 17): ("120", "60", "31"),
                date(2025, 6, 18): (None, "62", "31.1"),
                date(2025, 6, 19): ("123", "63", "31.2"),
                date(2025, 6, 20): ("125", "64", "31.3"),
            },
            False,
            False,
            id="weekday_tw_closed_us_open",
        ),
        pytest.param(
            date(2025, 6, 16),
            date(2025, 6, 18),
            {
                date(2025, 6, 16): ("118", "58", "31"),
                date(2025, 6, 17): ("120", "60", "31"),
                date(2025, 6, 18): (None, "62", "31.1"),
                date(2025, 6, 19): ("123", "63", "31.2"),
                date(2025, 6, 20): ("125", "64", "31.3"),
            },
            True,
            False,
            id="weekday_tw_closed_us_open_with_prior_day_buy",
        ),
        # 4. Start day S is a weekday when all markets are closed (Mon 2025-06-16);
        #    D0 = Fri 2025-06-13, S-1 = Sun, S+2 = Wed.
        pytest.param(
            date(2025, 6, 13),
            date(2025, 6, 16),
            {
                date(2025, 6, 13): ("120", "60", "31"),
                date(2025, 6, 17): ("122", "61", "31.2"),
                date(2025, 6, 18): ("124", "62", "31.4"),
            },
            False,
            False,
            id="weekday_all_markets_closed",
        ),
        pytest.param(
            date(2025, 6, 13),
            date(2025, 6, 16),
            {
                date(2025, 6, 13): ("120", "60", "31"),
                date(2025, 6, 17): ("122", "61", "31.2"),
                date(2025, 6, 18): ("124", "62", "31.4"),
            },
            True,
            True,
            id="weekday_all_markets_closed_with_prior_day_buy",
        ),
    ],
)
def test_replay_split_matches_continuous_for_four_start_days(
    d0,
    start_day,
    prices_by_day,
    buy_day_before,
    expect_start_xirr_null,
):
    end_day = start_day + timedelta(days=2)
    prior_day = start_day - timedelta(days=1)

    def _seed(db):
        _seed_tx(
            db,
            symbol="ZZA",
            market="TW",
            side=portfolio_models.TransactionType.BUY,
            qty=10,
            price="100",
            currency="TWD",
            fx_rate_to_twd="1",
            trade_date=date(2025, 1, 6),
        )
        _seed_tx(
            db,
            symbol="ZZB",
            market="US",
            side=portfolio_models.TransactionType.BUY,
            qty=4,
            price="50",
            currency="USD",
            fx_rate_to_twd="30",
            trade_date=date(2025, 1, 13),
        )
        if buy_day_before:
            _seed_tx(
                db,
                symbol="ZZA",
                market="TW",
                side=portfolio_models.TransactionType.BUY,
                qty=5,
                price="120",
                currency="TWD",
                fx_rate_to_twd="1",
                trade_date=prior_day,
            )
        for day, (tw_close, us_close, usd_fx) in prices_by_day.items():
            if tw_close is not None:
                _seed_price(
                    db,
                    symbol="ZZA",
                    market="TW",
                    d=day,
                    close=tw_close,
                    currency="TWD",
                    source="TWSE",
                )
            if us_close is not None:
                _seed_price(
                    db,
                    symbol="ZZB",
                    market="US",
                    d=day,
                    close=us_close,
                    currency="USD",
                    source="YFINANCE",
                )
            if usd_fx is not None:
                _seed_fx(db, currency="USD", d=day, rate=usd_fx)
        db.commit()

    def _read_window(db):
        db.expire_all()
        rows = {}
        for offset in range(3):
            day = start_day + timedelta(days=offset)
            snap = db.get(PortfolioSnapshot, day)
            assert snap is not None, f"missing snapshot for {day}"
            rows[day] = (
                snap.portfolio_xirr,
                snap.total_market_value,
                snap.total_cost,
            )
        return rows

    # Run A: continuous replay D0..S+2.
    with _fresh_db() as db_a:
        _seed(db_a)
        nbs.replay_snapshots_range(db_a, d0, end_day)
        continuous = _read_window(db_a)

    # Run B: fresh DB, split replay D0..S-1 then S..S+2.
    with _fresh_db() as db_b:
        _seed(db_b)
        nbs.replay_snapshots_range(db_b, d0, prior_day)
        nbs.replay_snapshots_range(db_b, start_day, end_day)
        split = _read_window(db_b)

    assert (continuous[start_day][0] is None) is expect_start_xirr_null
    for offset in range(3):
        day = start_day + timedelta(days=offset)
        assert split[day] == continuous[day], (
            f"{day}: split={split[day]} != continuous={continuous[day]}"
        )


def test_replay_split_ignores_weekend_price_row_for_formerly_held_symbol():
    buy_day = date(2025, 1, 6)
    exit_day = date(2025, 2, 10)
    fri = date(2025, 6, 13)
    sat = date(2025, 6, 14)
    sun = date(2025, 6, 15)

    def _seed(db):
        _seed_tx(
            db,
            symbol="ZZA",
            market="TW",
            side=portfolio_models.TransactionType.BUY,
            qty=10,
            price="100",
            trade_date=buy_day,
        )
        _seed_tx(
            db,
            symbol="ZZC",
            market="TW",
            side=portfolio_models.TransactionType.BUY,
            qty=5,
            price="50",
            trade_date=buy_day,
        )
        _seed_tx(
            db,
            symbol="ZZC",
            market="TW",
            side=portfolio_models.TransactionType.SELL,
            qty=5,
            price="60",
            trade_date=exit_day,
        )
        _seed_tx(
            db,
            symbol="ZZA",
            market="TW",
            side=portfolio_models.TransactionType.BUY,
            qty=5,
            price="120",
            trade_date=sat,
        )
        _seed_price(db, symbol="ZZA", market="TW", d=fri, close="120")
        # Stray Saturday price row for a formerly held symbol: the continuous
        # loop skips Saturday, so the split seed must skip it too.
        _seed_price(db, symbol="ZZC", market="TW", d=sat, close="65")
        db.commit()

    def _read_weekend(db):
        db.expire_all()
        rows = {}
        for day in (fri, sat, sun):
            snap = db.get(PortfolioSnapshot, day)
            assert snap is not None, f"missing snapshot for {day}"
            rows[day] = (
                snap.portfolio_xirr,
                snap.total_market_value,
                snap.total_cost,
            )
        return rows

    with _fresh_db() as db_a:
        _seed(db_a)
        nbs.replay_snapshots_range(db_a, fri, sun)
        continuous = _read_weekend(db_a)

    with _fresh_db() as db_b:
        _seed(db_b)
        nbs.replay_snapshots_range(db_b, fri, sat)
        nbs.replay_snapshots_range(db_b, sun, sun)
        split = _read_weekend(db_b)

    assert continuous[fri][0] is not None
    assert continuous[sat][0] is None
    assert continuous[sun][0] is None
    assert split[sun][0] is None
    assert split == continuous


def test_replay_split_matches_continuous_for_fractional_market_value():
    fri = date(2025, 6, 13)
    sat = date(2025, 6, 14)
    sun = date(2025, 6, 15)

    def _seed(db):
        _seed_tx(
            db,
            symbol="ZZB",
            market="US",
            side=portfolio_models.TransactionType.BUY,
            qty=1,
            price="10",
            currency="USD",
            fx_rate_to_twd="30",
            trade_date=fri,
        )
        _seed_price(
            db,
            symbol="ZZB",
            market="US",
            d=fri,
            close="10",
            currency="USD",
            source="YFINANCE",
        )
        _seed_fx(db, currency="USD", d=fri, rate="30.000004")
        db.commit()

    def _read_sunday(db):
        db.expire_all()
        snap = db.get(PortfolioSnapshot, sun)
        assert snap is not None
        return (
            snap.portfolio_xirr,
            snap.total_market_value,
            snap.total_cost,
        )

    with _fresh_db() as db_a:
        _seed(db_a)
        nbs.replay_snapshots_range(db_a, fri, sun)
        continuous_sun = _read_sunday(db_a)

    with _fresh_db() as db_b:
        _seed(db_b)
        nbs.replay_snapshots_range(db_b, fri, sat)
        nbs.replay_snapshots_range(db_b, sun, sun)
        split_sun = _read_sunday(db_b)

    expected_xirr = _calculate_xirr(
        [(fri, Decimal("-300")), (sun, Decimal("300.0000"))]
    )
    assert expected_xirr is not None
    assert continuous_sun[1] == Decimal("300.0000")
    assert continuous_sun[0] == expected_xirr
    assert split_sun == continuous_sun


def test_replay_split_matches_continuous_for_half_tie_market_value():
    fri = date(2025, 6, 13)
    sat = date(2025, 6, 14)
    sun = date(2025, 6, 15)

    def _seed(db):
        _seed_tx(
            db,
            symbol="ZZB",
            market="US",
            side=portfolio_models.TransactionType.BUY,
            qty=1,
            price="10",
            currency="USD",
            fx_rate_to_twd="30",
            trade_date=fri,
        )
        _seed_price(
            db,
            symbol="ZZB",
            market="US",
            d=fri,
            close="10",
            currency="USD",
            source="YFINANCE",
        )
        _seed_fx(db, currency="USD", d=fri, rate="30.0005")
        db.commit()

    def _read_day(db, day):
        db.expire_all()
        snap = db.get(PortfolioSnapshot, day)
        assert snap is not None
        return (
            snap.portfolio_xirr,
            snap.total_market_value,
            snap.total_cost,
        )

    with _fresh_db() as db_a:
        _seed(db_a)
        nbs.replay_snapshots_range(db_a, fri, sun)
        continuous_sat = _read_day(db_a, sat)
        continuous_sun = _read_day(db_a, sun)

    with _fresh_db() as db_b:
        _seed(db_b)
        nbs.replay_snapshots_range(db_b, fri, sat)
        split_sat = _read_day(db_b, sat)
        nbs.replay_snapshots_range(db_b, sun, sun)
        split_sun = _read_day(db_b, sun)

    expected_xirr = _calculate_xirr(
        [(fri, Decimal("-300")), (sun, Decimal("300.0100"))]
    )
    assert expected_xirr is not None
    assert continuous_sat[1] == Decimal("300.0100")
    assert split_sat[1] == Decimal("300.0100")
    assert continuous_sun[1] == Decimal("300.0100")
    assert continuous_sun[0] == expected_xirr
    assert split_sun[0] == continuous_sun[0]
    assert split_sun == continuous_sun


def test_snapshot_amount_rounds_half_up():
    assert nbs._snapshot_amount(Decimal("300.00005")) == Decimal("300.0001")
