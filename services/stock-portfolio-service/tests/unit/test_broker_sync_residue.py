"""The rounding-residue planner, where its row is read, and that nothing matches a marked row to a trade.

Every number is invented. "Zero" is always asked of the two real readers: the portfolio summary (which lets
a position go below zero) and the realized-P&L pool (which does not).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy.exc import IntegrityError

from app.models.corporate_action import CorporateAction
from app.models.fx_rate import FXRate
from app.models.portfolio import PositionSide, Transaction, TransactionType
from app.schemas.portfolio import TransactionResponse
from app.services import broker_firstrade_service, import_service, portfolio_service
from app.services.broker_sync.positions import compare_positions
from app.services.broker_sync.residue import (
    ResidueNotPlannable,
    build_adjustment_row,
    plan_residue_adjustment,
)
from app.services.broker_sync.tolerances import FOUR_DECIMAL_HALF_STEP
from app.services.realized_pnl_service import compute_events, iter_realized_events
from tests.unit.test_broker_sync_positions import _add_holdings_run, _make_connection

BUY, SELL = TransactionType.BUY, TransactionType.SELL
FIXTURES = Path(__file__).parent / "fixtures"
FX = Decimal("30")
PRICE = Decimal("400")


def _at(day: int, hour: int = 0, month: int = 3) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=timezone.utc)


def _row(type_, quantity, when, *, broker="SCHWAB", symbol="ZZZT", price=PRICE, **over) -> Transaction:
    values = dict(
        broker=broker, symbol=symbol, market="US", name="Invented Co", type=type_, position_side=PositionSide.LONG,
        quantity=Decimal(quantity), price=price, currency="USD", fx_rate_to_twd=FX, trade_date=when,
        fee=Decimal("0"), tax=Decimal("0"),
    )
    return Transaction(**{**values, **over})


def _store(db, *rows) -> list[Transaction]:
    for row in rows:  # one flush each, so ids follow the order written here
        db.add(row)
        db.flush()
    db.commit()
    return list(rows)


def _broker_rows(db, broker="SCHWAB") -> list[Transaction]:
    # Newest first on purpose: the planner must not depend on the order it is handed.
    return db.query(Transaction).filter_by(broker=broker, symbol="ZZZT").order_by(Transaction.id.desc()).all()


def _plan(db, broker="SCHWAB"):
    return plan_residue_adjustment(_broker_rows(db, broker), db.query(CorporateAction).all())


def _adjust(db):
    plan = _plan(db)
    return plan, _store(db, build_adjustment_row(plan))[0]


def _split(db, ratio, when):
    db.add(
        CorporateAction(
            symbol="ZZZT", market="US", action_type="split", ratio=Decimal(ratio), effective_date=when,
            source="test", source_event_key=f"invented-{when}",
        )
    )
    db.commit()


def _pool(db) -> tuple[Decimal, Decimal]:
    """Shares and TWD cost left in the realized-P&L pool: what an enormous sell after everything would take out."""
    probe = _row(SELL, "1000000", _at(1, month=12), price=Decimal("0"))
    event = list(iter_realized_events([*portfolio_service._load_adjusted_transactions(db), probe]))[-1]
    if event.note == "no_long_inventory":
        return Decimal("0"), Decimal("0")
    return event.quantity, event.cost_out


def _holding(db) -> tuple[Decimal, Decimal]:
    """Shares and TWD cost the portfolio summary carries, below zero included.

    The summary reports only positions above zero, so one share bought at a known price is added after
    everything else, read, and rolled back.
    """
    db.add(_row(BUY, "1", _at(1, month=12), broker="IB", price=Decimal("1000")))
    db.flush()
    with patch("app.services.portfolio_service.get_stock_quotes", return_value={}):
        [holding] = portfolio_service.get_portfolio_summary(db).holdings
    active = portfolio_service._aggregate_active_holdings(
        db.query(Transaction).order_by(Transaction.trade_date, Transaction.id).all(),
        portfolio_service._load_corp_actions_by_symbol(db),
    )
    db.rollback()
    assert active[("ZZZT", "US")]["total_quantity"] == holding.total_quantity
    return holding.total_quantity - 1, holding.avg_cost * holding.total_quantity - 1000 * FX


def _is_held(db) -> bool:
    return bool(
        portfolio_service._aggregate_active_holdings(
            portfolio_service._load_adjusted_transactions(db), None
        )
    )


def _assert_both_zero(db):
    assert _holding(db) == (Decimal("0"), Decimal("0"))
    assert _pool(db) == (Decimal("0"), Decimal("0"))
    assert not _is_held(db)


# ---- the two cases ----


def test_positive_residue_is_sold_right_after_the_closing_sell(db_session):
    *_buys, sell = _store(
        db_session, _row(BUY, "1.2346", _at(2)), _row(BUY, "2.3457", _at(3)), _row(SELL, "3.58022", _at(9))
    )
    assert _pool(db_session)[0] == _holding(db_session)[0] == Decimal("0.00008")

    plan, row = _adjust(db_session)

    assert (plan.type, plan.quantity, plan.anchor.id) == (SELL, Decimal("0.00008"), sell.id)
    assert row.trade_date == sell.trade_date
    order = [t.id for t in portfolio_service._load_adjusted_transactions(db_session)]
    assert order[-2:] == [sell.id, row.id]
    _assert_both_zero(db_session)


def test_negative_residue_is_bought_before_the_oversold_sell(db_session):
    _buy, sell = _store(db_session, _row(BUY, "1.2345", _at(2)), _row(SELL, "1.23454", _at(9)))
    assert _holding(db_session)[0] == Decimal("-0.00004")

    plan, row = _adjust(db_session)

    assert (plan.type, plan.quantity, plan.anchor.id) == (BUY, Decimal("0.00004"), sell.id)
    assert row.trade_date == sell.trade_date and row.id > sell.id
    order = [t.id for t in portfolio_service._load_adjusted_transactions(db_session)]
    assert order.index(row.id) < order.index(sell.id)
    _assert_both_zero(db_session)


def test_a_buy_read_after_the_oversold_sell_leaves_the_residue_in_the_pool(db_session):
    """Why the placement is a rule: the same row one second later repairs the holding and not the pool."""
    _store(db_session, _row(BUY, "1.2345", _at(2)), _row(SELL, "1.23454", _at(9)))
    wrong = build_adjustment_row(_plan(db_session))
    wrong.trade_date = wrong.trade_date + timedelta(seconds=1)
    _store(db_session, wrong)

    assert _holding(db_session)[0] == 0
    assert _pool(db_session)[0] == Decimal("0.00004")


def test_the_built_row_copies_the_anchor_and_carries_no_money(db_session):
    _buy, sell = _store(db_session, _row(BUY, "1.2345", _at(2)), _row(SELL, "1.23454", _at(9)))
    row = build_adjustment_row(_plan(db_session))

    assert row.id is None and row not in db_session
    assert (row.price, row.fee, row.tax) == (0, 0, 0)
    assert row.adjustment_kind == "rounding_residue"
    for name in ("broker", "market", "symbol", "name", "currency", "fx_rate_to_twd", "position_side", "trade_date"):
        assert getattr(row, name) == getattr(sell, name), name


def test_the_cost_of_a_positive_residue_is_realized_as_a_loss(db_session):
    _store(db_session, _row(BUY, "2.0001", _at(2)), _row(SELL, "2.00005", _at(9), price=Decimal("500")))
    before = sum(e.realized_pnl for e in compute_events(db_session))
    _plan_, row = _adjust(db_session)

    [event] = [e for e in compute_events(db_session) if e.sell_price == 0]
    assert (event.quantity, event.trade_date) == (row.quantity, row.trade_date.date())
    assert event.realized_pnl == Decimal("-0.6")  # 0.00005 shares x 400 USD x 30
    assert sum(e.realized_pnl for e in compute_events(db_session)) == before - Decimal("0.6")


# ---- several trades on one day ----

_NOON = _at(9, 12)

SAME_DAY = {
    # Written sell first: only the buys-before-sells rule makes this readable at all.
    "one timestamp, sell stored first": (
        [(SELL, "3.00004", _NOON), (BUY, "1", _NOON), (BUY, "2", _NOON)], 0),
    "second sell of one timestamp oversells": (
        [(BUY, "3", _NOON), (SELL, "1", _NOON), (SELL, "2.00004", _NOON)], 2),
    "sold out, then bought and sold again the same day": (
        [(BUY, "3", _at(9, 9)), (SELL, "3.00004", _at(9, 10)), (BUY, "2", _at(9, 14)), (SELL, "2", _at(9, 15))], 1),
    "oversold sell is followed by a later buy the same day": (
        [(BUY, "3", _at(9, 9)), (SELL, "3.00004", _at(9, 10)), (BUY, "2", _at(9, 14)), (SELL, "2", _at(20))], 1),
}


@pytest.mark.parametrize("trades, oversold", SAME_DAY.values(), ids=SAME_DAY.keys())
def test_same_day_trades(db_session, trades, oversold):
    rows = _store(db_session, *(_row(type_, quantity, when) for type_, quantity, when in trades))

    plan, row = _adjust(db_session)

    assert (plan.type, plan.quantity, plan.anchor.id) == (BUY, Decimal("0.00004"), rows[oversold].id)
    order = [t.id for t in portfolio_service._load_adjusted_transactions(db_session)]
    assert order.index(row.id) < order.index(rows[oversold].id)
    _assert_both_zero(db_session)


def test_a_position_reopened_after_the_adjustment_gets_its_own_anchor(db_session):
    _store(db_session, _row(BUY, "1.2345", _at(2)), _row(SELL, "1.23454", _at(9)))
    first, _ = _adjust(db_session)
    _store(db_session, _row(BUY, "5.4321", _at(12)), _row(SELL, "5.43207", _at(16)))

    second, _ = _adjust(db_session)

    assert (second.type, second.quantity) == (SELL, Decimal("0.00003"))
    assert second.fingerprint != first.fingerprint
    _assert_both_zero(db_session)


def test_the_adjustment_carries_the_anchors_time_of_day(db_session):
    _buy, sell = _store(db_session, _row(BUY, "1.2345", _at(2)), _row(SELL, "1.23454", _at(9, hour=15)))

    plan, row = _adjust(db_session)

    assert plan.trade_date == sell.trade_date and plan.trade_date.hour == 15
    assert row.trade_date == sell.trade_date
    _assert_both_zero(db_session)


def test_the_fingerprint_is_the_documented_one(db_session):
    from hashlib import sha256

    _buy, sell = _store(db_session, _row(BUY, "1.2345", _at(2)), _row(SELL, "1.23454", _at(9)))

    plan = _plan(db_session)

    assert plan.fingerprint == sha256(f"rounding_residue|SCHWAB|US|ZZZT|{sell.id}".encode()).hexdigest()


def test_shares_held_again_with_no_sale_since_are_not_a_residue_to_plan(db_session):
    _buy, sell = _store(db_session, _row(BUY, "1.2346", _at(2)), _row(SELL, "1.23454", _at(9)))
    first, _adjustment = _adjust(db_session)
    assert first.type == SELL and first.anchor.id == sell.id
    _store(db_session, _row(BUY, "0.00002", _at(12)))        # held again, and no trade has sold since

    with pytest.raises(ResidueNotPlannable):                 # never a second row against the same closing
        _plan(db_session)


# ---- splits ----


def test_residue_from_before_a_ten_for_one_split(db_session):
    _split(db_session, "10", date(2026, 4, 1))
    _store(db_session, _row(BUY, "1.2345", _at(2)), _row(SELL, "1.23454", _at(9)))
    assert _holding(db_session)[0] == Decimal("-0.0004")  # today's shares

    plan, _ = _adjust(db_session)

    assert plan.quantity == Decimal("0.00004")  # shares of the sell's own day
    _assert_both_zero(db_session)


@pytest.mark.parametrize("sold, type_, quantity", [("1.23452", BUY, "0.00002"), ("1.23448", SELL, "0.00002")])
def test_residue_from_after_a_reverse_split(db_session, sold, type_, quantity):
    _split(db_session, "0.1", date(2026, 3, 5))
    _store(db_session, _row(BUY, "12.345", _at(2)), _row(SELL, sold, _at(9)))

    plan, _ = _adjust(db_session)

    assert (plan.type, plan.quantity) == (type_, Decimal(quantity))
    _assert_both_zero(db_session)


@pytest.mark.parametrize("sold", ["0.41149", "0.41154"])
def test_a_residue_finer_than_the_column_leaves_nothing_a_reader_reports(db_session, sold):
    """1.2345 x 0.33333333 has twelve decimals; the column stores eight."""
    _split(db_session, "0.33333333", date(2026, 3, 5))
    _store(db_session, _row(BUY, "1.2345", _at(2)), _row(SELL, sold, _at(9)))

    _adjust(db_session)

    assert Decimal("-0.00000001") < _holding(db_session)[0] < 0
    assert _pool(db_session)[0] == 0
    assert not _is_held(db_session)
    assert _plan(db_session) is None


def test_less_than_one_storage_step_oversold_needs_no_row(db_session):
    _split(db_session, "0.33333333", date(2026, 3, 5))
    _store(db_session, _row(BUY, "1.2345", _at(2)), _row(SELL, "0.4115", _at(9)))
    assert _plan(db_session) is None
    assert not _is_held(db_session) and _pool(db_session)[0] == 0


# ---- a symbol is pooled across brokers ----


@pytest.mark.parametrize("sold, type_", [("1.23454", BUY), ("1.23446", SELL)])
def test_another_brokers_position_is_left_exactly_as_it_was(db_session, sold, type_):
    _store(
        db_session,
        _row(BUY, "7.5", _at(1), broker="FIRSTRADE"),
        _row(BUY, "1.2345", _at(2)),
        _row(SELL, sold, _at(9)),
    )
    plan, _ = _adjust(db_session)

    assert plan.type is type_ and plan.anchor.broker == "SCHWAB"
    assert _holding(db_session)[0] == _pool(db_session)[0] == Decimal("7.5")
    assert _plan(db_session) is None


# ---- when there is no plan ----


def test_no_plan_for_a_position_that_is_zero(db_session):
    assert _plan(db_session) is None
    _store(db_session, _row(BUY, "1.5", _at(2)), _row(SELL, "1.5", _at(9)))
    assert _plan(db_session) is None


@pytest.mark.parametrize("sold", ["1.23454", "1.23446"])
def test_planning_again_after_the_adjustment_finds_nothing(db_session, sold):
    _store(db_session, _row(BUY, "1.2345", _at(2)), _row(SELL, sold, _at(9)))
    _adjust(db_session)
    assert _plan(db_session) is None


def test_two_closings_with_opposite_residues_are_refused(db_session):
    """Oversold by 0.00002, later 0.00005 left over: one row cannot repair the holding and the pool both."""
    _store(
        db_session,
        _row(BUY, "1", _at(2)), _row(SELL, "1.00002", _at(3)),
        _row(BUY, "2", _at(5)), _row(SELL, "1.99995", _at(6)),
    )
    with pytest.raises(ResidueNotPlannable):
        _plan(db_session)


def _dips_below_zero_and_recovers(db):
    """Half a storage step below zero after day 3, back at zero on day 4, 0.00002 left over on day 9."""
    _split(db, "0.5", date(2026, 3, 5))
    return _store(
        db,
        _row(BUY, "1", _at(2)), _row(SELL, "1.00000001", _at(3)), _row(BUY, "1.00000001", _at(4)),
        _row(SELL, "0.49998", _at(9)),
    )


def test_a_dip_under_one_storage_step_that_recovers_is_refused(db_session):
    """Selling 0.00002 would bring the holding to zero and leave what the pool did not sell at the dip."""
    _dips_below_zero_and_recovers(db_session)
    with pytest.raises(ResidueNotPlannable, match="below zero"):
        _plan(db_session)

    last = _broker_rows(db_session)[0]
    _store(db_session, _row(SELL, "0.00002", last.trade_date, price=Decimal("0")))
    assert _holding(db_session)[0] == 0 and _pool(db_session)[0] == Decimal("0.000000005")


def test_a_position_never_sold_is_refused(db_session):
    _store(db_session, _row(BUY, "0.00003", _at(2)))
    with pytest.raises(ResidueNotPlannable):
        _plan(db_session)


@pytest.mark.parametrize(
    "other",
    [dict(broker="FIRSTRADE"), dict(symbol="QQQXZZ"), dict(market="LSE"), dict(position_side=PositionSide.SHORT)],
    ids=lambda over: next(iter(over)),
)
def test_rows_of_more_than_one_long_position_are_refused(db_session, other):
    rows = _store(db_session, _row(BUY, "1", _at(2)), _row(SELL, "1.00002", _at(3), **other))
    with pytest.raises(ValueError):
        plan_residue_adjustment(rows, [])


# ---- the marker ----


def test_the_same_anchor_cannot_be_adjusted_twice(db_session):
    _store(db_session, _row(BUY, "1.2345", _at(2)), _row(SELL, "1.23454", _at(9)))
    plan, _ = _adjust(db_session)
    db_session.add(build_adjustment_row(plan))
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


@pytest.mark.parametrize("stored_quantity", ["10", "4"], ids=["identical content", "same day in another shape"])
@pytest.mark.parametrize("marked", [True, False])
def test_a_file_upload_never_matches_a_marked_row(db_session, marked, stored_quantity):
    """The marked row gets the trade's price here: a real one costs nothing, but the mark alone must decide."""
    db_session.add(FXRate(currency="USD", date=date(2026, 3, 9), rate_to_twd=FX, source="test"))
    [stored] = _store(
        db_session,
        _row(BUY, stored_quantity, _at(9), broker="FIRSTRADE", price=Decimal("15.65"), import_fingerprint="kept",
             adjustment_kind="rounding_residue" if marked else None),
    )
    raw = (
        '"日期","交易類別","數量","說明","代號","賬戶類別","價格","金額"\n'
        '"2026/3/9","買進","10","Invented Co","ZZZT","融資","15.65","-156.50"\n'
    ).encode("utf-8")

    result = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert result.created == (1 if marked else 0)
    assert (result.skipped_duplicates, len(result.errors)) == (
        (0, 0) if marked else (1, 0) if stored_quantity == "10" else (0, 1)
    )
    assert stored.import_fingerprint == "kept"


