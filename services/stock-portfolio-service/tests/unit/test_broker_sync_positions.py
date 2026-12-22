"""Unit tests for broker_sync position comparison."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal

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
from app.models.corporate_action import CorporateAction
from app.models.portfolio import PositionSide, Transaction, TransactionType
from app.services.broker_sync.connections import preflight
from app.services.broker_sync.positions import compare_positions
from app.services.broker_sync.tolerances import FOUR_DECIMAL_HALF_STEP


_TEST_CIPHER = TokenCipher(Fernet.generate_key())


def _make_connection(
    db_session,
    *,
    broker: str = "SCHWAB",
    enabled_accounts: tuple[str, ...] = ("acct-inv-1",),
    disabled_accounts: tuple[str, ...] = ("acct-chk-2",),
) -> BrokerConnection:
    cipher = _TEST_CIPHER
    conn = preflight(db_session, cipher, broker=broker, environment="sandbox")
    conn.access_token_enc = cipher.encrypt("access-sandbox-pos-0001")
    conn.item_id_enc = cipher.encrypt("item-pos-0001")
    conn.status = "active"
    db_session.commit()

    for idx, acc_id in enumerate(enabled_accounts, start=1):
        db_session.add(
            BrokerConnectionAccount(
                connection_id=conn.id,
                source_account_id=acc_id,
                mask=f"100{idx}",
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
                mask=f"200{idx}",
                name=f"Checking {idx}",
                type="depository",
                subtype="checking",
                enabled=False,
            )
        )
    db_session.commit()
    return conn


def _add_holdings_run(
    db_session,
    conn: BrokerConnection,
    *,
    requested_accounts: list[str] | None = None,
    result: str = "ok",
    complete_fetch: bool = True,
) -> BrokerSyncRun:
    run = BrokerSyncRun(
        connection_id=conn.id,
        kind="holdings",
        result=result,
        complete_fetch=complete_fetch,
        requested_accounts=json.dumps(
            requested_accounts if requested_accounts is not None else ["acct-inv-1"]
        ),
    )
    db_session.add(run)
    db_session.commit()
    return run


def _add_holding(
    db_session,
    conn: BrokerConnection,
    run: BrokerSyncRun,
    *,
    symbol: str | None = "ZZZT",
    quantity: Decimal | None = Decimal("10"),
    cost_basis: Decimal | None = Decimal("100"),
    account_id: str = "acct-inv-1",
    state: str = "staged",
    currency: str | None = "USD",
) -> BrokerSourceHolding:
    row = BrokerSourceHolding(
        run_id=run.id,
        connection_id=conn.id,
        source_account_id=account_id,
        symbol=symbol,
        quantity=quantity,
        cost_basis=cost_basis,
        currency=currency,
        state=state,
        raw_json="{}" if state == "error" else None,
    )
    db_session.add(row)
    db_session.commit()
    return row


def _add_tx(
    db_session,
    *,
    broker: str = "SCHWAB",
    symbol: str = "ZZZT",
    market: str = "US",
    tx_type: TransactionType = TransactionType.BUY,
    position_side: PositionSide = PositionSide.LONG,
    quantity: Decimal = Decimal("10"),
    price: Decimal = Decimal("10"),
    trade_date: datetime | None = None,
) -> Transaction:
    tx = Transaction(
        broker=broker,
        symbol=symbol,
        market=market,
        type=tx_type,
        position_side=position_side,
        quantity=quantity,
        price=price,
        currency="USD",
        trade_date=trade_date or datetime(2026, 5, 1, 14, 0, tzinfo=timezone.utc),
    )
    db_session.add(tx)
    db_session.commit()
    return tx


def _mark_posted_by_source(
    db_session,
    conn: BrokerConnection,
    tx: Transaction,
    *,
    source_tx_id: str = "src-tx-posted-1",
) -> BrokerSourceTransaction:
    tx_run = BrokerSyncRun(
        connection_id=conn.id,
        kind="transactions",
        result="ok",
        complete_fetch=True,
        requested_accounts=json.dumps(["acct-inv-1"]),
    )
    db_session.add(tx_run)
    db_session.commit()
    staged = BrokerSourceTransaction(
        connection_id=conn.id,
        source_transaction_id=source_tx_id,
        source_account_id="acct-inv-1",
        source_type="sell",
        kind="sell",
        symbol=tx.symbol,
        quantity=tx.quantity,
        price=tx.price,
        amount=tx.quantity * tx.price,
        currency="USD",
        posting_date=date(2026, 6, 1),
        first_seen_run_id=tx_run.id,
        last_seen_run_id=tx_run.id,
        state="posted",
        ledger_transaction_id=tx.id,
    )
    db_session.add(staged)
    db_session.commit()
    return staged


def test_equal_source_only_and_plain_difference(db_session):
    conn = _make_connection(db_session)
    run = _add_holdings_run(db_session, conn)

    # ZZZT: equal (10 vs 10)
    _add_tx(db_session, symbol="ZZZT", quantity=Decimal("10"))
    _add_holding(db_session, conn, run, symbol="zzzt", quantity=Decimal("10"), cost_basis=Decimal("100"))

    # QQQX: source_only (ledger has no row, source holds 5)
    _add_holding(db_session, conn, run, symbol="QQQX", quantity=Decimal("5"), cost_basis=Decimal("250"))

    # XXXY: plain difference (ledger 12 vs source 10)
    _add_tx(db_session, symbol="XXXY", quantity=Decimal("12"))
    _add_holding(db_session, conn, run, symbol="XXXY", quantity=Decimal("10"), cost_basis=Decimal("300"))

    # YYYW: closed on both sides (bought 3, sold 3, source 0) -> omitted
    _add_tx(db_session, symbol="YYYW", tx_type=TransactionType.BUY, quantity=Decimal("3"))
    _add_tx(db_session, symbol="YYYW", tx_type=TransactionType.SELL, quantity=Decimal("3"))

    report = compare_positions(db_session, conn)
    assert report.problem is None
    assert report.holdings_run_id == run.id
    assert report.uncomparable == 0
    assert [line.symbol for line in report.lines] == ["QQQX", "XXXY", "ZZZT"]

    by_sym = {line.symbol: line for line in report.lines}
    assert by_sym["ZZZT"].kind == "equal"
    assert by_sym["ZZZT"].difference == Decimal("0")
    assert by_sym["ZZZT"].source_cost_basis == Decimal("100")

    assert by_sym["QQQX"].kind == "source_only"
    assert by_sym["QQQX"].ledger_quantity == Decimal("0")
    assert by_sym["QQQX"].source_quantity == Decimal("5")
    assert by_sym["QQQX"].difference == Decimal("-5")
    assert by_sym["QQQX"].ledger_rows == 0

    assert by_sym["XXXY"].kind == "difference"
    assert by_sym["XXXY"].difference == Decimal("2")
    assert by_sym["XXXY"].ledger_rows == 1

    assert report.open_residues() == ()
    assert [line.symbol for line in report.differences()] == ["QQQX", "XXXY"]


def test_rounding_residue_and_beyond_bound_and_rounding_while_held(db_session):
    conn = _make_connection(db_session)
    run = _add_holdings_run(db_session, conn)

    # ZZZT: 4-decimal buy 0.4745 + posted 8-decimal sell 0.47445, source holds 0 -> residue
    _add_tx(db_session, symbol="ZZZT", tx_type=TransactionType.BUY, quantity=Decimal("0.4745"))
    sell_zzzt = _add_tx(db_session, symbol="ZZZT", tx_type=TransactionType.SELL, quantity=Decimal("0.47445"))
    _mark_posted_by_source(db_session, conn, sell_zzzt, source_tx_id="src-sell-zzzt")

    # QQQX: 1 four-decimal buy leaving 0.0002 (> bound 0.00005), source holds 0 -> difference
    _add_tx(db_session, symbol="QQQX", tx_type=TransactionType.BUY, quantity=Decimal("0.4745"))
    sell_qqqx = _add_tx(db_session, symbol="QQQX", tx_type=TransactionType.SELL, quantity=Decimal("0.4743"))
    _mark_posted_by_source(db_session, conn, sell_qqqx, source_tx_id="src-sell-qqqx")

    # XXXY: source still holds 10.00000, ledger has 10.00004 (diff 0.00004 <= bound 0.00005) -> rounding
    _add_tx(db_session, symbol="XXXY", tx_type=TransactionType.BUY, quantity=Decimal("10.00004"))
    _add_holding(db_session, conn, run, symbol="XXXY", quantity=Decimal("10"))

    report = compare_positions(db_session, conn)
    by_sym = {line.symbol: line for line in report.lines}

    zzzt = by_sym["ZZZT"]
    assert zzzt.kind == "residue"
    assert zzzt.difference == Decimal("0.00005")
    assert zzzt.bound == Decimal("0.00005")
    assert zzzt.ledger_rows == 2

    qqqx = by_sym["QQQX"]
    assert qqqx.kind == "difference"
    assert qqqx.difference == Decimal("0.0002")
    assert qqqx.bound == Decimal("0.00005")

    xxxy = by_sym["XXXY"]
    assert xxxy.kind == "rounding"
    assert xxxy.difference == Decimal("0.00004")
    assert xxxy.bound == Decimal("0.00005")

    assert [line.symbol for line in report.open_residues()] == ["ZZZT"]
    assert [line.symbol for line in report.differences()] == ["QQQX"]


def test_split_multiplies_bound_and_posted_row_adds_nothing(db_session):
    conn = _make_connection(db_session)
    run = _add_holdings_run(db_session, conn)

    # Buy before 10-for-1 split: 1.0000 share -> 10 shares after split, bound = 10 * 0.00005 = 0.0005
    _add_tx(
        db_session,
        symbol="ZZZT",
        market="US",
        tx_type=TransactionType.BUY,
        quantity=Decimal("1.0000"),
        trade_date=datetime(2026, 2, 1, 14, 0, tzinfo=timezone.utc),
    )
    db_session.add(
        CorporateAction(
            symbol="ZZZT",
            market="US",
            effective_date=date(2026, 3, 1),
            action_type="SPLIT",
            ratio=Decimal("10"),
            source="test",
            source_event_key="test-zzzt-split-2026-03-01",
        )
    )
    # Posted sell after split: adds nothing to bound
    posted_sell = _add_tx(
        db_session,
        symbol="ZZZT",
        market="US",
        tx_type=TransactionType.SELL,
        quantity=Decimal("9.9996"),
        trade_date=datetime(2026, 4, 1, 14, 0, tzinfo=timezone.utc),
    )
    _mark_posted_by_source(db_session, conn, posted_sell, source_tx_id="src-split-sell")
    db_session.commit()

    report = compare_positions(db_session, conn)
    line = report.lines[0]
    assert line.symbol == "ZZZT"
    assert line.ledger_quantity == Decimal("0.0004")
    assert line.bound == FOUR_DECIMAL_HALF_STEP * Decimal("10")
    assert line.kind == "residue"


def test_other_broker_and_short_side_ignored(db_session):
    conn = _make_connection(db_session, broker="SCHWAB")
    run = _add_holdings_run(db_session, conn)

    _add_tx(db_session, broker="SCHWAB", symbol="ZZZT", quantity=Decimal("5"))
    _add_tx(db_session, broker="FIRSTRADE", symbol="ZZZT", quantity=Decimal("99"))
    _add_tx(db_session, broker="FIRSTRADE", symbol="QQQX", quantity=Decimal("50"))
    _add_tx(
        db_session,
        broker="SCHWAB",
        symbol="ZZZT",
        position_side=PositionSide.SHORT,
        quantity=Decimal("7"),
    )
    _add_tx(
        db_session,
        broker="SCHWAB",
        symbol="XXXY",
        position_side=PositionSide.SHORT,
        quantity=Decimal("4"),
    )
    _add_holding(db_session, conn, run, symbol="ZZZT", quantity=Decimal("5"))

    report = compare_positions(db_session, conn)
    assert len(report.lines) == 1
    assert report.lines[0].symbol == "ZZZT"
    assert report.lines[0].kind == "equal"
    assert report.lines[0].ledger_quantity == Decimal("5")
    assert report.lines[0].ledger_rows == 1


def test_disabled_account_ignored_and_error_or_empty_symbol_uncomparable(db_session):
    conn = _make_connection(
        db_session,
        enabled_accounts=("acct-inv-1",),
        disabled_accounts=("acct-chk-2",),
    )
    run = _add_holdings_run(db_session, conn, requested_accounts=["acct-inv-1"])

    _add_holding(db_session, conn, run, symbol="ZZZT", quantity=Decimal("5"), account_id="acct-inv-1")
    # Disabled account row is ignored (not in lines, not counted in uncomparable)
    _add_holding(db_session, conn, run, symbol="QQQX", quantity=Decimal("9"), account_id="acct-chk-2")
    # Error state row on enabled account -> uncomparable
    _add_holding(
        db_session,
        conn,
        run,
        symbol="XXXY",
        quantity=None,
        currency=None,
        state="error",
        account_id="acct-inv-1",
    )
    # Missing symbol row on enabled account -> uncomparable
    _add_holding(db_session, conn, run, symbol="", quantity=Decimal("1"), account_id="acct-inv-1")
    _add_holding(db_session, conn, run, symbol=None, quantity=Decimal("2"), account_id="acct-inv-1")

    report = compare_positions(db_session, conn)
    assert report.problem is None
    assert [line.symbol for line in report.lines] == ["ZZZT"]
    assert report.uncomparable == 3


def test_holdings_run_problems_and_skipping_incomplete_runs(db_session):
    conn = _make_connection(db_session, enabled_accounts=("acct-inv-1",))

    # No complete holdings fetch at all
    r0 = compare_positions(db_session, conn)
    assert r0.problem == "no complete holdings fetch"
    assert r0.holdings_run_id is None
    assert r0.lines == ()

    # Older complete run covering acct-inv-1, followed by newer failed and incomplete runs
    good_run = _add_holdings_run(db_session, conn, requested_accounts=["acct-inv-1"])
    _add_holding(db_session, conn, good_run, symbol="ZZZT", quantity=Decimal("4"))
    _add_holdings_run(db_session, conn, requested_accounts=["acct-inv-1"], result="error", complete_fetch=False)
    _add_holdings_run(db_session, conn, requested_accounts=["acct-inv-1"], result="ok", complete_fetch=False)

    r1 = compare_positions(db_session, conn)
    assert r1.problem is None
    assert r1.holdings_run_id == good_run.id
    assert [line.symbol for line in r1.lines] == ["ZZZT"]

    # Newer complete run asked for different accounts than currently enabled
    mismatch_run = _add_holdings_run(db_session, conn, requested_accounts=["acct-inv-1", "acct-other-9"])
    r2 = compare_positions(db_session, conn)
    assert r2.holdings_run_id == mismatch_run.id
    assert r2.problem == "the latest holdings fetch does not cover the enabled accounts"
    assert r2.lines == ()


def test_compare_positions_writes_nothing(db_session):
    conn = _make_connection(db_session)
    run = _add_holdings_run(db_session, conn)
    _add_tx(db_session, symbol="ZZZT", quantity=Decimal("5.1234"))
    _add_holding(db_session, conn, run, symbol="ZZZT", quantity=Decimal("5.1234"))

    def _dump_transactions():
        return [
            (
                t.id,
                t.broker,
                t.symbol,
                t.market,
                t.type,
                t.position_side,
                t.quantity,
                t.price,
                t.trade_date,
            )
            for t in db_session.query(Transaction).order_by(Transaction.id).all()
        ]

    before = _dump_transactions()
    report = compare_positions(db_session, conn)
    after = _dump_transactions()

    assert report.problem is None
    assert before == after
    assert not db_session.dirty
    assert not db_session.new
    assert not db_session.deleted


def test_cli_positions_ok_and_problem(db_session, capsys):
    conn = _make_connection(db_session, enabled_accounts=("acct-secret-id-99",))
    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())

    # Problem case: no holdings fetch -> exit 1
    rc_err = cli_main(["positions", "--connection", str(conn.id)], db_factory=factory)
    out_err = capsys.readouterr()
    assert rc_err == 1
    assert "no complete holdings fetch" in out_err.out
    assert "acct-secret-id-99" not in out_err.out + out_err.err

    # OK case with one equal and one difference -> exit 0
    run = _add_holdings_run(db_session, conn, requested_accounts=["acct-secret-id-99"])
    _add_tx(db_session, symbol="ZZZT", quantity=Decimal("10.0000"))
    _add_holding(db_session, conn, run, symbol="ZZZT", quantity=Decimal("10"), account_id="acct-secret-id-99")
    _add_holding(
        db_session,
        conn,
        run,
        symbol="QQQX",
        quantity=Decimal("2.50000000"),
        cost_basis=Decimal("125.5000"),
        account_id="acct-secret-id-99",
    )

    rc_ok = cli_main(["positions", "--connection", str(conn.id)], db_factory=factory)
    out_ok = capsys.readouterr()
    assert rc_ok == 0
    assert "ZZZT" not in out_ok.out  # equal lines are not printed individually
    assert "QQQX ledger=0 source=2.5 difference=-2.5 bound=0 kind=source_only" in out_ok.out
    assert "equal=1" in out_ok.out
    assert "source_only=1" in out_ok.out
    assert "uncomparable=0" in out_ok.out
    assert "acct-secret-id-99" not in out_ok.out + out_ok.err


def test_an_error_holding_is_never_a_position_even_when_it_carries_a_quantity(db_session):
    conn = _make_connection(db_session)
    run = _add_holdings_run(db_session, conn)
    _add_holding(db_session, conn, run, symbol="QQQX", quantity=Decimal("5"), state="error")

    report = compare_positions(db_session, conn)

    assert report.problem is None and report.uncomparable == 1
    assert [line.symbol for line in report.lines] == []        # not offered as something the source holds
