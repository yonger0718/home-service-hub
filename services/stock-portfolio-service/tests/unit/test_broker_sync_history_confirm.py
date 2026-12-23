"""Unit tests for broker_sync history review, confirm_history, and CLI confirm-history."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

from shared_lib.plaid_link.cipher import TokenCipher

from app.cli.broker_sync import main as cli_main
from app.models.broker_sync import (
    BrokerConnection,
    BrokerConnectionAccount,
    BrokerResidueAcknowledgement,
    BrokerSourceHolding,
    BrokerSourceTransaction,
    BrokerSyncRun,
)
from app.models.corporate_action import CorporateAction
from app.models.portfolio import Transaction, TransactionType
from app.services.broker_sync.connections import ConnectionBusy, preflight
from app.services.broker_sync import history_confirm
from app.services.broker_sync.history import FULL_WINDOW_DAYS
from app.services.broker_sync.history_confirm import (
    HistoryNotConfirmable,
    ResidueNotAcknowledgeable,
    acknowledge_residue,
    confirm_history,
    review_history,
)
from app.services.broker_sync.locks import LedgerBusy, connection_sync_lock

TODAY = date(2026, 12, 22)
FULL_START = TODAY - timedelta(days=FULL_WINDOW_DAYS)
RECENT_START = TODAY - timedelta(days=90)


_TEST_CIPHER = TokenCipher(Fernet.generate_key())


def _make_connection(
    db_session,
    *,
    broker: str = "SCHWAB",
    status: str = "active",
    enabled_accounts: tuple[str, ...] = ("acct-inv-1",),
    disabled_accounts: tuple[str, ...] = (),
) -> BrokerConnection:
    cipher = _TEST_CIPHER
    conn = preflight(db_session, cipher, broker=broker, environment="sandbox")
    conn.access_token_enc = cipher.encrypt("access-sandbox-hc-0001")
    conn.item_id_enc = cipher.encrypt("item-hc-0001")
    conn.status = status
    db_session.commit()

    for idx, acc_id in enumerate(enabled_accounts, start=1):
        db_session.add(
            BrokerConnectionAccount(
                connection_id=conn.id,
                source_account_id=acc_id,
                mask=f"300{idx}",
                name=f"Brokerage {idx}",
                type="investment",
                subtype="brokerage",
                enabled=True,
            )
        )
    for idx, acc_id in enumerate(disabled_accounts, start=1):
        db_session.add(
            BrokerConnectionAccount(
                connection_id=conn.id,
                source_account_id=acc_id,
                mask=f"400{idx}",
                name=f"Other {idx}",
                type="investment",
                subtype="brokerage",
                enabled=False,
            )
        )
    db_session.commit()
    return conn


def _add_tx_run(
    db_session,
    conn: BrokerConnection,
    *,
    window_start: date = FULL_START,
    window_end: date = TODAY,
    requested_accounts: list[str] | None = None,
    rows_seen: int = 12,
    earliest_date_seen: date | None = date(2025, 3, 15),
    result: str = "ok",
    complete_fetch: bool = True,
) -> BrokerSyncRun:
    run = BrokerSyncRun(
        connection_id=conn.id,
        kind="transactions",
        window_start=window_start,
        window_end=window_end,
        rows_seen=rows_seen,
        earliest_date_seen=earliest_date_seen,
        result=result,
        complete_fetch=complete_fetch,
        requested_accounts=json.dumps(
            requested_accounts if requested_accounts is not None else ["acct-inv-1"]
        ),
    )
    db_session.add(run)
    if result == "ok" and complete_fetch and (window_end - window_start).days >= FULL_WINDOW_DAYS:
        conn.earliest_trade_date = earliest_date_seen
        conn.total_transactions = rows_seen
    db_session.commit()
    return run


def _add_holdings_run(
    db_session,
    conn: BrokerConnection,
    *,
    requested_accounts: list[str] | None = None,
    holdings: list[tuple[str, Decimal, str]] | None = None,
) -> BrokerSyncRun:
    run = BrokerSyncRun(
        connection_id=conn.id,
        kind="holdings",
        result="ok",
        complete_fetch=True,
        requested_accounts=json.dumps(
            requested_accounts if requested_accounts is not None else ["acct-inv-1"]
        ),
    )
    db_session.add(run)
    db_session.commit()
    for sym, qty, acc_id in holdings or []:
        db_session.add(
            BrokerSourceHolding(
                run_id=run.id,
                connection_id=conn.id,
                source_account_id=acc_id,
                symbol=sym,
                security_type="equity",
                quantity=qty,
                currency="USD",
                state="staged",
            )
        )
    db_session.commit()
    return run


def _connection_snapshot(conn: BrokerConnection) -> dict[str, object]:
    return {
        col.name: getattr(conn, col.name)
        for col in BrokerConnection.__table__.columns
    }


def test_happy_path_review_and_confirm(db_session):
    conn = _make_connection(db_session)
    full_run = _add_tx_run(db_session, conn)
    _add_holdings_run(db_session, conn, holdings=[("ZZZT", Decimal("10"), "acct-inv-1")])
    db_session.add(
        Transaction(
            broker="SCHWAB",
            symbol="ZZZT",
            market="US",
            type=TransactionType.BUY,
            quantity=Decimal("10"),
            price=Decimal("20"),
            currency="USD",
            trade_date=datetime(2026, 6, 1, 14, 0, tzinfo=timezone.utc),
        )
    )
    db_session.commit()

    review = review_history(db_session, conn)
    assert review.connection_id == conn.id
    assert review.history_status == "partial"
    assert review.confirmed is False
    assert review.basis_run_id == full_run.id
    assert review.earliest_trade_date == date(2025, 3, 15)
    assert review.total_transactions == 12
    assert review.blockers == ()
    assert review.uncovered_accounts == ()
    assert len(review.recent_runs) == 1

    before = _connection_snapshot(conn)
    confirmed_at = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    res = confirm_history(db_session, conn, confirm_run_id=full_run.id, now=confirmed_at)

    assert res.confirmed is True
    assert res.history_status == "complete"
    db_session.refresh(conn)
    after = _connection_snapshot(conn)
    assert after["history_status"] == "complete"
    assert after["history_confirmed_at"].replace(tzinfo=timezone.utc) == confirmed_at
    # Nothing else on the connection row changed (ignoring updated_at if touched by ORM)
    for key in before:
        if key in ("history_status", "history_confirmed_at", "updated_at"):
            continue
        assert after[key] == before[key], f"unexpected change to column {key}"


def test_refused_when_enabled_account_lacks_full_history(db_session):
    # Case 1: account enabled after the full fetch
    conn = _make_connection(db_session, enabled_accounts=("acct-inv-1",))
    full_run = _add_tx_run(db_session, conn, requested_accounts=["acct-inv-1"])
    new_acc = BrokerConnectionAccount(
        connection_id=conn.id,
        source_account_id="acct-inv-2",
        mask="3002",
        name="Brokerage 2",
        type="investment",
        subtype="brokerage",
        enabled=True,
    )
    db_session.add(new_acc)
    db_session.commit()
    _add_holdings_run(db_session, conn, requested_accounts=["acct-inv-1", "acct-inv-2"])

    rev1 = review_history(db_session, conn)
    assert len(rev1.uncovered_accounts) == 1
    assert rev1.uncovered_accounts[0][0] == new_acc.id
    assert any(f"accounts with no complete 24-month fetch: {new_acc.id}; run sync first" in b for b in rev1.blockers)

    with pytest.raises(HistoryNotConfirmable, match="accounts with no complete 24-month fetch"):
        confirm_history(db_session, conn, confirm_run_id=full_run.id)
    db_session.refresh(conn)
    assert conn.history_status == "partial"

    # Case 2: account was in the full fetch, then left out of a later complete fetch
    conn2 = _make_connection(db_session, broker="FIRSTRADE", enabled_accounts=("acct-a", "acct-b"))
    full_run2 = _add_tx_run(db_session, conn2, requested_accounts=["acct-a", "acct-b"])
    # Later complete fetch asked only for acct-a (acct-b had been disabled and re-enabled)
    _add_tx_run(
        db_session,
        conn2,
        window_start=RECENT_START,
        window_end=TODAY,
        requested_accounts=["acct-a"],
    )
    _add_holdings_run(db_session, conn2, requested_accounts=["acct-a", "acct-b"])

    rev2 = review_history(db_session, conn2)
    assert len(rev2.uncovered_accounts) == 1
    with pytest.raises(HistoryNotConfirmable, match="accounts with no complete 24-month fetch"):
        confirm_history(db_session, conn2, confirm_run_id=full_run2.id)
    db_session.refresh(conn2)
    assert conn2.history_status == "partial"


def test_refused_with_open_residue_but_allowed_with_plain_difference(db_session):
    conn = _make_connection(db_session)
    full_run = _add_tx_run(db_session, conn)
    _add_holdings_run(db_session, conn, holdings=[("QQQXZZ", Decimal("5"), "acct-inv-1")])

    # Open residue on ZZZT: 4-decimal buy 0.4745, posted 8-decimal sell 0.47445, source 0
    db_session.add(
        Transaction(
            broker="SCHWAB",
            symbol="ZZZT",
            market="US",
            type=TransactionType.BUY,
            quantity=Decimal("0.4745"),
            price=Decimal("10"),
            currency="USD",
            trade_date=datetime(2026, 4, 1, 14, 0, tzinfo=timezone.utc),
        )
    )
    sell_tx = Transaction(
        broker="SCHWAB",
        symbol="ZZZT",
        market="US",
        type=TransactionType.SELL,
        quantity=Decimal("0.47445"),
        price=Decimal("10"),
        currency="USD",
        trade_date=datetime(2026, 5, 1, 14, 0, tzinfo=timezone.utc),
    )
    db_session.add(sell_tx)
    db_session.commit()
    db_session.add(
        BrokerSourceTransaction(
            connection_id=conn.id,
            source_transaction_id="src-posted-res-1",
            source_account_id="acct-inv-1",
            source_type="sell",
            kind="sell",
            symbol="ZZZT",
            quantity=Decimal("0.47445"),
            price=Decimal("10"),
            amount=Decimal("4.7445"),
            currency="USD",
            posting_date=date(2026, 5, 2),
            first_seen_run_id=full_run.id,
            last_seen_run_id=full_run.id,
            state="posted",
            ledger_transaction_id=sell_tx.id,
        )
    )
    db_session.commit()

    with pytest.raises(HistoryNotConfirmable, match="open rounding residue for 1 symbol"):
        confirm_history(db_session, conn, confirm_run_id=full_run.id)

    # Now close ZZZT completely (plain difference on QQQXZZ remains as source_only)
    db_session.add(
        Transaction(
            broker="SCHWAB",
            symbol="ZZZT",
            market="US",
            type=TransactionType.SELL,
            quantity=Decimal("0.00005"),
            price=Decimal("0"),
            currency="USD",
            trade_date=datetime(2026, 5, 2, 14, 0, tzinfo=timezone.utc),
        )
    )
    db_session.commit()

    rev = review_history(db_session, conn)
    assert rev.blockers == ()
    assert len(rev.positions.differences()) == 1
    res = confirm_history(db_session, conn, confirm_run_id=full_run.id)
    assert res.confirmed is True
    assert res.history_status == "complete"


def test_refused_for_wrong_run_id_inactive_and_missing_holdings(db_session):
    conn = _make_connection(db_session)
    older_full = _add_tx_run(db_session, conn)
    newer_full = _add_tx_run(db_session, conn)
    recent_run = _add_tx_run(db_session, conn, window_start=RECENT_START, window_end=TODAY)
    _add_holdings_run(db_session, conn)

    # Older full run id
    with pytest.raises(
        HistoryNotConfirmable,
        match=f"the latest complete 24-month fetch is run {newer_full.id}, not {older_full.id}",
    ):
        confirm_history(db_session, conn, confirm_run_id=older_full.id)

    # Recent-window run id
    with pytest.raises(
        HistoryNotConfirmable,
        match=f"the latest complete 24-month fetch is run {newer_full.id}, not {recent_run.id}",
    ):
        confirm_history(db_session, conn, confirm_run_id=recent_run.id)

    # Inactive connection
    conn.status = "login_required"
    db_session.commit()
    with pytest.raises(HistoryNotConfirmable, match="connection is not active"):
        confirm_history(db_session, conn, confirm_run_id=newer_full.id)

    # Missing holdings fetch
    conn2 = _make_connection(db_session, broker="FIRSTRADE")
    full2 = _add_tx_run(db_session, conn2)
    with pytest.raises(HistoryNotConfirmable, match="no complete holdings fetch"):
        confirm_history(db_session, conn2, confirm_run_id=full2.id)


def test_already_complete_is_noop(db_session):
    conn = _make_connection(db_session)
    full_run = _add_tx_run(db_session, conn)
    _add_holdings_run(db_session, conn)
    original_ts = datetime(2026, 12, 20, 8, 0, 0, tzinfo=timezone.utc)
    conn.history_status = "complete"
    conn.history_confirmed_at = original_ts
    db_session.commit()

    res = confirm_history(db_session, conn, confirm_run_id=full_run.id)
    assert res.confirmed is False
    assert res.history_status == "complete"
    db_session.refresh(conn)
    assert conn.history_confirmed_at.replace(tzinfo=timezone.utc) == original_ts


def test_lock_held_raises_connection_busy(db_session):
    conn = _make_connection(db_session)
    full_run = _add_tx_run(db_session, conn)
    _add_holdings_run(db_session, conn)

    with connection_sync_lock(db_session, conn.id) as acquired:
        assert acquired is True
        with pytest.raises(ConnectionBusy):
            confirm_history(db_session, conn, confirm_run_id=full_run.id)

    db_session.refresh(conn)
    assert conn.history_status == "partial"


def test_refreshes_connection_under_lock_when_changed_by_another_session(db_session):
    conn = _make_connection(db_session)
    full_run = _add_tx_run(db_session, conn)
    _add_holdings_run(db_session, conn)

    # Another session updates status to login_required after db_session already loaded conn as active
    Session2 = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())
    other_db = Session2()
    try:
        other_conn = other_db.query(BrokerConnection).filter_by(id=conn.id).one()
        other_conn.status = "login_required"
        other_db.commit()
    finally:
        other_db.close()

    assert conn.status == "active"  # stale in-memory state before lock refresh
    with pytest.raises(HistoryNotConfirmable, match="connection is not active"):
        confirm_history(db_session, conn, confirm_run_id=full_run.id)
    assert conn.history_status == "partial"


def test_cli_confirm_history_report_confirm_refusal_busy_and_no_account_id(db_session, capsys):
    secret_acct = "acct-secret-source-id-777"
    conn = _make_connection(db_session, enabled_accounts=(secret_acct,))
    full_run = _add_tx_run(db_session, conn, requested_accounts=[secret_acct])
    _add_holdings_run(db_session, conn, requested_accounts=[secret_acct])
    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())

    # Report-only run prints `to confirm:` and changes nothing
    rc_report = cli_main(["confirm-history", "--connection", str(conn.id)], db_factory=factory)
    out_report = capsys.readouterr()
    assert rc_report == 0
    assert (
        f"to confirm: confirm-history --connection {conn.id} --confirm-run {full_run.id}"
        in out_report.out
    )
    assert secret_acct not in out_report.out + out_report.err
    db_session.refresh(conn)
    assert conn.history_status == "partial"

    # Refusal (wrong run id) exits 1 and prints error on stderr
    rc_refuse = cli_main(
        ["confirm-history", "--connection", str(conn.id), "--confirm-run", str(full_run.id + 99)],
        db_factory=factory,
    )
    out_refuse = capsys.readouterr()
    assert rc_refuse == 1
    assert "error:" in out_refuse.err
    assert secret_acct not in out_refuse.out + out_refuse.err

    # Busy lock exits 3
    with connection_sync_lock(db_session, conn.id) as acquired:
        assert acquired is True
        rc_busy = cli_main(
            ["confirm-history", "--connection", str(conn.id), "--confirm-run", str(full_run.id)],
            db_factory=factory,
        )
        out_busy = capsys.readouterr()
        assert rc_busy == 3
        assert "error:" in out_busy.err
        assert secret_acct not in out_busy.out + out_busy.err

    # Confirm succeeds and exits 0
    rc_ok = cli_main(
        ["confirm-history", "--connection", str(conn.id), "--confirm-run", str(full_run.id)],
        db_factory=factory,
    )
    out_ok = capsys.readouterr()
    assert rc_ok == 0
    assert f"connection {conn.id}: history confirmed complete (run {full_run.id})" in out_ok.out
    assert secret_acct not in out_ok.out + out_ok.err
    db_session.refresh(conn)
    assert conn.history_status == "complete"


def test_a_connection_with_no_enabled_account_cannot_be_confirmed(db_session):
    conn = _make_connection(db_session, enabled_accounts=())
    run = _add_tx_run(db_session, conn, requested_accounts=[])
    _add_holdings_run(db_session, conn, requested_accounts=[])

    review = review_history(db_session, conn)

    assert review.blockers == ("no account is enabled",)
    with pytest.raises(HistoryNotConfirmable, match="no account is enabled"):
        confirm_history(db_session, conn, confirm_run_id=run.id)
    db_session.refresh(conn)
    assert conn.history_status == "partial"


def test_recent_window_fetches_alone_are_no_basis(db_session):
    conn = _make_connection(db_session)
    recent = _add_tx_run(db_session, conn, window_start=TODAY - timedelta(days=90))
    _add_holdings_run(db_session, conn)

    review = review_history(db_session, conn)

    assert review.basis_run_id is None
    assert "no complete 24-month fetch yet" in review.blockers
    with pytest.raises(HistoryNotConfirmable, match="no complete 24-month fetch yet"):
        confirm_history(db_session, conn, confirm_run_id=recent.id)


# ---- residues one adjustment row cannot close ----


BUY, SELL = TransactionType.BUY, TransactionType.SELL


def _trade(db, type_, quantity, day, *, symbol="ZZZT", market="US") -> None:
    db.add(
        Transaction(
            broker="SCHWAB", symbol=symbol, market=market, type=type_, quantity=Decimal(quantity),
            price=Decimal("10"), currency="USD", trade_date=datetime(2026, 4, day, 14, tzinfo=timezone.utc),
        )
    )
    db.commit()


def _unplannable(db, symbol="ZZZT") -> None:
    """Oversold by 0.00002, later 0.00005 left over: no single row repairs both."""
    _trade(db, BUY, "1", 2, symbol=symbol)
    _trade(db, SELL, "1.00002", 3, symbol=symbol)
    _trade(db, BUY, "2", 6, symbol=symbol)
    _trade(db, SELL, "1.99995", 7, symbol=symbol)


def _plannable(db, symbol="ZZZT") -> None:
    _trade(db, BUY, "1.2346", 2, symbol=symbol)
    _trade(db, SELL, "1.23455", 3, symbol=symbol)


def _ready_connection(db, holdings=()):
    conn = _make_connection(db)
    run = _add_tx_run(db, conn)
    _add_holdings_run(db, conn, holdings=[(sym, Decimal(qty), "acct-inv-1") for sym, qty in holdings])
    return conn, run


def _acknowledgements(db) -> list[BrokerResidueAcknowledgement]:
    return db.query(BrokerResidueAcknowledgement).order_by(BrokerResidueAcknowledgement.id).all()


def _ledger_rows(db) -> list[tuple]:
    return [tuple(row) for row in db.query(*Transaction.__table__.columns).order_by(Transaction.id)]


def test_an_unplannable_residue_blocks_until_it_is_acknowledged(db_session):
    conn, run = _ready_connection(db_session)
    _unplannable(db_session)
    [residue] = review_history(db_session, conn).residues
    assert (residue.plannable, residue.acknowledged_at, residue.blocks) == (False, None, True)
    with pytest.raises(HistoryNotConfirmable, match="that one adjustment row cannot close"):
        confirm_history(db_session, conn, confirm_run_id=run.id)

    connection_before, ledger_before = _connection_snapshot(conn), _ledger_rows(db_session)
    when = datetime(2026, 12, 22, 9, tzinfo=timezone.utc)
    acknowledge_residue(db_session, conn, symbol=" zzzt ", reason="  invented reason ", now=when)

    db_session.expire_all()
    assert _connection_snapshot(conn) == connection_before
    assert _ledger_rows(db_session) == ledger_before
    [stored] = _acknowledgements(db_session)
    assert (stored.connection_id, stored.symbol, stored.ledger_quantity, stored.reason) == (
        conn.id, "ZZZT", Decimal("0.00003"), "invented reason"
    )
    assert stored.created_at.replace(tzinfo=timezone.utc) == when
    review = review_history(db_session, conn)
    assert stored.holdings_run_id == review.positions.holdings_run_id
    assert review.blockers == ()
    assert (review.residues[0].acknowledged_reason, review.residues[0].blocks) == ("invented reason", False)
    assert confirm_history(db_session, conn, confirm_run_id=run.id).confirmed is True


def test_a_plannable_residue_cannot_be_acknowledged_and_still_blocks(db_session):
    conn, run = _ready_connection(db_session)
    _plannable(db_session)
    with pytest.raises(ResidueNotAcknowledgeable, match="one adjustment row can close"):
        acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    assert _acknowledgements(db_session) == []

    # Not even an acknowledgement that is there already (stored while it was not plannable) lets it through.
    [residue] = review_history(db_session, conn).residues
    db_session.add(
        BrokerResidueAcknowledgement(
            connection_id=conn.id, symbol="ZZZT", ledger_quantity=residue.line.ledger_quantity,
            ledger_digest=residue.ledger_digest,
            holdings_run_id=review_history(db_session, conn).positions.holdings_run_id, reason="invented reason",
        )
    )
    db_session.commit()
    with pytest.raises(HistoryNotConfirmable, match="has to be closed with an adjustment"):
        confirm_history(db_session, conn, confirm_run_id=run.id)


@pytest.mark.parametrize("reason", ["", " \t\n "])
def test_an_acknowledgement_needs_a_reason(db_session, reason):
    conn, _run = _ready_connection(db_session)
    _unplannable(db_session)
    with pytest.raises(ResidueNotAcknowledgeable, match="a reason is required"):
        acknowledge_residue(db_session, conn, symbol="ZZZT", reason=reason)
    assert _acknowledgements(db_session) == []


@pytest.mark.parametrize(
    "bought, held, kind",
    [("10", "4", "difference"), ("10", "10.00003", "rounding"), ("10", "10", "equal"), (None, None, None)],
)
def test_a_symbol_without_a_residue_line_cannot_be_acknowledged(db_session, bought, held, kind):
    conn, _run = _ready_connection(db_session, holdings=[("QQQXZZ", held)] if held else [])
    _unplannable(db_session)
    if bought:
        _trade(db_session, BUY, bought, 2, symbol="QQQXZZ")
    kinds = {line.symbol: line.kind for line in review_history(db_session, conn).positions.lines}
    assert (kinds["ZZZT"], kinds.get("QQQXZZ")) == ("residue", kind)
    for symbol in ("QQQXZZ", "*", "all", "", "ZZZT,QQQXZZ"):
        with pytest.raises(ResidueNotAcknowledgeable, match="no open rounding residue"):
            acknowledge_residue(db_session, conn, symbol=symbol, reason="invented reason")
    assert _acknowledgements(db_session) == []


def test_no_acknowledgement_without_a_usable_holdings_fetch(db_session):
    conn = _make_connection(db_session)
    _unplannable(db_session)
    with pytest.raises(ResidueNotAcknowledgeable, match="no complete holdings fetch"):
        acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    assert _acknowledgements(db_session) == []


def test_a_covered_residue_is_not_acknowledged_twice_but_a_changed_one_is(db_session):
    conn, run = _ready_connection(db_session)
    _unplannable(db_session)
    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="first")
    with pytest.raises(ResidueNotAcknowledgeable, match="already acknowledged"):
        acknowledge_residue(db_session, conn, symbol="ZZZT", reason="again")
    assert len(_acknowledgements(db_session)) == 1

    _trade(db_session, BUY, "0.00001", 9)  # the ledger moves: still a residue, no longer the acknowledged one
    [residue] = review_history(db_session, conn).residues
    assert (residue.plannable, residue.acknowledged_at) == (False, None)
    with pytest.raises(HistoryNotConfirmable, match="that one adjustment row cannot close"):
        confirm_history(db_session, conn, confirm_run_id=run.id)

    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="second")
    assert [(a.ledger_quantity, a.reason) for a in _acknowledgements(db_session)] == [
        (Decimal("0.00003"), "first"), (Decimal("0.00004"), "second"),
    ]
    assert confirm_history(db_session, conn, confirm_run_id=run.id).confirmed is True


def test_every_symbol_needs_its_own_acknowledgement(db_session):
    conn, run = _ready_connection(db_session)
    _unplannable(db_session)
    _unplannable(db_session, "QQQXZZ")
    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    with pytest.raises(HistoryNotConfirmable, match=r"for 1 symbol\(s\) that one adjustment row cannot close"):
        confirm_history(db_session, conn, confirm_run_id=run.id)
    acknowledge_residue(db_session, conn, symbol="QQQXZZ", reason="invented reason")
    assert confirm_history(db_session, conn, confirm_run_id=run.id).confirmed is True


def test_another_connections_acknowledgement_does_not_cover(db_session):
    other, _run = _ready_connection(db_session)
    _unplannable(db_session)
    acknowledge_residue(db_session, other, symbol="ZZZT", reason="invented reason")
    other.status = "disabled"
    db_session.commit()
    conn, _run = _ready_connection(db_session)
    assert conn.id != other.id
    assert review_history(db_session, conn).residues[0].blocks is True


def test_acknowledging_while_the_lock_is_held_stores_nothing(db_session):
    conn, _run = _ready_connection(db_session)
    _unplannable(db_session)
    with connection_sync_lock(db_session, conn.id) as acquired:
        assert acquired is True
        with pytest.raises(ConnectionBusy):
            acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    assert _acknowledgements(db_session) == []


def test_rows_in_two_markets_are_not_plannable(db_session):
    conn, run = _ready_connection(db_session)
    _trade(db_session, BUY, "1.2346", 2)
    _trade(db_session, SELL, "1.23455", 3, market="LSE")
    [residue] = review_history(db_session, conn).residues
    assert residue.plannable is False
    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    assert confirm_history(db_session, conn, confirm_run_id=run.id).confirmed is True


def test_plannability_is_judged_on_split_adjusted_rows(db_session):
    """Read without the ten-for-one split, the first sell would take the position far below zero."""
    conn, _run = _ready_connection(db_session)
    _trade(db_session, BUY, "1", 2)
    _trade(db_session, SELL, "10", 8)
    _trade(db_session, BUY, "12", 9)
    _trade(db_session, SELL, "11.99997", 10)
    db_session.add(
        CorporateAction(
            symbol="ZZZT", market="US", action_type="split", ratio=Decimal("10"),
            effective_date=date(2026, 4, 6), source="test", source_event_key="invented-split",
        )
    )
    db_session.commit()
    [residue] = review_history(db_session, conn).residues
    assert (residue.line.ledger_quantity, residue.plannable) == (Decimal("0.00003"), True)


def test_a_residue_under_one_storage_step_of_the_anchors_day_can_be_acknowledged(db_session):
    """Before a ten-for-one split one stored step is ten of today's: 0.00000005 cannot be written there."""
    conn, run = _ready_connection(db_session)
    _trade(db_session, BUY, "1", 2)
    _trade(db_session, SELL, "1.00000001", 3)
    db_session.add(
        CorporateAction(
            symbol="ZZZT", market="US", action_type="split", ratio=Decimal("10"),
            effective_date=date(2026, 4, 6), source="test", source_event_key="invented-split",
        )
    )
    db_session.commit()
    _trade(db_session, BUY, "2", 8)
    _trade(db_session, SELL, "1.99999995", 9)
    [residue] = review_history(db_session, conn).residues
    assert (residue.line.ledger_quantity, residue.plannable) == (Decimal("-0.00000005"), False)

    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    assert confirm_history(db_session, conn, confirm_run_id=run.id).confirmed is True


