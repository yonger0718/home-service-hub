"""Unit tests for broker_sync staging sync, locking, row errors, CLI sync/runs, and log hygiene."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable

import pytest
from cryptography.fernet import Fernet
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from shared_lib.plaid_link.cipher import TokenCipher
from shared_lib.plaid_link.client import PlaidClient

from app.cli.broker_sync import main as cli_main
from app.models.broker_sync import (
    BrokerConnection,
    BrokerConnectionAccount,
    BrokerSourceHolding,
    BrokerSourceTransaction,
    BrokerSyncRaw,
    BrokerSyncRun,
)
from app.models.portfolio import BrokerCashFlow, Dividend, Transaction
from app.services.broker_sync.connections import (
    ConnectionBusy,
    EnvironmentMismatch,
    consent_reminder_due,
    preflight,
    recheck_login_required,
    send_consent_reminder,
    set_account_enabled,
    verify,
)
from app.services.broker_sync.history import account_history_covered
from app.services.broker_sync.plaid_source import PAGINATION_INCONSISTENT, PlaidSource
from app.services.broker_sync.source import HoldingsSnapshot, NotReady, RawPage, SourceHolding, TransactionsPage
import app.services.broker_sync.sync as sync_module
from app.services.broker_sync.source import SourceTransaction
from app.services.broker_sync.sync import _fits_numeric_38_18, check_row, fetch_window
from app.services.broker_sync.sync import (
    FULL_WINDOW_DAYS,
    RECENT_WINDOW_DAYS,
    WAIT_STEPS,
    connection_sync_lock,
    runs_proving_absence,
    runs_usable_for_absence,
    sync_all,
    sync_connection,
)

ACCESS_TOKEN = "access-sandbox-sync-0001"
ITEM_ID = "item-sync-0001"
TODAY = date(2026, 12, 22)

@pytest.fixture(autouse=True)
def _stdout_is_a_terminal(monkeypatch):
    """`link` and `relink` print the login address only to a terminal; the tests stand in for one."""
    monkeypatch.setattr("app.cli.broker_sync._stdout_is_terminal", lambda: True)



class FakeTransport:
    def __init__(self, handler: Callable[[str, dict[str, Any]], tuple[int, str]]):
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._handler = handler

    def __call__(
        self,
        url: str,
        headers: dict[str, str],
        body_bytes: bytes,
        timeout: float,
    ) -> tuple[int, str]:
        path = "/" + url.split(".com/", 1)[1]
        body = json.loads(body_bytes.decode("utf-8"))
        self.calls.append((path, body))
        return self._handler(path, body)


def _make_cipher() -> TokenCipher:
    return TokenCipher(Fernet.generate_key())


def _make_source(transport: FakeTransport, *, env: str = "sandbox") -> PlaidSource:
    return PlaidSource(
        PlaidClient(
            env=env,
            client_id="cid-sync-0001",
            secret="sec-sync-0001",
            transport=transport,
        )
    )


def _make_connection(
    db_session,
    cipher: TokenCipher,
    *,
    broker: str = "SCHWAB",
    environment: str = "sandbox",
    status: str = "active",
    automatic: bool = False,
    enabled_accounts: tuple[str, ...] = ("acct-inv-1",),
    disabled_accounts: tuple[str, ...] = ("acct-chk-2",),
    access_token: str = ACCESS_TOKEN,
    item_id: str = ITEM_ID,
) -> BrokerConnection:
    conn = preflight(db_session, cipher, broker=broker, environment=environment)
    conn.access_token_enc = cipher.encrypt(access_token)
    conn.item_id_enc = cipher.encrypt(item_id)
    conn.status = status
    conn.automatic = automatic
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


def _raw_tx(
    idx: int,
    *,
    account_id: str = "acct-inv-1",
    security_id: str | None = "sec-01",
    tx_date: str | None = "2026-11-03",
    tx_datetime: str | None = "2026-11-01T00:00:00Z",
    include_datetime: bool = True,
    quantity: Any = 3,
    price: Any = 40.5,
    amount: Any = 121.5,
    fees: Any = 0,
    tx_type: str = "buy",
    subtype: str = "buy",
    iso_currency_code: str | None = "USD",
    unofficial_currency_code: str | None = None,
    tx_id: str | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "investment_transaction_id": tx_id if tx_id is not None else f"tx-{idx:04d}",
        "account_id": account_id,
        "security_id": security_id,
        "date": tx_date,
        "name": f"BUY ACME #{idx}",
        "quantity": quantity,
        "amount": amount,
        "price": price,
        "fees": fees,
        "type": tx_type,
        "subtype": subtype,
        "iso_currency_code": iso_currency_code,
        "unofficial_currency_code": unofficial_currency_code,
    }
    if include_datetime:
        row["transaction_datetime"] = tx_datetime
    return row


def _default_sync_handler(
    tx_rows: list[dict[str, Any]],
    *,
    holdings: list[dict[str, Any]] | None = None,
    consent: str | None = None,
) -> Callable[[str, dict[str, Any]], tuple[int, str]]:
    securities = [
        {"security_id": "sec-01", "ticker_symbol": "ACME", "name": "Acme Test Corp"},
        {"security_id": "sec-02", "ticker_symbol": "BETA", "name": "Beta Holdings Inc"},
    ]
    if holdings is None:
        holdings = [
            {
                "account_id": "acct-inv-1",
                "security_id": "sec-01",
                "quantity": 10,
                "cost_basis": 405,
                "institution_price": 42,
                "institution_price_as_of": "2026-12-21",
                "institution_value": 420,
                "iso_currency_code": "USD",
            }
        ]

    def handler(path: str, body: dict[str, Any]) -> tuple[int, str]:
        if path == "/investments/transactions/get":
            offset = body["options"]["offset"]
            count = body["options"]["count"]
            chunk = tx_rows[offset : offset + count]
            return 200, json.dumps(
                {
                    "investment_transactions": chunk,
                    "securities": securities,
                    "total_investment_transactions": len(tx_rows),
                    "accounts": [],
                    "item": {},
                    "request_id": f"req-tx-{offset}",
                }
            )
        if path == "/investments/holdings/get":
            return 200, json.dumps(
                {
                    "holdings": holdings,
                    "securities": securities,
                    "accounts": [],
                    "request_id": "req-hold",
                }
            )
        if path == "/item/get":
            return 200, json.dumps({"item": _item_ok(consent=consent), "request_id": "req-item"})
        if path == "/accounts/get":
            return 200, json.dumps({"accounts": [_ACCOUNT_INV_1], "request_id": "req-acct"})
        raise AssertionError(f"unexpected path: {path}")

    return handler


_ACCOUNT_INV_1 = {"account_id": "acct-inv-1", "mask": "1001", "name": "Brokerage 1", "type": "investment",
                  "subtype": "brokerage"}


def _item_ok(*, consent: str | None = None, error: str | None = None, institution: str = "ins_11") -> dict[str, Any]:
    return {
        "institution_id": institution,
        "products": ["investments"],
        "billed_products": ["investments"],
        "consented_products": ["investments"],
        "consent_expiration_time": consent,
        "error": {"error_type": "ITEM_ERROR", "error_code": error} if error else None,
    }


# --- Full pagination, raw sha256, no existing table changes, log hygiene ---


def test_full_sync_1169_rows_raw_sha256_and_ledger_untouched(db_session, caplog):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    rows = [
        _raw_tx(i, tx_date="2025-02-15" if i == 1 else "2026-11-03")
        for i in range(1, 1170)
    ]
    transport = FakeTransport(_default_sync_handler(rows))
    source = _make_source(transport)

    before_counts = (
        db_session.query(Transaction).count(),
        db_session.query(Dividend).count(),
        db_session.query(BrokerCashFlow).count(),
    )

    with caplog.at_level(logging.DEBUG):
        res = sync_connection(db_session, source, cipher, conn, today=TODAY)

    assert res.result == "ok"
    assert res.complete_fetch is True
    assert res.rows_seen == 1169
    assert res.rows_new == 1169
    assert res.rows_changed == 0
    assert res.rows_error == 0
    assert res.earliest_date_seen == date(2025, 2, 15)
    assert res.holdings_result == "ok"
    assert res.holdings_count == 1

    tx_calls = [c for c in transport.calls if c[0] == "/investments/transactions/get"]
    assert [c[1]["options"]["offset"] for c in tx_calls] == [0, 500, 1000]
    assert all(c[1]["options"]["account_ids"] == ["acct-inv-1"] for c in transport.calls)

    staged = db_session.query(BrokerSourceTransaction).filter_by(connection_id=conn.id).all()
    assert len(staged) == 1169
    assert len({r.source_transaction_id for r in staged}) == 1169
    assert all(r.trade_date is None and r.trade_date_source is None for r in staged)

    raw_rows = (
        db_session.query(BrokerSyncRaw)
        .filter_by(run_id=res.tx_run_id)
        .order_by(BrokerSyncRaw.seq.asc())
        .all()
    )
    assert len(raw_rows) == 3
    for raw in raw_rows:
        assert raw.sha256 == hashlib.sha256(raw.body.encode("utf-8")).hexdigest()

    # Existing ledger tables must be completely untouched
    after_counts = (
        db_session.query(Transaction).count(),
        db_session.query(Dividend).count(),
        db_session.query(BrokerCashFlow).count(),
    )
    assert after_counts == before_counts

    # Log hygiene at DEBUG
    for rec in caplog.records:
        msg = rec.getMessage()
        assert ACCESS_TOKEN not in msg
        assert ITEM_ID not in msg


# --- Inconsistent paging ---


@pytest.mark.parametrize(
    "case",
    [
        "total_changed",
        "short_then_empty",
        "dup_across_pages",
        "dup_within_page",
        "more_than_total",
        "missing_total",
    ],
)
def test_inconsistent_paging_leaves_history_untouched_and_unusable_for_absence(db_session, case: str):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    securities = [{"security_id": "sec-01", "ticker_symbol": "ACME", "name": "Acme Test Corp"}]

    def handler(path: str, body: dict[str, Any]) -> tuple[int, str]:
        offset = body["options"]["offset"]
        if case == "total_changed":
            if offset == 0:
                return 200, json.dumps({
                    "investment_transactions": [_raw_tx(i) for i in range(1, 501)],
                    "securities": securities,
                    "total_investment_transactions": 1169,
                    "request_id": "r1",
                })
            return 200, json.dumps({
                "investment_transactions": [_raw_tx(i) for i in range(501, 1001)],
                "securities": securities,
                "total_investment_transactions": 1170,
                "request_id": "r2",
            })
        if case == "short_then_empty":
            if offset == 0:
                return 200, json.dumps({
                    "investment_transactions": [_raw_tx(i) for i in range(1, 501)],
                    "securities": securities,
                    "total_investment_transactions": 1169,
                    "request_id": "r1",
                })
            if offset == 500:
                return 200, json.dumps({
                    "investment_transactions": [_raw_tx(i) for i in range(501, 901)],
                    "securities": securities,
                    "total_investment_transactions": 1169,
                    "request_id": "r2",
                })
            return 200, json.dumps({
                "investment_transactions": [],
                "securities": securities,
                "total_investment_transactions": 1169,
                "request_id": "r3",
            })
        if case == "dup_across_pages":
            if offset == 0:
                return 200, json.dumps({
                    "investment_transactions": [_raw_tx(i) for i in range(1, 501)],
                    "securities": securities,
                    "total_investment_transactions": 600,
                    "request_id": "r1",
                })
            return 200, json.dumps({
                "investment_transactions": [_raw_tx(1)] + [_raw_tx(i) for i in range(502, 601)],
                "securities": securities,
                "total_investment_transactions": 600,
                "request_id": "r2",
            })
        if case == "dup_within_page":
            return 200, json.dumps({
                "investment_transactions": [_raw_tx(1), _raw_tx(1)],
                "securities": securities,
                "total_investment_transactions": 2,
                "request_id": "r1",
            })
        if case == "more_than_total":
            return 200, json.dumps({
                "investment_transactions": [_raw_tx(1), _raw_tx(2), _raw_tx(3)],
                "securities": securities,
                "total_investment_transactions": 2,
                "request_id": "r1",
            })
        if case == "missing_total":
            return 200, json.dumps({
                "investment_transactions": [_raw_tx(1)],
                "securities": securities,
                "request_id": "r1",
            })
        raise AssertionError(case)

    res = sync_connection(db_session, _make_source(FakeTransport(handler)), cipher, conn, today=TODAY)
    assert res.result == "error"
    assert res.complete_fetch is False
    assert res.error_code == PAGINATION_INCONSISTENT

    db_session.refresh(conn)
    assert conn.last_sync_at is None
    assert conn.history_ready_at is None
    assert conn.earliest_trade_date is None
    assert conn.total_transactions is None
    assert conn.last_error_code == PAGINATION_INCONSISTENT
    assert _usable(db_session, conn.id, "acct-inv-1") == []


# --- Row errors & recovery ---


def test_row_errors_staged_without_failing_good_rows_and_later_clean_recovers(db_session):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)

    # Use raw JSON strings so 18- and 19-decimal numbers and 21-digit integers are preserved verbatim
    tx_list_json = (
        '['
        '{"investment_transaction_id": "tx-good-1", "account_id": "acct-inv-1", "security_id": "sec-01",'
        ' "date": "2026-11-03", "transaction_datetime": "2026-11-01T00:00:00Z",'
        ' "quantity": 1.123456789012345678, "price": 10.5, "amount": 11.8, "fees": 0,'
        ' "type": "buy", "subtype": "buy", "iso_currency_code": "USD", "unofficial_currency_code": null},'
        '{"investment_transaction_id": "tx-good-2", "account_id": "acct-inv-1", "security_id": "sec-01",'
        ' "date": "2026-11-04", "quantity": 2, "price": 10, "amount": 20, "fees": 0,'
        ' "type": "buy", "subtype": "buy", "iso_currency_code": "USD", "unofficial_currency_code": null},'
        '{"investment_transaction_id": "tx-bad-null-ccy", "account_id": "acct-inv-1", "security_id": "sec-01",'
        ' "date": "2026-11-03", "quantity": 1, "price": 10, "amount": 10, "fees": 0,'
        ' "type": "buy", "subtype": "buy", "iso_currency_code": null, "unofficial_currency_code": null},'
        '{"investment_transaction_id": "tx-bad-empty-ccy", "account_id": "acct-inv-1", "security_id": "sec-01",'
        ' "date": "2026-11-03", "quantity": 1, "price": 10, "amount": 10, "fees": 0,'
        ' "type": "buy", "subtype": "buy", "iso_currency_code": "", "unofficial_currency_code": null},'
        '{"investment_transaction_id": "tx-bad-unofficial-ccy", "account_id": "acct-inv-1", "security_id": "sec-01",'
        ' "date": "2026-11-03", "quantity": 1, "price": 10, "amount": 10, "fees": 0,'
        ' "type": "buy", "subtype": "buy", "iso_currency_code": null, "unofficial_currency_code": "USDT"},'
        '{"investment_transaction_id": "tx-bad-19dec", "account_id": "acct-inv-1", "security_id": "sec-01",'
        ' "date": "2026-11-03", "quantity": 1.1234567890123456789, "price": 10, "amount": 10, "fees": 0,'
        ' "type": "buy", "subtype": "buy", "iso_currency_code": "USD", "unofficial_currency_code": null},'
        '{"investment_transaction_id": "tx-bad-21int", "account_id": "acct-inv-1", "security_id": "sec-01",'
        ' "date": "2026-11-03", "quantity": 1, "price": 10, "amount": 123456789012345678901, "fees": 0,'
        ' "type": "buy", "subtype": "buy", "iso_currency_code": "USD", "unofficial_currency_code": null},'
        '{"investment_transaction_id": "tx-bad-nodate", "account_id": "acct-inv-1", "security_id": "sec-01",'
        ' "date": null, "quantity": 1, "price": 10, "amount": 10, "fees": 0,'
        ' "type": "buy", "subtype": "buy", "iso_currency_code": "USD", "unofficial_currency_code": null}'
        ']'
    )
    tx_body = (
        f'{{"investment_transactions": {tx_list_json},'
        ' "securities": [{"security_id": "sec-01", "ticker_symbol": "ACME", "name": "Acme Test Corp"}],'
        ' "total_investment_transactions": 8, "request_id": "req-err-rows"}'
    )
    hold_body = '{"holdings": [], "securities": [], "accounts": [], "request_id": "req-h"}'

    def handler(path: str, body: dict[str, Any]) -> tuple[int, str]:
        return (200, tx_body) if path == "/investments/transactions/get" else (200, hold_body)

    res = sync_connection(db_session, _make_source(FakeTransport(handler)), cipher, conn, today=TODAY)
    assert res.result == "ok"
    assert res.complete_fetch is True
    assert res.rows_seen == 8
    assert res.rows_error == 6

    by_id = {
        r.source_transaction_id: r
        for r in db_session.query(BrokerSourceTransaction).filter_by(connection_id=conn.id).all()
    }
    assert by_id["tx-good-1"].state == "staged"
    assert by_id["tx-good-1"].transaction_datetime == "2026-11-01T00:00:00Z"
    assert by_id["tx-good-2"].state == "staged"
    assert by_id["tx-good-2"].transaction_datetime is None

    for bad_ccy in ("tx-bad-null-ccy", "tx-bad-empty-ccy", "tx-bad-unofficial-ccy"):
        row = by_id[bad_ccy]
        assert row.state == "error"
        assert row.currency is None
        assert "no currency" in (row.reason or "")
        assert row.raw_json and bad_ccy in row.raw_json

    row_19 = by_id["tx-bad-19dec"]
    assert row_19.state == "error"
    assert row_19.quantity is None
    assert "value does not fit: quantity" in (row_19.reason or "")
    assert "1.1234567890123456789" not in (row_19.reason or "")
    assert row_19.raw_json and "1.1234567890123456789" in row_19.raw_json

    row_21 = by_id["tx-bad-21int"]
    assert row_21.state == "error"
    assert row_21.amount is None
    assert "value does not fit: amount" in (row_21.reason or "")
    assert "123456789012345678901" not in (row_21.reason or "")

    row_nodate = by_id["tx-bad-nodate"]
    assert row_nodate.state == "error"
    assert row_nodate.posting_date is None
    assert "no posting date" in (row_nodate.reason or "")

    # Later clean copy of an error row turns it into staged and clears raw_json & reason
    clean_rows = [_raw_tx(1, tx_id="tx-bad-null-ccy", iso_currency_code="USD", amount=10)]
    res2 = sync_connection(
        db_session,
        _make_source(FakeTransport(_default_sync_handler(clean_rows))),
        cipher,
        conn,
        today=TODAY,
    )
    assert res2.result == "ok"
    assert res2.rows_changed == 1
    db_session.expire_all()
    recovered = (
        db_session.query(BrokerSourceTransaction)
        .filter_by(connection_id=conn.id, source_transaction_id="tx-bad-null-ccy")
        .one()
    )
    assert recovered.state == "staged"
    assert recovered.currency == "USD"
    assert recovered.reason is None
    assert recovered.raw_json is None


# --- Database error redaction ---


def test_database_error_redacted_in_logs_and_cli_and_releases_lock(
    db_session, caplog, capsys, monkeypatch
):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    rows = [_raw_tx(1)]
    source = _make_source(FakeTransport(_default_sync_handler(rows)))

    def failing_stage(*args, **kwargs):
        raise IntegrityError(
            "INSERT INTO broker_source_transaction VALUES (:amount, :symbol)",
            {"amount": "98765.43", "symbol": "SECRET_TICKER"},
            Exception("unique violation"),
        )

    monkeypatch.setattr(sync_module, "_stage_transactions", failing_stage)
    with caplog.at_level(logging.DEBUG):
        res = sync_connection(db_session, source, cipher, conn, today=TODAY)

    assert res.result == "error"
    assert res.error_code == "db_error:IntegrityError"
    db_session.refresh(conn)
    assert conn.last_sync_at is None
    assert conn.last_error_code == "db_error:IntegrityError"
    failed_run = db_session.query(BrokerSyncRun).filter_by(id=res.tx_run_id).one()
    assert failed_run.result == "error"
    assert failed_run.error_code == "db_error:IntegrityError"
    assert failed_run.finished_at is not None
    # what the source sent is kept even though staging failed
    assert db_session.query(BrokerSyncRaw).filter_by(run_id=res.tx_run_id).count() == 1
    assert db_session.query(BrokerSourceTransaction).count() == 0

    for rec in caplog.records:
        assert rec.exc_info is None
        text = f"{rec.getMessage()} {rec.args!r} {rec.__dict__!r}"
        assert "98765.43" not in text
        assert "SECRET_TICKER" not in text
        assert "INSERT INTO" not in text

    # Lock must have been released: a subsequent sync succeeds once staging works again
    monkeypatch.undo()
    res_after = sync_connection(db_session, source, cipher, conn, today=TODAY)
    assert res_after.result == "ok"

    # Also verify CLI output does not leak statement/params when sync_connection returns db_error
    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())

    def failing_sync(*args, **kwargs):
        raise IntegrityError(
            "INSERT INTO broker_source_transaction VALUES (:amount, :symbol)",
            {"amount": "98765.43", "symbol": "SECRET_TICKER"},
            Exception("boom"),
        )

    monkeypatch.setattr("app.cli.broker_sync.sync_connection", failing_sync)
    rc = cli_main(["sync", "--connection", str(conn.id)], db_factory=factory, source=source, cipher=cipher)
    captured = capsys.readouterr()
    assert rc == 2
    assert "98765.43" not in captured.out + captured.err
    assert "SECRET_TICKER" not in captured.out + captured.err
    assert "INSERT INTO" not in captured.out + captured.err


# --- Failed fetch matrix ---


@pytest.mark.parametrize(
    "mode",
    ["first_page_error", "later_page_error", "not_ready", "holdings_only_failure", "raised_exception"],
)
def test_failed_fetch_history_fields_behavior(db_session, mode: str):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    securities = [{"security_id": "sec-01", "ticker_symbol": "ACME", "name": "Acme Test Corp"}]

    def handler(path: str, body: dict[str, Any]) -> tuple[int, str]:
        if path == "/investments/transactions/get":
            if mode == "first_page_error":
                return 500, json.dumps(
                    {"error_type": "API_ERROR", "error_code": "INTERNAL_SERVER_ERROR", "request_id": "r1"}
                )
            if mode == "not_ready":
                return 400, json.dumps(
                    {"error_type": "ITEM_ERROR", "error_code": "PRODUCT_NOT_READY", "request_id": "r1"}
                )
            if mode == "later_page_error":
                if body["options"]["offset"] == 0:
                    return 200, json.dumps({
                        "investment_transactions": [_raw_tx(i) for i in range(1, 501)],
                        "securities": securities,
                        "total_investment_transactions": 600,
                        "request_id": "r1",
                    })
                return 500, json.dumps(
                    {"error_type": "API_ERROR", "error_code": "INTERNAL_SERVER_ERROR", "request_id": "r2"}
                )
            if mode == "raised_exception":
                raise RuntimeError("unexpected crash")
            return 200, json.dumps({
                "investment_transactions": [_raw_tx(1, tx_date="2026-05-01")],
                "securities": securities,
                "total_investment_transactions": 1,
                "request_id": "r1",
            })
        if path == "/investments/holdings/get":
            return 500, json.dumps(
                {"error_type": "API_ERROR", "error_code": "INTERNAL_SERVER_ERROR", "request_id": "rh"}
            )
        raise AssertionError(path)

    source = _make_source(FakeTransport(handler))
    if mode == "raised_exception":
        with pytest.raises(RuntimeError, match="unexpected crash"):
            sync_connection(db_session, source, cipher, conn, today=TODAY)
    else:
        res = sync_connection(db_session, source, cipher, conn, today=TODAY)

    db_session.refresh(conn)
    if mode == "holdings_only_failure":
        assert res.result == "ok"
        assert res.holdings_result == "error"
        assert res.holdings_error_code == "INTERNAL_SERVER_ERROR"
        assert conn.last_sync_at is not None
        assert conn.history_ready_at is not None
        assert conn.earliest_trade_date == date(2026, 5, 1)
        assert conn.total_transactions == 1
    else:
        assert conn.last_sync_at is None
        assert conn.history_ready_at is None
        assert conn.earliest_trade_date is None
        assert conn.total_transactions is None
        if mode == "later_page_error":
            assert db_session.query(BrokerSourceTransaction).filter_by(connection_id=conn.id).count() == 500
        if mode == "not_ready":
            assert conn.last_error_code is None
        if mode == "raised_exception":
            run = db_session.query(BrokerSyncRun).filter_by(connection_id=conn.id).one()
            assert run.result == "error"
            assert run.finished_at is not None


# --- Idempotent rerun & change detection ---


def test_identical_rerun_and_changes_on_staged_vs_posted(db_session):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    rows = [_raw_tx(1, amount=100), _raw_tx(2, amount=200)]

    r1 = sync_connection(db_session, _make_source(FakeTransport(_default_sync_handler(rows))), cipher, conn, today=TODAY)
    assert (r1.rows_seen, r1.rows_new, r1.rows_changed) == (2, 2, 0)

    r2 = sync_connection(db_session, _make_source(FakeTransport(_default_sync_handler(rows))), cipher, conn, today=TODAY)
    assert (r2.rows_seen, r2.rows_new, r2.rows_changed) == (2, 0, 0)
    staged = db_session.query(BrokerSourceTransaction).filter_by(connection_id=conn.id).order_by(BrokerSourceTransaction.id).all()
    assert len(staged) == 2
    assert all(s.first_seen_run_id == r1.tx_run_id and s.last_seen_run_id == r2.tx_run_id for s in staged)

    # Mark row 2 as posted, then change amount on both rows
    staged[1].state = "posted"
    db_session.commit()

    changed_rows = [_raw_tx(1, amount=105), _raw_tx(2, amount=205)]
    r3 = sync_connection(db_session, _make_source(FakeTransport(_default_sync_handler(changed_rows))), cipher, conn, today=TODAY)
    assert (r3.rows_seen, r3.rows_new, r3.rows_changed) == (2, 0, 2)

    db_session.expire_all()
    s1 = db_session.query(BrokerSourceTransaction).filter_by(source_transaction_id="tx-0001").one()
    s2 = db_session.query(BrokerSourceTransaction).filter_by(source_transaction_id="tx-0002").one()
    assert s1.amount == Decimal("105")
    assert s1.state == "staged"
    assert s2.amount == Decimal("200")  # untouched because posted
    assert s2.state == "posted"
    assert s2.reason and "changed" in s2.reason


# --- Polling & wait steps ---


def test_product_not_ready_wait_steps_and_no_wait_and_exhausted(db_session):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)

    # 3x PRODUCT_NOT_READY then success with wait=True
    attempts = {"n": 0}
    base = _default_sync_handler([_raw_tx(1)])

    def handler_3x(path: str, body: dict[str, Any]) -> tuple[int, str]:
        if path == "/investments/transactions/get":
            attempts["n"] += 1
            if attempts["n"] <= 3:
                return 400, json.dumps(
                    {"error_type": "ITEM_ERROR", "error_code": "PRODUCT_NOT_READY", "request_id": "r"}
                )
        return base(path, body)

    sleeps: list[float] = []
    res = sync_connection(
        db_session,
        _make_source(FakeTransport(handler_3x)),
        cipher,
        conn,
        today=TODAY,
        wait=True,
        sleep=sleeps.append,
    )
    assert res.result == "ok"
    assert sleeps == [5, 10, 20]

    # wait=False -> 1 call, not_ready, no new staging rows
    conn2 = _make_connection(db_session, cipher, broker="FIRSTRADE")
    t_nr = FakeTransport(
        lambda path, body: (
            400,
            json.dumps({"error_type": "ITEM_ERROR", "error_code": "PRODUCT_NOT_READY", "request_id": "r"}),
        )
    )
    res_nr = sync_connection(db_session, _make_source(t_nr), cipher, conn2, today=TODAY, wait=False)
    assert res_nr.result == "not_ready"
    assert len(t_nr.calls) == 1
    assert db_session.query(BrokerSourceTransaction).filter_by(connection_id=conn2.id).count() == 0

    # Steps exhausted -> not_ready after len(WAIT_STEPS) sleeps
    sleeps2: list[float] = []
    res_ex = sync_connection(
        db_session,
        _make_source(FakeTransport(lambda p, b: (400, json.dumps({"error_type": "ITEM_ERROR", "error_code": "PRODUCT_NOT_READY", "request_id": "r"})))),
        cipher,
        conn2,
        today=TODAY,
        wait=True,
        sleep=sleeps2.append,
    )
    assert res_ex.result == "not_ready"
    assert tuple(sleeps2) == WAIT_STEPS

    # Non-wait error on first page -> no sleep, error with code
    sleeps3: list[float] = []
    res_err = sync_connection(
        db_session,
        _make_source(FakeTransport(lambda p, b: (500, json.dumps({"error_type": "API_ERROR", "error_code": "INTERNAL_SERVER_ERROR", "request_id": "r"})))),
        cipher,
        conn2,
        today=TODAY,
        wait=True,
        sleep=sleeps3.append,
    )
    assert res_err.result == "error"
    assert res_err.error_code == "INTERNAL_SERVER_ERROR"
    assert sleeps3 == []


# --- History window (730 vs 90 days) ---


def test_history_window_switches_after_owner_sets_complete(db_session):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    transport = FakeTransport(_default_sync_handler([_raw_tx(1, tx_date="2026-06-01")]))
    source = _make_source(transport)

    r1 = sync_connection(db_session, source, cipher, conn, today=TODAY)
    assert r1.result == "ok"
    db_session.refresh(conn)
    assert conn.history_status == "partial"
    assert conn.history_ready_at is not None
    assert conn.earliest_trade_date == date(2026, 6, 1)
    assert conn.total_transactions == 1
    tx_call_1 = [c for c in transport.calls if c[0] == "/investments/transactions/get"][0]
    assert tx_call_1[1]["start_date"] == (TODAY - timedelta(days=FULL_WINDOW_DAYS)).isoformat()

    # Owner marks history complete by hand -> next run uses 90-day window
    conn.history_status = "complete"
    db_session.commit()

    transport.calls.clear()
    r2 = sync_connection(db_session, source, cipher, conn, today=TODAY)
    assert r2.result == "ok"
    tx_call_2 = [c for c in transport.calls if c[0] == "/investments/transactions/get"][0]
    assert tx_call_2[1]["start_date"] == (TODAY - timedelta(days=RECENT_WINDOW_DAYS)).isoformat()


# --- Exact Decimals handed to model ---


def test_exact_decimals_handed_to_model_without_float_rounding(db_session, monkeypatch):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    raw_tx_body = (
        '{"investment_transactions": ['
        '{"investment_transaction_id": "tx-prec-1", "account_id": "acct-inv-1", "security_id": "sec-01",'
        ' "date": "2026-11-03", "quantity": 3, "price": 40.5, "amount": 49.999999544999994, "fees": 0,'
        ' "type": "buy", "subtype": "buy", "iso_currency_code": "USD", "unofficial_currency_code": null},'
        '{"investment_transaction_id": "tx-prec-2", "account_id": "acct-inv-1", "security_id": "sec-01",'
        ' "date": "2026-11-03", "quantity": 1.2345678901234567, "price": 40.5, "amount": 49.999999544999994, "fees": 0,'
        ' "type": "buy", "subtype": "buy", "iso_currency_code": "USD", "unofficial_currency_code": null}'
        '], "securities": [{"security_id": "sec-01", "ticker_symbol": "ACME", "name": "Acme Test Corp"}],'
        ' "total_investment_transactions": 2, "request_id": "req-prec"}'
    )
    hold_body = '{"holdings": [], "securities": [], "accounts": [], "request_id": "req-h"}'
    source = _make_source(
        FakeTransport(lambda p, b: (200, raw_tx_body) if p == "/investments/transactions/get" else (200, hold_body))
    )

    handed: dict[str, tuple[Decimal, Decimal]] = {}
    orig_add = db_session.add

    def spy_add(obj):
        if isinstance(obj, BrokerSourceTransaction):
            # SQLite does not keep 18 decimals, so look at what the model was given
            handed[obj.source_transaction_id] = (obj.quantity, obj.amount)
        return orig_add(obj)

    monkeypatch.setattr(db_session, "add", spy_add)
    res = sync_connection(db_session, source, cipher, conn, today=TODAY)
    assert res.result == "ok"
    assert res.rows_error == 0
    assert handed["tx-prec-1"] == (Decimal("3"), Decimal("49.999999544999994"))
    assert handed["tx-prec-2"] == (Decimal("1.2345678901234567"), Decimal("49.999999544999994"))
    assert all(isinstance(v, Decimal) for pair in handed.values() for v in pair)


# --- Accounts, statuses, login_required, environments, sync_all ---


def test_account_filtering_disable_and_unexpected_account_rows(db_session, caplog):
    cipher = _make_cipher()
    conn = _make_connection(
        db_session,
        cipher,
        enabled_accounts=("acct-inv-1", "acct-inv-2"),
        disabled_accounts=("acct-chk-3",),
    )
    # Include a row from the disabled account to verify it is skipped and logged once
    rows = [
        _raw_tx(1, account_id="acct-inv-1"),
        _raw_tx(2, account_id="acct-chk-3"),
    ]
    transport = FakeTransport(_default_sync_handler(rows))
    source = _make_source(transport)

    with caplog.at_level(logging.WARNING):
        res = sync_connection(db_session, source, cipher, conn, today=TODAY)

    # The answer holds a row of an account that was not asked for: nothing is staged for that
    # account, the asked-for row is kept, and the run does not count as a complete read.
    assert (res.result, res.error_code, res.complete_fetch) == ("error", "unexpected_account_rows", False)
    assert res.rows_seen == 1
    assert [r.source_account_id for r in db_session.query(BrokerSourceTransaction).all()] == ["acct-inv-1"]
    assert all(c[1]["options"]["account_ids"] == ["acct-inv-1", "acct-inv-2"] for c in transport.calls)
    warn_recs = [r for r in caplog.records if "broker_sync.unexpected_account_rows" in r.getMessage()]
    assert len(warn_recs) == 1
    db_session.refresh(conn)
    assert conn.last_sync_at is None and conn.history_ready_at is None
    assert _usable(db_session, conn.id, "acct-inv-1") == []

    # Disable acct-inv-2 -> next run sends only acct-inv-1
    set_account_enabled(db_session, conn, "acct-inv-2", False)
    transport.calls.clear()
    sync_connection(db_session, source, cipher, conn, today=TODAY)
    assert all(c[1]["options"]["account_ids"] == ["acct-inv-1"] for c in transport.calls)

    # Disable last enabled account -> no_enabled_accounts with zero calls
    set_account_enabled(db_session, conn, "acct-inv-1", False)
    transport.calls.clear()
    res_none = sync_connection(db_session, source, cipher, conn, today=TODAY)
    assert res_none.result == "no_enabled_accounts"
    assert transport.calls == []


@pytest.mark.parametrize("status", ["pending", "choice_pending", "unverified", "login_required", "disabled"])
def test_non_active_statuses_make_no_call(db_session, status: str):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher, status=status)
    transport = FakeTransport(_default_sync_handler([_raw_tx(1)]))
    res = sync_connection(db_session, _make_source(transport), cipher, conn, today=TODAY)
    assert res.result == "skipped"
    assert transport.calls == []
    assert db_session.query(BrokerSyncRun).filter_by(connection_id=conn.id).count() == 0


def test_item_login_required_sets_status_logs_once_and_keeps_token(db_session, caplog):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    transport = FakeTransport(
        lambda p, b: (
            400,
            json.dumps({"error_type": "ITEM_ERROR", "error_code": "ITEM_LOGIN_REQUIRED", "request_id": "r-lr"}),
        )
    )
    with caplog.at_level(logging.WARNING):
        res = sync_connection(db_session, _make_source(transport), cipher, conn, today=TODAY)

    assert res.result == "error"
    assert res.error_code == "ITEM_LOGIN_REQUIRED"
    db_session.refresh(conn)
    assert conn.status == "login_required"
    assert cipher.decrypt(conn.access_token_enc) == ACCESS_TOKEN
    lr_logs = [r for r in caplog.records if "broker_sync.login_required" in r.getMessage()]
    assert len(lr_logs) == 1
    assert lr_logs[0].levelno == logging.WARNING


def test_environment_mismatch_and_sync_all_skips_sandbox_and_isolates_failures(db_session):
    cipher = _make_cipher()
    sb_conn = _make_connection(db_session, cipher, broker="SCHWAB", environment="sandbox", automatic=False)
    prod_transport = FakeTransport(_default_sync_handler([_raw_tx(1)]))
    prod_source = _make_source(prod_transport, env="production")

    with pytest.raises(EnvironmentMismatch):
        sync_connection(db_session, prod_source, cipher, sb_conn, today=TODAY)
    assert prod_transport.calls == []

    # Two automatic production connections + one sandbox connection
    p1 = _make_connection(
        db_session,
        cipher,
        broker="SCHWAB",
        environment="production",
        automatic=True,
        access_token="access-prod-1",
    )
    p2 = _make_connection(
        db_session,
        cipher,
        broker="FIRSTRADE",
        environment="production",
        automatic=True,
        access_token="access-prod-2",
    )

    base = _default_sync_handler([_raw_tx(1)])

    def handler(path: str, body: dict[str, Any]) -> tuple[int, str]:
        if body["access_token"] == "access-prod-1":
            return 500, json.dumps(
                {"error_type": "API_ERROR", "error_code": "INTERNAL_SERVER_ERROR", "request_id": "r-p1"}
            )
        return base(path, body)

    t_all = FakeTransport(handler)
    summary = sync_all(db_session, _make_source(t_all, env="production"), cipher, today=TODAY)
    assert summary.total == 2
    assert summary.error_count == 1
    assert summary.ok_count == 1
    assert [r.connection_id for r in summary.results] == [p1.id, p2.id]
    # Sandbox connection was never touched
    assert all(c[1]["access_token"] != ACCESS_TOKEN for c in t_all.calls)


# --- Concurrency lock (local + threaded + PostgreSQL advisory lock) ---


def test_connection_sync_lock_blocks_concurrent_and_releases_on_exception(db_session):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    transport = FakeTransport(_default_sync_handler([_raw_tx(1)]))
    source = _make_source(transport)

    with connection_sync_lock(db_session, conn.id) as acquired:
        assert acquired is True
        res = sync_connection(db_session, source, cipher, conn, today=TODAY)
        assert res.result == "already_running"
        assert transport.calls == []
        assert db_session.query(BrokerSyncRun).filter_by(connection_id=conn.id).count() == 0

    # After release, it runs
    res_ok = sync_connection(db_session, source, cipher, conn, today=TODAY)
    assert res_ok.result == "ok"

    # Exception inside sync releases lock
    def boom_handler(path: str, body: dict[str, Any]) -> tuple[int, str]:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        sync_connection(db_session, _make_source(FakeTransport(boom_handler)), cipher, conn, today=TODAY)

    res_after = sync_connection(db_session, source, cipher, conn, today=TODAY)
    assert res_after.result == "ok"


def test_two_threads_same_connection_only_one_runs_and_different_connections_parallel(db_session):
    cipher = _make_cipher()
    c1 = _make_connection(db_session, cipher, broker="SCHWAB")
    c2 = _make_connection(db_session, cipher, broker="FIRSTRADE")
    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())

    entered = threading.Event()
    release = threading.Event()

    class BlockingSource:
        name = "plaid"
        env = "sandbox"

        def fetch_transactions(self, access_token, start, end, account_ids):
            entered.set()
            release.wait(timeout=5)
            return TransactionsPage(transactions=(), total_transactions=0, raw_pages=(), complete=True)

        def fetch_holdings(self, access_token, account_ids):
            return HoldingsSnapshot(holdings=(), raw_pages=())

    results: list[str] = []

    def worker(conn_id: int) -> None:
        db = factory()
        try:
            row = db.query(BrokerConnection).filter_by(id=conn_id).one()
            r = sync_connection(db, BlockingSource(), cipher, row, today=TODAY)
            results.append(r.result)
        finally:
            db.close()

    t1 = threading.Thread(target=worker, args=(c1.id,))
    t1.start()
    assert entered.wait(timeout=5)

    t2 = threading.Thread(target=worker, args=(c1.id,))
    t2.start()
    t2.join(timeout=5)

    # Different connection c2 does not block on c1's lock
    with connection_sync_lock(db_session, c2.id) as c2_acquired:
        assert c2_acquired is True

    release.set()
    t1.join(timeout=5)
    assert sorted(results) == ["already_running", "ok"]


def test_postgresql_advisory_lock_uses_dedicated_engine_connection_and_invalidates_on_unlock_error():
    events: list[tuple[int, str]] = []

    class FakeScalarResult:
        def __init__(self, val: bool):
            self._val = val

        def scalar(self) -> bool:
            return self._val

    class FakePGConnection:
        def __init__(self, conn_id: int, *, fail_unlock: bool = False):
            self.conn_id = conn_id
            self.closed = False
            self.invalidated = False
            self._fail_unlock = fail_unlock
            self.executed: list[str] = []

        def execute(self, stmt, params=None):
            sql = str(stmt)
            self.executed.append(sql)
            events.append((self.conn_id, sql))
            if "pg_advisory_unlock" in sql and self._fail_unlock:
                raise RuntimeError("unlock failed")
            return FakeScalarResult(True)

        def commit(self):
            events.append((self.conn_id, "COMMIT"))

        def close(self):
            self.closed = True
            events.append((self.conn_id, "CLOSE"))

        def invalidate(self):
            self.invalidated = True
            events.append((self.conn_id, "INVALIDATE"))

    class FakeDialect:
        name = "postgresql"

    class FakeEngine:
        dialect = FakeDialect()

        def __init__(self, *, fail_unlock: bool = False):
            self.conns: list[FakePGConnection] = []
            self._fail_unlock = fail_unlock

        def connect(self) -> FakePGConnection:
            c = FakePGConnection(len(self.conns) + 1, fail_unlock=self._fail_unlock)
            self.conns.append(c)
            return c

    class FakeSession:
        def __init__(self, engine: FakeEngine):
            self._engine = engine
            self.session_conn = FakePGConnection(0)
            self.commits = 0

        def get_bind(self):
            # Simulate a Session bound to a Connection whose .engine is the Engine
            class _BoundConn:
                def __init__(self, eng):
                    self.engine = eng

            return _BoundConn(self._engine)

        def commit(self):
            self.commits += 1

    # Normal unlock path
    eng = FakeEngine()
    sess = FakeSession(eng)
    with connection_sync_lock(sess, 42) as acquired:  # type: ignore[arg-type]
        assert acquired is True
        assert len(eng.conns) == 1
        lock_conn = eng.conns[0]
        assert lock_conn is not sess.session_conn
        assert lock_conn.closed is False
        # Body commits several times on the session; lock connection stays open and untouched
        sess.commit()
        sess.commit()
        assert lock_conn.closed is False
        assert any("pg_try_advisory_lock" in s for s in lock_conn.executed)
        assert not any("pg_advisory_unlock" in s for s in lock_conn.executed)

    assert any("pg_advisory_unlock" in s for s in lock_conn.executed)
    assert lock_conn.closed is True
    assert lock_conn.invalidated is False

    # Unlock failure invalidates the connection
    eng2 = FakeEngine(fail_unlock=True)
    sess2 = FakeSession(eng2)
    with connection_sync_lock(sess2, 42) as acquired:  # type: ignore[arg-type]
        assert acquired is True
        lock_conn2 = eng2.conns[0]
    assert lock_conn2.invalidated is True
    assert lock_conn2.closed is True


# --- CLI sync & runs ---


def test_cli_sync_wait_already_running_and_runs_hide_secrets(db_session, capsys):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())

    attempts = {"n": 0}
    base = _default_sync_handler([_raw_tx(1)])

    def handler(path: str, body: dict[str, Any]) -> tuple[int, str]:
        if path == "/investments/transactions/get":
            attempts["n"] += 1
            if attempts["n"] == 1:
                return 400, json.dumps(
                    {"error_type": "ITEM_ERROR", "error_code": "PRODUCT_NOT_READY", "request_id": "r-nr"}
                )
        return base(path, body)

    source = _make_source(FakeTransport(handler))
    sleeps: list[float] = []
    rc = cli_main(
        ["sync", "--connection", str(conn.id), "--wait"],
        db_factory=factory,
        source=source,
        cipher=cipher,
        today=TODAY,
        sleep=sleeps.append,
    )
    assert rc == 0
    assert sleeps == [5]
    sync_out = capsys.readouterr().out
    assert "waiting 5s" in sync_out
    assert "result=ok" in sync_out
    assert "complete_fetch=True" in sync_out
    assert "holdings=1" in sync_out
    for forbidden in (ACCESS_TOKEN, ITEM_ID, "acct-inv-1"):
        assert forbidden not in sync_out

    # Locked -> exit status 3
    with connection_sync_lock(db_session, conn.id) as acquired:
        assert acquired is True
        rc_locked = cli_main(
            ["sync", "--connection", str(conn.id)],
            db_factory=factory,
            source=source,
            cipher=cipher,
            today=TODAY,
        )
    assert rc_locked == 3
    assert f"sync already running for connection {conn.id}" in capsys.readouterr().out

    # runs output
    rc_runs = cli_main(["runs", "--connection", str(conn.id), "--limit", "5"], db_factory=factory)
    assert rc_runs == 0
    runs_out = capsys.readouterr().out
    assert "kind=transactions" in runs_out
    assert "kind=holdings" in runs_out
    assert "complete_fetch=True" in runs_out
    for forbidden in (ACCESS_TOKEN, ITEM_ID, "acct-inv-1"):
        assert forbidden not in runs_out


# --- added in review ---


def test_a_row_the_database_refuses_becomes_an_error_row_and_the_batch_goes_on(db_session, caplog, monkeypatch):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    rows = [_raw_tx(1), _raw_tx(2), _raw_tx(3)]
    source = _make_source(FakeTransport(_default_sync_handler(rows)))
    orig_flush = db_session.flush
    state = {"raised": False}

    def flush_refusing_one_row(*args, **kwargs):
        if not state["raised"] and any(
            isinstance(o, BrokerSourceTransaction) and o.source_transaction_id == "tx-0002" and o.state == "staged"
            for o in db_session.new
        ):
            state["raised"] = True
            raise IntegrityError("INSERT INTO t VALUES (:amount, :symbol)",
                                 {"amount": "98765.43", "symbol": "SECRET_TICKER"}, Exception("refused"))
        return orig_flush(*args, **kwargs)

    monkeypatch.setattr(db_session, "flush", flush_refusing_one_row)
    with caplog.at_level(logging.DEBUG):
        res = sync_connection(db_session, source, cipher, conn, today=TODAY)

    assert state["raised"]
    assert (res.result, res.rows_seen, res.rows_new, res.rows_error) == ("ok", 3, 3, 1)
    by_id = {r.source_transaction_id: r for r in db_session.query(BrokerSourceTransaction).all()}
    assert (by_id["tx-0001"].state, by_id["tx-0003"].state) == ("staged", "staged")
    refused = by_id["tx-0002"]
    assert refused.state == "error"
    assert refused.reason == "database refused row: IntegrityError"
    assert refused.amount is None and json.loads(refused.raw_json)["investment_transaction_id"] == "tx-0002"
    text = " ".join(f"{r.getMessage()} {r.__dict__!r}" for r in caplog.records) + (refused.reason or "")
    assert "98765.43" not in text and "SECRET_TICKER" not in text and "INSERT INTO" not in text


@pytest.mark.parametrize(
    "override, reason",
    [
        ({"quantity": "1.5"}, "value is not a number: quantity"),
        ({"amount": True}, "value is not a number: amount"),
        ({"price": [1]}, "value is not a number: price"),
    ],
)
def test_a_number_field_that_is_not_a_number_sets_that_row_aside(db_session, override, reason):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    rows = [_raw_tx(1), _raw_tx(2, **override), _raw_tx(3)]
    source = _make_source(FakeTransport(_default_sync_handler(rows)))

    res = sync_connection(db_session, source, cipher, conn, today=TODAY)

    assert (res.result, res.rows_new, res.rows_error) == ("ok", 3, 1)
    bad = db_session.query(BrokerSourceTransaction).filter_by(source_transaction_id="tx-0002").one()
    assert bad.state == "error" and reason in bad.reason
    assert getattr(bad, next(iter(override))) is None
    assert json.loads(bad.raw_json)[next(iter(override))] == next(iter(override.values()))
    assert db_session.query(BrokerSourceTransaction).filter_by(state="staged").count() == 2


def test_text_the_database_cannot_hold_sets_that_row_aside():
    row = SourceTransaction(
        source_transaction_id="tx-nul", source_account_id="acct-inv-1", source_type="buy", source_subtype="buy",
        kind="buy", symbol="AC\x00ME", security_name="Acme", quantity=Decimal("1"), price=Decimal("1"),
        amount=Decimal("1"), fees=None, currency="USD", posting_date="2026-11-03", transaction_datetime=None,
        raw_json="{}",
    )
    assert check_row(row) == ["text cannot be stored: symbol"]


def test_status_is_read_again_once_the_lock_is_held(db_session):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    assert conn.status == "active"                       # loaded in this session
    transport = FakeTransport(_default_sync_handler([_raw_tx(1)]))
    # another session changes the row; this session's object still says "active"
    other = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())()
    try:
        other.query(BrokerConnection).filter_by(id=conn.id).update({"status": "login_required"})
        other.commit()
    finally:
        other.close()
    assert conn.__dict__["status"] == "active"

    res = sync_connection(db_session, _make_source(transport), cipher, conn, today=TODAY)

    assert res.result == "skipped"
    assert transport.calls == []
    assert db_session.query(BrokerSyncRun).count() == 0


def test_absence_helper_needs_ok_and_complete_and_the_account(db_session):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    asked = json.dumps(["acct-inv-1"])

    def add(result, complete, kind="transactions", requested=asked,
            window=(date(2026, 9, 23), date(2026, 12, 22))):
        run = BrokerSyncRun(connection_id=conn.id, kind=kind, result=result, complete_fetch=complete,
                            requested_accounts=requested, window_start=window[0], window_end=window[1])
        db_session.add(run)
        db_session.commit()
        return run.id

    good = add("ok", True)
    add("ok", False)                      # must never count, whatever its result says
    add("error", True)
    add("not_ready", False)
    add("ok", True, kind="holdings")
    add("ok", True, requested=json.dumps(["acct-inv-2"]))
    add("ok", True, requested=None)
    add("ok", True, requested="not json")
    add("ok", True, window=(date(2026, 11, 4), date(2026, 12, 22)))     # the date was not asked for
    add("ok", True, window=(date(2026, 8, 1), date(2026, 11, 2)))
    add("ok", True, window=(None, None))
    edge_a = add("ok", True, window=(date(2026, 11, 3), date(2026, 12, 22)))   # window edges count
    edge_b = add("ok", True, window=(date(2026, 8, 1), date(2026, 11, 3)))

    assert _usable(db_session, conn.id, "acct-inv-1") == [good, edge_a, edge_b]
    assert _usable(db_session, conn.id, "acct-inv-1", after_run_id=good) == [edge_a, edge_b]
    assert _usable(db_session, conn.id, "acct-inv-1", after_run_id=edge_b) == []


def test_only_a_row_seen_in_a_complete_fetch_and_missing_from_a_later_one_counts_as_gone(db_session):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    state = {"rows": [_raw_tx(1), _raw_tx(2)]}
    source = _make_source(FakeTransport(lambda p, b: _default_sync_handler(state["rows"])(p, b)))
    first = sync_connection(db_session, source, cipher, conn, today=TODAY)
    row = db_session.query(BrokerSourceTransaction).filter_by(source_transaction_id="tx-0002").one()
    assert runs_proving_absence(db_session, row) == []                 # nothing came after it yet

    state["rows"] = [_raw_tx(1)]                                       # the source no longer returns tx 2
    second = sync_connection(db_session, source, cipher, conn, today=TODAY)
    db_session.refresh(row)
    assert (first.result, second.result, row.last_seen_run_id) == ("ok", "ok", first.tx_run_id)
    assert [r.id for r in runs_proving_absence(db_session, row)] == [second.tx_run_id]

    # an error row, a row without a date, and a row whose own last sighting was not a complete read
    row.state = "error"
    assert runs_proving_absence(db_session, row) == []
    row.state = "staged"
    seen_in = db_session.get(BrokerSyncRun, first.tx_run_id)
    seen_in.complete_fetch = False
    db_session.flush()
    assert runs_proving_absence(db_session, row) == []
    seen_in.complete_fetch = True
    seen_in.window_start = date(2026, 11, 4)                           # its date was outside that window
    db_session.flush()
    assert runs_proving_absence(db_session, row) == []
    db_session.rollback()


def test_holdings_rows_that_cannot_be_stored_are_counted_not_rounded(db_session):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    good = {"account_id": "acct-inv-1", "security_id": "sec-01", "quantity": 10, "cost_basis": 405,
            "institution_price": 42, "institution_price_as_of": "2026-12-21", "institution_value": 420,
            "iso_currency_code": "USD"}
    too_fine = dict(good, security_id="sec-02", quantity=Decimal("0.1234567890123456789"))
    not_number = dict(good, security_id="sec-02", quantity="ten")
    body = json.dumps({"holdings": [good, {**too_fine, "quantity": 0}, not_number], "securities": [],
                       "accounts": [], "request_id": "req-h"}).replace('"quantity": 0,', '"quantity": 0.1234567890123456789,')
    base = _default_sync_handler([_raw_tx(1)])
    source = _make_source(FakeTransport(lambda p, b: (200, body) if p == "/investments/holdings/get" else base(p, b)))

    res = sync_connection(db_session, source, cipher, conn, today=TODAY)

    assert res.result == "ok" and res.holdings_count == 1
    run = db_session.query(BrokerSyncRun).filter_by(id=res.holdings_run_id).one()
    assert (run.result, run.rows_seen, run.rows_error, run.complete_fetch) == ("ok", 1, 2, False)
    rows = db_session.query(BrokerSourceHolding).order_by(BrokerSourceHolding.id).all()
    assert [r.state for r in rows] == ["staged", "error", "error"]
    assert [r.reason for r in rows[1:]] == ["value does not fit: quantity", "value is not a number: quantity"]
    # an error row holds the source's own row and nothing derived from it
    assert all(r.quantity is None and r.currency is None and r.symbol is None for r in rows[1:])
    assert "0.1234567890123456789" in rows[1].raw_json and '"ten"' in rows[2].raw_json
    assert "0.1234567890123456789" in db_session.query(BrokerSyncRaw).filter_by(run_id=run.id).one().body


@pytest.mark.parametrize(
    "change, reason",
    [
        ({"iso_currency_code": None}, "no currency"),
        ({"iso_currency_code": "USDOLLARS"}, "text too long: currency"),
        ({"quantity": None}, "no quantity"),
        ({"institution_value": 1e21}, "value does not fit: institution_value"),
    ],
)
def test_a_holding_that_cannot_be_stored_becomes_an_error_row_and_the_rest_is_kept(db_session, change, reason):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    good = {"account_id": "acct-inv-1", "security_id": "sec-01", "quantity": 10, "cost_basis": 405,
            "institution_price": 42, "institution_price_as_of": "2026-12-21", "institution_value": 420,
            "iso_currency_code": "USD"}
    source = _make_source(FakeTransport(_default_sync_handler([_raw_tx(1)], holdings=[good, {**good, **change}, good])))

    res = sync_connection(db_session, source, cipher, conn, today=TODAY)

    assert res.result == "ok" and res.holdings_count == 2          # the batch did not fail
    run = db_session.query(BrokerSyncRun).filter_by(id=res.holdings_run_id).one()
    assert (run.rows_seen, run.rows_error, run.complete_fetch) == (2, 1, False)
    bad = db_session.query(BrokerSourceHolding).filter_by(state="error").one()
    assert bad.reason == reason and bad.raw_json and bad.quantity is None


@pytest.mark.parametrize(
    "text, fits",
    [
        ("12345678901234567890.123456789012345678", True),       # 20 + 18 digits: the most that fits
        ("12345678901234567890.1234567800000000001", False),     # a 19th decimal, past 28 digits in all
        ("0.1234567890123456789", False),
        ("123456789012345678901", False),                        # 21 digits before the point
        ("1E+19", True),
        ("1E+20", False),
        ("1.2300000000000000000000000000000000", True),          # zeros at the end are not digits lost
        ("0E-40", True),
        ("-99999999999999999999.999999999999999999", True),
        ("0.000000000000000001", True),
        ("0.0000000000000000001", False),
        ("NaN", False),
        ("Infinity", False),
    ],
)
def test_the_number_check_counts_every_digit_it_is_given(text, fits):
    assert _fits_numeric_38_18(Decimal(text)) is fits


def test_an_amount_with_more_digits_than_the_default_decimal_context_is_refused_not_rounded(db_session):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    body_rows = [_raw_tx(1), _raw_tx(2, amount=0)]
    base = _default_sync_handler(body_rows)

    def handler(path, body):
        status, text = base(path, body)
        if path == "/investments/transactions/get":
            text = text.replace('"amount": 0,', '"amount": 12345678901234567890.1234567800000000001,')
        return status, text

    res = sync_connection(db_session, _make_source(FakeTransport(handler)), cipher, conn, today=TODAY)

    assert res.result == "ok" and res.rows_error == 1
    bad = db_session.query(BrokerSourceTransaction).filter_by(source_transaction_id="tx-0002").one()
    assert (bad.state, bad.reason, bad.amount) == ("error", "value does not fit: amount", None)
    assert "12345678901234567890.1234567800000000001" in bad.raw_json


def test_a_row_without_an_account_is_kept_as_an_error_row_and_the_run_proves_nothing(db_session, caplog):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    orphan = _raw_tx(2)
    orphan["account_id"] = None
    source = _make_source(FakeTransport(_default_sync_handler([_raw_tx(1), orphan])))

    with caplog.at_level(logging.WARNING):
        res = sync_connection(db_session, source, cipher, conn, today=TODAY)

    assert (res.result, res.error_code, res.complete_fetch) == ("error", "unexpected_account_rows", False)
    kept = db_session.query(BrokerSourceTransaction).filter_by(source_transaction_id="tx-0002").one()
    assert kept.state == "error" and kept.raw_json and "account" in kept.reason
    db_session.refresh(conn)
    assert conn.last_sync_at is None and conn.total_transactions is None
    assert _usable(db_session, conn.id, "acct-inv-1") == []


def test_a_run_says_nothing_about_an_account_it_did_not_ask_for(db_session):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher, enabled_accounts=("acct-inv-1", "acct-inv-9"))
    rows = [_raw_tx(1), _raw_tx(2, account_id="acct-inv-9")]

    def handler_for(tx_rows):
        base = _default_sync_handler(tx_rows)

        def handler(path, body):
            if path == "/investments/transactions/get":
                wanted = set(body["options"]["account_ids"])
                kept = [r for r in tx_rows if r["account_id"] in wanted]
                return _default_sync_handler(kept)(path, body)
            return base(path, body)

        return handler

    source = _make_source(FakeTransport(handler_for(rows)))
    first = sync_connection(db_session, source, cipher, conn, today=TODAY)
    assert first.result == "ok" and first.rows_seen == 2

    # the person stops sharing the second account: it is disabled and no longer asked for
    acct = db_session.query(BrokerConnectionAccount).filter_by(source_account_id="acct-inv-9").one()
    acct.enabled = False
    acct.unshared_at = datetime.now(timezone.utc)
    db_session.commit()
    second = sync_connection(db_session, source, cipher, conn, today=TODAY)

    assert second.result == "ok" and second.rows_seen == 1 and second.complete_fetch is True
    run1 = db_session.query(BrokerSyncRun).filter_by(id=first.tx_run_id).one()
    run2 = db_session.query(BrokerSyncRun).filter_by(id=second.tx_run_id).one()
    assert json.loads(run1.requested_accounts) == ["acct-inv-1", "acct-inv-9"]
    assert json.loads(run2.requested_accounts) == ["acct-inv-1"]
    # the second run is complete, yet it may not be used to call the unshared account's rows gone
    assert _usable(db_session, conn.id, "acct-inv-9") == [run1.id]
    assert _usable(db_session, conn.id, "acct-inv-1") == [run1.id, run2.id]
    # ... and for a row last seen in run 1, only what came after it counts
    assert _usable(db_session, conn.id, "acct-inv-9", after_run_id=run1.id) == []
    assert _usable(db_session, conn.id, "acct-inv-1", after_run_id=run1.id) == [run2.id]
    kept = db_session.query(BrokerSourceTransaction).filter_by(source_transaction_id="tx-0002").one()
    assert (kept.state, kept.last_seen_run_id) == ("staged", run1.id)   # history stays as it was


# --- consent expiry, reminders, login recheck, catch-up window ---


def _usable(db, connection_id, account, *, posting_date=date(2026, 11, 3), after_run_id=0):
    return [
        r.id
        for r in runs_usable_for_absence(
            db, connection_id, account, posting_date=posting_date, after_run_id=after_run_id
        )
    ]


def _warnings(caplog, name):
    return [r for r in caplog.records if r.levelno == logging.WARNING and r.getMessage().startswith(name)]


def _prod(db_session, cipher, **kw):
    kw.setdefault("environment", "production")
    kw.setdefault("automatic", True)
    return _make_connection(db_session, cipher, **kw)


def test_verify_stores_the_consent_date_and_no_date_is_not_never(db_session, capsys):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher, status="unverified")
    src = _make_source(FakeTransport(_default_sync_handler([], consent="2027-03-01T00:00:00Z")))
    assert verify(db_session, src, cipher, conn).status == "active"
    db_session.refresh(conn)
    assert conn.consent_expires_at.date() == date(2027, 3, 1) and conn.consent_checked_at is not None

    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())
    assert cli_main(["status"], db_factory=factory) == 0
    assert "consent_expires=2027-03-01" in capsys.readouterr().out

    src_none = _make_source(FakeTransport(_default_sync_handler([], consent=None)))
    verify(db_session, src_none, cipher, conn)
    db_session.refresh(conn)
    assert conn.consent_expires_at is None and conn.consent_checked_at is not None
    assert cli_main(["status"], db_factory=factory) == 0
    out = capsys.readouterr().out
    assert "consent_expires=not-provided" in out and "does not mean it never expires" in out
    assert "consent_expires=never" not in out and "consent_expires=-" not in out


def test_status_says_not_checked_yet_before_any_item_get(db_session, capsys):
    cipher = _make_cipher()
    _make_connection(db_session, cipher)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())
    assert cli_main(["status"], db_factory=factory) == 0
    assert "consent_expires=not-checked-yet" in capsys.readouterr().out


def test_consent_reminders_go_out_once_at_30_7_and_1_days(db_session, caplog):
    cipher = _make_cipher()
    conn = _prod(db_session, cipher)
    expiry = date(2027, 3, 1)
    source = _make_source(FakeTransport(_default_sync_handler([_raw_tx(1)], consent="2027-03-01T00:00:00Z")),
                          env="production")
    sent_on: list[tuple[int, int]] = []
    for days_left in range(33, -2, -1):          # one run a day, from 33 days before to the day after
        caplog.clear()
        with caplog.at_level(logging.INFO):
            summary = sync_all(db_session, source, cipher, today=expiry - timedelta(days=days_left))
        records = _warnings(caplog, "broker_sync.consent_expiring")
        assert len(records) == summary.reminders_sent
        for rec in records:
            sent_on.append((days_left, rec.threshold))
            assert (rec.connection_id, rec.broker, rec.expires_on) == (conn.id, "SCHWAB", "2027-03-01")

    assert sent_on == [(30, 30), (7, 7), (1, 1)]


def test_a_missed_day_still_sends_that_reminder_once_and_a_new_date_starts_over(db_session, caplog):
    cipher = _make_cipher()
    conn = _prod(db_session, cipher)
    src = lambda consent: _make_source(  # noqa: E731
        FakeTransport(_default_sync_handler([_raw_tx(1)], consent=consent)), env="production")

    def run(today, consent="2027-03-01T00:00:00Z"):
        caplog.clear()
        with caplog.at_level(logging.INFO):
            sync_all(db_session, src(consent), cipher, today=today)
        return [r.threshold for r in _warnings(caplog, "broker_sync.consent_expiring")]

    assert run(date(2027, 1, 10)) == []          # 50 days left
    assert run(date(2027, 2, 24)) == [7]         # the job did not run for weeks: 5 days left -> the 7-day one
    assert run(date(2027, 2, 25)) == []          # not repeated; the 30-day one is not sent late
    assert run(date(2027, 2, 28)) == [1]
    assert run(date(2027, 2, 28)) == []          # a second run the same day
    # consent renewed: a new date, the three reminders are due again in their time
    assert run(date(2027, 3, 2), consent="2028-03-01T00:00:00Z") == []
    assert run(date(2028, 2, 1), consent="2028-03-01T00:00:00Z") == [30]
    # no date from the source: no reminder, and nothing is assumed
    assert run(date(2028, 2, 20), consent=None) == []
    db_session.refresh(conn)
    assert conn.consent_expires_at is None and consent_reminder_due(conn, date(2028, 2, 20)) is None


def test_daily_job_looks_again_at_login_required_and_restores_only_through_verify(db_session, caplog):
    cipher = _make_cipher()
    conn = _prod(db_session, cipher, status="login_required")
    conn.last_error_code = "ITEM_LOGIN_REQUIRED"
    db_session.commit()
    state = {"error": "ITEM_LOGIN_REQUIRED", "institution": "ins_11"}
    base = _default_sync_handler([_raw_tx(1)])

    def handler(path, body):
        if path == "/item/get":
            return 200, json.dumps({"item": _item_ok(error=state["error"], institution=state["institution"]),
                                    "request_id": "req-item"})
        return base(path, body)

    transport = FakeTransport(handler)
    source = _make_source(transport, env="production")

    # day 1: still broken -> one /item/get, no fetch, no new warning
    with caplog.at_level(logging.INFO):
        day1 = sync_all(db_session, source, cipher, today=TODAY)
    assert day1.login_rechecks == ((conn.id, "still_login_required"),) and day1.total == 0
    assert [c[0] for c in transport.calls] == ["/item/get"]
    assert _warnings(caplog, "broker_sync.login_required") == []
    db_session.refresh(conn)
    assert conn.status == "login_required"

    # day 2: the error is gone but the Item is the wrong institution -> verify does not pass, no fetch
    transport.calls.clear()
    state.update(error=None, institution="ins_120188")
    day2 = sync_all(db_session, source, cipher, today=TODAY)
    assert day2.login_rechecks == ((conn.id, "still_login_required"),) and day2.total == 0
    assert not any(c[0].startswith("/investments/") for c in transport.calls)
    db_session.refresh(conn)
    assert conn.status == "unverified" and conn.automatic is False

    # day 3 (set back to the repaired case): error gone, verify passes -> active again and synced in the same run
    conn.status = "login_required"
    conn.automatic = True
    db_session.commit()
    transport.calls.clear()
    caplog.clear()
    state.update(error=None, institution="ins_11")
    with caplog.at_level(logging.INFO):
        day3 = sync_all(db_session, source, cipher, today=TODAY)
    assert day3.login_rechecks == ((conn.id, "restored"),)
    assert [r.result for r in day3.results] == ["ok"]
    assert "/item/public_token/exchange" not in [c[0] for c in transport.calls]
    assert _warnings(caplog, "broker_sync.login_required") == []
    db_session.refresh(conn)
    assert conn.status == "active" and cipher.decrypt(conn.access_token_enc) == ACCESS_TOKEN


def test_an_active_connection_that_is_not_automatic_gets_reminders_but_no_fetch(db_session, caplog):
    cipher = _make_cipher()
    manual = _prod(db_session, cipher, automatic=False)
    transport = FakeTransport(_default_sync_handler([_raw_tx(1)], consent="2027-03-01T00:00:00Z"))
    source = _make_source(transport, env="production")

    with caplog.at_level(logging.INFO):
        first = sync_all(db_session, source, cipher, today=date(2027, 2, 22))
        second = sync_all(db_session, source, cipher, today=date(2027, 2, 22))

    assert (first.total, first.reminders_sent, second.reminders_sent) == (0, 1, 0)
    assert {c[0] for c in transport.calls} == {"/item/get"}            # the date is read, no data is fetched
    assert [r.connection_id for r in _warnings(caplog, "broker_sync.consent_expiring")] == [manual.id]
    db_session.refresh(manual)
    assert manual.consent_expires_at.date() == date(2027, 3, 1) and manual.last_sync_at is None
    assert db_session.query(BrokerSyncRun).count() == 0


def test_recheck_leaves_the_connection_alone_when_the_source_cannot_be_asked(db_session, caplog):
    cipher = _make_cipher()
    conn = _prod(db_session, cipher, status="login_required")
    transport = FakeTransport(lambda p, b: (500, json.dumps(
        {"error_type": "API_ERROR", "error_code": "INTERNAL_SERVER_ERROR", "request_id": "r"})))
    with caplog.at_level(logging.INFO):
        outcome = recheck_login_required(db_session, _make_source(transport, env="production"), cipher, conn)
    assert outcome == "unknown"
    db_session.refresh(conn)
    assert conn.status == "login_required"
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_daily_job_stops_before_fetching_when_the_item_itself_needs_a_login(db_session, caplog):
    cipher = _make_cipher()
    conn = _prod(db_session, cipher)
    base = _default_sync_handler([_raw_tx(1)])
    transport = FakeTransport(lambda p, b: (200, json.dumps({"item": _item_ok(error="ITEM_LOGIN_REQUIRED"),
                                                             "request_id": "r"})) if p == "/item/get" else base(p, b))
    source = _make_source(transport, env="production")

    with caplog.at_level(logging.INFO):
        first = sync_all(db_session, source, cipher, today=TODAY)
        second = sync_all(db_session, source, cipher, today=TODAY)

    assert [r.result for r in first.results] == ["error"] and second.total == 0
    assert not any(c[0].startswith("/investments/") for c in transport.calls)
    assert len(_warnings(caplog, "broker_sync.login_required")) == 1      # once, not every day
    db_session.refresh(conn)
    assert conn.status == "login_required" and conn.last_sync_at is None
    assert cipher.decrypt(conn.access_token_enc) == ACCESS_TOKEN


@pytest.mark.parametrize(
    "history, days_since_last_ok, expected_start_days_back, gap",
    [
        ("partial", None, 730, None),                 # never synced: the whole 24 months
        ("partial", 3, 730, None),
        ("complete", None, 90, None),
        ("complete", 3, 90, None),                    # normal day: the 90-day window is the wider one
        ("complete", 76, 90, None),                   # 76 + 14 = 90
        ("complete", 77, 91, None),                   # from here the catch-up start is further back
        ("complete", 200, 214, None),                 # after an outage: 14 days before the last success
        ("complete", 716, 730, None),                 # 716 + 14 = 730: just reaches, no gap
        ("complete", 730, 730, None),                 # overlap cut short, but the last good day is still inside
        ("complete", 731, 730, (731, 731)),           # one day cannot be fetched any more
        ("complete", 800, 730, (800, 731)),
    ],
)
def test_fetch_window_catches_up_from_14_days_before_the_last_success(history, days_since_last_ok,
                                                                      expected_start_days_back, gap):
    last = None if days_since_last_ok is None else datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc) - timedelta(
        days=days_since_last_ok)
    start, end, found = fetch_window(TODAY, history, last)
    assert (start, end) == (TODAY - timedelta(days=expected_start_days_back), TODAY)
    expected_gap = None if gap is None else (TODAY - timedelta(days=gap[0]), TODAY - timedelta(days=gap[1]))
    assert found == expected_gap


def test_a_sync_after_a_long_outage_asks_from_14_days_before_the_last_success_and_upserts(db_session):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    transport = FakeTransport(_default_sync_handler([_raw_tx(1), _raw_tx(2)]))
    source = _make_source(transport)
    assert sync_connection(db_session, source, cipher, conn, today=TODAY).result == "ok"
    conn.history_status = "complete"
    conn.last_sync_at = datetime(2026, 6, 5, 3, 0, tzinfo=timezone.utc)      # 200 days before TODAY
    db_session.commit()
    transport.calls.clear()

    res = sync_connection(db_session, source, cipher, conn, today=TODAY)

    assert res.result == "ok" and (res.rows_new, res.rows_changed) == (0, 0)   # same ids: nothing doubled
    assert (res.window_start, res.gap_start) == (date(2026, 5, 22), None)
    tx_call = next(c for c in transport.calls if c[0] == "/investments/transactions/get")
    assert (tx_call[1]["start_date"], tx_call[1]["end_date"]) == ("2026-05-22", "2026-12-22")
    assert db_session.query(BrokerSourceTransaction).count() == 2
    db_session.refresh(conn)
    assert conn.history_status == "complete"


def test_more_than_24_months_since_the_last_success_is_reported_as_a_gap(db_session, caplog, capsys):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    conn.history_status = "complete"
    conn.last_sync_at = datetime(2024, 10, 13, 3, 0, tzinfo=timezone.utc)     # 800 days before TODAY
    db_session.commit()
    transport = FakeTransport(_default_sync_handler([_raw_tx(1)]))
    source = _make_source(transport)

    with caplog.at_level(logging.INFO):
        res = sync_connection(db_session, source, cipher, conn, today=TODAY)

    assert res.result == "ok"
    assert (res.window_start, res.gap_start, res.gap_end) == (date(2024, 12, 22), date(2024, 10, 13), date(2024, 12, 21))
    run = db_session.query(BrokerSyncRun).filter_by(id=res.tx_run_id).one()
    assert (run.gap_start, run.gap_end) == (date(2024, 10, 13), date(2024, 12, 21))
    assert len(_warnings(caplog, "broker_sync.history_gap")) == 1
    db_session.refresh(conn)
    assert conn.history_status == "partial"            # no longer complete; only the owner sets it back

    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())
    conn.last_sync_at = datetime(2024, 10, 13, 3, 0, tzinfo=timezone.utc)
    db_session.commit()
    rc = cli_main(
        ["sync", "--connection", str(conn.id)], db_factory=factory, source=source, cipher=cipher, today=TODAY
    )
    out = capsys.readouterr().out
    assert rc == 0 and "GAP 2024-10-13..2024-12-2" in out and "more than 24 months" in out
    assert cli_main(["runs", "--connection", str(conn.id)], db_factory=factory) == 0
    assert "GAP=2024-10-13..2024-12-21" in capsys.readouterr().out


# --- review round ---


def test_a_failed_fetch_leaves_a_confirmed_history_alone_even_with_a_gap(db_session, caplog):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    conn.history_status = "complete"
    conn.last_sync_at = datetime(2024, 10, 13, 3, 0, tzinfo=timezone.utc)
    db_session.commit()
    failing = _make_source(FakeTransport(lambda p, b: (500, json.dumps(
        {"error_type": "API_ERROR", "error_code": "INTERNAL_SERVER_ERROR", "request_id": "r-1"}))))

    with caplog.at_level(logging.INFO):
        res = sync_connection(db_session, failing, cipher, conn, today=TODAY)

    assert res.result == "error" and res.gap_start == date(2024, 10, 13)     # the gap is still reported
    db_session.refresh(conn)
    assert conn.history_status == "complete"                                 # ... but nothing was changed
    assert conn.last_sync_at.replace(tzinfo=timezone.utc) == datetime(2024, 10, 13, 3, 0, tzinfo=timezone.utc)
    assert _warnings(caplog, "broker_sync.history_gap") == []
    run = db_session.query(BrokerSyncRun).filter_by(id=res.tx_run_id).one()
    assert (run.result, run.gap_start) == ("error", date(2024, 10, 13))

    # the next run that works finds the same gap, and only then is the history set back
    caplog.clear()
    with caplog.at_level(logging.INFO):
        ok = sync_connection(db_session, _make_source(FakeTransport(_default_sync_handler([_raw_tx(1)]))),
                             cipher, conn, today=TODAY)
    db_session.refresh(conn)
    assert ok.result == "ok" and conn.history_status == "partial"
    assert len(_warnings(caplog, "broker_sync.history_gap")) == 1


def test_the_scheduled_sync_reads_automatic_again_once_it_holds_the_lock(db_session):
    cipher = _make_cipher()
    conn = _prod(db_session, cipher)
    other = sessionmaker(bind=db_session.get_bind())()
    base = _default_sync_handler([_raw_tx(1)])

    def handler(path, body):
        if path == "/item/get":
            # while the job is busy with this connection, the owner takes "automatic" away
            other.query(BrokerConnection).filter_by(id=conn.id).update({"automatic": False})
            other.commit()
        return base(path, body)

    transport = FakeTransport(handler)
    summary = sync_all(db_session, _make_source(transport, env="production"), cipher, today=TODAY)

    assert [(r.result, r.reason) for r in summary.results] == [("skipped", "not_automatic")]
    assert not any(c[0].startswith("/investments/") for c in transport.calls)
    assert db_session.query(BrokerSyncRun).count() == 0
    # asked for directly (the owner's own command) a non-automatic connection still syncs
    direct = sync_connection(db_session, _make_source(transport, env="production"), cipher, conn, today=TODAY)
    assert direct.result == "ok"


def test_a_login_error_answer_from_the_item_check_stops_the_fetch(db_session, caplog):
    cipher = _make_cipher()
    conn = _prod(db_session, cipher)
    base = _default_sync_handler([_raw_tx(1)])
    transport = FakeTransport(lambda p, b: (400, json.dumps(
        {"error_type": "ITEM_ERROR", "error_code": "ITEM_LOGIN_REQUIRED", "request_id": "r-2"}))
        if p == "/item/get" else base(p, b))

    with caplog.at_level(logging.INFO):
        summary = sync_all(db_session, _make_source(transport, env="production"), cipher, today=TODAY)

    assert [r.result for r in summary.results] == ["error"]
    assert [c[0] for c in transport.calls] == ["/item/get"]
    assert len(_warnings(caplog, "broker_sync.login_required")) == 1
    db_session.refresh(conn)
    assert conn.status == "login_required" and conn.last_error_code == "ITEM_LOGIN_REQUIRED"


def test_any_other_error_from_the_item_check_lets_the_sync_report_for_itself(db_session):
    cipher = _make_cipher()
    conn = _prod(db_session, cipher)
    base = _default_sync_handler([_raw_tx(1)])
    transport = FakeTransport(lambda p, b: (500, json.dumps(
        {"error_type": "API_ERROR", "error_code": "INTERNAL_SERVER_ERROR", "request_id": "r-3"}))
        if p == "/item/get" else base(p, b))
    summary = sync_all(db_session, _make_source(transport, env="production"), cipher, today=TODAY)
    assert [r.result for r in summary.results] == ["ok"]
    db_session.refresh(conn)
    assert conn.status == "active"


def test_a_connection_that_passes_verify_but_is_refused_at_the_fetch_warns_once_not_daily(db_session, caplog):
    cipher = _make_cipher()
    conn = _prod(db_session, cipher)
    state = {"fetch_ok": False}
    base = _default_sync_handler([_raw_tx(1)])

    def handler(path, body):
        if path == "/investments/transactions/get" and not state["fetch_ok"]:
            return 400, json.dumps({"error_type": "ITEM_ERROR", "error_code": "ITEM_LOGIN_REQUIRED",
                                    "request_id": "r-4"})
        return base(path, body)

    source = _make_source(FakeTransport(handler), env="production")
    with caplog.at_level(logging.INFO):
        for _day in range(4):                # the item check and verify pass each day, the fetch does not
            summary = sync_all(db_session, source, cipher, today=TODAY)
    assert summary.login_rechecks == ((conn.id, "restored"),)
    assert len(_warnings(caplog, "broker_sync.login_required")) == 1
    db_session.refresh(conn)
    assert conn.status == "login_required" and conn.login_alerted_at is not None

    # once a sync has worked the slate is clean, and a later failure is a new event
    state["fetch_ok"] = True
    sync_all(db_session, source, cipher, today=TODAY)
    db_session.refresh(conn)
    assert conn.status == "active" and conn.login_alerted_at is None
    state["fetch_ok"] = False
    with caplog.at_level(logging.INFO):
        sync_all(db_session, source, cipher, today=TODAY)
    assert len(_warnings(caplog, "broker_sync.login_required")) == 2


def test_two_jobs_at_once_send_one_reminder(db_session, caplog):
    cipher = _make_cipher()
    conn = _prod(db_session, cipher)
    conn.consent_expires_at = datetime(2027, 3, 1, tzinfo=timezone.utc)
    db_session.commit()
    other = sessionmaker(bind=db_session.get_bind())()
    same_row = other.get(BrokerConnection, conn.id)          # the second job read the row before the first claimed
    assert same_row.consent_reminder_days is None

    with caplog.at_level(logging.INFO):
        first = send_consent_reminder(db_session, conn, date(2027, 2, 22))
        second = send_consent_reminder(other, same_row, date(2027, 2, 22))

    assert (first, second) == (7, None)
    assert len(_warnings(caplog, "broker_sync.consent_expiring")) == 1
    other.close()


def test_a_date_that_goes_missing_and_comes_back_does_not_start_the_reminders_again(db_session, caplog):
    cipher = _make_cipher()
    _prod(db_session, cipher)
    src = lambda consent: _make_source(  # noqa: E731
        FakeTransport(_default_sync_handler([_raw_tx(1)], consent=consent)), env="production")

    def run(consent):
        caplog.clear()
        with caplog.at_level(logging.INFO):
            sync_all(db_session, src(consent), cipher, today=date(2027, 2, 22))
        return [r.threshold for r in _warnings(caplog, "broker_sync.consent_expiring")]

    assert run("2027-03-01T00:00:00Z") == [7]
    assert run(None) == []
    assert run("2027-03-01T00:00:00Z") == []                # the same date again: already reminded
    assert run("2027-03-01T08:00:00+08:00") == []           # the same moment written with another offset
    assert run("2027-02-25T00:00:00Z") == [7]               # a different date is a new countdown


def test_a_database_failure_that_is_not_about_the_row_fails_the_batch(db_session, monkeypatch):
    from sqlalchemy.exc import OperationalError

    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)

    def broken(*args, **kwargs):
        raise OperationalError("INSERT ... VALUES (%s)", {"amount": "999.25"}, Exception("server closed the connection"))

    monkeypatch.setattr(sync_module, "_stage_one", broken)
    res = sync_connection(db_session, _make_source(FakeTransport(_default_sync_handler([_raw_tx(1)]))),
                          cipher, conn, today=TODAY)

    assert res.result == "error" and res.error_code.startswith("db_error:OperationalError")
    assert res.complete_fetch is False
    assert db_session.query(BrokerSourceTransaction).count() == 0     # not turned into "error rows"
    db_session.refresh(conn)
    assert conn.last_sync_at is None


def test_a_lock_request_whose_answer_is_lost_never_returns_its_connection_to_the_pool():
    events: list[str] = []

    class Conn:
        def execute(self, *a, **k):
            events.append("execute")
            raise RuntimeError("connection reset while waiting for the answer")

        def commit(self):
            events.append("commit")

        def invalidate(self):
            events.append("invalidate")

        def close(self):
            events.append("close")

    class Engine:
        class dialect:  # noqa: N801
            name = "postgresql"

        def connect(self):
            return Conn()

    class Sess:
        def get_bind(self):
            return Engine()

    with pytest.raises(RuntimeError):
        with connection_sync_lock(Sess(), 7):  # type: ignore[arg-type]
            raise AssertionError("the block must not run")
    assert events == ["execute", "invalidate", "close"]


def test_days_are_days_of_the_ledger_time_zone():
    # 2026-06-05 17:30 UTC is already 6 June in Taipei
    late = datetime(2026, 6, 5, 17, 30, tzinfo=timezone.utc)
    start, _end, _gap = fetch_window(TODAY, "complete", late)
    assert start == date(2026, 6, 6) - timedelta(days=14)
    naive = datetime(2026, 6, 5, 17, 30)                    # a value read back without its zone is UTC
    assert fetch_window(TODAY, "complete", naive)[0] == start
    assert sync_module.ledger_today() == datetime.now(sync_module.LEDGER_TZ).date()


def test_a_job_that_was_overtaken_cannot_put_the_old_date_back(db_session, caplog):
    cipher = _make_cipher()
    conn = _prod(db_session, cipher)
    d1, d2 = datetime(2027, 3, 1, tzinfo=timezone.utc), datetime(2027, 6, 1, tzinfo=timezone.utc)
    conn.consent_expires_at = d1
    db_session.commit()
    slow = sessionmaker(bind=db_session.get_bind())()
    stale = slow.get(BrokerConnection, conn.id)
    assert stale.consent_expires_at is not None              # the slow job has read the old date

    # meanwhile the other job stores the new date and sends its 30-day reminder
    conn.consent_expires_at = d2
    db_session.commit()
    with caplog.at_level(logging.INFO):
        assert send_consent_reminder(db_session, conn, date(2027, 5, 10)) == 30
        # now the slow job goes on with the date it read; 22 Feb is 7 days before that old date
        assert send_consent_reminder(slow, stale, date(2027, 2, 22)) is None
        # and the new date's reminder is not opened again by it
        db_session.refresh(conn)
        assert send_consent_reminder(db_session, conn, date(2027, 5, 11)) is None

    assert [r.threshold for r in _warnings(caplog, "broker_sync.consent_expiring")] == [30]
    db_session.refresh(conn)
    assert conn.consent_reminder_days == 30
    assert conn.consent_reminder_for.replace(tzinfo=timezone.utc) == d2
    slow.close()


def test_two_jobs_reaching_the_login_warning_together_send_one(db_session, caplog):
    cipher = _make_cipher()
    conn = _prod(db_session, cipher)
    other = sessionmaker(bind=db_session.get_bind())()
    same_row = other.get(BrokerConnection, conn.id)
    assert same_row.login_alerted_at is None and conn.login_alerted_at is None   # both read "not warned yet"

    with caplog.at_level(logging.INFO):
        conn.status = "login_required"
        sync_module._log_login_required(db_session, conn, "ITEM_LOGIN_REQUIRED")
        same_row.status = "login_required"
        sync_module._log_login_required(other, same_row, "ITEM_LOGIN_REQUIRED")

    assert len(_warnings(caplog, "broker_sync.login_required")) == 1
    db_session.refresh(conn)
    assert conn.status == "login_required" and conn.login_alerted_at is not None
    other.close()


# --- history fields and per-account history ---


def _tx_call(transport):
    return [c for c in transport.calls if c[0] == "/investments/transactions/get"][-1][1]


def _confirmed(db_session, cipher, **kw):
    """A connection whose one enabled account has a complete 24-month fetch, history confirmed."""
    conn = _make_connection(db_session, cipher, **kw)
    old_rows = [_raw_tx(1, tx_date="2025-03-10"), _raw_tx(2), _raw_tx(3)]
    first = sync_connection(db_session, _make_source(FakeTransport(_default_sync_handler(old_rows))),
                            cipher, conn, today=TODAY)
    assert first.result == "ok" and first.window_start == TODAY - timedelta(days=730)
    conn.history_status = "complete"
    db_session.commit()
    return conn


def test_a_recent_window_sync_leaves_earliest_date_and_total_alone(db_session):
    cipher = _make_cipher()
    conn = _confirmed(db_session, cipher)
    assert (conn.earliest_trade_date, conn.total_transactions) == (date(2025, 3, 10), 3)
    ready_at, synced_at = conn.history_ready_at, conn.last_sync_at
    transport = FakeTransport(_default_sync_handler([_raw_tx(3), _raw_tx(4, tx_date="2026-12-01")]))

    res = sync_connection(db_session, _make_source(transport), cipher, conn, today=TODAY)

    assert res.result == "ok" and res.window_start == TODAY - timedelta(days=90)
    assert (res.rows_seen, res.rows_new, res.earliest_date_seen) == (2, 1, date(2026, 11, 3))
    db_session.refresh(conn)
    # what the last 90 days hold says nothing about how far the history goes or how much there is
    assert (conn.earliest_trade_date, conn.total_transactions) == (date(2025, 3, 10), 3)
    assert conn.history_ready_at == ready_at and conn.history_status == "complete"
    assert conn.last_sync_at != synced_at                               # the sync itself did count
    run = db_session.query(BrokerSyncRun).filter_by(id=res.tx_run_id).one()
    assert (run.rows_seen, run.earliest_date_seen) == (2, date(2026, 11, 3))   # the run keeps its own numbers


def test_a_full_window_fetch_does_update_earliest_date_and_total(db_session):
    cipher = _make_cipher()
    conn = _confirmed(db_session, cipher)
    conn.history_status = "partial"                                      # e.g. set back by the owner
    db_session.commit()
    rows = [_raw_tx(1, tx_date="2025-01-15"), _raw_tx(2), _raw_tx(3), _raw_tx(4)]
    res = sync_connection(db_session, _make_source(FakeTransport(_default_sync_handler(rows))), cipher, conn, today=TODAY)
    db_session.refresh(conn)
    assert res.window_start == TODAY - timedelta(days=730)
    assert (conn.earliest_trade_date, conn.total_transactions) == (date(2025, 1, 15), 4)


def test_enabling_an_account_that_has_no_full_fetch_sets_the_history_back(db_session, capsys):
    cipher = _make_cipher()
    conn = _confirmed(db_session, cipher, disabled_accounts=("acct-inv-9",))
    late = db_session.query(BrokerConnectionAccount).filter_by(source_account_id="acct-inv-9").one()
    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())

    assert cli_main(["accounts", "--connection", str(conn.id), "--enable", str(late.id)], db_factory=factory) == 0

    assert "history is set back to partial" in capsys.readouterr().out
    db_session.refresh(conn)
    assert conn.history_status == "partial"
    # the next sync reads the whole 24 months for both accounts
    transport = FakeTransport(_default_sync_handler([_raw_tx(1, tx_date="2025-03-10"), _raw_tx(2), _raw_tx(3),
                                                     _raw_tx(7, account_id="acct-inv-9", tx_date="2025-06-01")]))
    res = sync_connection(db_session, _make_source(transport), cipher, conn, today=TODAY)
    body = _tx_call(transport)
    assert body["start_date"] == (TODAY - timedelta(days=730)).isoformat()
    assert body["options"]["account_ids"] == ["acct-inv-1", "acct-inv-9"]
    db_session.refresh(conn)
    assert res.result == "ok" and conn.history_status == "partial"      # only the owner confirms again
    assert conn.total_transactions == 4


def test_only_disabling_an_account_leaves_a_confirmed_history_alone(db_session, capsys):
    cipher = _make_cipher()
    conn = _confirmed(db_session, cipher, enabled_accounts=("acct-inv-1", "acct-inv-2"))
    set_account_enabled(db_session, conn, "acct-inv-2", False)
    db_session.refresh(conn)
    assert conn.history_status == "complete"
    transport = FakeTransport(_default_sync_handler([_raw_tx(3)]))
    res = sync_connection(db_session, _make_source(transport), cipher, conn, today=TODAY)
    db_session.refresh(conn)
    assert res.window_start == TODAY - timedelta(days=90) and conn.history_status == "complete"


def test_disabling_an_account_that_never_had_a_full_fetch_changes_nothing_either(db_session):
    cipher = _make_cipher()
    conn = _confirmed(db_session, cipher, disabled_accounts=("acct-inv-9",))
    late = db_session.query(BrokerConnectionAccount).filter_by(source_account_id="acct-inv-9").one()
    late.enabled = True                                # enabled some other way, never fetched
    db_session.commit()

    set_account_enabled(db_session, conn, "acct-inv-9", False)

    db_session.refresh(conn)
    assert conn.history_status == "complete"
    res = sync_connection(db_session, _make_source(FakeTransport(_default_sync_handler([_raw_tx(3)]))),
                          cipher, conn, today=TODAY)
    db_session.refresh(conn)
    assert res.window_start == TODAY - timedelta(days=90) and conn.history_status == "complete"


def test_switching_an_account_off_and_on_between_two_syncs_changes_nothing(db_session):
    cipher = _make_cipher()
    conn = _confirmed(db_session, cipher)
    set_account_enabled(db_session, conn, "acct-inv-1", False)
    set_account_enabled(db_session, conn, "acct-inv-1", True)            # no fetch left it out in between
    db_session.refresh(conn)
    assert conn.history_status == "complete"


def test_re_enabling_an_account_that_a_complete_fetch_left_out_sets_the_history_back(db_session):
    cipher = _make_cipher()
    conn = _confirmed(db_session, cipher, enabled_accounts=("acct-inv-1", "acct-inv-2"))
    set_account_enabled(db_session, conn, "acct-inv-2", False)
    skipped = sync_connection(db_session, _make_source(FakeTransport(_default_sync_handler([_raw_tx(3)]))),
                              cipher, conn, today=TODAY)                 # a complete fetch without account 2
    assert skipped.result == "ok" and json.loads(
        db_session.query(BrokerSyncRun).filter_by(id=skipped.tx_run_id).one().requested_accounts) == ["acct-inv-1"]

    set_account_enabled(db_session, conn, "acct-inv-2", True)

    db_session.refresh(conn)
    assert conn.history_status == "partial"      # the days it was not asked for are a hole
    # a failed or incomplete fetch that left it out would not have counted
    assert account_history_covered(db_session, conn.id, "acct-inv-1") is True
    assert account_history_covered(db_session, conn.id, "acct-inv-2") is False


def test_an_account_enabled_past_the_command_still_gets_the_full_window_and_sets_the_history_back(db_session):
    cipher = _make_cipher()
    conn = _confirmed(db_session, cipher, disabled_accounts=("acct-inv-9",))
    late = db_session.query(BrokerConnectionAccount).filter_by(source_account_id="acct-inv-9").one()
    late.enabled = True                                                   # not through set_account_enabled
    db_session.commit()
    assert conn.history_status == "complete"

    failing = FakeTransport(lambda p, b: (500, json.dumps(
        {"error_type": "API_ERROR", "error_code": "INTERNAL_SERVER_ERROR", "request_id": "r-9"})))
    failed = sync_connection(db_session, _make_source(failing), cipher, conn, today=TODAY)
    db_session.refresh(conn)
    assert failed.result == "error" and failed.window_start == TODAY - timedelta(days=730)
    assert conn.history_status == "complete"                              # a failed fetch changes nothing

    ok = sync_connection(db_session, _make_source(FakeTransport(_default_sync_handler([_raw_tx(1), _raw_tx(2)]))),
                         cipher, conn, today=TODAY)
    db_session.refresh(conn)
    assert ok.result == "ok" and ok.window_start == TODAY - timedelta(days=730)
    assert conn.history_status == "partial"


@pytest.mark.parametrize(
    "runs, covered",
    [
        ([], False),
        ([("ok", True, 730, True)], True),
        ([("ok", True, 729, True)], False),                              # one day short of the whole window
        ([("ok", True, 730, True), ("ok", True, 90, True)], True),
        ([("ok", True, 730, True), ("ok", True, 90, False)], False),     # left out of a later complete fetch
        ([("ok", True, 730, True), ("ok", True, 90, False), ("ok", True, 90, True)], False),
        ([("ok", True, 730, True), ("ok", True, 90, False), ("ok", True, 730, True)], True),   # healed by a full fetch
        ([("ok", True, 730, True), ("error", False, 90, False)], True),  # a failed run is not a hole
        ([("ok", True, 730, True), ("ok", False, 90, False)], True),     # nor an incomplete one
        ([("ok", False, 730, True)], False),                             # an incomplete full fetch covers nothing
        ([("error", True, 730, True)], False),
        ([("ok", True, 730, False), ("ok", True, 90, True)], False),     # the full fetch was without this account
    ],
)
def test_what_counts_as_a_complete_history_for_one_account(db_session, runs, covered):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    for result, complete, days, asked in runs:
        db_session.add(BrokerSyncRun(
            connection_id=conn.id, kind="transactions", result=result, complete_fetch=complete,
            window_start=TODAY - timedelta(days=days), window_end=TODAY,
            requested_accounts=json.dumps(["acct-inv-1"] if asked else ["acct-other"])))
        db_session.commit()
    db_session.add(BrokerSyncRun(connection_id=conn.id, kind="holdings", result="ok", complete_fetch=True,
                                 requested_accounts=json.dumps(["acct-other"])))   # holdings runs never count
    db_session.commit()
    assert account_history_covered(db_session, conn.id, "acct-inv-1") is covered


def test_an_account_cannot_be_enabled_while_a_sync_of_its_connection_is_running(db_session):
    """Accounts A and B confirmed; B disabled; while the sync for A alone is under way, B is enabled."""
    cipher = _make_cipher()
    conn = _confirmed(db_session, cipher, enabled_accounts=("acct-inv-1", "acct-inv-2"))
    set_account_enabled(db_session, conn, "acct-inv-2", False)
    other = sessionmaker(bind=db_session.get_bind())()
    attempts: list[str] = []
    base = _default_sync_handler([_raw_tx(3)])

    def handler(path, body):
        if path == "/investments/transactions/get":
            # the request for A alone is out; someone enables B before the sync has finished
            try:
                set_account_enabled(other, other.get(BrokerConnection, conn.id), "acct-inv-2", True)
                attempts.append("enabled")
            except ConnectionBusy:
                attempts.append("refused")
                other.rollback()
        return base(path, body)

    res = sync_connection(db_session, _make_source(FakeTransport(handler)), cipher, conn, today=TODAY)

    assert attempts == ["refused"] and res.result == "ok"
    other.close()
    db_session.expire_all()
    account = db_session.query(BrokerConnectionAccount).filter_by(source_account_id="acct-inv-2").one()
    assert account.enabled is False                       # nothing was changed by the refused command
    assert conn.history_status == "complete"              # true: every enabled account is covered

    # afterwards the command works, and now it sees the complete run that left B out
    set_account_enabled(db_session, conn, "acct-inv-2", True)
    db_session.refresh(conn)
    assert conn.history_status == "partial"


def test_disabling_is_refused_during_a_sync_too_and_the_row_is_read_again_under_the_lock(db_session):
    cipher = _make_cipher()
    conn = _confirmed(db_session, cipher, disabled_accounts=("acct-inv-9",))
    with connection_sync_lock(db_session, conn.id) as held:
        assert held
        with pytest.raises(ConnectionBusy):
            set_account_enabled(db_session, conn, "acct-inv-1", False)
    assert db_session.query(BrokerConnectionAccount).filter_by(source_account_id="acct-inv-1").one().enabled is True

    # this command's picture of the connection is old: the history was confirmed by another command since
    conn.history_status = "partial"
    db_session.commit()
    assert conn.history_status == "partial"
    other = sessionmaker(bind=db_session.get_bind())()
    other.query(BrokerConnection).filter_by(id=conn.id).update({"history_status": "complete"})
    other.commit()
    other.close()
    set_account_enabled(db_session, conn, "acct-inv-9", True)           # an account no full fetch covered
    db_session.refresh(conn)
    assert conn.history_status == "partial"
    assert db_session.query(BrokerConnection).filter_by(id=conn.id).one().history_status == "partial"


# --- security type: stored, filled later, and never a change by itself ---

_TYPED = [
    {"security_id": "sec-01", "ticker_symbol": "ACME", "name": "Acme Test Corp", "type": "equity"},
    {"security_id": "sec-cash", "ticker_symbol": "CUR:USD", "name": "US Dollar", "type": "cash"},
]
_UNTYPED = [{k: v for k, v in sec.items() if k != "type"} for sec in _TYPED]
_HELD = {"account_id": "acct-inv-1", "quantity": 10, "cost_basis": 405, "institution_price": 42,
         "institution_price_as_of": "2026-12-21", "institution_value": 420, "iso_currency_code": "USD"}


def _typed_sync(db_session, cipher, conn, tx_rows, securities, holdings=None):
    """One sync whose answers describe the securities as given."""
    base = _default_sync_handler(tx_rows, holdings=holdings)

    def handler(path, body):
        status, text = base(path, body)
        if path.startswith("/investments/"):
            text = json.dumps({**json.loads(text), "securities": securities})
        return status, text

    return sync_connection(db_session, _make_source(FakeTransport(handler)), cipher, conn, today=TODAY)


def _staged(db_session, tx_id):
    db_session.expire_all()
    return db_session.query(BrokerSourceTransaction).filter_by(source_transaction_id=tx_id).one()


def test_the_security_type_is_stored_with_transactions_and_holdings(db_session):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    rows = [_raw_tx(1), _raw_tx(2, security_id="sec-cash", tx_type="transfer", subtype="transfer", quantity=0,
                                price=0, amount=-90), _raw_tx(3, security_id=None)]
    holdings = [dict(_HELD, security_id="sec-01"), dict(_HELD, security_id="sec-cash"),
                dict(_HELD, security_id="sec-unlisted")]

    res = _typed_sync(db_session, cipher, conn, rows, _TYPED, holdings)

    assert res.result == "ok"
    staged = {r.source_transaction_id: (r.security_type, r.kind, r.state) for r in
              db_session.query(BrokerSourceTransaction)}
    assert staged == {"tx-0001": ("equity", "buy", "staged"), "tx-0002": ("cash", "deposit", "staged"),
                      "tx-0003": (None, "buy", "staged")}
    held = db_session.query(BrokerSourceHolding).order_by(BrokerSourceHolding.id).all()
    assert [(h.symbol, h.security_type, h.state) for h in held] == [
        ("ACME", "equity", "staged"), ("CUR:USD", "cash", "staged"), (None, None, "staged")]


def test_a_type_learnt_later_fills_the_row_and_is_not_a_source_change(db_session):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    rows = [_raw_tx(1), _raw_tx(2), _raw_tx(3, security_id="sec-cash", tx_type="transfer", subtype="transfer",
                                            quantity=0, price=0, amount=-90)]
    # stored as rows were before the type was kept
    first = _typed_sync(db_session, cipher, conn, rows, _UNTYPED)
    assert (first.rows_new, first.rows_changed) == (3, 0)
    assert [(r.security_type, r.kind) for r in db_session.query(BrokerSourceTransaction).order_by(
        BrokerSourceTransaction.id)] == [(None, "buy"), (None, "buy"), (None, "unknown")]
    posted = _staged(db_session, "tx-0002")
    posted.state, posted.ledger_transaction_id = "posted", 4242
    db_session.commit()

    second = _typed_sync(db_session, cipher, conn, rows, _TYPED)

    assert (second.rows_seen, second.rows_new, second.rows_changed) == (3, 0, 0)
    filled, posted, transfer = (_staged(db_session, f"tx-000{n}") for n in (1, 2, 3))
    assert (filled.security_type, filled.state, filled.reason) == ("equity", "staged", None)
    # a posted row gets the type and is not marked
    assert (posted.security_type, posted.state, posted.reason, posted.ledger_transaction_id) == (
        "equity", "posted", None, 4242)
    # the kind that needed the type follows, on a row nothing was done with yet
    assert (transfer.security_type, transfer.kind, transfer.state, transfer.reason) == (
        "cash", "deposit", "staged", None)

    third = _typed_sync(db_session, cipher, conn, rows, _TYPED)
    assert (third.rows_new, third.rows_changed) == (0, 0)


@pytest.mark.parametrize("state, kind", [("review", "deposit"), ("posted", "unknown"), ("ignored", "unknown")])
def test_the_kind_follows_a_type_learnt_later_only_while_the_row_is_not_in_the_ledger(db_session, state, kind):
    """A row in review is judged again by every posting report, so it has to carry the kind known now. What a
    posted row was posted as stays."""
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    rows = [_raw_tx(1, security_id="sec-cash", tx_type="transfer", subtype="transfer", quantity=0, price=0,
                    amount=-90)]
    _typed_sync(db_session, cipher, conn, rows, _UNTYPED)
    row = _staged(db_session, "tx-0001")
    row.state = state
    row.reason = "decided earlier" if state == "review" else None
    db_session.commit()

    res = _typed_sync(db_session, cipher, conn, rows, _TYPED)

    row = _staged(db_session, "tx-0001")
    assert res.rows_changed == 0
    assert (row.security_type, row.kind, row.state) == ("cash", kind, state)
    assert row.reason == ("decided earlier" if state == "review" else None)


def test_a_review_row_the_source_changed_waits_again_with_the_new_values(db_session):
    """The review was decided on the old values. A posted row keeps its values and is only marked."""
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    _typed_sync(db_session, cipher, conn, [_raw_tx(1, amount=100), _raw_tx(2, amount=200)], _TYPED)
    review, posted = _staged(db_session, "tx-0001"), _staged(db_session, "tx-0002")
    review.state, review.reason = "review", "price x quantity and fees do not give the amount"
    posted.state = "posted"
    db_session.commit()

    same = _typed_sync(db_session, cipher, conn, [_raw_tx(1, amount=100), _raw_tx(2, amount=200)], _TYPED)
    review = _staged(db_session, "tx-0001")
    assert same.rows_changed == 0
    assert (review.state, review.reason) == ("review", "price x quantity and fees do not give the amount")

    res = _typed_sync(db_session, cipher, conn, [_raw_tx(1, amount=105), _raw_tx(2, amount=205)], _TYPED)

    review, posted = _staged(db_session, "tx-0001"), _staged(db_session, "tx-0002")
    assert res.rows_changed == 2
    assert (review.amount, review.state, review.reason) == (Decimal("105"), "staged", None)
    assert (posted.amount, posted.state, posted.reason) == (Decimal("200"), "posted", "source changed")


@pytest.mark.parametrize("amount_now", [105, 100])
def test_a_row_an_undo_left_out_of_date_waits_again_after_the_next_sync(db_session, amount_now):
    """With the source's new values, or with the old ones when the source says those again."""
    from app.services.broker_sync.sync import STALE_AFTER_UNDO

    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    _typed_sync(db_session, cipher, conn, [_raw_tx(1, amount=100)], _TYPED)
    row = _staged(db_session, "tx-0001")
    row.state, row.reason = "review", STALE_AFTER_UNDO
    db_session.commit()

    res = _typed_sync(db_session, cipher, conn, [_raw_tx(1, amount=amount_now)], _TYPED)

    row = _staged(db_session, "tx-0001")
    assert res.rows_changed == 1
    assert (row.amount, row.state, row.reason) == (Decimal(amount_now), "staged", None)