@pytest.mark.parametrize("marked", [True, False])
def test_the_flex_legacy_pairing_never_adopts_a_marked_row(client, db_session, marked):
    for day in range(1, 31):
        db_session.add(FXRate(currency="USD", date=date(2026, 6, day), rate_to_twd=FX, source="test"))
    # The content of the sample file's first trade, with no fingerprint: a pair unless the mark forbids it.
    [stored] = _store(
        db_session,
        _row(BUY, "1", _at(2, month=6), broker="IB", symbol="ACWD", market="LSE", price=Decimal("325.05"),
             fee=Decimal("1.78"), adjustment_kind="rounding_residue" if marked else None),
    )
    body = client.post(
        "/api/portfolio/imports/ib-flex",
        params={"legacy_until": "2026-06-30"},
        files={"file": ("flex.xml", BytesIO((FIXTURES / "ib_flex_sample.xml").read_bytes()), "application/xml")},
    ).json()

    assert body["legacy_duplicates"] == (0 if marked else 1)
    db_session.refresh(stored)
    assert (stored.import_fingerprint is None) is marked


def test_a_marked_row_adds_nothing_to_the_position_bound(db_session):
    conn = _make_connection(db_session)
    _add_holdings_run(db_session, conn)
    _store(db_session, _row(BUY, "1.2345", _at(2)), _row(SELL, "1.23454", _at(9)))
    [residue] = compare_positions(db_session, conn).open_residues()
    assert (residue.ledger_quantity, residue.bound) == (Decimal("-0.00004"), 2 * FOUR_DECIMAL_HALF_STEP)

    _adjust(db_session)
    assert compare_positions(db_session, conn).lines == ()

    _store(db_session, _row(BUY, "1", _at(12)))  # reopened, so that the symbol has a line again
    [line] = compare_positions(db_session, conn).lines
    assert (line.ledger_rows, line.bound) == (4, 3 * FOUR_DECIMAL_HALF_STEP)