def test_history_can_be_confirmed_after_a_residue_no_stored_row_closes_exactly_is_acknowledged(db_session):
    conn, run = _ready_connection(db_session)
    _trade(db_session, BUY, "1", 2)
    _trade(db_session, SELL, "1.00002", 3)
    _split(db_session, "10")
    _trade(db_session, BUY, "2", 8)
    _trade(db_session, SELL, "2.00000005", 9)
    with pytest.raises(HistoryNotConfirmable, match="that one adjustment row cannot close"):
        confirm_history(db_session, conn, confirm_run_id=run.id)

    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    assert confirm_history(db_session, conn, confirm_run_id=run.id).confirmed is True


def test_an_acknowledgement_covers_a_quantity_finer_than_its_column(db_session):
    """A reverse split can leave more decimals than are stored; the quantity is not what is compared."""
    conn, run = _ready_connection(db_session)
    _trade(db_session, BUY, "0.00010001", 2)
    db_session.add(
        CorporateAction(
            symbol="ZZZT", market="US", action_type="split", ratio=Decimal("0.125"),
            effective_date=date(2026, 4, 6), source="test", source_event_key="invented-reverse-split",
        )
    )
    db_session.commit()
    # Sold before it was bought: no single row closes this one.
    _trade(db_session, SELL, "1", 7)
    _trade(db_session, BUY, "1", 8)
    [residue] = review_history(db_session, conn).residues
    assert residue.line.ledger_quantity == Decimal("0.00001250125")
    assert residue.plannable is False

    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    with pytest.raises(ResidueNotAcknowledgeable, match="already acknowledged"):
        acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    assert confirm_history(db_session, conn, confirm_run_id=run.id).confirmed is True


