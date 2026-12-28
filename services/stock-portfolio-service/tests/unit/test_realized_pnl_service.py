from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from app.models import portfolio as models
from app.models.corporate_action import CorporateAction
from app.services import portfolio_service, realized_pnl_service


def _tx(
    *,
    symbol: str,
    side: models.TransactionType,
    quantity: int,
    price: str,
    trade_date: datetime,
    name: str | None = None,
    fee: str = "0.00",
    tax: str = "0.00",
    is_day_trade: bool = False,
    market: str = "TW",
    currency: str = "TWD",
    fx_rate_to_twd: str | None = None,
    broker: str | None = None,
) -> models.Transaction:
    return models.Transaction(
        symbol=symbol,
        market=market,
        name=name,
        type=side,
        quantity=quantity,
        price=Decimal(price),
        currency=currency,
        fx_rate_to_twd=Decimal(fx_rate_to_twd) if fx_rate_to_twd is not None else None,
        broker=broker,
        fee=Decimal(fee),
        tax=Decimal(tax),
        trade_date=trade_date,
        is_day_trade=is_day_trade,
    )


def _seed_transactions(db_session, rows: list[models.Transaction]) -> None:
    db_session.add_all(rows)
    db_session.commit()


def test_multi_buy_sell_uses_moving_average_and_net_proceeds(db_session) -> None:
    _seed_transactions(
        db_session,
        [
            _tx(
                symbol="2330",
                name="台積電",
                side=models.TransactionType.BUY,
                quantity=1000,
                price="100.00",
                trade_date=datetime(2025, 1, 1, 9, 0),
            ),
            _tx(
                symbol="2330",
                name="台積電",
                side=models.TransactionType.BUY,
                quantity=500,
                price="130.00",
                trade_date=datetime(2025, 1, 2, 9, 0),
            ),
            _tx(
                symbol="2330",
                name="台積電",
                side=models.TransactionType.SELL,
                quantity=600,
                price="140.00",
                fee="85.00",
                tax="255.00",
                trade_date=datetime(2025, 1, 3, 9, 0),
                is_day_trade=True,
            ),
        ],
    )

    events = realized_pnl_service.compute_events(db_session)

    assert len(events) == 1
    event = events[0]
    assert event.trade_date == date(2025, 1, 3)
    assert event.symbol == "2330"
    assert event.name == "台積電"
    assert event.quantity == 600
    assert event.sell_price == Decimal("140.00")
    assert event.avg_cost_at_sale == Decimal("110.00")
    assert event.fee == Decimal("85.00")
    assert event.tax == Decimal("255.00")
    assert event.proceeds_gross == Decimal("84000.00")
    assert event.proceeds_net == Decimal("83660.00")
    assert event.cost_out == Decimal("66000.00")
    assert event.realized_pnl == Decimal("17660.00")
    assert event.is_day_trade is True
    assert event.note is None


def test_sell_spanning_corporate_action_split_uses_adjusted_view(db_session) -> None:
    db_session.add_all(
        [
            _tx(
                symbol="2330",
                name="台積電",
                side=models.TransactionType.BUY,
                quantity=1,
                price="600.00",
                trade_date=datetime(2026, 1, 1, 9, 0),
            ),
            CorporateAction(
                symbol="2330",
                effective_date=date(2026, 2, 1),
                ratio=Decimal("10"),
                source="TWSE",
                source_event_key="2330_2026-02-01",
            ),
            _tx(
                symbol="2330",
                name="台積電",
                side=models.TransactionType.SELL,
                quantity=5,
                price="70.00",
                trade_date=datetime(2026, 3, 1, 9, 0),
            ),
        ]
    )
    db_session.commit()

    [event] = realized_pnl_service.compute_events(db_session)

    assert event.quantity == 5
    assert event.avg_cost_at_sale == Decimal("60.00")
    assert event.cost_out == Decimal("300.00")
    assert event.proceeds_net == Decimal("350.00")
    assert event.realized_pnl == Decimal("50.00")


