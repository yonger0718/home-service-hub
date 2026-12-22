"""Unit tests for broker_sync history review, confirm_history, and CLI confirm-history."""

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
    BrokerSourceHolding,
    BrokerSourceTransaction,
    BrokerSyncRun,
)
from app.models.portfolio import Transaction, TransactionType
from app.services.broker_sync.connections import ConnectionBusy, preflight
from app.services.broker_sync.history import FULL_WINDOW_DAYS
from app.services.broker_sync.history_confirm import (
    HistoryNotConfirmable,
    confirm_history,
    review_history,
)
from app.services.broker_sync.locks import connection_sync_lock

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
    _add_holdings_run(db_session, conn, holdings=[("QQQX", Decimal("5"), "acct-inv-1")])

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

    # Now close ZZZT completely (plain difference on QQQX remains as source_only)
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
