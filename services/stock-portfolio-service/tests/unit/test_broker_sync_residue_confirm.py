"""``confirm-residue``: a report first, then one adjustment row, on a production connection only.

Every number is invented.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from shared_lib.plaid_link.cipher import TokenCipher

from app.cli.broker_sync import main as cli_main
from app.models.broker_sync import BrokerConnection, BrokerConnectionAccount
from app.models.portfolio import PositionSide, Transaction
from app.services.broker_sync import residue_confirm
from app.services.broker_sync.connections import ConnectionBusy, preflight
from app.services.broker_sync.history_confirm import acknowledge_residue, review_history
from app.services.broker_sync.locks import LedgerBusy, connection_sync_lock, lock_ledger_for_write
from app.services.broker_sync.residue import ResiduePlan, adjustment_values, build_adjustment_row
from app.services.broker_sync.residue_confirm import (
    AdjustmentNotRemovable,
    ResidueNotConfirmable,
    confirm_residue,
    confirmation_value,
    removal_value,
    remove_adjustment,
    review_removal,
    review_residues,
    write_adjustment_with_rows,
)
from tests.unit.test_broker_sync_positions import _add_holding, _add_holdings_run
from tests.unit.test_broker_sync_residue import (
    BUY,
    SELL,
    _assert_both_zero,
    _at,
    _dips_below_zero_and_recovers,
    _holding,
    _pool,
    _row,
    _split,
    _store,
)

ACCOUNT = "acct-secret-source-id-991"
TOKEN = "access-invented-0001"
ITEM = "item-invented-0001"
_CIPHER = TokenCipher(Fernet.generate_key())


def _connection(db, *, environment="production", status="active", holdings=(), fetched=True) -> BrokerConnection:
    conn = preflight(db, _CIPHER, broker="SCHWAB", environment=environment)
    conn.access_token_enc = _CIPHER.encrypt(TOKEN)
    conn.item_id_enc = _CIPHER.encrypt(ITEM)
    conn.status = status
    db.add(
        BrokerConnectionAccount(
            connection_id=conn.id, source_account_id=ACCOUNT, mask="1001", name="Brokerage 1",
            type="investment", subtype="brokerage", enabled=True,
        )
    )
    db.commit()
    if fetched:
        run = _add_holdings_run(db, conn, requested_accounts=[ACCOUNT])
        for symbol, quantity in holdings:
            _add_holding(db, conn, run, symbol=symbol, quantity=Decimal(quantity), account_id=ACCOUNT)
    return conn


def _positive(db, symbol="ZZZT"):
    return _store(db, _row(BUY, "1.2346", _at(2), symbol=symbol), _row(SELL, "1.23455", _at(9), symbol=symbol))


def _negative(db, symbol="ZZZT"):
    return _store(db, _row(BUY, "1.2345", _at(2), symbol=symbol), _row(SELL, "1.23454", _at(9), symbol=symbol))


def _unplannable(db, symbol="ZZZT"):
    return _store(
        db,
        _row(BUY, "1", _at(2), symbol=symbol), _row(SELL, "1.00002", _at(3), symbol=symbol),
        _row(BUY, "2", _at(5), symbol=symbol), _row(SELL, "1.99995", _at(6), symbol=symbol),
    )


def _value(db, conn, symbol="ZZZT") -> str:
    [found] = [r for r in review_residues(db, conn).residues if r.line.symbol == symbol]
    return found.confirmation


def _ledger(db) -> list[tuple]:
    return [tuple(row) for row in db.query(*Transaction.__table__.columns).order_by(Transaction.id)]


def _stored(conn) -> dict:
    return {column.name: getattr(conn, column.name) for column in BrokerConnection.__table__.columns}


def _refused(db, conn, match, *, symbol="ZZZT", confirm="0" * 12):
    before = _ledger(db)
    with pytest.raises(ResidueNotConfirmable, match=match):
        confirm_residue(db, conn, symbol=symbol, confirm=confirm)
    db.commit()  # nothing may be left behind for a later commit either
    assert _ledger(db) == before


# ---- written ----


@pytest.mark.parametrize(
    "seed, type_, quantity", [(_positive, SELL, "0.00005"), (_negative, BUY, "0.00004")], ids=["positive", "negative"]
)
def test_a_confirmed_residue_is_written_and_both_readers_end_at_zero(db_session, caplog, seed, type_, quantity):
    conn = _connection(db_session)
    _buy, sell = seed(db_session)
    before, connection_before = _ledger(db_session), _stored(conn)
    [reported] = review_residues(db_session, conn).residues
    assert _ledger(db_session) == before  # the report writes nothing
    when = datetime(2026, 12, 22, 9, tzinfo=timezone.utc)

    with caplog.at_level(logging.DEBUG):
        row = confirm_residue(db_session, conn, symbol=" zzzt ", confirm=reported.confirmation.upper(), now=when)

    db_session.expire_all()
    assert (row.type, row.quantity, row.trade_date) == (type_, Decimal(quantity), sell.trade_date)
    assert (row.price, row.fee, row.tax) == (0, 0, 0)
    assert (row.broker, row.adjustment_kind) == ("SCHWAB", "rounding_residue")
    assert row.import_fingerprint == reported.plan.fingerprint
    assert row.created_at.replace(tzinfo=timezone.utc) == when
    assert _ledger(db_session)[:-1] == before and len(_ledger(db_session)) == len(before) + 1
    _assert_both_zero(db_session)
    assert _stored(conn) == connection_before
    assert "ZZZT" not in caplog.text and quantity not in caplog.text and ACCOUNT not in caplog.text


def test_the_history_review_no_longer_lists_a_closed_residue(db_session):
    conn = _connection(db_session)
    _negative(db_session)
    assert any("has to be closed with an adjustment" in b for b in review_history(db_session, conn).blockers)

    confirm_residue(db_session, conn, symbol="ZZZT", confirm=_value(db_session, conn))

    review = review_history(db_session, conn)
    assert review.residues == () and not any("residue" in b for b in review.blockers)
    assert review.history_status == "partial"


def test_other_brokers_and_other_symbols_are_left_alone(db_session):
    conn = _connection(db_session)
    _store(db_session, _row(BUY, "7.5", _at(1), broker="FIRSTRADE"))
    _negative(db_session)
    _positive(db_session, "QQQXZZ")
    before = _ledger(db_session)

    confirm_residue(db_session, conn, symbol="ZZZT", confirm=_value(db_session, conn))

    assert _ledger(db_session)[:-1] == before
    assert _holding_of_zzzt(db_session) == Decimal("7.5")
    assert [r.line.symbol for r in review_residues(db_session, conn).residues] == ["QQQXZZ"]


def _holding_of_zzzt(db) -> Decimal:
    rows = db.query(Transaction).filter_by(symbol="ZZZT")
    return sum((row.quantity if row.type == BUY else -row.quantity for row in rows), Decimal("0"))


def test_a_position_sold_after_a_split_is_validated_in_split_adjusted_shares(db_session):
    conn = _connection(db_session)
    _split(db_session, "10", date(2026, 3, 5))
    _store(db_session, _row(BUY, "1.2345", _at(2)), _row(SELL, "12.3453", _at(9)))

    row = confirm_residue(db_session, conn, symbol="ZZZT", confirm=_value(db_session, conn))

    assert (row.type, row.quantity) == (BUY, Decimal("0.0003"))
    _assert_both_zero(db_session)


@pytest.mark.parametrize("sold", ["0.41149", "0.41154"])
def test_what_an_odd_ratio_leaves_under_one_storage_step_passes(db_session, sold):
    conn = _connection(db_session)
    _split(db_session, "0.33333333", date(2026, 3, 5))
    _store(db_session, _row(BUY, "1.2345", _at(2)), _row(SELL, sold, _at(9)))

    confirm_residue(db_session, conn, symbol="ZZZT", confirm=_value(db_session, conn))

    assert Decimal("-0.00000001") < _holding(db_session)[0] < 0
    assert _pool(db_session)[0] == 0
    assert review_residues(db_session, conn).residues == ()


# ---- refused ----


def test_a_sandbox_connection_gets_the_report_and_not_the_write(db_session):
    conn = _connection(db_session, environment="sandbox")
    _positive(db_session)
    report = review_residues(db_session, conn)
    assert report.write_problem.startswith("only a production connection")
    _refused(db_session, conn, "only a production connection", confirm=report.residues[0].confirmation)


@pytest.mark.parametrize("status", ["disabled", "login_required", "unverified"])
def test_an_inactive_connection_is_refused(db_session, status):
    conn = _connection(db_session, status=status)
    _positive(db_session)
    _refused(db_session, conn, "not active", confirm=_value(db_session, conn))


def test_the_connection_is_read_again_under_the_lock(db_session):
    conn = _connection(db_session)
    _positive(db_session)
    value = _value(db_session, conn)
    assert conn.status == "active"
    other = sessionmaker(bind=db_session.get_bind())()
    other.get(BrokerConnection, conn.id).status = "disabled"
    other.commit()
    other.close()
    _refused(db_session, conn, "not active", confirm=value)


def test_no_usable_holdings_fetch_is_refused(db_session):
    conn = _connection(db_session, fetched=False)
    _positive(db_session)
    _refused(db_session, conn, "no complete holdings fetch")


def test_nothing_is_written_while_a_source_holding_could_not_be_read(db_session):
    conn = _connection(db_session, fetched=False)
    run = _add_holdings_run(db_session, conn, requested_accounts=[ACCOUNT])
    _add_holding(db_session, conn, run, symbol="ZZZT", quantity=Decimal("0.00008"), state="error", account_id=ACCOUNT)
    _positive(db_session)
    assert review_residues(db_session, conn).positions.uncomparable == 1
    _refused(db_session, conn, "could not be read", confirm=_value(db_session, conn))


@pytest.mark.parametrize("wrong", ["", "0" * 12, "short", "long"])
def test_a_wrong_confirmation_value_is_refused(db_session, wrong):
    conn = _connection(db_session)
    _positive(db_session)
    value = _value(db_session, conn)
    assert len(value) == 12
    wrong = {"short": value[:11], "long": value + "0"}.get(wrong, wrong)
    _refused(db_session, conn, "read the report again", confirm=wrong)


def test_the_value_names_the_planned_type_quantity_and_time(db_session):
    conn = _connection(db_session)
    _positive(db_session)
    [reported] = review_residues(db_session, conn).residues
    plan, planned_on = reported.plan, reported.ledger_digest
    assert plan.type is SELL and reported.confirmation == confirmation_value(plan, planned_on)
    values = {
        confirmation_value(plan, planned_on),
        confirmation_value(replace(plan, type=BUY), planned_on),
        confirmation_value(replace(plan, quantity=plan.quantity + Decimal("0.00000001")), planned_on),
        confirmation_value(replace(plan, trade_date=_at(10)), planned_on),
        confirmation_value(plan, "0" * 64),
    }
    assert len(values) == 5


def test_the_value_covers_every_column_the_row_sets(db_session, monkeypatch):
    conn = _connection(db_session)
    _positive(db_session)
    [reported] = review_residues(db_session, conn).residues
    row = build_adjustment_row(reported.plan)
    columns = {name for name in Transaction.__table__.columns.keys() if getattr(row, name) is not None}
    values = adjustment_values(reported.plan)
    assert set(values) == columns
    seen = {reported.confirmation}
    for name in values:
        changed = {**values, name: "something else"}
        monkeypatch.setattr(residue_confirm, "adjustment_values", lambda _plan, changed=changed: changed)
        seen.add(confirmation_value(reported.plan, reported.ledger_digest))
    assert len(seen) == len(values) + 1


def _change_the_anchor(**values):
    def change(_db, _earlier, _buy, anchor):
        for name, value in values.items():
            setattr(anchor, name, value)
    return change


@pytest.mark.parametrize(
    "change",
    [
        _change_the_anchor(currency="EUR"),
        _change_the_anchor(fx_rate_to_twd=Decimal("31")),
        _change_the_anchor(name="Invented Holdings"),
        lambda _db, earlier, _buy, _anchor: setattr(earlier[0], "quantity", Decimal("2.00001")),
        lambda _db, earlier, _buy, _anchor: setattr(earlier[0], "trade_date", _at(1, 5)),
        lambda _db, earlier, _buy, _anchor: [setattr(r, "type", t) for r, t in zip(earlier[1:], (SELL, BUY))],
        lambda db, *_rows: db.add_all([_row(BUY, "1", _at(4)), _row(SELL, "1", _at(5))]),
        lambda db, *_rows: _split(db, "2", date(2026, 3, 1)),
    ],
    ids=["currency", "fx rate", "name", "quantity", "time", "type", "rows added", "split before every trade"],
)
def test_a_value_from_before_any_such_change_is_refused(db_session, change):
    """In all but the quantity case the same type, quantity and time are planned against the same sell."""
    conn = _connection(db_session)
    earlier = _store(
        db_session, _row(BUY, "2", _at(1)), _row(BUY, "1", _at(1, 6)), _row(SELL, "1", _at(1, 6)),
        _row(SELL, "2", _at(1, 8)),
    )
    buy, anchor = _positive(db_session)
    value = _value(db_session, conn)

    change(db_session, earlier, buy, anchor)
    db_session.commit()

    [now] = review_residues(db_session, conn).residues
    assert now.plan is not None and now.plan.anchor.id == anchor.id
    assert now.confirmation != value
    _refused(db_session, conn, "read the report again", confirm=value)


def test_a_value_from_before_a_later_trade_is_refused(db_session):
    conn = _connection(db_session)
    _positive(db_session)
    value = _value(db_session, conn)
    _store(db_session, _row(BUY, "3", _at(12)), _row(SELL, "2.99999", _at(13)))
    _refused(db_session, conn, "read the report again", confirm=value)


def test_a_value_from_before_a_correction_is_refused_although_the_anchor_is_the_same(db_session):
    conn = _connection(db_session)
    buy, sell = _positive(db_session)
    [reported] = review_residues(db_session, conn).residues
    fingerprint, value = reported.plan.fingerprint, reported.confirmation
    buy.quantity = Decimal("1.23457")
    db_session.commit()
    [now] = review_residues(db_session, conn).residues
    assert (now.plan.anchor.id, now.plan.fingerprint) == (sell.id, fingerprint)
    assert now.plan.quantity == Decimal("0.00002")
    _refused(db_session, conn, "read the report again", confirm=value)


def test_a_residue_no_single_row_closes_is_refused(db_session):
    conn = _connection(db_session)
    _unplannable(db_session)
    [reported] = review_residues(db_session, conn).residues
    assert (reported.plan, reported.confirmation) == (None, None) and "below zero" in reported.problem
    _refused(db_session, conn, "no single adjustment row")


def test_a_residue_after_a_dip_that_recovered_is_reported_without_a_plan_and_can_be_acknowledged(db_session):
    conn = _connection(db_session)
    _dips_below_zero_and_recovers(db_session)
    [reported] = review_residues(db_session, conn).residues
    assert (reported.plan, reported.line.ledger_quantity) == (None, Decimal("0.00002"))
    assert "below zero" in reported.problem
    _refused(db_session, conn, "no single adjustment row")

    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    [residue] = review_history(db_session, conn).residues
    assert (residue.plannable, residue.blocks) == (False, False)


def _rounded_away(db):
    """Oversold by 0.00002 before a ten-for-one split and by 0.00000005 after it: 0.000020005 of the first day's
    shares would close it, the column holds 0.00002000, and 0.00000005 of today's shares would stay."""
    rows = _store(
        db,
        _row(BUY, "1", _at(2)), _row(SELL, "1.00002", _at(3)),
        _row(BUY, "2", _at(8)), _row(SELL, "2.00000005", _at(9)),
    )
    _split(db, "10", date(2026, 3, 5))
    return rows


