"""Unit tests for broker_sync posting: the report, the confirmed write, what goes to review, and the undo.

Every symbol, quantity, price and amount here is invented. Staged figures are multiples of a power of two (.25,
.5, .125): SQLite keeps the staging columns as floats, and a figure like 0.03 would come back with more decimals
than the ledger keeps, which is itself a reason for review. PostgreSQL keeps them exact.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from cryptography.fernet import Fernet
from sqlalchemy.orm import sessionmaker

from shared_lib.plaid_link.cipher import TokenCipher

from app.cli.broker_sync import main as cli_main
from app.models.broker_sync import (
    BrokerConnection,
    BrokerConnectionAccount,
    BrokerPostingBatch,
    BrokerSourceHolding,
    BrokerSourceTransaction,
    BrokerSyncRun,
)
from app.models.fx_rate import FXRate
from app.models.portfolio import BrokerCashFlow, PositionSide, Transaction, TransactionType
from app.services.broker_sync import posting
from app.services.broker_sync.connections import ConnectionBusy, preflight
from app.services.broker_sync.locks import connection_sync_lock
from app.services.broker_sync.positions import compare_positions
from app.services.broker_sync.posting import (
    NotPostable,
    NotUndoable,
    cash_flow_fingerprint,
    post,
    review_posting,
    review_undo,
    transaction_fingerprint,
    undo,
)

ACCOUNT = "acct-secret-source-id-551"
WINDOW = (date(2024, 12, 22), date(2026, 12, 22))
RATE = Decimal("32.10000000")
_CIPHER = TokenCipher(Fernet.generate_key())
BUY, SELL = TransactionType.BUY, TransactionType.SELL


# ---- building blocks ----


def _connection(
    db, *, broker="SCHWAB", environment="production", status="active", automatic=True, history="complete"
) -> BrokerConnection:
    conn = preflight(db, _CIPHER, broker=broker, environment=environment)
    conn.access_token_enc = _CIPHER.encrypt("access-invented-0002")
    conn.item_id_enc = _CIPHER.encrypt("item-invented-0002")
    conn.status = status
    conn.automatic = automatic
    conn.history_status = history
    db.add(
        BrokerConnectionAccount(
            connection_id=conn.id, source_account_id=ACCOUNT, mask="1001", name="Brokerage 1",
            type="investment", subtype="brokerage", enabled=True,
        )
    )
    db.commit()
    return conn


def _rates(db, first=date(2026, 5, 25), days=40) -> None:
    for offset in range(days):
        db.add(FXRate(currency="USD", date=first + timedelta(days=offset), rate_to_twd=RATE))
    db.commit()


def _run(db, conn, kind, *, window=WINDOW, result="ok", complete=True, accounts=(ACCOUNT,)) -> BrokerSyncRun:
    run = BrokerSyncRun(
        connection_id=conn.id, kind=kind, result=result, complete_fetch=complete,
        window_start=window[0] if kind == "transactions" else None,
        window_end=window[1] if kind == "transactions" else None,
        requested_accounts=json.dumps(list(accounts)),
    )
    db.add(run)
    db.commit()
    return run


def _holdings(db, conn, positions: dict[str, str], cash: str | None, **run_kwargs) -> BrokerSyncRun:
    run = _run(db, conn, "holdings", **run_kwargs)
    for symbol, quantity in positions.items():
        db.add(BrokerSourceHolding(
            run_id=run.id, connection_id=conn.id, source_account_id=ACCOUNT, symbol=symbol,
            security_type="etf", quantity=Decimal(quantity), currency="USD", state="staged",
        ))
    if cash is not None:
        db.add(BrokerSourceHolding(
            run_id=run.id, connection_id=conn.id, source_account_id=ACCOUNT, symbol="CUR:USD",
            security_type="cash", quantity=Decimal(cash), currency="USD", state="staged",
        ))
    db.commit()
    return run


_COUNTER = iter(range(1, 10_000))


def _staged(
    db, conn, run, kind, *, symbol="ZZZT", quantity="10", price="12.5", fees="0", amount=None,
    posting=date(2026, 6, 9), when="2026-06-08T00:00:00Z", security_type="etf", source_id=None,
    state="staged", account=ACCOUNT, currency="USD",
) -> BrokerSourceTransaction:
    quantity, price, fees = Decimal(quantity), Decimal(price), Decimal(fees)
    if amount is None:
        amount = quantity * price + fees  # a sell carries a negative quantity, so this is negative for it
    row = BrokerSourceTransaction(
        connection_id=conn.id,
        source_transaction_id=source_id or f"src-{next(_COUNTER):05d}",
        source_account_id=account, source_type=kind, source_subtype=kind, kind=kind,
        symbol=symbol, security_type=security_type, quantity=quantity, price=price,
        amount=Decimal(amount), fees=fees, currency=currency, posting_date=posting,
        transaction_datetime=when, first_seen_run_id=run.id, last_seen_run_id=run.id, state=state,
        raw_json="{}" if state == "error" else None,
    )
    db.add(row)
    db.commit()
    return row


def _deposit(db, conn, run, amount="1000", posting=date(2026, 6, 4), **kwargs) -> BrokerSourceTransaction:
    return _staged(
        db, conn, run, "deposit", symbol="CUR:USD", quantity="0", price="0", amount=f"-{amount}",
        posting=posting, when=None, security_type="cash", **kwargs,
    )


def _ledger_trade(db, *, broker="FIRSTRADE", symbol="ZZZT", type_=BUY, quantity="10", price="12.5",
                  day=date(2026, 6, 8), fee="0", adjustment_kind=None) -> Transaction:
    row = Transaction(
        broker=broker, symbol=symbol, market="US", type=type_, position_side=PositionSide.LONG,
        quantity=Decimal(quantity), price=Decimal(price), currency="USD", fx_rate_to_twd=RATE,
        fee=Decimal(fee), tax=Decimal("0"), adjustment_kind=adjustment_kind,
        trade_date=datetime(day.year, day.month, day.day, tzinfo=timezone.utc),
    )
    db.add(row)
    db.commit()
    return row


def _scenario(db, *, cash="884.75", held=None):
    """A deposit, a buy that is still held, and a buy and a sell that close each other."""
    conn = _connection(db)
    _rates(db)
    run = _run(db, conn, "transactions")
    rows = [
        _deposit(db, conn, run),
        _staged(db, conn, run, "buy"),
        _staged(db, conn, run, "buy", symbol="QQQX", quantity="5", price="20",
                posting=date(2026, 6, 10), when="2026-06-09T00:00:00Z"),
        _staged(db, conn, run, "sell", symbol="QQQX", quantity="-5", price="22", fees="0.25",
                posting=date(2026, 6, 12), when="2026-06-11T00:00:00Z"),
    ]
    _holdings(db, conn, held if held is not None else {"ZZZT": "10"}, cash)
    return conn, run, rows


def _ledger(db) -> list[tuple]:
    trades = [tuple(row) for row in db.query(*Transaction.__table__.columns).order_by(Transaction.id)]
    flows = [tuple(row) for row in db.query(*BrokerCashFlow.__table__.columns).order_by(BrokerCashFlow.id)]
    return trades + flows


def _states(db, conn) -> list[tuple]:
    rows = db.query(BrokerSourceTransaction).filter_by(connection_id=conn.id).order_by(BrokerSourceTransaction.id)
    return [
        (row.id, row.state, row.reason, row.ledger_transaction_id, row.ledger_cash_flow_id, row.trade_date,
         row.trade_date_source, row.posting_batch_id)
        for row in rows
    ]


def _refused(db, conn, match, *, confirm="0" * 12, accept=()):
    ledger, states = _ledger(db), _states(db, conn)
    with pytest.raises(NotPostable, match=match):
        post(db, conn, confirm=confirm, accept=accept)
    db.commit()  # nothing may be left behind for a later commit either
    assert _ledger(db) == ledger
    assert _states(db, conn) == states
    assert db.query(BrokerPostingBatch).count() == 0


def _value(db, conn, accept=()) -> str:
    """The value of the batch planned now, also when the report withholds it because of a blocker."""
    db.rollback()
    try:
        plan = posting._build_plan(db, conn, frozenset(accept))
        return posting.confirmation_value(conn, plan, frozenset(accept))
    finally:
        db.rollback()


def _post(db, conn, accept=()):
    report = review_posting(db, conn, accept=accept)
    assert report.blockers == ()
    return post(db, conn, confirm=report.confirmation, accept=accept)


# ---- the report and the write ----


def test_the_report_writes_nothing_and_shows_what_the_write_then_does(db_session):
    conn, run, (deposit, buy, buy2, sell) = _scenario(db_session)
    ledger, states = _ledger(db_session), _states(db_session, conn)

    report = review_posting(db_session, conn)

    assert _ledger(db_session) == ledger == []
    assert _states(db_session, conn) == states
    assert db_session.query(BrokerPostingBatch).count() == 0
    assert report.blockers == () and report.review == ()
    assert [(row.staged_id, row.kind, row.target) for row in report.rows] == [
        (deposit.id, "deposit", "broker_cash_flows"),
        (buy.id, "buy", "transactions"),
        (buy2.id, "buy", "transactions"),
        (sell.id, "sell", "transactions"),
    ]
    assert len(report.confirmation) == 12
    assert [line.kind for line in report.before.positions.lines] == ["source_only"]
    assert [(line.symbol, line.kind) for line in report.after.positions.lines] == [("ZZZT", "equal")]
    assert report.before.cash.ledger == 0
    assert report.after.cash.ledger == report.after.cash.source == Decimal("884.75")
    assert report.after.cash.agrees
    assert (report.before.realized.broker_events, report.after.realized.broker_events) == (0, 1)
    [change] = report.realized_changes
    assert (change.symbol, change.broker, change.before) == ("QQQX", "SCHWAB", None)
    assert change.after == report.after.realized.broker_total

    written = post(db_session, conn, confirm=report.confirmation)

    assert written.batch_id is not None
    trades = db_session.query(Transaction).order_by(Transaction.id).all()
    assert [
        (t.symbol, t.market, t.type, t.position_side, t.quantity, t.price, t.fee, t.tax, t.currency, t.broker,
         t.trade_date.date(), t.fx_rate_to_twd, t.adjustment_kind)
        for t in trades
    ] == [
        ("ZZZT", "US", BUY, PositionSide.LONG, Decimal("10"), Decimal("12.5"), 0, 0, "USD", "SCHWAB",
         date(2026, 6, 8), RATE, None),
        ("QQQX", "US", BUY, PositionSide.LONG, Decimal("5"), Decimal("20"), 0, 0, "USD", "SCHWAB",
         date(2026, 6, 9), RATE, None),
        ("QQQX", "US", SELL, PositionSide.LONG, Decimal("5"), Decimal("22"), Decimal("0.25"), 0, "USD", "SCHWAB",
         date(2026, 6, 11), RATE, None),
    ]
    assert [t.import_fingerprint for t in trades] == [
        transaction_fingerprint("SCHWAB", row.source_transaction_id) for row in (buy, buy2, sell)
    ]
    [flow] = db_session.query(BrokerCashFlow).all()
    assert (flow.broker, flow.date, flow.type, flow.amount, flow.currency, flow.fx_rate_to_twd) == (
        "SCHWAB", date(2026, 6, 4), "deposit", Decimal("1000"), "USD", RATE,
    )
    assert flow.import_fingerprint == cash_flow_fingerprint("SCHWAB", deposit.source_transaction_id)

    [batch] = db_session.query(BrokerPostingBatch).all()
    assert (batch.id, batch.connection_id, batch.transactions_run_id, batch.rows_posted, batch.undone_at) == (
        written.batch_id, conn.id, run.id, 4, None,
    )
    assert batch.confirmation == report.confirmation
    assert _states(db_session, conn) == [
        (deposit.id, "posted", None, None, flow.id, None, None, batch.id),
        (buy.id, "posted", None, trades[0].id, None, date(2026, 6, 8), "owner_confirmed", batch.id),
        (buy2.id, "posted", None, trades[1].id, None, date(2026, 6, 9), "owner_confirmed", batch.id),
        (sell.id, "posted", None, trades[2].id, None, date(2026, 6, 11), "owner_confirmed", batch.id),
    ]
    positions = compare_positions(db_session, conn)
    assert [(line.symbol, line.kind, line.bound) for line in positions.lines] == [("ZZZT", "equal", 0)]
    assert written.after.cash.ledger == Decimal("884.75") and written.after.cash.agrees


def test_a_second_run_finds_nothing_to_post(db_session):
    conn, _run_, _rows = _scenario(db_session)
    first = review_posting(db_session, conn)
    post(db_session, conn, confirm=first.confirmation)
    ledger, states = _ledger(db_session), _states(db_session, conn)

    again = review_posting(db_session, conn)

    assert again.rows == () and again.review == () and again.blockers == ()
    assert again.confirmation is None
    for value in (first.confirmation, "0" * 12):
        with pytest.raises(NotPostable, match="nothing to post"):
            post(db_session, conn, confirm=value)
    assert _ledger(db_session) == ledger and _states(db_session, conn) == states
    assert db_session.query(BrokerPostingBatch).count() == 1


def test_another_confirmation_value_writes_nothing(db_session):
    conn, _run_, _rows = _scenario(db_session)
    _refused(db_session, conn, "confirmation value does not match")
    _refused(db_session, conn, "confirmation value does not match", confirm="")


def test_the_value_no_longer_fits_once_the_ledger_changed(db_session):
    conn, _run_, _rows = _scenario(db_session)
    report = review_posting(db_session, conn)
    # A row of another broker in a symbol of the batch: realized P&L pools it, so the report is out of date.
    _ledger_trade(db_session, symbol="QQQX", quantity="1", day=date(2026, 3, 2))

    _refused(db_session, conn, "confirmation value does not match", confirm=report.confirmation)

    assert review_posting(db_session, conn).confirmation != report.confirmation


def test_a_new_fetch_makes_the_value_stale(db_session):
    conn, _run_, rows = _scenario(db_session)
    report = review_posting(db_session, conn)
    later = _run(db_session, conn, "transactions")
    for row in rows:
        row.last_seen_run_id = later.id
    db_session.commit()

    _refused(db_session, conn, "confirmation value does not match", confirm=report.confirmation)


# ---- who may post ----


@pytest.mark.parametrize(
    "kwargs, match",
    [
        ({"environment": "sandbox", "automatic": False}, "only a production connection"),
        ({"status": "login_required"}, "connection is not active"),
        ({"automatic": False}, "not the broker's automatic source"),
        ({"history": "partial"}, "history is not confirmed complete"),
        ({"broker": "FIRSTRADE"}, "posting is not set up for FIRSTRADE"),
    ],
    ids=["sandbox", "inactive", "not-automatic", "history-partial", "broker-not-set-up"],
)
def test_only_a_production_automatic_connection_with_complete_history_posts(db_session, kwargs, match):
    conn = _connection(db_session, **kwargs)
    _rates(db_session)
    run = _run(db_session, conn, "transactions")
    _staged(db_session, conn, run, "buy")
    _holdings(db_session, conn, {"ZZZT": "10"}, "-125")

    report = review_posting(db_session, conn)

    assert any(match in blocker for blocker in report.blockers)
    assert report.confirmation is None and report.after is None
    _refused(db_session, conn, match)
    _refused(db_session, conn, match, confirm=_value(db_session, conn))


@pytest.mark.parametrize(
    "tx, holdings, match",
    [
        ({"complete": False}, {}, "latest transactions fetch is not a complete one"),
        ({"result": "error"}, {}, "latest transactions fetch is not a complete one"),
        ({"accounts": ("another-account",)}, {}, "transactions fetch does not cover the enabled accounts"),
        ({}, {"complete": False}, "latest holdings fetch is not a complete one"),
        ({}, {"accounts": ("another-account",)}, "holdings fetch does not cover the enabled accounts"),
    ],
    ids=["tx-incomplete", "tx-failed", "tx-other-accounts", "holdings-incomplete", "holdings-other-accounts"],
)
def test_the_latest_fetches_have_to_be_complete_and_cover_the_enabled_accounts(db_session, tx, holdings, match):
    conn = _connection(db_session)
    _rates(db_session)
    good = _run(db_session, conn, "transactions")
    _staged(db_session, conn, good, "buy")
    _holdings(db_session, conn, {"ZZZT": "10"}, "-125")
    if tx:
        _run(db_session, conn, "transactions", **tx)
    if holdings:
        _holdings(db_session, conn, {"ZZZT": "10"}, "-125", **holdings)

    assert any(match in blocker for blocker in review_posting(db_session, conn).blockers)
    _refused(db_session, conn, match)


def test_a_row_that_could_not_be_read_stops_the_batch(db_session):
    conn, run, _rows = _scenario(db_session)
    db_session.add(BrokerSourceTransaction(
        connection_id=conn.id, source_transaction_id="src-unreadable", source_account_id=ACCOUNT,
        source_type="buy", kind="buy", first_seen_run_id=run.id, last_seen_run_id=run.id, state="error",
        reason="quantity is not a number", raw_json="{}",
    ))
    db_session.commit()

    assert any("could not be read" in blocker for blocker in review_posting(db_session, conn).blockers)
    _refused(db_session, conn, "could not be read")


def test_a_day_without_an_exchange_rate_stops_the_batch(db_session):
    conn, run, _rows = _scenario(db_session)
    _staged(db_session, conn, run, "buy", symbol="YYYT", quantity="1", price="3",
            posting=date(2026, 8, 4), when="2026-08-03T00:00:00Z")

    report = review_posting(db_session, conn)

    assert any("no USD exchange rate is stored for 1 day(s) (2026-08-03)" in b for b in report.blockers)
    _refused(db_session, conn, "exchange rate")


def test_rows_of_an_account_that_is_not_enabled_are_left_alone(db_session):
    conn, run, _rows = _scenario(db_session)
    other = _staged(db_session, conn, run, "buy", symbol="YYYT", account="acct-not-enabled")

    report = review_posting(db_session, conn)
    assert report.left_alone == 1 and len(report.rows) == 4
    post(db_session, conn, confirm=report.confirmation)

    db_session.refresh(other)
    assert (other.state, other.ledger_transaction_id) == ("staged", None)


# ---- what goes to review ----


@pytest.mark.parametrize("kind", ["dividend", "interest", "fee", "tax", "withdrawal", "transfer", "other"])
def test_every_other_kind_goes_to_review_and_its_cash_is_counted_as_not_in_the_ledger(db_session, kind):
    conn, run, rows = _scenario(db_session, cash="887.75")
    extra = _staged(db_session, conn, run, kind, symbol="ZZZT", quantity="0", price="0", amount="-3",
                    posting=date(2026, 6, 15), when=None)

    report = review_posting(db_session, conn)

    [review] = report.review
    assert (review.staged_id, review.lookalike_only) == (extra.id, False)
    assert review.reason == f"kind {kind} is not posted in this version"
    assert len(report.rows) == 4
    assert report.after.cash.unposted == Decimal("3") and report.after.cash.agrees
    post(db_session, conn, confirm=report.confirmation)

    db_session.refresh(extra)
    assert (extra.state, extra.reason, extra.ledger_transaction_id, extra.ledger_cash_flow_id) == (
        "review", review.reason, None, None,
    )
    assert db_session.query(Transaction).count() == 3 and db_session.query(BrokerCashFlow).count() == 1
    # Still nothing to post next time, and the same decision does not need a second confirmation to stay.
    again = review_posting(db_session, conn)
    assert again.rows == () and [row.staged_id for row in again.review] == [extra.id]


@pytest.mark.parametrize(
    "kwargs, reason",
    [
        ({"when": None}, "the source gave no transaction datetime"),
        ({"when": "2026-06-05T00:00:00Z"}, "the market day before the posting date 2026-06-09 is 2026-06-08"),
        ({"when": "2026-06-09T00:00:00Z"}, "the transaction datetime says 2026-06-09"),
        ({"when": "not-a-date"}, "the transaction datetime is not a date"),
        ({"security_type": None}, "the security's type is not known"),
        ({"security_type": "mutual fund"}, "security type mutual fund is not posted"),
        ({"security_type": "derivative"}, "security type derivative is not posted"),
        ({"symbol": None}, "the row names no symbol"),
        ({"symbol": "  "}, "the row names no symbol"),
        ({"symbol": "ZZZ.T"}, "a ticker with a dot is not posted in this version"),
        ({"currency": "CAD"}, "currency CAD is not the USD"),
        ({"quantity": "10.123456789", "amount": "126.54"}, "more decimals than the ledger keeps"),
        ({"price": "12.50001", "amount": "125"}, "more decimals than the ledger keeps"),
        ({"fees": "0.001", "amount": "125"}, "more decimals than the ledger keeps"),
        ({"amount": "125.01"}, "price x quantity and fees do not give the amount"),
        ({"quantity": "-10", "amount": "125"}, "does not have the sign of a buy"),
        ({"amount": "-125"}, "does not have the sign of a buy"),
        ({"price": "-12.5", "amount": "125"}, "price or fees is negative"),
    ],
)
def test_a_trade_that_raises_a_doubt_goes_to_review(db_session, kwargs, reason):
    conn = _connection(db_session)
    _rates(db_session)
    run = _run(db_session, conn, "transactions")
    row = _staged(db_session, conn, run, "buy", **kwargs)
    _holdings(db_session, conn, {}, None)

    report = review_posting(db_session, conn)

    assert report.rows == ()
    [review] = report.review
    assert review.staged_id == row.id and reason in review.reason
    assert not review.lookalike_only


@pytest.mark.parametrize(
    "kwargs, reason",
    [
        ({"amount": "1000"}, "does not have the sign of money received"),
        ({"amount": "-1000.00001"}, "more decimals than the ledger keeps"),
        ({"quantity": "2"}, "a deposit carries no quantity"),
        ({"currency": "CAD"}, "currency CAD is not the USD"),
    ],
)
def test_a_deposit_that_raises_a_doubt_goes_to_review(db_session, kwargs, reason):
    conn = _connection(db_session)
    _rates(db_session)
    run = _run(db_session, conn, "transactions")
    values = dict(symbol=None, quantity="0", price="0", amount="-1000", posting=date(2026, 6, 4), when=None,
                  security_type=None)
    values.update(kwargs)
    row = _staged(db_session, conn, run, "deposit", **values)
    _holdings(db_session, conn, {}, None)

    [review] = review_posting(db_session, conn).review

    assert review.staged_id == row.id and reason in review.reason


def test_the_ticker_is_written_as_the_source_gives_it_apart_from_case_and_spaces(db_session):
    conn = _connection(db_session)
    _rates(db_session)
    run = _run(db_session, conn, "transactions")
    _staged(db_session, conn, run, "buy", symbol=" zzzt ")
    _holdings(db_session, conn, {"ZZZT": "10"}, "-125")

    _post(db_session, conn)

    assert [row.symbol for row in db_session.query(Transaction)] == ["ZZZT"]


def test_a_trade_day_on_a_market_holiday_is_not_guessed(db_session):
    conn = _connection(db_session)
    _rates(db_session, first=date(2026, 6, 28), days=14)
    run = _run(db_session, conn, "transactions")
    # 2026-07-03 is the day Independence Day is observed: the market day before Monday the 6th is Thursday the 2nd.
    holiday = _staged(db_session, conn, run, "buy", posting=date(2026, 7, 6), when="2026-07-03T00:00:00Z")
    thursday = _staged(db_session, conn, run, "buy", posting=date(2026, 7, 6), when="2026-07-02T00:00:00Z")
    _holdings(db_session, conn, {"ZZZT": "10"}, "-125")

    report = review_posting(db_session, conn)

    assert [row.staged_id for row in report.rows] == [thursday.id]
    assert [row.staged_id for row in report.review] == [holiday.id]


def test_a_row_the_source_no_longer_returns_is_not_posted(db_session):
    conn, run, rows = _scenario(db_session, cash="1009.75", held={})
    later = _run(db_session, conn, "transactions")
    for row in rows:
        if row is not rows[1]:
            row.last_seen_run_id = later.id
    db_session.commit()

    report = review_posting(db_session, conn)

    [review] = report.review
    assert (review.staged_id, review.reason) == (rows[1].id, "a later complete fetch no longer returned the row")
    assert len(report.rows) == 3


def test_a_review_row_is_judged_again_when_the_doubt_is_gone(db_session):
    conn = _connection(db_session)
    _rates(db_session)
    run = _run(db_session, conn, "transactions")
    row = _staged(db_session, conn, run, "buy", security_type=None)
    _holdings(db_session, conn, {"ZZZT": "10"}, "-125")
    first = review_posting(db_session, conn)
    post(db_session, conn, confirm=first.confirmation)
    db_session.refresh(row)
    assert row.state == "review"

    row.security_type = "etf"  # the next sync learnt it
    db_session.commit()
    second = review_posting(db_session, conn)

    assert [planned.staged_id for planned in second.rows] == [row.id] and second.review == ()
    post(db_session, conn, confirm=second.confirmation)
    db_session.refresh(row)
    assert (row.state, row.reason) == ("posted", None)


# ---- half a cent ----


def test_an_amount_the_source_rounded_to_the_cent_is_within_the_allowed_difference(db_session):
    conn = _connection(db_session)
    _rates(db_session)
    run = _run(db_session, conn, "transactions")
    _deposit(db_session, conn, run, amount="100")
    _staged(db_session, conn, run, "buy", quantity="2", price="10")
    # 2 x 10.3125 is 20.625; the source says 20.62. The ledger keeps price and quantity, so its cash is 20.625.
    _staged(db_session, conn, run, "sell", quantity="-2", price="10.3125", amount="-20.62",
            posting=date(2026, 6, 12), when="2026-06-11T00:00:00Z")
    _holdings(db_session, conn, {}, "100.62")

    report = review_posting(db_session, conn)

    assert report.review == () and report.blockers == ()
    assert report.after.cash.ledger == Decimal("100.625")
    # SQLite keeps the staged figures as floats, so the half cent is not exact here; PostgreSQL keeps it exact.
    assert abs(report.after.cash.difference + Decimal("0.005")) < Decimal("0.000000001")
    assert report.after.cash.bound == Decimal("0.010") and report.after.cash.agrees
    post(db_session, conn, confirm=report.confirmation)


def test_cash_that_differs_by_more_stops_the_batch(db_session):
    conn, _run_, _rows = _scenario(db_session, cash="885.75")

    report = review_posting(db_session, conn)

    assert report.confirmation is None
    assert report.blockers == ("the broker's USD cash would not equal the source's after the batch",)
    assert not report.after.cash.agrees
    _refused(db_session, conn, "cash would not equal", confirm=_value(db_session, conn))


def test_a_position_that_would_not_equal_the_sources_stops_the_batch(db_session):
    conn, _run_, _rows = _scenario(db_session, held={"ZZZT": "11"})

    report = review_posting(db_session, conn)

    assert report.confirmation is None
    assert report.blockers == ("1 position(s) would not equal the source's after the batch",)
    _refused(db_session, conn, "would not equal the source's", confirm=_value(db_session, conn))


def test_a_sell_of_more_than_this_brokers_rows_hold_stops_the_batch(db_session):
    conn = _connection(db_session)
    _rates(db_session)
    run = _run(db_session, conn, "transactions")
    _ledger_trade(db_session, broker="FIRSTRADE", quantity="20", day=date(2026, 3, 2))  # held elsewhere
    _staged(db_session, conn, run, "sell", quantity="-10", posting=date(2026, 6, 12), when="2026-06-11T00:00:00Z")
    _holdings(db_session, conn, {}, "125")

    report = review_posting(db_session, conn)

    assert any("sell more than this broker's rows hold" in blocker for blocker in report.blockers)
    _refused(db_session, conn, "sell more than this broker's rows hold", confirm=_value(db_session, conn))


def test_a_position_with_a_row_in_review_is_not_required_to_be_equal(db_session):
    conn, run, _rows = _scenario(db_session, cash="864.75", held={"ZZZT": "10", "YYYT": "2"})
    waiting = _staged(db_session, conn, run, "buy", symbol="YYYT", quantity="2", price="10", security_type=None)

    report = review_posting(db_session, conn)

    assert report.blockers == () and [row.staged_id for row in report.review] == [waiting.id]
    assert {line.symbol: line.kind for line in report.after.positions.lines} == {
        "YYYT": "source_only", "ZZZT": "equal",
    }
    assert report.after.cash.unposted == Decimal("-20") and report.after.cash.agrees


# ---- look-alikes ----


def test_a_row_of_any_broker_that_looks_like_the_trade_sends_it_to_review_until_accepted(db_session):
    conn, _run_, (_deposit_, buy, _buy2, _sell) = _scenario(db_session)
    _ledger_trade(db_session, broker="FIRSTRADE", day=date(2026, 6, 11), price="13")  # 3 days later

    report = review_posting(db_session, conn)

    [review] = report.review
    assert review.staged_id == buy.id and review.lookalike_only and not review.in_ledger
    assert "1 ledger row(s) look like this trade" in review.reason
    assert len(report.rows) == 3
    # The row is this broker's own trade: its shares and cash are still missing from the ledger.
    assert report.after.cash.unposted == Decimal("-125") and report.after.cash.agrees

    accepted = review_posting(db_session, conn, accept=[buy.id])

    assert accepted.review == () and len(accepted.rows) == 4
    assert accepted.confirmation != report.confirmation
    _refused(db_session, conn, "confirmation value does not match", confirm=accepted.confirmation)  # without accept
    post(db_session, conn, confirm=accepted.confirmation, accept=[buy.id])
    assert db_session.query(Transaction).filter_by(broker="SCHWAB").count() == 3


@pytest.mark.parametrize(
    "kwargs",
    [
        {"day": date(2026, 6, 12)},                 # four days away
        {"quantity": "10.0001"},                    # another quantity at four decimals
        {"type_": SELL},                            # the other side
        {"symbol": "YYYT"},                         # another symbol
        {"adjustment_kind": "rounding_residue", "price": "0"},
    ],
    ids=["four-days", "quantity", "side", "symbol", "adjustment"],
)
def test_what_does_not_look_like_the_trade(db_session, kwargs):
    conn, _run_, _rows = _scenario(db_session)
    _ledger_trade(db_session, broker="FIRSTRADE", day=date(2026, 3, 2), quantity="50", symbol=kwargs.get("symbol", "ZZZT"))
    _ledger_trade(db_session, broker="FIRSTRADE", **kwargs)

    assert review_posting(db_session, conn).review == ()


def test_a_look_alike_among_this_brokers_own_rows_counts_as_in_the_ledger(db_session):
    conn, _run_, (_deposit_, buy, _buy2, _sell) = _scenario(db_session)
    _ledger_trade(db_session, broker="SCHWAB", day=date(2026, 6, 8))  # entered by hand or from a file

    report = review_posting(db_session, conn)

    [review] = report.review
    assert review.staged_id == buy.id and review.lookalike_only and review.in_ledger
    assert report.blockers == () and report.after.cash.unposted == 0 and report.after.cash.agrees
    assert [(line.symbol, line.kind) for line in report.after.positions.lines] == [("ZZZT", "equal")]


def test_a_cash_flow_that_looks_like_the_deposit_sends_it_to_review(db_session):
    conn, _run_, (deposit, *_rest) = _scenario(db_session)
    db_session.add(BrokerCashFlow(
        broker="IB", date=date(2026, 6, 7), type="deposit", amount=Decimal("1000"), currency="USD",
        fx_rate_to_twd=RATE,
    ))
    db_session.add(BrokerCashFlow(  # another amount, another type: neither looks like it
        broker="IB", date=date(2026, 6, 4), type="deposit", amount=Decimal("1000.01"), currency="USD",
        fx_rate_to_twd=RATE,
    ))
    db_session.add(BrokerCashFlow(
        broker="IB", date=date(2026, 6, 4), type="interest", amount=Decimal("1000"), currency="USD",
        fx_rate_to_twd=RATE,
    ))
    db_session.commit()

    report = review_posting(db_session, conn)

    [review] = report.review
    assert review.staged_id == deposit.id and review.lookalike_only
    assert "1 ledger row(s) look like this deposit" in review.reason
    accepted = review_posting(db_session, conn, accept=[deposit.id])
    assert accepted.review == () and len(accepted.rows) == 4


def test_only_a_waiting_row_with_a_look_alike_can_be_accepted(db_session):
    conn, _run_, (_deposit_, buy, _buy2, _sell) = _scenario(db_session)

    report = review_posting(db_session, conn, accept=[buy.id, 9_999])

    assert f"row {buy.id} has no look-alike in the ledger that can be accepted" in report.blockers
    assert "no waiting row has the id(s) 9999" in report.blockers
    _refused(db_session, conn, "no look-alike", accept=[buy.id])


def test_two_source_rows_alike_are_two_trades(db_session):
    """A buy of the same quantity two days running: each has its own source id, both are posted."""
    conn = _connection(db_session)
    _rates(db_session)
    run = _run(db_session, conn, "transactions")
    _staged(db_session, conn, run, "buy")
    _holdings(db_session, conn, {"ZZZT": "10"}, "-125")
    _post(db_session, conn)
    later = _run(db_session, conn, "transactions")
    for row in db_session.query(BrokerSourceTransaction):
        row.last_seen_run_id = later.id
    second = _staged(db_session, conn, later, "buy", posting=date(2026, 6, 10), when="2026-06-09T00:00:00Z")
    _holdings(db_session, conn, {"ZZZT": "20"}, "-250")

    report = review_posting(db_session, conn)

    assert report.review == () and [row.staged_id for row in report.rows] == [second.id]
    post(db_session, conn, confirm=report.confirmation)
    assert db_session.query(Transaction).count() == 2


# ---- never twice ----


def test_the_same_rows_under_new_ids_are_not_posted_again(db_session):
    conn, _run_, old = _scenario(db_session)
    _post(db_session, conn)
    ledger = _ledger(db_session)
    # The source hands out new ids: a complete fetch returns the same four rows as new ones and none of the old.
    later = _run(db_session, conn, "transactions")
    new = [
        _deposit(db_session, conn, later),
        _staged(db_session, conn, later, "buy"),
        _staged(db_session, conn, later, "buy", symbol="QQQX", quantity="5", price="20",
                posting=date(2026, 6, 10), when="2026-06-09T00:00:00Z"),
        _staged(db_session, conn, later, "sell", symbol="QQQX", quantity="-5", price="22", fees="0.25",
                posting=date(2026, 6, 12), when="2026-06-11T00:00:00Z"),
    ]
    _holdings(db_session, conn, {"ZZZT": "10"}, "884.75")

    report = review_posting(db_session, conn, accept=[row.id for row in new])

    assert report.rows == ()
    assert [(row.staged_id, row.lookalike_only, row.in_ledger) for row in report.review] == [
        (row.id, False, True) for row in new
    ]
    assert all("broker sync wrote" in row.reason for row in report.review)
    assert all(f"row {row.id} has no look-alike in the ledger that can be accepted" in report.blockers for row in new)
    assert report.posted_gone == 4

    plain = review_posting(db_session, conn)
    assert plain.blockers == () and plain.rows == () and plain.after.cash.agrees
    post(db_session, conn, confirm=plain.confirmation)

    assert _ledger(db_session) == ledger
    assert [row.state for row in new] == ["review"] * 4
    assert [row.state for row in old] == ["posted"] * 4
    assert db_session.query(BrokerPostingBatch).count() == 1


def test_a_second_connection_of_the_broker_does_not_post_what_the_first_did(db_session):
    first, _run_, old = _scenario(db_session)
    _post(db_session, first)
    ledger = _ledger(db_session)
    first.automatic = False
    first.status = "disabled"
    db_session.commit()
    second = _connection(db_session)
    run = _run(db_session, second, "transactions")
    same_id = _staged(db_session, second, run, "buy", source_id=old[1].source_transaction_id)
    new_id = _staged(db_session, second, run, "sell", symbol="QQQX", quantity="-5", price="22", fees="0.25",
                     posting=date(2026, 6, 12), when="2026-06-11T00:00:00Z")
    _holdings(db_session, second, {"ZZZT": "10"}, "884.75")

    report = review_posting(db_session, second, accept=[same_id.id, new_id.id])

    assert report.rows == ()
    reasons = {row.staged_id: row.reason for row in report.review}
    assert "the ledger already holds a row written for this source id" in reasons[same_id.id]
    assert "broker sync wrote" in reasons[new_id.id]
    assert len(report.blockers) == 2  # neither can be accepted
    plain = review_posting(db_session, second)
    post(db_session, second, confirm=plain.confirmation)
    assert _ledger(db_session) == ledger


def test_a_ledger_row_with_the_fingerprint_is_never_written_twice(db_session):
    """Whatever the planner thought: the ledger's unique fingerprint refuses the row and the batch with it."""
    conn, _run_, (_deposit_, buy, _buy2, _sell) = _scenario(db_session)
    report = review_posting(db_session, conn)
    real = posting._ledger_for

    def blind(db, connection):
        ledger = real(db, connection)
        return posting.replace(ledger, trade_fingerprints=frozenset(), trades=())

    stray = _ledger_trade(db_session, broker="SCHWAB", symbol="VVVT", day=date(2026, 1, 5))
    stray.import_fingerprint = transaction_fingerprint("SCHWAB", buy.source_transaction_id)
    db_session.commit()
    ledger, states = _ledger(db_session), _states(db_session, conn)
    posting._ledger_for = blind
    try:
        blocked = review_posting(db_session, conn)
        assert blocked.confirmation is None
        assert blocked.blockers == ("the database refuses a row of the batch (it may be in the ledger already)",)
        with pytest.raises(NotPostable):
            post(db_session, conn, confirm=report.confirmation)
    finally:
        posting._ledger_for = real
    assert _ledger(db_session) == ledger and _states(db_session, conn) == states


