"""``declare-holding``: for a broker without a connection, one adjustment row on the owner's own statement.

Every number, date and reason is invented.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.orm import sessionmaker

from app.cli.broker_sync import main as cli_main
from app.models.broker_sync import BrokerConnection, BrokerDeclaredHolding, BrokerSourceTransaction, BrokerSyncRun
from app.models.portfolio import Transaction
from app.services.broker_sync import declared_holding
from app.services.broker_sync.declared_holding import (
    BrokerBusy,
    Declaration,
    HoldingNotDeclarable,
    confirmation_value,
    declare_holding,
    review_declared_holding,
)
from app.services.broker_sync.locks import LedgerBusy, broker_way_in_lock
from app.services.broker_sync.residue_confirm import ResidueNotConfirmable
from tests.unit.test_broker_sync_residue import BUY, SELL, _assert_both_zero, _at, _row, _split, _store

BROKER = "FIRSTRADE"
TODAY = date(2026, 3, 20)
REASON = "invented: sold out, the statement of that month shows no position"
STATED = Declaration(broker=BROKER, symbol="ZZZT", quantity=Decimal("0"), confirmed_on=date(2026, 3, 15), reason=REASON)


def _own(type_, quantity, when, **over) -> Transaction:
    return _row(type_, quantity, when, broker=BROKER, **over)


def _negative(db, symbol="ZZZT"):
    """Bought 1.2345 and 0.5 (four decimals), sold 1.7346: one unit more than the ledger holds."""
    return _store(
        db,
        _own(BUY, "1.2345", _at(2), symbol=symbol), _own(BUY, "0.5", _at(4), symbol=symbol),
        _own(SELL, "1.7346", _at(9), symbol=symbol),
    )


def _positive(db, symbol="ZZZT"):
    return _store(db, _own(BUY, "1.2346", _at(2), symbol=symbol), _own(SELL, "1.2345", _at(9), symbol=symbol))


def _unplannable(db, symbol="ZZZT"):
    return _store(
        db,
        _own(BUY, "1", _at(2), symbol=symbol), _own(SELL, "1.0001", _at(3), symbol=symbol),
        _own(BUY, "2", _at(5), symbol=symbol), _own(SELL, "1.9998", _at(6), symbol=symbol),
    )


def _ledger(db) -> list[tuple]:
    return [tuple(row) for row in db.query(*Transaction.__table__.columns).order_by(Transaction.id)]


def _records(db) -> list[BrokerDeclaredHolding]:
    return db.query(BrokerDeclaredHolding).order_by(BrokerDeclaredHolding.id).all()


def _review(db, stated=STATED):
    return review_declared_holding(db, stated, today=TODAY)


def _declare(db, stated=STATED, *, confirm=None):
    value = _review(db, stated).confirmation if confirm is None else confirm
    return declare_holding(db, stated, confirm=value, today=TODAY)


def _refused(db, match, *, stated=STATED, confirm="0" * 12):
    before = _ledger(db)
    with pytest.raises(HoldingNotDeclarable, match=match) as raised:
        declare_holding(db, stated, confirm=confirm, today=TODAY)
    assert str(raised.value).endswith("nothing was written") or "read the report again" in str(raised.value)
    db.commit()  # nothing may be left behind for a later commit either
    assert _ledger(db) == before and _records(db) == []


def _problem(db, stated=STATED) -> str:
    before = _ledger(db)
    report = _review(db, stated)
    assert report.plan is None and report.confirmation is None and _ledger(db) == before
    return report.problem


def _connection(db, broker=BROKER, *, automatic=True, environment="production") -> BrokerConnection:
    conn = BrokerConnection(
        purpose="brokerage", broker=broker, environment=environment, status="active", automatic=automatic
    )
    db.add(conn)
    db.commit()
    return conn


def _fetched_row(db, conn) -> None:
    run = BrokerSyncRun(connection_id=conn.id, kind="transactions", result="ok", complete_fetch=True)
    db.add(run)
    db.flush()
    db.add(BrokerSourceTransaction(
        connection_id=conn.id, source_transaction_id="src-invented-1", source_account_id="acct-invented-1",
        source_type="buy", kind="buy", amount=Decimal("125"), currency="USD", posting_date=date(2026, 3, 9),
        first_seen_run_id=run.id, last_seen_run_id=run.id, state="staged",
    ))
    db.commit()


# ---- the report ----


@pytest.mark.parametrize(
    "seed, type_, before, events_after, realized",
    [(_negative, BUY, "-0.0001", 1, "1.2"), (_positive, SELL, "0.0001", 2, "-1.2")],
    ids=["negative", "positive"],
)
def test_the_report_shows_before_the_planned_row_and_after_and_writes_nothing(
    db_session, seed, type_, before, events_after, realized
):
    *_rows, sell = seed(db_session)
    stored = _ledger(db_session)

    report = _review(db_session)

    assert (report.market, report.ledger_rows, report.last_trade_on) == ("US", len(stored), date(2026, 3, 9))
    assert (report.ledger_quantity, report.after_quantity) == (Decimal(before), Decimal("0"))
    assert report.bound == Decimal("0.00005") * len(stored)
    assert (report.plan.type, report.plan.quantity, report.plan.anchor.id) == (type_, Decimal("0.0001"), sell.id)
    assert report.problem is None and len(report.confirmation) == 12
    assert (report.adjustment_id, report.record_id) == (None, None)
    # One ten-thousandth of a share at 400 x 30: sold without cost, or given away with its cost.
    assert (report.realized_before.total, report.realized_before.events) == (0, 1)
    assert (report.realized_after.total, report.realized_after.events) == (Decimal(realized), events_after)
    assert report.realized_after.broker_total == Decimal(realized)
    assert _ledger(db_session) == stored and _records(db_session) == []
    assert not db_session.new and not db_session.dirty


def test_the_report_lists_each_realized_event_that_differs(db_session):
    """The oversold sell realized on what the pool had; with the zero-price buy before it, on all it sold."""
    _negative(db_session)

    gone, new = _review(db_session).realized_changes

    assert (gone.symbol, gone.broker, gone.trade_date) == (new.symbol, new.broker, new.trade_date)
    assert (gone.symbol, gone.broker, gone.trade_date) == ("ZZZT", BROKER, date(2026, 3, 9))
    assert (gone.quantity, gone.before, gone.after) == (Decimal("1.7345"), 0, None)
    assert (new.quantity, new.before, new.after) == (Decimal("1.7346"), None, Decimal("1.2"))


# ---- written ----


@pytest.mark.parametrize(
    "seed, type_, before", [(_negative, BUY, "-0.0001"), (_positive, SELL, "0.0001")], ids=["negative", "positive"]
)
def test_a_confirmed_statement_writes_the_row_and_the_record_and_both_readers_end_at_zero(
    db_session, caplog, seed, type_, before
):
    *_rows, sell = seed(db_session)
    stored = _ledger(db_session)
    reported = _review(db_session)

    with caplog.at_level(logging.DEBUG):
        written = declare_holding(db_session, STATED, confirm=reported.confirmation.upper(), today=TODAY)

    db_session.expire_all()
    row = db_session.get(Transaction, written.adjustment_id)
    assert (row.type, row.quantity, row.trade_date) == (type_, Decimal("0.0001"), sell.trade_date)
    assert (row.price, row.fee, row.tax) == (0, 0, 0)
    assert (row.broker, row.adjustment_kind) == (BROKER, "rounding_residue")
    assert row.import_fingerprint == reported.plan.fingerprint
    assert _ledger(db_session)[:-1] == stored and len(_ledger(db_session)) == len(stored) + 1
    _assert_both_zero(db_session)

    [record] = _records(db_session)
    assert record.id == written.record_id
    assert (record.broker, record.symbol, record.market) == (BROKER, "ZZZT", "US")
    assert (record.declared_quantity, record.ledger_quantity) == (Decimal("0"), Decimal(before))
    assert (record.confirmed_on, record.reason, record.confirmed_by) == (date(2026, 3, 15), REASON, "owner")
    assert (record.confirmation, record.adjustment_transaction_id) == (reported.confirmation, row.id)
    assert len(record.ledger_digest) == 64 and record.created_at is not None
    assert written.after_quantity == 0 and written.realized_changes == reported.realized_changes

    assert f"declared holding {record.id} recorded for broker {BROKER}" in caplog.text
    assert f"ledger row {row.id}" in caplog.text
    for private in ("ZZZT", "0.0001", REASON):
        assert private not in caplog.text


def test_the_statement_is_stored_as_given_but_trimmed(db_session):
    _negative(db_session)
    stated = replace(STATED, broker=" firstrade ", symbol=" zzzt ", reason=f"  {REASON}  ", confirmed_by=" someone ")

    _declare(db_session, stated)

    [record] = _records(db_session)
    assert (record.broker, record.symbol, record.reason, record.confirmed_by) == (BROKER, "ZZZT", REASON, "someone")


def test_other_brokers_and_other_symbols_are_left_alone(db_session):
    _store(db_session, _row(BUY, "7.5", _at(1), broker="IB"))
    _negative(db_session)
    _positive(db_session, "QQQXZZ")
    before = _ledger(db_session)

    written = _declare(db_session)

    assert _ledger(db_session)[:-1] == before
    assert written.after_quantity == 0
    assert _review(db_session, replace(STATED, symbol="QQQXZZ")).ledger_quantity == Decimal("0.0001")


def test_another_brokers_shares_do_not_stand_in_for_this_brokers(db_session):
    """The statement is about one broker: shares of the symbol elsewhere neither hide nor close its residue."""
    _store(db_session, _row(BUY, "3", _at(1), broker="IB"))
    _negative(db_session)

    report = _review(db_session)

    assert (report.ledger_quantity, report.plan.type) == (Decimal("-0.0001"), BUY)


def test_a_position_sold_after_a_split_is_planned_in_the_anchors_shares(db_session):
    _store(db_session, _own(BUY, "1.2345", _at(2)), _own(SELL, "2.4691", _at(9)))
    _split(db_session, "2", date(2026, 3, 5))

    report = _review(db_session)

    assert (report.ledger_quantity, report.bound) == (Decimal("-0.0001"), Decimal("0.00015"))
    assert (report.plan.type, report.plan.quantity) == (BUY, Decimal("0.0001"))
    assert _declare(db_session).after_quantity == 0


# ---- the confirmation value ----


@pytest.mark.parametrize("wrong", ["", "0" * 12, "short"])
def test_a_wrong_confirmation_value_is_refused(db_session, wrong):
    _negative(db_session)
    _refused(db_session, "does not match", confirm=wrong)


@pytest.mark.parametrize(
    "other",
    [
        replace(STATED, reason="invented: another reason"),
        replace(STATED, confirmed_on=date(2026, 3, 16)),
        replace(STATED, confirmed_by="someone else"),
    ],
    ids=["reason", "day", "by"],
)
def test_the_value_covers_the_statement(db_session, other):
    _negative(db_session)
    value = _review(db_session).confirmation
    assert _review(db_session, other).confirmation != value
    _refused(db_session, "read the report again", stated=other, confirm=value)


def test_the_value_covers_the_row_the_market_and_the_ledger_it_was_planned_on(db_session):
    _negative(db_session)
    report = _review(db_session)
    stated, plan = report.declaration, report.plan

    value = confirmation_value(stated, "US", plan, "d" * 64, "f" * 64)
    assert confirmation_value(stated, "US", plan, "d" * 64, "f" * 64) == value
    assert confirmation_value(stated, "LSE", plan, "d" * 64, "f" * 64) != value
    assert confirmation_value(stated, "US", plan, "e" * 64, "f" * 64) != value
    assert confirmation_value(stated, "US", plan, "d" * 64, "a" * 64) != value
    assert confirmation_value(stated, "US", replace(plan, quantity=Decimal("0.0002")), "d" * 64, "f" * 64) != value
    assert confirmation_value(stated, "US", replace(plan, type=SELL), "d" * 64, "f" * 64) != value


def test_a_value_from_before_a_later_change_of_the_ledger_is_refused(db_session):
    buy, *_rest = _negative(db_session)
    value = _review(db_session).confirmation
    buy.price = Decimal("401")  # not part of the plan, but of the realized P&L the report showed
    db_session.commit()
    priced = _review(db_session).confirmation
    assert priced != value
    _refused(db_session, "read the report again", confirm=value)

    buy.price = Decimal("400")
    db_session.commit()
    assert _review(db_session).confirmation == value  # the same ledger again: the same value

    buy.is_day_trade = not buy.is_day_trade  # a derived flag is a stored column too
    db_session.commit()
    assert _review(db_session).confirmation != value
    _refused(db_session, "read the report again", confirm=value)
    buy.is_day_trade = not buy.is_day_trade
    db_session.commit()
    assert _review(db_session).confirmation == value

    buy.quantity = Decimal("1.2346")
    db_session.commit()
    _store(db_session, _own(SELL, "0.0002", _at(9, hour=1)))
    assert _review(db_session).ledger_quantity == Decimal("-0.0002")
    _refused(db_session, "read the report again", confirm=value)


# ---- refusals ----


def test_only_a_holding_of_zero_can_be_declared(db_session):
    _negative(db_session)
    stated = replace(STATED, quantity=Decimal("1"))
    assert _problem(db_session, stated) == "only a holding of 0 can be declared"
    _refused(db_session, "only a holding of 0", stated=stated)


@pytest.mark.parametrize(
    "stated, problem",
    [
        (replace(STATED, reason="   "), "a reason is needed"),
        (replace(STATED, confirmed_by=" "), "who confirmed it is needed"),
        (replace(STATED, symbol=" "), "a symbol is needed"),
        (replace(STATED, broker="NOBROKER"), "that is not a ledger broker"),
        (replace(STATED, symbol="QQQXZZ"), "the ledger has no row of that symbol at that broker"),
        (replace(STATED, broker="IB"), "the ledger has no row of that symbol at that broker"),
    ],
    ids=["reason", "by", "symbol", "broker", "other symbol", "other broker"],
)
def test_an_incomplete_or_unfounded_statement_is_refused(db_session, stated, problem):
    _negative(db_session)
    assert _problem(db_session, stated) == problem
    _refused(db_session, problem, stated=stated)


def test_the_confirmation_date_is_not_earlier_than_the_last_trade(db_session):
    _negative(db_session)
    early = replace(STATED, confirmed_on=date(2026, 3, 8))
    assert _problem(db_session, early) == "the confirmation date is earlier than the symbol's last trade at that broker"
    _refused(db_session, "earlier than the symbol's last trade", stated=early)

    same_day = replace(STATED, confirmed_on=date(2026, 3, 9))
    assert _declare(db_session, same_day).after_quantity == 0


def test_a_later_buy_counts_as_the_last_trade_whatever_its_side_of_the_position(db_session):
    _negative(db_session)
    _store(db_session, _own(BUY, "0.0001", _at(17)))  # by chance the ledger is at 0 now; the statement is still early

    assert _problem(db_session) == "the confirmation date is earlier than the symbol's last trade at that broker"


def test_the_confirmation_date_is_not_in_the_future(db_session):
    _negative(db_session)
    late = replace(STATED, confirmed_on=date(2026, 3, 21))
    assert _problem(db_session, late) == "the confirmation date is in the future"
    _refused(db_session, "in the future", stated=late)
    assert _declare(db_session, replace(STATED, confirmed_on=TODAY)).after_quantity == 0


def test_a_difference_rounding_cannot_explain_is_refused(db_session):
    _store(db_session, _own(BUY, "1.2345", _at(2)), _own(SELL, "1.2342", _at(9)))  # 0.0003 against a bound of 0.0001
    assert _problem(db_session).startswith("the ledger differs from the declared quantity by more than rounding")
    _refused(db_session, "a missing trade is not closed with an adjustment")


def test_a_holding_still_in_the_ledger_is_refused(db_session):
    _store(db_session, _own(BUY, "2", _at(2)))
    _refused(db_session, "more than rounding explains")


def test_a_residue_no_single_row_closes_is_refused(db_session):
    _unplannable(db_session)
    assert _problem(db_session).startswith("no single adjustment row can close it: ")
    _refused(db_session, "no single adjustment row can close it")


def test_a_ledger_that_holds_the_declared_quantity_needs_nothing(db_session):
    _store(db_session, _own(BUY, "1.2345", _at(2)), _own(SELL, "1.2345", _at(9)))
    before = _ledger(db_session)

    report = _review(db_session)

    assert report.nothing_to_adjust and report.problem is None and report.plan is None
    assert _ledger(db_session) == before
    _refused(db_session, "holds the declared quantity already")


def test_declaring_twice_writes_once(db_session):
    _negative(db_session)
    value = _review(db_session).confirmation
    _declare(db_session, confirm=value)
    stored, [record] = _ledger(db_session), _records(db_session)

    assert _review(db_session).nothing_to_adjust
    with pytest.raises(HoldingNotDeclarable, match="holds the declared quantity already"):
        declare_holding(db_session, STATED, confirm=value, today=TODAY)
    db_session.commit()
    assert _ledger(db_session) == stored and [r.id for r in _records(db_session)] == [record.id]


def test_a_taken_fingerprint_is_refused_by_the_database(db_session):
    _positive(db_session)
    reported = _review(db_session)
    # The anchor's fingerprint is taken, though by a row that does not close the position.
    _store(db_session, _row(BUY, "1", _at(1), broker="IB", import_fingerprint=reported.plan.fingerprint))
    assert _problem(db_session) == "the database refuses the row (that closing may have an adjustment already)"
    _refused(db_session, "may have an adjustment already", confirm=reported.confirmation)


# ---- a broker that broker sync feeds ----


def test_a_broker_with_an_automatic_connection_is_refused(db_session, monkeypatch):
    _negative(db_session)
    conn = _connection(db_session)
    monkeypatch.setenv("BROKER_FILE_UPLOAD_ALLOWED", BROKER)  # opens file uploads, not this

    problem = _problem(db_session)

    assert problem == (
        f"{BROKER} comes in through broker sync (connection {conn.id}); "
        f"its residues are closed with confirm-residue --connection {conn.id}"
    )
    _refused(db_session, "comes in through broker sync")


def test_a_broker_with_rows_broker_sync_fetched_is_refused(db_session):
    _negative(db_session)
    _fetched_row(db_session, _connection(db_session, automatic=False))
    _refused(db_session, "comes in through broker sync")


def test_a_sandbox_connection_and_another_brokers_connection_do_not_matter(db_session):
    _negative(db_session)
    _fetched_row(db_session, _connection(db_session, automatic=False, environment="sandbox"))
    _connection(db_session, "SCHWAB")
    assert _declare(db_session).after_quantity == 0


# ---- locks and failures ----


def test_nothing_is_written_while_a_file_of_the_broker_is_on_its_way_in(db_session):
    _negative(db_session)
    before, value = _ledger(db_session), _review(db_session).confirmation
    with broker_way_in_lock(db_session, BROKER, exclusive=False) as importing:
        assert importing is True
        with pytest.raises(BrokerBusy, match="nothing was written"):
            declare_holding(db_session, STATED, confirm=value, today=TODAY)
    assert _ledger(db_session) == before and _records(db_session) == []
    assert _declare(db_session, confirm=value).after_quantity == 0


def test_the_write_keeps_files_and_the_switch_to_broker_sync_out(db_session, monkeypatch):
    _negative(db_session)
    value = _review(db_session).confirmation
    seen = []

    def locked(db):
        with broker_way_in_lock(db, BROKER, exclusive=False) as importing:
            with broker_way_in_lock(db, BROKER, exclusive=True) as switching:
                with broker_way_in_lock(db, "IB", exclusive=False) as other:
                    seen.append((importing, switching, other, len(db.new)))

    monkeypatch.setattr(declared_holding, "lock_ledger_and_read_again", locked)
    declare_holding(db_session, STATED, confirm=value, today=TODAY)

    assert seen == [(False, False, True, 0)]  # held alone, and before anything is planned
    with broker_way_in_lock(db_session, BROKER, exclusive=True) as free_again:
        assert free_again is True


def test_the_lock_is_given_back_after_a_refusal(db_session):
    _negative(db_session)
    _refused(db_session, "does not match")
    with broker_way_in_lock(db_session, BROKER, exclusive=True) as free_again:
        assert free_again is True


def test_a_busy_ledger_writes_nothing(db_session, monkeypatch):
    _negative(db_session)
    value = _review(db_session).confirmation

    def busy(_db):
        raise LedgerBusy("the ledger is being written by something else")

    monkeypatch.setattr(declared_holding, "lock_ledger_and_read_again", busy)
    with pytest.raises(HoldingNotDeclarable) as raised:
        declare_holding(db_session, STATED, confirm=value, today=TODAY)
    assert str(raised.value) == "the ledger is being written by something else; nothing was written"
    _refused(db_session, "being written by something else", confirm=value)


def test_a_change_committed_before_the_lock_was_granted_is_seen(db_session, monkeypatch):
    buy, *_rest = _negative(db_session)
    value = _review(db_session).confirmation
    before = len(_ledger(db_session))
    real_lock = declared_holding.lock_ledger_and_read_again

    def edited_meanwhile(db):
        other = sessionmaker(bind=db.get_bind())()
        other.get(Transaction, buy.id).quantity = Decimal("1.23455")
        other.commit()
        other.close()
        real_lock(db)

    monkeypatch.setattr(declared_holding, "lock_ledger_and_read_again", edited_meanwhile)
    with pytest.raises(HoldingNotDeclarable, match="read the report again"):
        declare_holding(db_session, STATED, confirm=value, today=TODAY)
    db_session.commit()
    assert len(_ledger(db_session)) == before and _records(db_session) == []


def test_a_ledger_that_does_not_validate_is_rolled_back(db_session, monkeypatch):
    _positive(db_session)
    value = _review(db_session).confirmation

    def fail(db, *_args):
        assert db.query(Transaction).filter(Transaction.adjustment_kind.isnot(None)).count() == 1
        assert db.query(BrokerDeclaredHolding).count() == 1
        raise ResidueNotConfirmable(
            "this broker's ledger of that symbol would still sell or cover more than is open; nothing was written"
        )

    monkeypatch.setattr(declared_holding, "_validate_stored_ledger", fail)
    assert _problem(db_session) == "this broker's ledger of that symbol would still sell or cover more than is open"
    _refused(db_session, "would still sell or cover more than is open; nothing was written$", confirm=value)


def test_an_adjustment_that_does_not_reach_the_declared_quantity_is_rolled_back(db_session, monkeypatch):
    _positive(db_session)
    value = _review(db_session).confirmation
    real = declared_holding._position
    calls = []

    def off_by_one(rows, actions):
        calls.append(1)
        return real(rows, actions) + (Decimal("0.0001") if len(calls) % 2 == 0 else 0)

    monkeypatch.setattr(declared_holding, "_position", off_by_one)
    _refused(db_session, "would not bring the ledger to the declared quantity", confirm=value)


def test_a_failed_commit_leaves_nothing(db_session, monkeypatch):
    _positive(db_session)
    before, value = _ledger(db_session), _review(db_session).confirmation
    with monkeypatch.context() as patched:
        patched.setattr(db_session, "commit", lambda: (_ for _ in ()).throw(RuntimeError("commit failed")))
        with pytest.raises(RuntimeError, match="commit failed"):
            declare_holding(db_session, STATED, confirm=value, today=TODAY)
    db_session.commit()
    assert _ledger(db_session) == before and _records(db_session) == []


def test_whatever_was_pending_in_the_session_is_not_committed_with_it(db_session):
    _negative(db_session)
    value = _review(db_session).confirmation
    db_session.add(_row(BUY, "9", _at(1), broker="IB", symbol="QQQXZZ"))

    declare_holding(db_session, STATED, confirm=value, today=TODAY)

    assert db_session.query(Transaction).filter_by(symbol="QQQXZZ").count() == 0


# ---- the ordinary API ----


def test_the_api_neither_changes_nor_deletes_the_adjustment_row(client, db_session):
    _negative(db_session)
    written = _declare(db_session)
    before = _ledger(db_session)
    url = f"/api/portfolio/transactions/{written.adjustment_id}"
    payload = {
        "symbol": "ZZZT", "market": "US", "type": "BUY", "quantity": "2", "price": "15", "currency": "USD",
        "fx_rate_to_twd": "30", "trade_date": "2026-03-12T00:00:00Z", "broker": BROKER,
    }

    for response in (client.put(url, json=payload), client.delete(url)):
        assert response.status_code == 400
        assert "rounding adjustment" in response.json()["message"]
        assert "0.0001" not in response.text and "ZZZT" not in response.text

    db_session.expire_all()
    assert _ledger(db_session) == before and len(_records(db_session)) == 1


# ---- command line ----


@pytest.fixture()
def cli(db_session, capsys):
    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())

    def run(*extra, symbol="ZZZT", on="2026-03-15", reason=REASON):
        argv = ["declare-holding", "--broker", BROKER, "--symbol", symbol, "--confirmed-on", on, "--reason", reason]
        code = cli_main([*argv, *extra], db_factory=factory, today=TODAY)
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return run


def test_cli_report_write_and_rerun(db_session, cli):
    *_buys, sell = _negative(db_session)
    before, value = _ledger(db_session), _review(db_session).confirmation

    code, out, err = cli()

    assert (code, err) == (0, "")
    lines = out.splitlines()
    assert lines[0] == (
        f"{BROKER} ZZZT (US): ledger=-0.0001 declared=0 on 2026-03-15 bound=0.00015 rows=3 last_trade=2026-03-09"
    )
    assert lines[1] == f"  planned: BUY 0.0001 at price 0 on 2026-03-09 (against ledger row {sell.id}) confirm={value}"
    assert lines[2] == "  after: ledger=0"
    assert lines[3].startswith("  realized P&L, every broker: ") and f"; {BROKER}: " in lines[3]
    assert lines[4].startswith(f"    2026-03-09 ZZZT {BROKER} quantity=")
    assert lines[-1] == f"  to write it: the same command with --confirm {value}"
    assert _ledger(db_session) == before and _records(db_session) == []

    code, out, err = cli("--confirm", value)

    db_session.expire_all()
    [record] = _records(db_session)
    assert (code, err) == (0, "")
    assert out == (
        f"{BROKER} ZZZT: BUY 0.0001 written as ledger row {record.adjustment_transaction_id}; "
        f"statement recorded as {record.id}\n"
    )
    assert len(_ledger(db_session)) == len(before) + 1

    code, out, err = cli()
    assert (code, err) == (0, "")
    assert out.splitlines()[1] == "  the ledger holds the declared quantity already; nothing to adjust"
    code, out, err = cli("--confirm", value)
    assert (code, out) == (1, "")
    assert err == "error: the ledger holds the declared quantity already; nothing was written\n"
    assert len(_records(db_session)) == 1


def test_cli_refusals(db_session, cli):
    _negative(db_session)
    before = _ledger(db_session)

    code, out, err = cli(on="2026-03-08")
    assert (code, err) == (1, "")
    assert out.splitlines() == [
        f"{BROKER} ZZZT (US): declared=0 on 2026-03-08 rows=3 last_trade=2026-03-09",
        "  cannot be written: the confirmation date is earlier than the symbol's last trade at that broker",
    ]

    code, out, err = cli("--quantity", "0.5")
    assert (code, out.splitlines()[-1]) == (1, "  cannot be written: only a holding of 0 can be declared")

    code, out, err = cli("--confirm", "0" * 12)
    assert (code, out) == (1, "")
    assert err.startswith("error: the confirmation value does not match")

    with broker_way_in_lock(db_session, BROKER, exclusive=False):
        code, out, err = cli("--confirm", "0" * 12)
    assert (code, out) == (3, "") and "nothing was written" in err

    assert _ledger(db_session) == before and _records(db_session) == []


def test_cli_needs_the_day_and_the_reason(cli, capsys):
    for argv in (
        ["declare-holding", "--broker", BROKER, "--symbol", "ZZZT", "--reason", REASON],
        ["declare-holding", "--broker", BROKER, "--symbol", "ZZZT", "--confirmed-on", "2026-03-15"],
        ["declare-holding", "--broker", BROKER, "--symbol", "ZZZT", "--confirmed-on", "15/03/2026", "--reason", REASON],
    ):
        with pytest.raises(SystemExit) as stopped:
            cli_main(argv)
        assert stopped.value.code == 2
        capsys.readouterr()