def test_a_residue_the_rounded_row_would_not_close_counts_as_one_row_cannot_close_it(db_session):
    conn = _connection(db_session)
    _rounded_away(db_session)

    [reported] = review_residues(db_session, conn).residues

    assert reported.line.ledger_quantity == Decimal("-0.00020005")
    assert (reported.plan, reported.confirmation) == (None, None)
    assert reported.problem == "one adjustment row would not bring it to zero"
    _refused(db_session, conn, "no single adjustment row can close that residue")
    [residue] = review_history(db_session, conn).residues
    assert (residue.plannable, residue.blocks) == (False, True)

    before = _ledger(db_session)
    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    review = review_history(db_session, conn)
    assert review.residues[0].blocks is False and not any("residue" in b for b in review.blockers)
    assert _ledger(db_session) == before


@pytest.mark.parametrize(
    "bought, held, kind", [("10", "4", "difference"), ("10", "10.00003", "rounding"), ("10", "10", "equal")]
)
def test_a_symbol_without_a_residue_line_is_refused(db_session, bought, held, kind):
    conn = _connection(db_session, holdings=[("QQQXZZ", held)])
    _positive(db_session)
    _store(db_session, _row(BUY, bought, _at(2), symbol="QQQXZZ"))
    lines = {line.symbol: line.kind for line in review_residues(db_session, conn).positions.lines}
    assert lines == {"QQQXZZ": kind, "ZZZT": "residue"}
    value = _value(db_session, conn)
    for symbol in ("QQQXZZ", "NOPE", "*", "all", "", "ZZZT,QQQXZZ"):
        _refused(db_session, conn, "no open rounding residue", symbol=symbol, confirm=value)