# ---- all or nothing ----


def test_a_failure_in_the_middle_of_the_batch_leaves_nothing_behind(db_session, monkeypatch):
    conn, _run_, _rows = _scenario(db_session)
    report = review_posting(db_session, conn)
    ledger, states = _ledger(db_session), _states(db_session, conn)
    real, calls = posting._recompute_day_trade_flags, []

    def fails_late(db, symbol, day):
        calls.append(symbol)
        if len(calls) == 3:  # every ledger row and every staged row has been flushed by now
            raise RuntimeError("invented failure")
        return real(db, symbol, day)

    monkeypatch.setattr(posting, "_recompute_day_trade_flags", fails_late)
    with pytest.raises(RuntimeError, match="invented failure"):
        post(db_session, conn, confirm=report.confirmation)
    db_session.commit()

    assert _ledger(db_session) == ledger == []
    assert _states(db_session, conn) == states
    assert db_session.query(BrokerPostingBatch).count() == 0
    monkeypatch.undo()
    post(db_session, conn, confirm=report.confirmation)  # and the same value still fits afterwards
    assert db_session.query(Transaction).count() == 3


def test_posting_waits_for_a_running_sync(db_session):
    conn, _run_, _rows = _scenario(db_session)
    report = review_posting(db_session, conn)

    with connection_sync_lock(db_session, conn.id) as acquired:
        assert acquired is True
        with pytest.raises(ConnectionBusy):
            post(db_session, conn, confirm=report.confirmation)
        with pytest.raises(ConnectionBusy):
            undo(db_session, conn, batch_id=1, confirm="0" * 12)

    assert _ledger(db_session) == []