# ---- validations on the write path ----


def _as_payload(row: Transaction) -> dict:
    return {
        name: getattr(row, name)
        for name in ("symbol", "market", "type", "position_side", "quantity", "price", "trade_date")
    }


def test_the_write_path_accepts_a_zero_price_row(db_session):
    _store(db_session, _row(BUY, "1.2345", _at(2)), _row(SELL, "1.23446", _at(9)))
    row = build_adjustment_row(_plan(db_session))

    portfolio_service._validate_transaction_ledger(db_session, _as_payload(row))
    _store(db_session, row)
    portfolio_service._recompute_day_trade_flags(db_session, "ZZZT", date(2026, 3, 9))
    portfolio_service._sync_transaction_cash_legs_if_twd(db_session, row)
    db_session.commit()

    assert row.is_day_trade is False
    assert TransactionResponse.model_validate(row).price == 0


def test_the_ledger_guard_accepts_an_oversold_symbol_once_its_adjustment_is_stored(db_session):
    _store(db_session, _row(BUY, "1.2345", _at(2)), _row(SELL, "1.23454", _at(9)))
    row = build_adjustment_row(_plan(db_session))
    later_trade = _as_payload(_row(BUY, "1", _at(20)))

    with pytest.raises(ValueError, match="Cannot sell"):
        portfolio_service._validate_transaction_ledger(db_session, later_trade)

    portfolio_service._validate_transaction_ledger(db_session, _as_payload(row))  # the row itself may be written
    _store(db_session, row)
    portfolio_service._validate_transaction_ledger(db_session, later_trade)