@pytest.mark.parametrize("later", ["etf", None])
def test_a_type_that_turns_into_another_is_a_source_change(db_session, later):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    rows = [_raw_tx(1), _raw_tx(2)]
    _typed_sync(db_session, cipher, conn, rows, _TYPED)
    posted = _staged(db_session, "tx-0002")
    posted.state = "posted"
    db_session.commit()

    res = _typed_sync(db_session, cipher, conn, rows, [dict(_TYPED[0], type=later), _TYPED[1]])

    assert res.rows_changed == 2
    staged, posted = _staged(db_session, "tx-0001"), _staged(db_session, "tx-0002")
    assert (staged.security_type, staged.state) == (later, "staged")
    assert (posted.security_type, posted.state, posted.reason) == ("equity", "posted", "source changed")


def test_an_error_row_keeps_the_type_and_a_type_too_long_sets_the_row_aside(db_session):
    cipher = _make_cipher()
    conn = _make_connection(db_session, cipher)
    rows = [_raw_tx(1, iso_currency_code=None), _raw_tx(2, security_id="sec-long")]
    long_type = {"security_id": "sec-long", "ticker_symbol": "QQQXZZ", "name": "Invented", "type": "t" * 33}
    holdings = [dict(_HELD, security_id="sec-01"), dict(_HELD, security_id="sec-long")]

    res = _typed_sync(db_session, cipher, conn, rows, _TYPED + [long_type], holdings)

    assert res.rows_error == 2
    no_currency, too_long = _staged(db_session, "tx-0001"), _staged(db_session, "tx-0002")
    assert (no_currency.state, no_currency.security_type) == ("error", "equity")
    assert (too_long.state, too_long.reason, too_long.security_type) == (
        "error", "text too long: security_type", None)
    held = db_session.query(BrokerSourceHolding).order_by(BrokerSourceHolding.id).all()
    assert [(h.state, h.reason, h.security_type) for h in held] == [
        ("staged", None, "equity"), ("error", "text too long: security_type", None)]

    # the error row is not counted as changed again while the source sends the same row
    again = _typed_sync(db_session, cipher, conn, rows, _TYPED + [long_type], holdings)
    assert again.rows_changed == 0