def test_the_connection_is_read_again_under_the_lock(db_session):
    conn, _run_, _rows = _scenario(db_session)
    report = review_posting(db_session, conn)
    other = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())()
    try:
        other.query(BrokerConnection).filter_by(id=conn.id).one().history_status = "partial"
        other.commit()
    finally:
        other.close()

    _refused(db_session, conn, "history is not confirmed complete", confirm=report.confirmation)


# ---- realized P&L of other brokers ----


def test_the_report_shows_events_of_other_brokers_that_get_another_figure(db_session):
    conn = _connection(db_session)
    _rates(db_session)
    run = _run(db_session, conn, "transactions")
    _ledger_trade(db_session, broker="FIRSTRADE", quantity="10", price="10", day=date(2026, 3, 2))
    _ledger_trade(db_session, broker="FIRSTRADE", type_=SELL, quantity="4", price="15", day=date(2026, 6, 20))
    _staged(db_session, conn, run, "buy", quantity="10", price="20")  # raises the pooled cost of the later sell
    _holdings(db_session, conn, {"ZZZT": "10"}, "-200")

    report = review_posting(db_session, conn)

    assert report.blockers == ()
    [change] = report.realized_changes
    assert (change.symbol, change.broker, change.quantity) == ("ZZZT", "FIRSTRADE", Decimal("4"))
    assert change.before is not None and change.after is not None and change.after < change.before
    assert report.after.realized.total - report.before.realized.total == change.after - change.before
    assert (report.before.realized.broker_events, report.after.realized.broker_events) == (0, 0)