SHORT = PositionSide.SHORT


def _guard(db, row):
    portfolio_service._validate_transaction_ledger(db, _as_payload(row))


def test_the_ledger_guard_reads_a_long_buy_before_a_sell_of_the_same_time(db_session, monkeypatch):
    sell, buy = _store(db_session, _row(SELL, "5", _at(2)), _row(BUY, "5", _at(2)))
    assert sell.id < buy.id
    later_trade = _row(BUY, "1", _at(20))

    _guard(db_session, later_trade)

    monkeypatch.setattr(  # the order before this rule: time, id
        portfolio_service, "_ledger_guard_order", lambda entry: (entry["sort_trade_date"], entry["sort_id"])
    )
    with pytest.raises(ValueError, match="Cannot sell 5 shares of ZZZT without holdings"):
        _guard(db_session, later_trade)


def test_the_ledger_guard_reads_short_rows_of_the_same_time_by_id(db_session):
    """Unchanged: the opening sell stored first passes, the cover stored first is refused."""
    _store(
        db_session,
        _row(SELL, "5", _at(2), position_side=SHORT), _row(BUY, "5", _at(2), position_side=SHORT),
    )
    _guard(db_session, _row(SELL, "1", _at(20), position_side=SHORT))

    _store(
        db_session,
        _row(BUY, "5", _at(2), symbol="QQQXZZ", position_side=SHORT),
        _row(SELL, "5", _at(2), symbol="QQQXZZ", position_side=SHORT),
    )
    with pytest.raises(ValueError, match="Cannot cover 5 shares of QQQXZZ without open short"):
        _guard(db_session, _row(SELL, "1", _at(20), symbol="QQQXZZ", position_side=SHORT))


def test_the_ledger_guard_still_refuses_a_sell_before_its_buy(db_session):
    _store(db_session, _row(BUY, "5", _at(2, hour=15)))
    with pytest.raises(ValueError, match="Cannot sell 5 shares of ZZZT without holdings"):
        _guard(db_session, _row(SELL, "5", _at(2, hour=14)))
    with pytest.raises(ValueError, match="Cannot sell 6 shares of ZZZT; only 5 available"):
        _guard(db_session, _row(SELL, "6", _at(2, hour=15)))