def test_confirming_twice_writes_once(db_session):
    conn = _connection(db_session)
    _negative(db_session)
    value = _value(db_session, conn)
    confirm_residue(db_session, conn, symbol="ZZZT", confirm=value)
    _refused(db_session, conn, "no open rounding residue", confirm=value)


def test_a_second_adjustment_for_the_same_anchor_is_refused_by_the_database(db_session):
    conn = _connection(db_session)
    _positive(db_session)
    [reported] = review_residues(db_session, conn).residues
    # The anchor's fingerprint is taken, though by a row that does not close the position.
    _store(db_session, _row(BUY, "1", _at(1), broker="IB", import_fingerprint=reported.plan.fingerprint))
    _refused(db_session, conn, "may have an adjustment already", confirm=reported.confirmation)


def test_a_ledger_that_does_not_validate_is_rolled_back(db_session, monkeypatch):
    conn = _connection(db_session)
    _positive(db_session)
    value = _value(db_session, conn)

    def fail(*_args, **_kwargs):
        assert db_session.query(Transaction).filter(Transaction.adjustment_kind.isnot(None)).count() == 1
        raise ValueError("Cannot sell 5 shares of ZZZT")

    monkeypatch.setattr(residue_confirm, "_validate_symbol_ledger", fail)
    with pytest.raises(ResidueNotConfirmable) as raised:
        confirm_residue(db_session, conn, symbol="ZZZT", confirm=value)
    assert "ZZZT" not in str(raised.value) and raised.value.__suppress_context__
    _refused(db_session, conn, "broker's ledger of that symbol", confirm=value)