# ---- undo ----


def test_undoing_the_newest_batch_removes_its_ledger_rows_and_the_rows_wait_again(db_session):
    conn, _run_, rows = _scenario(db_session)
    other = _ledger_trade(db_session, broker="FIRSTRADE", symbol="VVVT", day=date(2026, 2, 2))
    before = _states(db_session, conn)
    first = _post(db_session, conn)
    ledger = _ledger(db_session)

    report = review_undo(db_session, conn)

    assert _ledger(db_session) == ledger  # the report changes nothing
    assert (report.batch_id, report.rows, report.transactions, report.cash_flows, report.undone) == (
        first.batch_id, 4, 3, 1, False,
    )
    assert report.before.cash.ledger == Decimal("884.75") and report.after.cash.ledger == 0
    with pytest.raises(NotUndoable, match="confirmation value does not match"):
        undo(db_session, conn, batch_id=first.batch_id, confirm="0" * 12)
    assert _ledger(db_session) == ledger

    done = undo(db_session, conn, batch_id=first.batch_id, confirm=report.confirmation)

    assert done.undone
    assert [row.id for row in db_session.query(Transaction)] == [other.id]
    assert db_session.query(BrokerCashFlow).count() == 0
    assert _states(db_session, conn) == before
    [batch] = db_session.query(BrokerPostingBatch).all()
    assert batch.undone_at is not None
    with pytest.raises(NotUndoable, match="no batch to undo"):
        review_undo(db_session, conn)

    again = _post(db_session, conn)  # and the rows can be posted again, as a new batch
    assert again.batch_id != first.batch_id and db_session.query(Transaction).count() == 4