def test_no_inventory_sell_is_emitted_and_flagged(db_session) -> None:
    _seed_transactions(
        db_session,
        [
            _tx(
                symbol="9999",
                side=models.TransactionType.SELL,
                quantity=100,
                price="50.00",
                trade_date=datetime(2025, 3, 1, 9, 0),
            )
        ],
    )

    [event] = realized_pnl_service.compute_events(db_session)

    assert event.symbol == "9999"
    assert event.quantity == 100
    assert event.cost_out == Decimal("0")
    assert event.realized_pnl == Decimal("5000.00")
    assert event.note == "no_long_inventory"


def test_filters_and_sorts_events(db_session) -> None:
    _seed_transactions(
        db_session,
        [
            _tx(
                symbol="2330",
                side=models.TransactionType.BUY,
                quantity=100,
                price="100.00",
                trade_date=datetime(2024, 12, 31, 9, 0),
            ),
            _tx(
                symbol="2330",
                side=models.TransactionType.SELL,
                quantity=10,
                price="150.00",
                trade_date=datetime(2025, 1, 15, 9, 0),
            ),
            _tx(
                symbol="6488",
                side=models.TransactionType.BUY,
                quantity=100,
                price="50.00",
                trade_date=datetime(2025, 2, 1, 9, 0),
            ),
            _tx(
                symbol="6488",
                side=models.TransactionType.SELL,
                quantity=10,
                price="70.00",
                trade_date=datetime(2025, 2, 2, 9, 0),
                is_day_trade=True,
            ),
            _tx(
                symbol="2330",
                side=models.TransactionType.SELL,
                quantity=10,
                price="130.00",
                trade_date=datetime(2026, 1, 1, 9, 0),
            ),
        ],
    )

    assert [e.symbol for e in realized_pnl_service.compute_events(db_session, symbol="2330")] == [
        "2330",
        "2330",
    ]
    assert [
        e.trade_date
        for e in realized_pnl_service.compute_events(
            db_session,
            date_from=date(2025, 2, 1),
            date_to=date(2025, 12, 31),
        )
    ] == [date(2025, 2, 2)]
    assert [
        e.trade_date for e in realized_pnl_service.compute_events(db_session, year=2026)
    ] == [date(2026, 1, 1)]
    assert [
        e.symbol for e in realized_pnl_service.compute_events(db_session, day_trade_only=True)
    ] == ["6488"]
    assert [
        e.realized_pnl
        for e in realized_pnl_service.compute_events(db_session, sort="realized_pnl:asc")
    ] == [Decimal("200.00"), Decimal("300.00"), Decimal("500.00")]
    assert [
        e.trade_date
        for e in realized_pnl_service.compute_events(db_session, sort="trade_date:asc")
    ] == [date(2025, 1, 15), date(2025, 2, 2), date(2026, 1, 1)]


def test_symbol_filter_uses_prefix_match(db_session) -> None:
    _seed_transactions(
        db_session,
        [
            _tx(
                symbol="0050",
                side=models.TransactionType.BUY,
                quantity=100,
                price="100.00",
                trade_date=datetime(2025, 1, 1, 9, 0),
            ),
            _tx(
                symbol="0050",
                side=models.TransactionType.SELL,
                quantity=10,
                price="120.00",
                trade_date=datetime(2025, 1, 2, 9, 0),
            ),
            _tx(
                symbol="0056",
                side=models.TransactionType.BUY,
                quantity=100,
                price="30.00",
                trade_date=datetime(2025, 1, 3, 9, 0),
            ),
            _tx(
                symbol="0056",
                side=models.TransactionType.SELL,
                quantity=10,
                price="35.00",
                trade_date=datetime(2025, 1, 4, 9, 0),
            ),
            _tx(
                symbol="2330",
                side=models.TransactionType.BUY,
                quantity=100,
                price="500.00",
                trade_date=datetime(2025, 1, 5, 9, 0),
            ),
            _tx(
                symbol="2330",
                side=models.TransactionType.SELL,
                quantity=10,
                price="600.00",
                trade_date=datetime(2025, 1, 6, 9, 0),
            ),
        ],
    )

    # "00" matches every 00xxx ETF (0050 + 0056), excludes 2330
    assert sorted(
        {e.symbol for e in realized_pnl_service.compute_events(db_session, symbol="00")}
    ) == ["0050", "0056"]
    # "005" still matches both
    assert sorted(
        {e.symbol for e in realized_pnl_service.compute_events(db_session, symbol="005")}
    ) == ["0050", "0056"]
    # "0050" narrows to single ticker
    assert {
        e.symbol for e in realized_pnl_service.compute_events(db_session, symbol="0050")
    } == {"0050"}
    # "2" matches only 2330
    assert {
        e.symbol for e in realized_pnl_service.compute_events(db_session, symbol="2")
    } == {"2330"}