def _split(db, ratio, *, day=6, key="invented-split") -> None:
    db.add(
        CorporateAction(
            symbol="ZZZT", market="US", action_type="split", ratio=Decimal(ratio),
            effective_date=date(2026, 4, day), source="test", source_event_key=key,
        )
    )
    db.commit()


def _blocks(db, conn) -> bool:
    [residue] = review_history(db, conn).residues
    assert residue.plannable is False
    return residue.blocks


def test_going_back_to_an_older_ledger_needs_a_new_acknowledgement(db_session):
    conn, run = _ready_connection(db_session)
    _trade(db_session, BUY, "0.00002", 2)  # never sold: no row closes it
    row = db_session.query(Transaction).one()
    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="first")
    row.quantity = Decimal("0.00003")
    db_session.commit()
    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="second")
    assert _blocks(db_session, conn) is False

    row.quantity = Decimal("0.00002")
    db_session.commit()

    assert _blocks(db_session, conn) is True
    with pytest.raises(HistoryNotConfirmable, match="that one adjustment row cannot close"):
        confirm_history(db_session, conn, confirm_run_id=run.id)
    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="third")
    assert [a.reason for a in _acknowledgements(db_session)] == ["first", "second", "third"]
    assert _blocks(db_session, conn) is False


def test_two_ledgers_whose_quantities_store_alike_are_told_apart(db_session):
    conn, _run = _ready_connection(db_session)
    _split(db_session, "0.125")
    _trade(db_session, BUY, "0.00010001", 2)
    _trade(db_session, SELL, "1", 7)
    _trade(db_session, BUY, "1", 8)
    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="first")
    db_session.query(Transaction).order_by(Transaction.id).first().quantity = Decimal("0.00010002")
    db_session.commit()
    assert _blocks(db_session, conn) is True
    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="second")
    first, second = _acknowledgements(db_session)
    assert first.ledger_quantity == second.ledger_quantity
    assert first.ledger_digest != second.ledger_digest