def test_a_row_the_source_changed_while_posted_is_not_offered_again_with_the_old_values(db_session):
    conn, _run_, (_deposit_, buy, _buy2, _sell) = _scenario(db_session)
    first = _post(db_session, conn)
    buy.reason = "source changed"  # what a sync writes on a posted row whose source row differs
    db_session.commit()

    undo(db_session, conn, batch_id=first.batch_id, confirm=review_undo(db_session, conn).confirmation)

    db_session.refresh(buy)
    assert (buy.state, buy.reason, buy.ledger_transaction_id) == ("review", posting.STALE_AFTER_UNDO, None)
    report = review_posting(db_session, conn)
    assert [row.staged_id for row in report.review] == [buy.id] and len(report.rows) == 3
    assert report.review[0].reason == posting.STALE_AFTER_UNDO and not report.review[0].lookalike_only
    # The next sync takes the source's values and lets the row wait again (see the sync tests); then it posts.
    buy.state, buy.reason = "staged", None
    db_session.commit()
    assert len(review_posting(db_session, conn).rows) == 4


def test_only_the_newest_batch_can_be_undone(db_session):
    conn = _connection(db_session)
    _rates(db_session)
    run = _run(db_session, conn, "transactions")
    _staged(db_session, conn, run, "buy")
    _holdings(db_session, conn, {"ZZZT": "10"}, "-125")
    first = _post(db_session, conn)
    _staged(db_session, conn, run, "buy", symbol="QQQX", posting=date(2026, 6, 10), when="2026-06-09T00:00:00Z")
    _holdings(db_session, conn, {"ZZZT": "10", "QQQX": "10"}, "-250")
    second = _post(db_session, conn)

    with pytest.raises(NotUndoable, match=f"newest batch is {second.batch_id}, not {first.batch_id}"):
        review_undo(db_session, conn, batch_id=first.batch_id)

    undo(db_session, conn, batch_id=second.batch_id, confirm=review_undo(db_session, conn).confirmation)
    report = review_undo(db_session, conn)  # now the first one is the newest
    assert report.batch_id == first.batch_id


