"""net_flow_service.flows_at against the DB (D3 Task 1). Fictional round amounts."""
from __future__ import annotations

import itertools
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from app.models.broker_account import BrokerAccount, BrokerEnum
from app.models.cash_transaction import CashTransaction, CashTxnSource, CashTxnType
from app.models.fx_rate import FXRate, FxRate
from app.models.portfolio import PositionSide, Transaction, TransactionType
from app.models.sinopac_futures_statement import (
    DAY_AMOUNTS,
    MONTH_AMOUNTS,
    FuturesStatementDay,
    FuturesStatementMonth,
)
from app.services import cash_account_service, networth_backfill_service
from app.services.net_flow_service import flows_at

D = Decimal
NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
_fp = itertools.count(1)


def _account(db, *, currency="TWD", active=True, nickname="Main"):
    acct = BrokerAccount(
        broker=BrokerEnum.CATHAY, nickname=nickname, currency=currency, opening_balance=D(0),
        opening_date=date(2026, 1, 1), is_active=active,
    )
    db.add(acct)
    db.commit()
    return acct


def _cash(db, acct, kind, d, amount, *, currency=None, trade=None):
    db.add(CashTransaction(
        account_id=acct.id, txn_date=d, type=kind, amount=D(amount), currency=currency or acct.currency,
        related_transaction_id=trade.id if trade else None, source=CashTxnSource.MANUAL,
        import_fingerprint=f"fp{next(_fp)}",
    ))
    db.commit()


def _trade(db, kind, qty, price, d, *, fee="0", tax="0", currency="TWD", rate=None, points=False, side=PositionSide.LONG, when=None):
    t = Transaction(
        symbol="範例股", market="TW", type=kind, quantity=D(qty), price=D(price), currency=currency,
        fx_rate_to_twd=None if rate is None else D(rate), trade_date=when or datetime(d.year, d.month, d.day, 9, tzinfo=timezone.utc),
        fee=D(fee), tax=D(tax), paid_with_points=points, position_side=side,
    )
    db.add(t)
    db.commit()
    return t


def _rate(db, d, rate):
    db.add(FxRate(date=d, base_currency="USD", quote_currency="TWD", rate=D(rate), source="test"))
    db.commit()


def _amounts(db, dates):
    out = flows_at(db, dates)
    return [out[d].amount for d in dates]


D1, D2, D3 = date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4)


def test_recorded_deposit_and_withdraw_count(db_session):
    acct = _account(db_session)
    _cash(db_session, acct, CashTxnType.DEPOSIT, D1, "10000")
    _cash(db_session, acct, CashTxnType.WITHDRAW, D3, "-4000")
    assert _amounts(db_session, [D1, D2, D3]) == [D(10000), D(10000), D(6000)]


def test_internal_cash_types_are_not_flows(db_session):
    acct = _account(db_session)
    buy = _trade(db_session, TransactionType.BUY, 1, 100, D1)
    sell = _trade(db_session, TransactionType.SELL, 1, 100, D1)
    _cash(db_session, acct, CashTxnType.BUY_SETTLE, D1, "-100", trade=buy)
    _cash(db_session, acct, CashTxnType.SELL_SETTLE, D1, "100", trade=sell)
    _cash(db_session, acct, CashTxnType.FEE, D1, "-1", trade=buy)
    _cash(db_session, acct, CashTxnType.TAX, D1, "-1", trade=sell)
    for kind, amount in [
        (CashTxnType.DIVIDEND_CASH, "50"), (CashTxnType.INTEREST_IN, "5"), (CashTxnType.MARGIN_INTEREST, "-5"),
        (CashTxnType.WIRE_FEE, "-30"), (CashTxnType.FX_CONVERT, "-200"),
    ]:
        _cash(db_session, acct, kind, D1, amount)
    assert _amounts(db_session, [D1, D3]) == [D(0), D(0)]


def test_trade_without_a_leg_is_a_flow(db_session):
    _trade(db_session, TransactionType.BUY, 10, 100, D1, fee="20", tax="0")
    _trade(db_session, TransactionType.SELL, 4, 150, D3, fee="10", tax="5")
    assert _amounts(db_session, [D1, D2, D3]) == [D(1020), D(1020), D(435)]


def test_sell_without_a_leg_alone_is_money_out(db_session):
    _trade(db_session, TransactionType.SELL, 4, 150, D1, fee="10", tax="5")
    assert _amounts(db_session, [D1]) == [D(-585)]