def test_another_brokers_oversold_rows_do_not_keep_the_adjustment_out(db_session):
    conn = _connection(db_session)
    _store(db_session, _row(SELL, "2", _at(1), broker="FIRSTRADE"))
    _positive(db_session)
    before = _ledger(db_session)
    row = confirm_residue(db_session, conn, symbol="ZZZT", confirm=_value(db_session, conn))
    assert (row.type, row.broker) == (SELL, "SCHWAB")
    assert _ledger(db_session)[:-1] == before
    assert review_residues(db_session, conn).residues == ()


def test_another_brokers_open_short_does_not_hide_an_overcovered_one(db_session):
    """Both sides of the broker's own rows are walked: its cover has no short of its own."""
    conn = _connection(db_session)
    _store(
        db_session,
        _row(SELL, "5", _at(1), broker="FIRSTRADE", position_side=PositionSide.SHORT),
        _row(BUY, "2", _at(4), position_side=PositionSide.SHORT),
    )
    _positive(db_session)
    _refused(db_session, conn, "broker's ledger of that symbol", confirm=_value(db_session, conn))


def test_another_brokers_shares_do_not_hide_an_oversell(db_session, monkeypatch):
    """The planner refuses such a ledger already; here it is made to plan, so that the check after it is what refuses."""
    conn = _connection(db_session)
    _store(db_session, _row(BUY, "7.5", _at(1), broker="FIRSTRADE"))
    _unplannable(db_session)
    _refused(db_session, conn, "no single adjustment row")
    sell = db_session.query(Transaction).filter_by(broker="SCHWAB", type=SELL).order_by(Transaction.id.desc()).first()
    plan = ResiduePlan(
        anchor=sell, type=SELL, quantity=Decimal("0.00003"), trade_date=sell.trade_date, fingerprint="f" * 64,
        position_change=Decimal("-0.00003"),
    )
    monkeypatch.setattr(residue_confirm, "plan_residue_adjustment", lambda *_args: plan)
    _refused(db_session, conn, "broker's ledger of that symbol", confirm=_value(db_session, conn))


def test_an_adjustment_that_does_not_close_the_line_is_rolled_back(db_session, monkeypatch):
    conn = _connection(db_session)
    _positive(db_session)
    value = _value(db_session, conn)

    def half(plan):
        row = build_adjustment_row(plan)
        row.quantity = row.quantity / 2
        return row

    monkeypatch.setattr(residue_confirm, "build_adjustment_row", half)
    _refused(db_session, conn, "would not close", confirm=value)