@pytest.mark.parametrize("change", ["price", "quantity", "day", "fee", "deleted", "flow-amount", "flow-deleted"])
def test_a_batch_whose_ledger_rows_were_changed_since_is_not_undone(db_session, change):
    conn, _run_, _rows = _scenario(db_session)
    first = _post(db_session, conn)
    trade = db_session.query(Transaction).filter_by(symbol="ZZZT").one()
    flow = db_session.query(BrokerCashFlow).one()
    if change == "price":
        trade.price = Decimal("12.6")
    elif change == "quantity":
        trade.quantity = Decimal("9")
    elif change == "day":
        trade.trade_date = datetime(2026, 6, 5, tzinfo=timezone.utc)
    elif change == "fee":
        trade.fee = Decimal("1")
    elif change == "deleted":
        db_session.delete(trade)
    elif change == "flow-amount":
        flow.amount = Decimal("999")
    else:
        db_session.delete(flow)
    db_session.commit()
    ledger, states = _ledger(db_session), _states(db_session, conn)

    with pytest.raises(NotUndoable, match="missing or was changed since"):
        review_undo(db_session, conn)
    with pytest.raises(NotUndoable, match="missing or was changed since"):
        undo(db_session, conn, batch_id=first.batch_id, confirm="0" * 12)

    assert _ledger(db_session) == ledger and _states(db_session, conn) == states