def _set(**values):
    def change(db):
        row = db.query(Transaction).order_by(Transaction.id.desc()).first()
        for name, value in values.items():
            setattr(row, name, value)
    return change


def _swap_types(db):
    """Two rows of equal size trade places: the net quantity stays."""
    sell, buy = db.query(Transaction).order_by(Transaction.id)[1:3]
    sell.type, buy.type = BUY, SELL


def _remove_a_round_trip(db):
    for row in db.query(Transaction).order_by(Transaction.id)[1:3]:
        db.delete(row)


def _replace_the_first_row_by_an_equal_one(db):
    """Deleted and entered again with the same values: another row, although nothing a reader adds up changed."""
    db.delete(db.query(Transaction).order_by(Transaction.id).first())
    _trade(db, BUY, "0.00001", 2)


@pytest.mark.parametrize(
    "change",
    [
        _set(quantity=Decimal("0.00004")),
        _set(trade_date=datetime(2026, 4, 9, 15, tzinfo=timezone.utc)),
        _swap_types,
        _remove_a_round_trip,
        lambda db: _trade(db, BUY, "0.00001", 10),
        lambda db: _split(db, "1.5", day=1),   # before every trade: no quantity changes
        _replace_the_first_row_by_an_equal_one,
    ],
    ids=["quantity", "time", "type", "row removed", "row added", "split added", "row replaced by an equal one"],
)
def test_an_acknowledgement_stops_covering_when_the_ledger_changes(db_session, change):
    conn, _run = _ready_connection(db_session)
    for type_, quantity, day in ((BUY, "0.00001", 2), (SELL, "1", 3), (BUY, "1", 6), (BUY, "0.00002", 9)):
        _trade(db_session, type_, quantity, day)
    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    assert _blocks(db_session, conn) is False

    change(db_session)
    db_session.commit()

    assert _blocks(db_session, conn) is True