def test_a_failed_commit_leaves_nothing(db_session, monkeypatch):
    conn = _connection(db_session)
    _positive(db_session)
    before, value = _ledger(db_session), _value(db_session, conn)
    with monkeypatch.context() as patched:
        patched.setattr(db_session, "commit", lambda: (_ for _ in ()).throw(RuntimeError("commit failed")))
        with pytest.raises(RuntimeError, match="commit failed"):
            confirm_residue(db_session, conn, symbol="ZZZT", confirm=value)
    db_session.commit()
    assert _ledger(db_session) == before


def test_nothing_is_written_while_the_lock_is_held(db_session):
    conn = _connection(db_session)
    _positive(db_session)
    before, value = _ledger(db_session), _value(db_session, conn)
    with connection_sync_lock(db_session, conn.id) as acquired:
        assert acquired is True
        with pytest.raises(ConnectionBusy):
            confirm_residue(db_session, conn, symbol="ZZZT", confirm=value)
    assert _ledger(db_session) == before


# ---- the lock on the ledger table ----


class _FakeSession:
    """Records the statements a session of that dialect would run; ``error`` is raised by the LOCK TABLE."""

    def __init__(self, dialect, error=None):
        self.dialect, self.error, self.statements = SimpleNamespace(name=dialect), error, []

    def get_bind(self):
        return self

    def execute(self, statement):
        self.statements.append(str(statement))
        if self.error is not None and "LOCK TABLE" in str(statement):
            raise self.error


def _database_error(**codes) -> OperationalError:
    original = Exception("invented driver message")
    for name, value in codes.items():
        setattr(original, name, value)
    return OperationalError("LOCK TABLE transactions", {"quantity": "0.00005"}, original)


def test_postgresql_locks_the_ledger_table_with_a_bounded_wait():
    fake = _FakeSession("postgresql")
    lock_ledger_for_write(fake)
    assert fake.statements == [
        "SET LOCAL lock_timeout = '5s'", "LOCK TABLE transactions, corporate_actions IN SHARE ROW EXCLUSIVE MODE",
    ]


def test_other_databases_run_no_lock_statement():
    fake = _FakeSession("sqlite")
    lock_ledger_for_write(fake)
    assert fake.statements == []


def test_only_the_lock_timeout_is_reported_as_a_busy_ledger():
    for codes in ({"pgcode": "55P03"}, {"sqlstate": "55P03"}, {"pgcode": "40P01"}):
        with pytest.raises(LedgerBusy) as raised:
            lock_ledger_for_write(_FakeSession("postgresql", _database_error(**codes)))
        assert "LOCK" not in str(raised.value) and "0.00005" not in str(raised.value)
        assert raised.value.__suppress_context__
    with pytest.raises(OperationalError):
        lock_ledger_for_write(_FakeSession("postgresql", _database_error(pgcode="42501")))


def test_a_busy_ledger_rolls_back_and_writes_nothing(db_session, monkeypatch):
    conn = _connection(db_session)
    _positive(db_session)
    value = _value(db_session, conn)
    rolled_back = []
    event.listen(db_session, "after_rollback", lambda _session: rolled_back.append(True))

    def busy(_db):
        rolled_back.clear()
        lock_ledger_for_write(_FakeSession("postgresql", _database_error(pgcode="55P03")))

    monkeypatch.setattr(residue_confirm, "lock_ledger_for_write", busy)
    with pytest.raises(ResidueNotConfirmable) as raised:
        confirm_residue(db_session, conn, symbol="ZZZT", confirm=value)
    assert str(raised.value) == "the ledger is being written by something else; nothing was written"
    assert rolled_back == [True]
    _refused(db_session, conn, "being written by something else", confirm=value)


def test_the_ledger_is_locked_before_anything_is_flushed_or_planned(db_session, monkeypatch):
    """An edit committed just before the lock was granted is seen, also when its row was loaded earlier."""
    conn = _connection(db_session)
    buy, _sell = _positive(db_session)
    value = _value(db_session, conn)
    assert buy.quantity == Decimal("1.2346")
    before = len(_ledger(db_session))

    def edited_meanwhile(db):
        assert not db.new
        other = sessionmaker(bind=db.get_bind())()
        other.get(Transaction, buy.id).quantity = Decimal("1.23457")
        other.commit()
        other.close()

    monkeypatch.setattr(residue_confirm, "lock_ledger_for_write", edited_meanwhile)
    with pytest.raises(ResidueNotConfirmable, match="read the report again"):
        write_adjustment_with_rows(db_session, conn, symbol="ZZZT", confirm=value)
    db_session.commit()
    assert len(_ledger(db_session)) == before


# ---- together with rows that are not stored yet ----


def test_an_oversold_sell_and_its_buy_are_written_together(db_session):
    conn = _connection(db_session)
    _store(db_session, _row(BUY, "1.2345", _at(2)))
    before = _ledger(db_session)
    sell = _row(SELL, "1.23454", _at(9))

    buy = write_adjustment_with_rows(db_session, conn, symbol="ZZZT", rows=[sell], confirm=None)

    assert (buy.type, buy.quantity, buy.price) == (BUY, Decimal("0.00004"), 0)
    db_session.rollback()  # the caller commits: until then neither row is in the ledger
    assert _ledger(db_session) == before

    sell = _row(SELL, "1.23454", _at(9))
    write_adjustment_with_rows(db_session, conn, symbol="ZZZT", rows=[sell], confirm=None)
    db_session.commit()
    assert [row[0] for row in _ledger(db_session)][1:] == [sell.id, sell.id + 1]
    _assert_both_zero(db_session)


