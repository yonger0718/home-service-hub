"""Tests for long_trade_flows and snapshot-replay portfolio_xirr (#615).

Every ticker, amount, date and identifier here is invented.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

from app.models import portfolio as portfolio_models
from app.services.portfolio_service import long_trade_flows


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