def test_an_acknowledgement_keeps_covering_when_other_things_change(db_session):
    conn, _run = _ready_connection(db_session)
    _split(db_session, "2", day=1)
    _unplannable(db_session)
    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")

    _trade(db_session, BUY, "3", 9, symbol="QQQXZZ")                          # another symbol
    db_session.query(Transaction).filter_by(symbol="ZZZT").first().name = "Invented Co"
    db_session.add(                                                         # another broker's row of the symbol
        Transaction(
            broker="FIRSTRADE", symbol="ZZZT", market="US", type=BUY, quantity=Decimal("4"), price=Decimal("10"),
            currency="USD", trade_date=datetime(2026, 4, 9, 14, tzinfo=timezone.utc),
        )
    )
    db_session.commit()
    _add_holdings_run(db_session, conn)                                     # and a later fetch

    assert _blocks(db_session, conn) is False


def test_cli_accept_residue_and_the_three_report_states(db_session, capsys):
    secret = "acct-secret-source-id-778"
    conn = _make_connection(db_session, enabled_accounts=(secret,))
    run = _add_tx_run(db_session, conn, requested_accounts=[secret])
    _add_holdings_run(db_session, conn, requested_accounts=[secret])
    _unplannable(db_session)
    _plannable(db_session, "QQQXZZ")
    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())
    printed = []

    def cli(*extra):
        code = cli_main(["confirm-history", "--connection", str(conn.id), *extra], db_factory=factory)
        captured = capsys.readouterr()
        printed.append(captured.out + captured.err)
        return code, captured.out, captured.err

    code, out, _err = cli()
    assert code == 0
    assert "  QQQXZZ plannable (needs an adjustment row)\n" in out
    assert "  ZZZT not plannable, needs acknowledgement\n" in out

    for extra, message in (
        (("--accept-residue", "ZZZT"), "needs --reason"),
        (("--reason", "text"), "goes with --accept-residue"),
        (("--accept-residue", "ZZZT", "--reason", "text", "--confirm-run", str(run.id)), "cannot be combined"),
        (("--accept-residue", "ZZZT", "--accept-residue", "QQQXZZ", "--reason", "text"), "one symbol per call"),
    ):
        code, out, err = cli(*extra)
        assert (code, out) == (2, "") and message in err
    code, _out, err = cli("--accept-residue", "QQQXZZ", "--reason", "text")
    assert code == 1 and "one adjustment row can close" in err
    code, _out, err = cli("--accept-residue", "ZZZT", "--reason", " ")
    assert code == 1 and "a reason is required" in err
    with connection_sync_lock(db_session, conn.id):
        assert cli("--accept-residue", "ZZZT", "--reason", "text")[0] == 3
    assert _acknowledgements(db_session) == []

    code, out, _err = cli("--accept-residue", "ZZZT", "--reason", "invented reason")
    assert code == 0 and "residue of ZZZT acknowledged at ledger=0.00003" in out
    [stored] = _acknowledgements(db_session)
    code, out, _err = cli()
    assert f"  ZZZT not plannable, acknowledged {stored.created_at.date().isoformat()}: invented reason\n" in out
    assert "  QQQXZZ plannable (needs an adjustment row)\n" in out
    assert "cannot be confirmed yet" in out
    db_session.refresh(conn)
    assert conn.history_status == "partial"
    assert secret not in "".join(printed)