def test_points_paid_buy_counts(db_session):
    _trade(db_session, TransactionType.BUY, 2, 100, D1, points=True)
    assert _amounts(db_session, [D1]) == [D(200)]


def test_only_the_trade_without_a_leg_gets_a_synthetic_flow(db_session):
    acct = _account(db_session)
    legged = _trade(db_session, TransactionType.BUY, 1, 100, D1)
    bare = _trade(db_session, TransactionType.BUY, 3, 100, D1)
    _cash(db_session, acct, CashTxnType.BUY_SETTLE, D1, "-100", trade=legged)
    assert _amounts(db_session, [D1]) == [D(300)]
    _cash(db_session, acct, CashTxnType.BUY_SETTLE, D1, "-300", trade=bare)
    assert _amounts(db_session, [D1]) == [D(0)]


def _hrate(db, d, cur, rate):
    db.add(FXRate(date=d, currency=cur, rate_to_twd=D(rate), source="test"))
    db.commit()


def test_foreign_trade_uses_its_row_rate_then_the_holdings_lookup(db_session):
    t = _trade(db_session, TransactionType.BUY, 1, 100, D2, currency="USD", rate="32")
    assert _amounts(db_session, [D2]) == [D(3200)]
    t.fx_rate_to_twd = None
    db_session.commit()
    _rate(db_session, D1, "29")  # the cash table alone gives a trade no rate
    assert _amounts(db_session, [D2]) == [D(0)]
    _hrate(db_session, D1, "USD", "31")
    assert _amounts(db_session, [D2]) == [D(3100)]
    db_session.query(FXRate).delete()
    db_session.query(FxRate).delete()
    db_session.commit()
    out = flows_at(db_session, [D2])
    assert out[D2].amount == 0 and out[D2].known is True


def test_pence_trade_without_a_row_rate_converts_per_penny(db_session):
    _trade(db_session, TransactionType.BUY, 10, 500, D1, currency="GBp")
    _hrate(db_session, D1, "GBP", "40")
    assert _amounts(db_session, [D1]) == [D(2000)]


def test_usd_deposit_before_the_first_rate_counts_from_that_rate(db_session):
    acct = _account(db_session, currency="USD")
    _cash(db_session, acct, CashTxnType.DEPOSIT, D1, "100")
    assert _amounts(db_session, [D1, D2, D3]) == [D(0), D(0), D(0)]
    _rate(db_session, D3, "30")
    assert _amounts(db_session, [D1, D2, D3]) == [D(0), D(0), D(3000)]
    assert flows_at(db_session, [D1])[D1].known is True


def test_legs_in_an_inactive_account_do_not_count_as_a_leg(db_session):
    off = _account(db_session, active=False, nickname="Old")
    t = _trade(db_session, TransactionType.BUY, 10, 100, D1, fee="20")
    _cash(db_session, off, CashTxnType.BUY_SETTLE, D1, "-1000", trade=t)
    _cash(db_session, off, CashTxnType.FEE, D1, "-20", trade=t)
    assert _amounts(db_session, [D1]) == [D(1020)]


def test_short_trades_never_get_a_synthetic_flow(db_session):
    _trade(db_session, TransactionType.SELL, 5, 100, D1, side=PositionSide.SHORT)
    _trade(db_session, TransactionType.BUY, 5, 100, D2, side=PositionSide.SHORT)
    assert _amounts(db_session, [D1, D2, D3]) == [D(0), D(0), D(0)]


def test_a_lone_fee_row_is_not_a_settlement_leg(db_session):
    acct = _account(db_session)
    t = _trade(db_session, TransactionType.BUY, 10, 100, D1, fee="20")
    _cash(db_session, acct, CashTxnType.FEE, D1, "-20", trade=t)
    assert _amounts(db_session, [D1]) == [D(1020)]


def test_trade_date_is_the_stored_instants_date(db_session):
    when = datetime(2026, 3, 3, 0, 30, tzinfo=timezone(timedelta(hours=8)))
    t = _trade(db_session, TransactionType.BUY, 1, 100, D1, when=when)
    db_session.refresh(t)
    expected = networth_backfill_service._trade_date_of(t)
    out = flows_at(db_session, [expected - timedelta(days=1), expected])
    assert out[expected].amount == 100 and out[expected - timedelta(days=1)].amount == 0


def _cash_total(db, d):
    return cash_account_service.get_total_balance_in(db, "TWD", asof=d)[0]