def test_a_batch_under_a_rounding_adjustment_is_not_undone(db_session):
    conn, _run_, _rows = _scenario(db_session)
    _post(db_session, conn)
    _ledger_trade(db_session, broker="SCHWAB", type_=SELL, quantity="0.00001", price="0", day=date(2026, 6, 8),
                  adjustment_kind="rounding_residue")

    with pytest.raises(NotUndoable, match="rounding adjustment rests on a symbol of the batch"):
        review_undo(db_session, conn)


def test_a_batch_whose_shares_were_sold_by_a_later_row_is_not_undone(db_session):
    conn, _run_, _rows = _scenario(db_session)
    first = _post(db_session, conn)
    _ledger_trade(db_session, broker="SCHWAB", type_=SELL, quantity="4", day=date(2026, 7, 1))
    ledger = _ledger(db_session)

    with pytest.raises(NotUndoable, match="sell what the batch bought"):
        undo(db_session, conn, batch_id=first.batch_id, confirm=_undo_value(db_session, conn, first.batch_id))
    db_session.commit()

    assert _ledger(db_session) == ledger


def _undo_value(db, conn, batch_id) -> str:
    """The confirmation value of an undo whose report itself is refused."""
    import hashlib

    batch = db.get(BrokerPostingBatch, batch_id)
    rows = db.query(BrokerSourceTransaction).filter_by(posting_batch_id=batch_id).all()
    text = json.dumps([
        "undo", conn.id, batch.id, batch.confirmation,
        sorted(row.ledger_transaction_id for row in rows if row.ledger_transaction_id),
        sorted(row.ledger_cash_flow_id for row in rows if row.ledger_cash_flow_id),
    ])
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def test_an_undo_needs_a_production_connection_that_is_active(db_session):
    conn, _run_, _rows = _scenario(db_session)
    first = _post(db_session, conn)
    conn.status = "login_required"
    db_session.commit()

    with pytest.raises(NotUndoable, match="connection is not active"):
        review_undo(db_session, conn)
    conn.status = "active"
    conn.history_status = "partial"  # an undo does not need the history to be complete
    db_session.commit()
    assert review_undo(db_session, conn).batch_id == first.batch_id


# ---- the accounting cross-check ----


def test_the_report_looks_the_deposit_up_and_the_write_does_not(db_session, tmp_path):
    conn, _run_, (deposit, *_rest) = _scenario(db_session)
    token = tmp_path / "token"
    token.write_text("invented-token\n")
    environ = {
        "BROKER_ACCOUNTING_URL": "http://accounting.invalid/api",
        "BROKER_ACCOUNTING_TOKEN_FILE": str(token),
        "BROKER_ACCOUNTING_ACCOUNTS": "SCHWAB:9021",
    }
    calls = []

    def fetch(base_url, bearer, params):
        calls.append((base_url, bearer, dict(params)))
        return [{"entry_date": "2026-06-04", "amount": "1000.00", "currency": "USD", "kind": "transfer_in"}]

    report = review_posting(db_session, conn, environ=environ, accounting_fetch=fetch)

    [line] = report.accounting
    assert (line.staged_id, line.outcome, line.account_id, line.entry_date) == (
        deposit.id, "matched", 9021, date(2026, 6, 4),
    )
    assert calls == [(
        "http://accounting.invalid/api", "invented-token",
        {"account_id": 9021, "kind": "transfer_in", "date_from": "2026-05-30", "date_to": "2026-06-09", "limit": 100},
    )]

    def never(*_args):
        raise AssertionError("the write must not call the accounting service")

    posting.check_deposits, real = (lambda *a, **k: never()), posting.check_deposits
    try:
        written = post(db_session, conn, confirm=report.confirmation)
    finally:
        posting.check_deposits = real
    assert written.accounting == ()