# ---- one ledger state for the quantity and the digest; the market in the digest ----


def test_a_split_moved_to_the_other_market_ends_the_acknowledgement(db_session):
    """Same date, type and ratio, another market: it now applies to other rows."""
    conn, _run = _ready_connection(db_session)
    _trade(db_session, BUY, "0.00001", 2, market="TW")
    _trade(db_session, BUY, "0.00002", 3)
    db_session.add(
        CorporateAction(
            symbol="ZZZT", market="TW", action_type="split", ratio=Decimal("2"),
            effective_date=date(2026, 4, 6), source="test", source_event_key="invented-market-split",
        )
    )
    db_session.commit()
    [before] = review_history(db_session, conn).residues
    assert (before.line.ledger_quantity, before.plannable) == (Decimal("0.00004"), False)
    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    assert _blocks(db_session, conn) is False

    db_session.query(CorporateAction).one().market = "US"
    db_session.commit()

    [after] = review_history(db_session, conn).residues
    assert after.line.ledger_quantity == Decimal("0.00005")
    assert after.ledger_digest != before.ledger_digest and after.blocks is True


def test_a_row_moved_to_the_other_market_ends_the_acknowledgement(db_session):
    conn, _run = _ready_connection(db_session)
    _trade(db_session, BUY, "0.00001", 2, market="TW")
    _trade(db_session, BUY, "0.00002", 3)
    acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    assert _blocks(db_session, conn) is False

    db_session.query(Transaction).order_by(Transaction.id).first().market = "US"
    db_session.commit()
    assert review_history(db_session, conn).residues[0].blocks is True