def test_value_and_flow_move_together_on_the_cash_side(db_session):
    acct = _account(db_session)
    off = _account(db_session, active=False, nickname="Old")
    day = date(2026, 5, 10)
    before = day - timedelta(days=1)

    def delta(d):
        f = flows_at(db_session, [before, d])
        return _cash_total(db_session, d) - _cash_total(db_session, before), f[d].amount - f[before].amount

    _cash(db_session, acct, CashTxnType.DEPOSIT, day, "1000")
    dc, df = delta(day)
    assert dc - df == 0

    day = date(2026, 5, 11)
    before = day - timedelta(days=1)
    t = _trade(db_session, TransactionType.BUY, 10, 100, day, fee="20")
    _cash(db_session, acct, CashTxnType.BUY_SETTLE, day, "-1000", trade=t)
    _cash(db_session, acct, CashTxnType.FEE, day, "-20", trade=t)
    dc, df = delta(day)
    assert dc - df == -1020 and df == 0

    day = date(2026, 5, 12)
    before = day - timedelta(days=1)
    t = _trade(db_session, TransactionType.BUY, 10, 100, day, fee="20")
    _cash(db_session, off, CashTxnType.BUY_SETTLE, day, "-1000", trade=t)
    _cash(db_session, off, CashTxnType.FEE, day, "-20", trade=t)
    dc, df = delta(day)
    assert dc == 0 and df == 1020

    day = date(2026, 5, 13)
    before = day - timedelta(days=1)
    _cash(db_session, acct, CashTxnType.WITHDRAW, day, "-20000")
    month = FuturesStatementMonth(
        month=date(2026, 5, 1), month_end=day, accepted_sha256="b" * 64, accepted_at=NOW,
        open_positions=0, **{c: D(0) for c in MONTH_AMOUNTS},
    )
    month.a, month.b, month.m, month.total_equity = D(0), D(20000), D(20000), D(20000)
    db_session.add(month)
    db_session.commit()
    dc, df = delta(day)
    assert dc == -20000 and df == 0


def test_usd_deposit_converts_on_its_own_date(db_session):
    acct = _account(db_session, currency="USD")
    _rate(db_session, D1, "30")
    _rate(db_session, D3, "33")
    _cash(db_session, acct, CashTxnType.DEPOSIT, D1, "100")
    assert _amounts(db_session, [D1, D3]) == [D(3000), D(3000)]


def test_inactive_account_flows_are_left_out(db_session):
    acct = _account(db_session, active=False)
    _cash(db_session, acct, CashTxnType.DEPOSIT, D1, "10000")
    assert _amounts(db_session, [D1]) == [D(0)]


def test_futures_part_and_unknown_flag(db_session):
    month = FuturesStatementMonth(
        month=date(2026, 3, 1), month_end=date(2026, 3, 31), accepted_sha256="b" * 64, accepted_at=NOW,
        open_positions=0, **{c: D(0) for c in MONTH_AMOUNTS},
    )
    month.a, month.b, month.m, month.total_equity = D(50000), D(20000), D(70000), D(70000)
    db_session.add(month)
    day = FuturesStatementDay(
        statement_date=date(2026, 4, 10), accepted_sha256="a" * 64, accepted_at=NOW, open_positions=0,
        **{k: D(0) for k in DAY_AMOUNTS},
    )
    day.prev_balance, day.balance, day.deposits_net, day.total_equity = D(1), D(2), D(0), D(2)
    db_session.add(day)
    db_session.commit()
    out = flows_at(db_session, [date(2026, 2, 1), date(2026, 3, 31), date(2026, 4, 10)])
    assert out[date(2026, 2, 1)].amount == 0 and out[date(2026, 2, 1)].known
    assert out[date(2026, 3, 31)].amount == 70000 and out[date(2026, 3, 31)].known
    assert out[date(2026, 4, 10)].known is False


def test_first_later_rate_is_looked_up_once_per_currency(db_session, monkeypatch):
    from app.services import net_flow_service

    acct = _account(db_session, currency="USD")
    _cash(db_session, acct, CashTxnType.DEPOSIT, D1, "100")
    _cash(db_session, acct, CashTxnType.DEPOSIT, D2, "200")
    _rate(db_session, D3, "30")
    seen = []
    real = db_session.execute

    def spy(stmt, *a, **k):
        text = str(stmt)
        if "FROM fx_rate " in text and "<=" not in text:
            seen.append(text)
        return real(stmt, *a, **k)

    monkeypatch.setattr(db_session, "execute", spy)
    assert _amounts(db_session, [D2, D3]) == [D(0), D(9000)]
    assert len(seen) == 1