def test_neither_row_is_left_when_validation_fails(db_session):
    conn = _connection(db_session)
    _store(db_session, _row(BUY, "2", _at(1), position_side=PositionSide.SHORT), _row(BUY, "1.2345", _at(2)))
    before = _ledger(db_session)
    with pytest.raises(ResidueNotConfirmable, match="broker's ledger of that symbol"):
        write_adjustment_with_rows(
            db_session, conn, symbol="ZZZT", rows=[_row(SELL, "1.23454", _at(9))], confirm=None
        )
    db_session.commit()
    assert _ledger(db_session) == before


@pytest.mark.parametrize("sold", ["1.23456", "1.2345"], ids=["beyond the bound", "exactly sold out"])
def test_a_new_sell_does_not_widen_the_bound_and_needs_a_residue(db_session, sold):
    """One four-decimal buy allows 0.00005; the sell carries the source's own quantity and allows nothing."""
    conn = _connection(db_session)
    _store(db_session, _row(BUY, "1.2345", _at(2)))
    before = _ledger(db_session)
    with pytest.raises(ResidueNotConfirmable, match="no open rounding residue"):
        write_adjustment_with_rows(db_session, conn, symbol="ZZZT", rows=[_row(SELL, sold, _at(9))], confirm=None)
    db_session.commit()
    assert _ledger(db_session) == before


def test_rows_with_an_adjustment_are_refused_on_a_sandbox_connection_and_for_another_position(db_session):
    sandbox = _connection(db_session, environment="sandbox")
    conn = _connection(db_session)
    _store(db_session, _row(BUY, "1.2345", _at(2)))
    before = _ledger(db_session)
    with pytest.raises(ResidueNotConfirmable, match="only a production connection"):
        write_adjustment_with_rows(
            db_session, sandbox, symbol="ZZZT", rows=[_row(SELL, "1.23454", _at(9))], confirm=None
        )
    for other in (dict(broker="FIRSTRADE"), dict(symbol="QQQXZZ")):
        rows = [_row(SELL, "1.23454", _at(9)), _row(SELL, "1", _at(9), **other)]
        with pytest.raises(ValueError, match="new long rows"):
            write_adjustment_with_rows(db_session, conn, symbol="ZZZT", rows=rows, confirm=None)
    db_session.commit()
    assert _ledger(db_session) == before


# ---- the ordinary API and the removal ----


def _adjusted(db, conn) -> Transaction:
    _negative(db)
    return confirm_residue(db, conn, symbol="ZZZT", confirm=_value(db, conn))


def _payload(**over) -> dict:
    return {
        "symbol": "ZZZT", "market": "US", "type": "BUY", "quantity": "2", "price": "15", "currency": "USD",
        "fx_rate_to_twd": "30", "trade_date": "2026-03-12T00:00:00Z", "broker": "SCHWAB", **over,
    }


def test_the_api_neither_changes_nor_deletes_an_adjustment_row(client, db_session):
    adjustment = _adjusted(db_session, _connection(db_session))
    row_id, before = adjustment.id, _ledger(db_session)
    url = f"/api/portfolio/transactions/{row_id}"

    for response in (client.put(url, json=_payload()), client.delete(url)):
        assert response.status_code == 400
        assert "rounding adjustment" in response.json()["message"]
        assert "0.00004" not in response.text and "ZZZT" not in response.text

    db_session.expire_all()
    assert _ledger(db_session) == before


def test_the_api_still_changes_and_deletes_ordinary_rows_and_cannot_mark_one(client, db_session):
    created = client.post("/api/portfolio/transactions", json=_payload(adjustment_kind="rounding_residue"))
    assert created.status_code == 200
    row_id = created.json()["id"]
    url = f"/api/portfolio/transactions/{row_id}"
    assert db_session.get(Transaction, row_id).adjustment_kind is None

    assert client.put(url, json=_payload(quantity="3", adjustment_kind="rounding_residue")).status_code == 200
    db_session.expire_all()
    stored = db_session.get(Transaction, row_id)
    assert (stored.quantity, stored.adjustment_kind) == (Decimal("3"), None)
    assert client.delete(url).status_code == 200
    db_session.expire_all()
    assert _ledger(db_session) == []


def test_removing_an_adjustment_deletes_exactly_that_row(db_session, caplog):
    conn = _connection(db_session)
    _positive(db_session, "QQQXZZ")
    confirm_residue(db_session, conn, symbol="QQQXZZ", confirm=_value(db_session, conn, "QQQXZZ"))
    row_id = _adjusted(db_session, conn).id
    before, connection_before = _ledger(db_session), _stored(conn)
    value = removal_value(review_removal(db_session, conn, row_id=row_id))
    assert len(value) == 12 and _ledger(db_session) == before

    with caplog.at_level(logging.DEBUG):
        assert remove_adjustment(db_session, conn, row_id=row_id, confirm=f" {value.upper()} ") is False

    db_session.expire_all()
    assert _ledger(db_session) == [row for row in before if row[0] != row_id]
    assert _stored(conn) == connection_before
    assert [r.line.symbol for r in review_residues(db_session, conn).residues] == ["ZZZT"]
    assert f"ledger row {row_id}, removed" in caplog.text
    assert "ZZZT" not in caplog.text and "0.00004" not in caplog.text and ACCOUNT not in caplog.text