def test_explicit_date_range_takes_precedence_over_year(db_session) -> None:
    _seed_transactions(
        db_session,
        [
            _tx(
                symbol="2330",
                side=models.TransactionType.BUY,
                quantity=100,
                price="100.00",
                trade_date=datetime(2024, 12, 31, 9, 0),
            ),
            _tx(
                symbol="2330",
                side=models.TransactionType.SELL,
                quantity=10,
                price="150.00",
                trade_date=datetime(2025, 1, 15, 9, 0),
            ),
            _tx(
                symbol="2330",
                side=models.TransactionType.SELL,
                quantity=10,
                price="130.00",
                trade_date=datetime(2026, 1, 1, 9, 0),
            ),
        ],
    )

    events = realized_pnl_service.compute_events(
        db_session,
        year=2025,
        date_from=date(2026, 1, 1),
        date_to=date(2026, 12, 31),
    )

    assert [event.trade_date for event in events] == [date(2026, 1, 1)]


def test_twd_native_realized_pnl_stays_unchanged(db_session) -> None:
    _seed_transactions(
        db_session,
        [
            _tx(
                symbol="2330",
                side=models.TransactionType.BUY,
                quantity=1000,
                price="100",
                trade_date=datetime(2025, 1, 1, 9, 0),
            ),
            _tx(
                symbol="2330",
                side=models.TransactionType.SELL,
                quantity=1000,
                price="120",
                trade_date=datetime(2025, 1, 2, 9, 0),
            ),
        ],
    )

    [event] = realized_pnl_service.compute_events(db_session)

    assert event.avg_cost_at_sale == Decimal("100")
    assert event.proceeds_gross == Decimal("120000")
    assert event.realized_pnl == Decimal("20000")


def test_twd_realized_pnl_preserves_four_decimal_price(db_session) -> None:
    _seed_transactions(
        db_session,
        [
            _tx(
                symbol="2330",
                side=models.TransactionType.BUY,
                quantity=100,
                price="10.1234",
                trade_date=datetime(2025, 1, 1, 9, 0),
            ),
            _tx(
                symbol="2330",
                side=models.TransactionType.SELL,
                quantity=100,
                price="11.1234",
                trade_date=datetime(2025, 1, 2, 9, 0),
            ),
        ],
    )

    [event] = realized_pnl_service.compute_events(db_session)

    assert event.avg_cost_at_sale == Decimal("10.1234")
    assert event.sell_price == Decimal("11.1234")
    assert event.cost_out == Decimal("1012.3400")
    assert event.proceeds_gross == Decimal("1112.3400")
    assert event.realized_pnl == Decimal("100.0000")


def test_usd_realized_pnl_uses_frozen_fx_per_leg(db_session) -> None:
    _seed_transactions(
        db_session,
        [
            _tx(
                symbol="AAPL",
                side=models.TransactionType.BUY,
                quantity=10,
                price="100",
                trade_date=datetime(2025, 1, 1, 9, 0),
                market="US",
                currency="USD",
                fx_rate_to_twd="32.0",
            ),
            _tx(
                symbol="AAPL",
                side=models.TransactionType.SELL,
                quantity=10,
                price="110",
                trade_date=datetime(2025, 1, 2, 9, 0),
                market="US",
                currency="USD",
                fx_rate_to_twd="33.0",
            ),
        ],
    )

    [event] = realized_pnl_service.compute_events(db_session)

    assert event.cost_out == Decimal("32000.0")
    assert event.proceeds_gross == Decimal("36300.0")
    assert event.realized_pnl == Decimal("4300.0")
    # Native fields preserve the USD numbers so the UI can render foreign
    # rows in their own currency rather than the FX-converted TWD totals.
    assert event.market == "US"
    assert event.native_currency == "USD"
    assert event.native_sell_price == Decimal("110")
    assert event.native_proceeds_gross == Decimal("1100")
    assert event.native_proceeds == Decimal("1100")
    assert event.native_cost == Decimal("1000")