def test_an_accounting_answer_never_decides_what_is_posted(db_session):
    conn, _run_, _rows = _scenario(db_session)

    def fails(*_args):
        raise RuntimeError("down")

    with_check = review_posting(
        db_session, conn, accounting_fetch=fails,
        environ={"BROKER_ACCOUNTING_URL": "http://x.invalid", "BROKER_ACCOUNTING_TOKEN_FILE": "/nonexistent",
                 "BROKER_ACCOUNTING_ACCOUNTS": "SCHWAB:9021"},
    )
    without = review_posting(db_session, conn, environ={})

    assert [line.outcome for line in with_check.accounting] == ["unavailable"]
    assert [line.outcome for line in without.accounting] == ["not_configured"]
    assert with_check.confirmation == without.confirmation
    assert with_check.rows == without.rows


# ---- command line ----


def test_cli_report_post_and_undo(db_session, capsys):
    conn, _run_, (deposit, buy, *_rest) = _scenario(db_session)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())
    base = ["--connection", str(conn.id)]

    assert cli_main(["post", *base], db_factory=factory) == 0
    out = capsys.readouterr().out
    value = review_posting(db_session, conn).confirmation
    assert "to post: 4 row(s)" in out and "to review: 0 row(s)" in out
    assert f"row {buy.id} buy ZZZT quantity=10 price=12.5 fee=0 trade_date=2026-06-08 posting_date=2026-06-09" in out
    assert f"row {deposit.id} deposit amount=1000 USD date=2026-06-04" in out
    assert "ZZZT ledger=0 -> 10 source=10 kind=equal" in out
    assert "cash USD: ledger=0 -> 884.75 source=884.75 not_in_ledger=0 difference=0" in out and "agrees" in out
    assert "accounting, read only: row" in out and "not looked up" in out
    assert f"  to write it: post --connection {conn.id} --confirm {value}" in out
    assert ACCOUNT not in out
    assert db_session.query(Transaction).count() == 0

    assert cli_main(["post", *base, "--confirm", "0" * 12], db_factory=factory) == 1
    assert "confirmation value does not match" in capsys.readouterr().err

    with connection_sync_lock(db_session, conn.id):
        assert cli_main(["post", *base, "--confirm", value], db_factory=factory) == 3
    capsys.readouterr()

    assert cli_main(["post", *base, "--confirm", value], db_factory=factory) == 0
    out = capsys.readouterr().out
    assert f"connection {conn.id}: batch 1, 4 row(s) written to the ledger, 0 row(s) sent to review" in out
    assert db_session.query(Transaction).count() == 3

    assert cli_main(["post", *base], db_factory=factory) == 0
    assert "nothing to post" in capsys.readouterr().out

    assert cli_main(["undo-post", *base], db_factory=factory) == 0
    out = capsys.readouterr().out
    undo_value = review_undo(db_session, conn).confirmation
    assert "batch 1 of" in out and "3 trade(s) and 1 cash flow(s) would be removed" in out
    assert f"  to undo it: undo-post --connection {conn.id} --batch 1 --confirm {undo_value}" in out
    assert cli_main(["undo-post", *base, "--confirm", undo_value], db_factory=factory) == 2
    assert "--confirm needs --batch" in capsys.readouterr().err
    assert cli_main(["undo-post", *base, "--batch", "1", "--confirm", "0" * 12], db_factory=factory) == 1
    capsys.readouterr()
    assert cli_main(["undo-post", *base, "--batch", "1", "--confirm", undo_value], db_factory=factory) == 0
    assert "removed from the ledger; their source rows wait again" in capsys.readouterr().out
    db_session.expire_all()
    assert db_session.query(Transaction).count() == 0 and db_session.query(BrokerCashFlow).count() == 0


def test_cli_shows_blockers_and_look_alikes(db_session, capsys):
    conn, _run_, (_deposit_, buy, *_rest) = _scenario(db_session)
    _ledger_trade(db_session, broker="FIRSTRADE", day=date(2026, 6, 9))
    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())

    assert cli_main(["post", "--connection", str(conn.id)], db_factory=factory) == 0
    out = capsys.readouterr().out
    assert f"row {buy.id} buy: 1 ledger row(s) look like this trade" in out
    assert f"if it is a trade of its own: post --connection {conn.id} --accept {buy.id}" in out

    assert cli_main(["post", "--connection", str(conn.id), "--accept", str(buy.id)], db_factory=factory) == 0
    out = capsys.readouterr().out
    assert "to post: 4 row(s)" in out and f"--accept {buy.id} --confirm " in out

    conn.history_status = "partial"
    db_session.commit()
    assert cli_main(["post", "--connection", str(conn.id)], db_factory=factory) == 1
    assert "blocked: history is not confirmed complete" in capsys.readouterr().out


# ---- the ledger lock ----


def test_posting_and_undo_lock_the_cash_flows_too_before_anything_is_planned(db_session, monkeypatch):
    from types import SimpleNamespace

    from app.services.broker_sync.locks import lock_ledger_for_write

    class Recorder:
        def __init__(self):
            self.statements = []

        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        def execute(self, statement):
            self.statements.append(str(statement))

    recorder = Recorder()
    lock_ledger_for_write(recorder, cash_flows=True)
    assert recorder.statements == [
        "SET LOCAL lock_timeout = '5s'",
        "LOCK TABLE transactions, corporate_actions, broker_cash_flows IN SHARE ROW EXCLUSIVE MODE",
    ]

    conn, _run_, _rows = _scenario(db_session)
    report = review_posting(db_session, conn)
    order = []
    real_plan = posting._build_plan
    monkeypatch.setattr(posting, "lock_ledger_for_write", lambda db, **kwargs: order.append(("lock", kwargs)))
    monkeypatch.setattr(posting, "_build_plan", lambda *args: order.append("plan") or real_plan(*args))

    written = post(db_session, conn, confirm=report.confirmation)
    assert order == [("lock", {"cash_flows": True}), "plan"]

    order.clear()
    undo(db_session, conn, batch_id=written.batch_id, confirm=review_undo(db_session, conn).confirmation)
    assert order == [("lock", {"cash_flows": True})]


def test_a_busy_ledger_writes_nothing(db_session, monkeypatch):
    from app.services.broker_sync.locks import LedgerBusy

    conn, _run_, _rows = _scenario(db_session)
    report = review_posting(db_session, conn)

    def busy(_db, **_kwargs):
        raise LedgerBusy("the ledger is being written by something else")

    monkeypatch.setattr(posting, "lock_ledger_for_write", busy)

    _refused(db_session, conn, "being written by something else; nothing was written", confirm=report.confirmation)