def _not_removed(db, conn, row_id, confirm, match):
    before = _ledger(db)
    with pytest.raises(AdjustmentNotRemovable, match=match):
        remove_adjustment(db, conn, row_id=row_id, confirm=confirm)
    db.commit()
    assert _ledger(db) == before


def test_a_removal_needs_the_value_of_the_row_as_it_is(db_session):
    conn = _connection(db_session)
    row = _adjusted(db_session, conn)
    value = removal_value(row)
    for wrong in ("", "0" * 12, value[:11], value + "0"):
        _not_removed(db_session, conn, row.id, wrong, "read the report again")
    row.quantity = Decimal("0.00005")
    db_session.commit()
    _not_removed(db_session, conn, row.id, value, "read the report again")


def test_only_an_adjustment_row_of_the_connections_broker_is_removed(db_session):
    conn = _connection(db_session)
    trade = _adjusted(db_session, conn).id - 1
    [other] = _store(
        db_session, _row(BUY, "0.00001", _at(1), broker="FIRSTRADE", adjustment_kind="rounding_residue")
    )
    for row_id in (trade, other.id, 987654):
        with pytest.raises(AdjustmentNotRemovable, match="not the id of an adjustment row"):
            review_removal(db_session, conn, row_id=row_id)
        _not_removed(db_session, conn, row_id, "0" * 12, "not the id of an adjustment row")
    _not_removed(db_session, conn, other.id, removal_value(other), "not the id of an adjustment row")


def test_no_removal_through_a_sandbox_or_inactive_connection(db_session):
    conn = _connection(db_session)
    row = _adjusted(db_session, conn)
    row_id, value = row.id, removal_value(row)
    sandbox = _connection(db_session, environment="sandbox")
    _not_removed(db_session, sandbox, row_id, value, "only a production connection")
    conn.status = "disabled"
    db_session.commit()
    _not_removed(db_session, conn, row_id, value, "not active")


def test_no_removal_while_a_lock_is_held(db_session, monkeypatch):
    conn = _connection(db_session)
    row = _adjusted(db_session, conn)
    row_id, value, before = row.id, removal_value(row), _ledger(db_session)
    with connection_sync_lock(db_session, conn.id):
        with pytest.raises(ConnectionBusy):
            remove_adjustment(db_session, conn, row_id=row_id, confirm=value)
    assert _ledger(db_session) == before

    def busy(_db):
        raise LedgerBusy("the ledger is being written by something else")

    monkeypatch.setattr(residue_confirm, "lock_ledger_for_write", busy)
    _not_removed(db_session, conn, row_id, value, "something else; nothing was deleted")


# ---- command line ----


@pytest.fixture()
def cli(db_session, capsys):
    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())
    printed = []

    def run(conn, *extra, command="confirm-residue"):
        code = cli_main([command, "--connection", str(conn.id), *extra], db_factory=factory)
        captured = capsys.readouterr()
        printed.append(captured.out + captured.err)
        return code, captured.out, captured.err

    yield run
    for secret in (ACCOUNT, TOKEN, ITEM):
        assert secret not in "".join(printed)


def test_cli_report_and_write(db_session, cli):
    conn = _connection(db_session)
    _buy, sell = _negative(db_session)
    _unplannable(db_session, "QQQXZZ")
    before, value = _ledger(db_session), _value(db_session, conn)

    code, out, err = cli(conn)

    command = f"confirm-residue --connection {conn.id} --symbol ZZZT --confirm {value}"
    assert (code, err) == (0, "")
    assert "  ZZZT ledger=-0.00004 source=0 bound=0.0001\n" in out
    assert (
        f"    planned: BUY 0.00004 at price 0 on 2026-03-09 (against ledger row {sell.id}) confirm={value}\n"
        f"    to write it: {command}\n"
    ) in out
    assert "  QQQXZZ ledger=0.00003 source=0 bound=0.0002\n    cannot be closed by one adjustment row: " in out
    assert f'confirm-history --connection {conn.id} --accept-residue QQQXZZ --reason "..."' in out
    assert "--symbol QQQXZZ" not in out and "write not available" not in out
    assert _ledger(db_session) == before

    code, out, err = cli(conn, *command.split()[3:])

    db_session.expire_all()
    row_id = _ledger(db_session)[-1][0]
    assert (code, err) == (0, "")
    assert out == f"connection {conn.id}: ZZZT BUY 0.00004 written as ledger row {row_id}\n"
    assert len(_ledger(db_session)) == len(before) + 1
    assert "ZZZT" not in cli(conn)[1]


def test_cli_refusals(db_session, cli):
    conn = _connection(db_session)
    _positive(db_session)
    before, value = _ledger(db_session), _value(db_session, conn)
    for extra, message in (
        (("--symbol", "ZZZT"), "--symbol needs --confirm"),
        (("--confirm", value), "--confirm goes with --symbol"),
        (("--symbol", "ZZZT", "--symbol", "QQQXZZ", "--confirm", value), "one symbol per call"),
    ):
        code, out, err = cli(conn, *extra)
        assert (code, out) == (2, "") and message in err
    code, out, err = cli(conn, "--symbol", "ZZZT", "--confirm", "0" * 12)
    assert (code, out) == (1, "") and "read the report again" in err
    with connection_sync_lock(db_session, conn.id):
        assert cli(conn, "--symbol", "ZZZT", "--confirm", value)[0] == 3
    assert _ledger(db_session) == before