def test_foreign_realized_pnl_converts_fee_and_tax_with_frozen_fx(db_session) -> None:
    _seed_transactions(
        db_session,
        [
            _tx(
                symbol="AAPL",
                side=models.TransactionType.BUY,
                quantity=1,
                price="100",
                trade_date=datetime(2025, 1, 1, 9, 0),
                market="US",
                currency="USD",
                fx_rate_to_twd="32",
            ),
            _tx(
                symbol="AAPL",
                side=models.TransactionType.SELL,
                quantity=1,
                price="110",
                fee="1",
                tax="0.5",
                trade_date=datetime(2025, 1, 2, 9, 0),
                market="US",
                currency="USD",
                fx_rate_to_twd="32",
            ),
        ],
    )

    [event] = realized_pnl_service.compute_events(db_session)

    assert event.fee == Decimal("32")
    assert event.tax == Decimal("16.0")
    assert event.proceeds_net == Decimal("3472.0")
    # Native fee/tax stay in the source currency (USD), not the TWD legs.
    assert event.native_fee == Decimal("1")
    assert event.native_tax == Decimal("0.5")
    assert event.native_proceeds == Decimal("108.5")


def test_foreign_realized_pnl_requires_frozen_fx(db_session) -> None:
    _seed_transactions(
        db_session,
        [
            _tx(
                symbol="AAPL",
                side=models.TransactionType.BUY,
                quantity=10,
                price="100",
                trade_date=datetime(2025, 1, 1, 9, 0),
                market="US",
                currency="USD",
                fx_rate_to_twd=None,
            )
        ],
    )

    try:
        realized_pnl_service.compute_events(db_session)
    except ValueError as exc:
        assert "missing fx_rate_to_twd" in str(exc)
        assert "AAPL" in str(exc)
    else:
        raise AssertionError("expected missing-FX ValueError")


def test_usd_dividend_of_a_symbol_not_held_now_counts_in_summary_total_dividends(db_session) -> None:
    # Money of a position that is sold counts, as for TW and as the replayed history always counted it.
    db_session.add(
        models.Dividend(
            symbol="AAPL",
            market="US",
            amount=Decimal("50.0"),
            currency="USD",
            fx_rate_to_twd=Decimal("32.5"),
            ex_dividend_date=datetime(2025, 1, 5, 9, 0),
            fee=Decimal("0"),
            tax=Decimal("0"),
        )
    )
    db_session.commit()

    summary = portfolio_service.get_portfolio_summary(db_session)

    assert summary.total_dividends == Decimal("1625.00")
    assert summary.holdings == [] and "US" not in summary.market_totals


def test_realized_events_emit_originating_broker(db_session) -> None:
    _seed_transactions(
        db_session,
        [
            _tx(
                symbol="ACWD",
                side=models.TransactionType.BUY,
                quantity=5,
                price="325",
                trade_date=datetime(2026, 5, 12, 9, 0),
                market="US",
                currency="USD",
                fx_rate_to_twd="31",
                broker="IB",
            ),
            _tx(
                symbol="ACWD",
                side=models.TransactionType.SELL,
                quantity=5,
                price="350",
                trade_date=datetime(2026, 7, 15, 9, 0),
                market="US",
                currency="USD",
                fx_rate_to_twd="31",
                broker="IB",
            ),
            _tx(
                symbol="2330",
                side=models.TransactionType.BUY,
                quantity=1000,
                price="600",
                trade_date=datetime(2026, 6, 1, 9, 0),
                broker="TW_CATHAY",
            ),
            _tx(
                symbol="2330",
                side=models.TransactionType.SELL,
                quantity=1000,
                price="610",
                trade_date=datetime(2026, 6, 2, 9, 0),
                broker="TW_CATHAY",
            ),
        ],
    )

    events = sorted(
        realized_pnl_service.compute_events(db_session),
        key=lambda event: event.symbol,
    )

    assert {event.symbol: event.broker for event in events} == {
        "ACWD": "IB",
        "2330": "TW_CATHAY",
    }