@pytest.mark.parametrize("call", ["acknowledge", "confirm"])
def test_the_ledger_is_locked_before_the_position_and_the_digest_are_read(db_session, monkeypatch, call):
    """Quantity and digest come from separate queries: nothing may be committed between them."""
    conn, run = _ready_connection(db_session)
    _trade(db_session, BUY, "0.00002", 2)
    if call == "confirm":
        acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    order = []
    locked = history_confirm.lock_ledger_and_read_again
    compared = history_confirm.compare_positions
    monkeypatch.setattr(history_confirm, "lock_ledger_and_read_again", lambda db: (order.append("lock"), locked(db))[1])
    monkeypatch.setattr(
        history_confirm, "compare_positions", lambda *a, **kw: (order.append("read"), compared(*a, **kw))[1]
    )

    if call == "acknowledge":
        acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    else:
        assert confirm_history(db_session, conn, confirm_run_id=run.id).confirmed is True
    assert order[0] == "lock" and "read" in order[1:]


@pytest.mark.parametrize("call", ["acknowledge", "confirm"])
def test_a_busy_ledger_records_nothing(db_session, monkeypatch, call):
    conn, run = _ready_connection(db_session)
    _trade(db_session, BUY, "0.00002", 2)
    if call == "confirm":
        acknowledge_residue(db_session, conn, symbol="ZZZT", reason="invented reason")
    stored = len(_acknowledgements(db_session))

    def busy(_db):
        raise LedgerBusy("the ledger is being written by something else")

    monkeypatch.setattr(history_confirm, "lock_ledger_and_read_again", busy)
    refusal = ResidueNotAcknowledgeable if call == "acknowledge" else HistoryNotConfirmable
    with pytest.raises(refusal, match="being written by something else; nothing was recorded"):
        if call == "acknowledge":
            acknowledge_residue(db_session, conn, symbol="ZZZT", reason="again")
        else:
            confirm_history(db_session, conn, confirm_run_id=run.id)
    db_session.commit()
    db_session.refresh(conn)
    assert len(_acknowledgements(db_session)) == stored and conn.history_status == "partial"