def test_cli_on_a_sandbox_connection(db_session, cli):
    conn = _connection(db_session, environment="sandbox")
    _positive(db_session)
    before, value = _ledger(db_session), _value(db_session, conn)
    code, out, _err = cli(conn)
    assert code == 0
    assert "write not available: only a production connection may write to the ledger" in out
    assert "planned: SELL 0.00005" in out and "to write it" not in out
    code, _out, err = cli(conn, "--symbol", "ZZZT", "--confirm", value)
    assert code == 1 and "only a production connection" in err
    assert _ledger(db_session) == before


def test_cli_report_with_nothing_to_show(db_session, cli):
    without_fetch = _connection(db_session, fetched=False)
    code, out, _err = cli(without_fetch)
    assert code == 1 and "problem: no complete holdings fetch" in out
    code, out, _err = cli(_connection(db_session))
    assert code == 0 and "no open rounding residue" in out


def test_removing_an_adjustment_makes_a_complete_history_partial_again(db_session, caplog):
    conn = _connection(db_session)
    _positive(db_session)
    confirm_residue(db_session, conn, symbol="ZZZT", confirm=_value(db_session, conn))
    row_id = _adjusted(db_session, conn).id
    conn.history_status, conn.history_confirmed_at = "complete", datetime(2026, 4, 1, tzinfo=timezone.utc)
    db_session.commit()
    connection_before = _stored(conn)
    value = removal_value(review_removal(db_session, conn, row_id=row_id))

    with pytest.raises(AdjustmentNotRemovable):
        remove_adjustment(db_session, conn, row_id=row_id, confirm="0" * 12)
    db_session.refresh(conn)
    assert _stored(conn) == connection_before  # a refused removal changes nothing

    seen = []
    event.listen(db_session, "before_commit", lambda session: seen.append(
        (session.get(Transaction, row_id) in session.deleted, conn.history_status)
    ))
    with caplog.at_level(logging.INFO):
        assert remove_adjustment(db_session, conn, row_id=row_id, confirm=value) is True

    assert seen == [(True, "partial")]  # one commit carries the deletion and the status
    db_session.refresh(conn)
    assert db_session.get(Transaction, row_id) is None
    changed = {k for k, v in _stored(conn).items() if v != connection_before[k]}
    assert changed == {"history_status"} and conn.history_status == "partial"
    assert "history is partial again" in caplog.text


def test_cli_remove_residue_adjustment_says_when_history_is_partial_again(db_session, cli):
    conn = _connection(db_session)
    row_id = _adjusted(db_session, conn).id
    conn.history_status = "complete"
    db_session.commit()
    value = removal_value(db_session.get(Transaction, row_id))

    code, out, err = cli(conn, "--id", str(row_id), "--confirm", value, command="remove-residue-adjustment")

    assert (code, err) == (0, "")
    assert f"ledger row {row_id} deleted" in out
    assert f"connection {conn.id}: history was complete and is partial again" in out and "confirm-history" in out


def test_cli_remove_residue_adjustment(db_session, cli):
    conn = _connection(db_session)
    row_id = _adjusted(db_session, conn).id
    before, command = _ledger(db_session), "remove-residue-adjustment"
    value = removal_value(db_session.get(Transaction, row_id))

    code, out, err = cli(conn, "--id", str(row_id), command=command)

    assert (code, err) == (0, "")
    assert out == (
        f"ledger row {row_id}: ZZZT BUY 0.00004 at price 0 on 2026-03-09 confirm={value}\n"
        f"  to delete it: remove-residue-adjustment --connection {conn.id} --id {row_id} --confirm {value}\n"
    )
    code, out, err = cli(conn, "--id", str(row_id), "--confirm", "0" * 12, command=command)
    assert (code, out) == (1, "") and "read the report again" in err
    code, out, err = cli(conn, "--id", str(row_id - 1), command=command)
    assert (code, out) == (1, "") and "not the id of an adjustment row" in err
    with connection_sync_lock(db_session, conn.id):
        assert cli(conn, "--id", str(row_id), "--confirm", value, command=command)[0] == 3
    assert _ledger(db_session) == before

    code, out, err = cli(conn, "--id", str(row_id), "--confirm", value, command=command)

    assert (code, err) == (0, "") and f"ledger row {row_id} deleted" in out
    db_session.expire_all()
    assert _ledger(db_session) == before[:-1]


def test_nothing_is_written_while_a_source_holding_has_no_type_yet(db_session):
    conn = _connection(db_session, fetched=False)
    run = _add_holdings_run(db_session, conn, requested_accounts=[ACCOUNT])
    # another symbol's row, stored before the type was kept
    _add_holding(db_session, conn, run, symbol="QQQXZZ", quantity=Decimal("5"), security_type=None, account_id=ACCOUNT)
    _positive(db_session)
    report = review_residues(db_session, conn)
    assert report.positions.type_unknown == 1 and [r.line.symbol for r in report.residues] == ["ZZZT"]
    _refused(db_session, conn, "no security type yet", confirm=_value(db_session, conn))


def test_cash_among_the_holdings_does_not_keep_a_residue_from_being_closed(db_session):
    conn = _connection(db_session, fetched=False)
    run = _add_holdings_run(db_session, conn, requested_accounts=[ACCOUNT])
    _add_holding(db_session, conn, run, symbol="CUR:USD", quantity=Decimal("77"), security_type="cash",
                 account_id=ACCOUNT)
    _positive(db_session)
    row = confirm_residue(db_session, conn, symbol="ZZZT", confirm=_value(db_session, conn))
    assert row.adjustment_kind is not None