def test_a_refused_confirmation_ends_its_transaction(db_session):
    """Otherwise the ledger lock would be held until the caller closes the session."""
    conn, run = _ready_connection(db_session)
    _trade(db_session, BUY, "0.00002", 2)  # an open residue blocks
    rolled_back = []
    event.listen(db_session, "after_rollback", lambda _session: rolled_back.append(True))
    with pytest.raises(HistoryNotConfirmable):
        confirm_history(db_session, conn, confirm_run_id=run.id)
    assert rolled_back


def test_history_is_not_confirmed_while_a_holding_has_no_security_type(db_session):
    conn = _make_connection(db_session)
    full_run = _add_tx_run(db_session, conn)
    run = _add_holdings_run(db_session, conn, holdings=[("ZZZT", Decimal("10"), "acct-inv-1")])
    held = db_session.query(BrokerSourceHolding).filter_by(run_id=run.id).one()
    held.security_type = None                 # stored before the type was kept
    db_session.commit()

    review = review_history(db_session, conn)
    assert review.blockers == ("1 source holding(s) have no security type yet; run sync first",)
    with pytest.raises(HistoryNotConfirmable, match="no security type yet"):
        confirm_history(db_session, conn, confirm_run_id=full_run.id)
    db_session.refresh(conn)
    assert conn.history_status == "partial"

    held = db_session.query(BrokerSourceHolding).filter_by(run_id=run.id).one()
    held.security_type = "etf"                # what the next sync stores
    db_session.commit()
    assert review_history(db_session, conn).blockers == ()


def test_cash_among_the_holdings_does_not_block_the_history(db_session):
    conn = _make_connection(db_session)
    full_run = _add_tx_run(db_session, conn)
    run = _add_holdings_run(db_session, conn, holdings=[("CUR:USD", Decimal("120"), "acct-inv-1")])
    held = db_session.query(BrokerSourceHolding).filter_by(run_id=run.id).one()
    held.security_type = "cash"
    db_session.commit()

    review = review_history(db_session, conn)
    assert review.blockers == () and review.positions.lines == () and len(review.positions.cash) == 1
    assert confirm_history(db_session, conn, confirm_run_id=full_run.id).confirmed is True
