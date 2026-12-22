"""Unit tests for broker_sync settings, models, PlaidSource, and connection lifecycle."""

from __future__ import annotations

import json
import os
from typing import Any, Callable

import pytest
import requests
import sqlalchemy as sa
import sqlalchemy.orm
from cryptography.fernet import Fernet

from shared_lib.plaid_link.cipher import KeyFileError, TokenCipher, generate_key_file
from shared_lib.plaid_link.client import PlaidClient, PlaidTransportError
from shared_lib.plaid_link.link import PurposeNotImplemented

from app.models.broker_sync import (
    BrokerConnection,
    BrokerConnectionAccount,
    EnvironmentImmutable,
)
from app.services.broker_sync.connections import (
    AlreadyLinked,
    BrokerSyncError,
    ChoicePending,
    LinkBusy,
    StoredTokenUnreadable,
    UnexchangedTokens,
    choose_connection,
    ConnectionDisabled,
    EnvironmentMismatch,
    MissingTokenError,
    ProductionItemNotConfirmed,
    complete_link,
    preflight,
    set_account_enabled,
    start_link,
    start_relink,
    verify,
)
from app.services.broker_sync.plaid_source import PlaidSource
from app.services.broker_sync.settings import (
    BrokerSyncConfigError,
    build_cipher,
    build_client,
    get_plaid_env,
    is_broker_sync_enabled,
)

LINK_TOKEN = "link-sandbox-test-0001"
PUBLIC_TOKEN = "public-sandbox-test-0001"
ACCESS_TOKEN = "access-sandbox-test-0001"
ITEM_ID = "item-test-0001"
HOSTED_URL = "https://hosted.plaid.com/link/test-session-0001"


class FakeTransport:
    def __init__(self, handler: Callable[[str, dict[str, Any]], tuple[int, str]]):
        self.calls: list[tuple[str, dict[str, str], dict[str, Any]]] = []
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
        self.calls.append((path, dict(headers), body))
        return self._handler(path, body)


def _ok(payload: dict[str, Any]) -> tuple[int, str]:
    payload = {"request_id": "req-test-0001", **payload}
    return 200, json.dumps(payload)


def _default_handler(
    *,
    public_tokens: list[str] | None = None,
    products: list[str] | None = None,
    billed_products: list[str] | None = None,
    accounts: list[dict[str, Any]] | None = None,
) -> Callable[[str, dict[str, Any]], tuple[int, str]]:
    if public_tokens is None:
        public_tokens = [PUBLIC_TOKEN]
    if products is None:
        products = ["investments"]
    if billed_products is None:
        billed_products = ["investments"]
    if accounts is None:
        accounts = [
            {
                "account_id": "acct-inv-0001",
                "mask": "1111",
                "name": "Brokerage",
                "type": "investment",
                "subtype": "brokerage",
            },
            {
                "account_id": "acct-chk-0002",
                "mask": "2222",
                "name": "Checking",
                "type": "depository",
                "subtype": "checking",
            },
            {
                "account_id": "acct-cc-0003",
                "mask": "3333",
                "name": "Card",
                "type": "credit",
                "subtype": "credit card",
            },
        ]

    def handler(path: str, body: dict[str, Any]) -> tuple[int, str]:
        if path == "/link/token/create":
            return _ok(
                {
                    "link_token": LINK_TOKEN,
                    "hosted_link_url": HOSTED_URL,
                    "expiration": "2026-12-22T12:00:00Z",
                }
            )
        if path == "/link/token/get":
            sessions = (
                [
                    {
                        "finished_at": "2026-12-22T11:05:00Z",
                        "results": {
                            "item_add_results": [
                                {"public_token": tok} for tok in public_tokens
                            ]
                        },
                    }
                ]
                if public_tokens
                else []
            )
            return _ok({"link_sessions": sessions})
        if path == "/item/public_token/exchange":
            return _ok({"access_token": ACCESS_TOKEN, "item_id": ITEM_ID})
        if path == "/item/get":
            return _ok(
                {
                    "item": {
                        "item_id": ITEM_ID,
                        "institution_id": "ins_11",
                        "products": products,
                        "billed_products": billed_products,
                        "consented_products": ["investments", "identity", "identity_match"],
                        "error": None,
                    }
                }
            )
        if path == "/accounts/get":
            return _ok({"accounts": accounts})
        raise AssertionError(f"unexpected path: {path}")

    return handler


def _make_cipher() -> TokenCipher:
    return TokenCipher(Fernet.generate_key())


def _make_source(
    transport: FakeTransport,
    *,
    env: str = "sandbox",
) -> PlaidSource:
    client = PlaidClient(
        env=env,
        client_id="client-id-test-0001",
        secret="secret-test-0001",
        transport=transport,
    )
    return PlaidSource(client)


# --- Settings tests ---


def test_settings_missing_vars_and_env_selection(tmp_path):
    with pytest.raises(BrokerSyncConfigError, match="PLAID_ENV"):
        get_plaid_env({"PLAID_ENV": "development"})

    assert get_plaid_env({}) == "sandbox"
    assert get_plaid_env({"PLAID_ENV": "production"}) == "production"
    assert is_broker_sync_enabled({}) is False
    assert is_broker_sync_enabled({"BROKER_SYNC_ENABLED": "true"}) is True

    with pytest.raises(BrokerSyncConfigError, match="PLAID_CLIENT_ID"):
        build_client(environ={"PLAID_ENV": "sandbox"})

    with pytest.raises(BrokerSyncConfigError, match="PLAID_SANDBOX_SECRET"):
        build_client(environ={"PLAID_ENV": "sandbox", "PLAID_CLIENT_ID": "cid-test"})

    with pytest.raises(BrokerSyncConfigError, match="PLAID_SECRET"):
        build_client(environ={"PLAID_ENV": "production", "PLAID_CLIENT_ID": "cid-test"})

    with pytest.raises(BrokerSyncConfigError, match="BROKER_TOKEN_KEY_FILE"):
        build_cipher(environ={})

    # Verify sandbox uses PLAID_SANDBOX_SECRET and production uses PLAID_SECRET
    seen_headers: list[dict[str, str]] = []

    def capture_transport(url, headers, body_bytes, timeout):
        seen_headers.append(dict(headers))
        return _ok({"item": {"products": ["investments"], "billed_products": ["investments"]}})

    sb_client = build_client(
        environ={
            "PLAID_ENV": "sandbox",
            "PLAID_CLIENT_ID": "cid-test",
            "PLAID_SANDBOX_SECRET": "sb-secret-test",
            "PLAID_SECRET": "prod-secret-test",
        },
        transport=capture_transport,
    )
    assert sb_client.env == "sandbox"
    with pytest.raises(AttributeError):
        sb_client.env = "production"  # type: ignore[misc]
    sb_client.post("/item/get", {"access_token": ACCESS_TOKEN})
    assert seen_headers[-1]["PLAID-SECRET"] == "sb-secret-test"

    prod_client = build_client(
        environ={
            "PLAID_ENV": "production",
            "PLAID_CLIENT_ID": "cid-test",
            "PLAID_SANDBOX_SECRET": "sb-secret-test",
            "PLAID_SECRET": "prod-secret-test",
        },
        transport=capture_transport,
    )
    assert prod_client.env == "production"
    prod_client.post("/item/get", {"access_token": ACCESS_TOKEN})
    assert seen_headers[-1]["PLAID-SECRET"] == "prod-secret-test"

    key_path = generate_key_file(tmp_path / "key.txt")
    cipher = build_cipher(environ={"BROKER_TOKEN_KEY_FILE": str(key_path)})
    cipher.self_test()


# --- Preflight tests ---


def test_preflight_failures_stop_before_transport(db_session, tmp_path):
    transport = FakeTransport(_default_handler())

    # Bad key file (mode 644)
    bad_key = tmp_path / "bad.key"
    bad_key.write_bytes(Fernet.generate_key())
    os.chmod(bad_key, 0o644)
    with pytest.raises(KeyFileError):
        TokenCipher.from_key_file(bad_key)

    # Failing self_test
    class BrokenCipher(TokenCipher):
        def self_test(self) -> None:
            raise RuntimeError("broken cipher")

    with pytest.raises(RuntimeError, match="broken cipher"):
        preflight(db_session, BrokenCipher(Fernet.generate_key()), broker="SCHWAB")

    # credit_card purpose
    cipher = _make_cipher()
    with pytest.raises(PurposeNotImplemented):
        preflight(db_session, cipher, broker="SCHWAB", purpose="credit_card")

    # Unknown broker
    with pytest.raises(ValueError, match="unknown broker"):
        preflight(db_session, cipher, broker="NOT_A_BROKER")

    assert transport.calls == []
    assert db_session.query(BrokerConnection).filter_by(status="active").count() == 0
    assert db_session.query(BrokerConnection).count() == 0


def test_preflight_success_commits_pending_row(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    assert conn.id is not None
    assert conn.status == "pending"
    assert conn.environment == "sandbox"
    assert conn.broker == "SCHWAB"
    assert "SCHWAB" in repr(conn)
    assert "pending" in repr(conn)


# --- Environment immutability & sandbox automatic rules ---


def test_environment_immutable_orm_and_raw_sql(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")

    with pytest.raises(EnvironmentImmutable):
        conn.environment = "production"

    # Also after expiring the ORM instance
    db_session.expire(conn)
    with pytest.raises(EnvironmentImmutable):
        conn.environment = "production"

    # Raw SQL UPDATE must be rejected by the DB trigger
    with pytest.raises(sa.exc.DatabaseError, match="immutable"):
        db_session.execute(
            sa.text("UPDATE broker_connection SET environment = 'production' WHERE id = :id"),
            {"id": conn.id},
        )
    db_session.rollback()


def test_sandbox_cannot_be_automatic_via_raw_sql(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    with pytest.raises(sa.exc.IntegrityError):
        db_session.execute(
            sa.text("UPDATE broker_connection SET automatic = 1 WHERE id = :id"),
            {"id": conn.id},
        )
    db_session.rollback()


def test_environment_mismatch_refused_with_zero_transport_calls(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    conn.link_token_enc = cipher.encrypt(LINK_TOKEN)
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    db_session.commit()

    transport = FakeTransport(_default_handler())
    prod_source = _make_source(transport, env="production")

    with pytest.raises(EnvironmentMismatch):
        start_link(db_session, prod_source, cipher, conn, new_production_item=True)
    with pytest.raises(EnvironmentMismatch):
        complete_link(db_session, prod_source, cipher, conn)
    with pytest.raises(EnvironmentMismatch):
        verify(db_session, prod_source, cipher, conn)
    with pytest.raises(EnvironmentMismatch):
        start_relink(db_session, prod_source, cipher, conn)

    assert transport.calls == []


# --- Production flag ---


def test_production_link_requires_explicit_flag(db_session):
    cipher = _make_cipher()
    transport = FakeTransport(_default_handler())
    source = _make_source(transport, env="production")
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="production")

    with pytest.raises(ProductionItemNotConfirmed):
        start_link(db_session, source, cipher, conn, new_production_item=False)
    assert transport.calls == []

    url = start_link(db_session, source, cipher, conn, new_production_item=True)
    assert url == HOSTED_URL
    assert [c[0] for c in transport.calls] == ["/link/token/create"]


# --- Complete & ordering ---


def test_complete_not_finished_and_multiple_items(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    t_empty = FakeTransport(_default_handler(public_tokens=[]))
    src_empty = _make_source(t_empty)
    start_link(db_session, src_empty, cipher, conn)

    res = complete_link(db_session, src_empty, cipher, conn)
    assert res.status == "not_finished"
    assert conn.status == "pending"
    assert conn.access_token_enc is None

    t_two = FakeTransport(_default_handler(public_tokens=[PUBLIC_TOKEN, "public-sandbox-test-0002"]))
    src_two = _make_source(t_two)
    res2 = complete_link(db_session, src_two, cipher, conn)
    assert res2.status == "multiple_items"
    assert res2.verify is None


def test_complete_commits_encrypted_token_before_item_get(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    observed_at_item_get: dict[str, Any] = {}
    base = _default_handler()

    def spy_handler(path: str, body: dict[str, Any]) -> tuple[int, str]:
        if path == "/item/get":
            row = db_session.query(BrokerConnection).filter_by(id=conn.id).one()
            observed_at_item_get["status"] = row.status
            observed_at_item_get["decrypted_access"] = cipher.decrypt(row.access_token_enc)
            observed_at_item_get["decrypted_item"] = cipher.decrypt(row.item_id_enc)
        return base(path, body)

    transport = FakeTransport(spy_handler)
    source = _make_source(transport)
    start_link(db_session, source, cipher, conn)

    res = complete_link(db_session, source, cipher, conn)
    assert res.status == "active"
    assert observed_at_item_get == {
        "status": "unverified",
        "decrypted_access": ACCESS_TOKEN,
        "decrypted_item": ITEM_ID,
    }
    assert res.verify is not None
    assert res.verify.automatic is False
    assert "sandbox" in (res.verify.automatic_reason or "").lower()


@pytest.mark.parametrize("failure_kind", ["timeout", "http_500", "http_429"])
def test_transient_item_get_failure_keeps_token_and_verify_recovers(db_session, failure_kind):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    base = _default_handler()
    fail_item_get = {"active": True}

    def handler(path: str, body: dict[str, Any]) -> tuple[int, str]:
        if path == "/item/get" and fail_item_get["active"]:
            if failure_kind == "timeout":
                raise requests.Timeout("timed out")
            if failure_kind == "http_500":
                return 500, json.dumps(
                    {
                        "error_type": "API_ERROR",
                        "error_code": "INTERNAL_SERVER_ERROR",
                        "error_message": "boom",
                        "request_id": "req-500",
                    }
                )
            if failure_kind == "http_429":
                return 429, json.dumps(
                    {
                        "error_type": "RATE_LIMIT_EXCEEDED",
                        "error_code": "ITEM_GET_LIMIT",
                        "error_message": "slow down",
                        "request_id": "req-429",
                    }
                )
        return base(path, body)

    transport = FakeTransport(handler)
    source = _make_source(transport)
    start_link(db_session, source, cipher, conn)

    res = complete_link(db_session, source, cipher, conn)
    assert res.status == "retry_later"
    db_session.refresh(conn)
    assert conn.status == "unverified"
    assert cipher.decrypt(conn.access_token_enc) == ACCESS_TOKEN
    assert conn.last_error_code is not None

    # Now recover via verify — no second exchange!
    fail_item_get["active"] = False
    exchange_calls_before = sum(1 for c in transport.calls if c[0] == "/item/public_token/exchange")
    v_res = verify(db_session, source, cipher, conn)
    assert v_res.status == "active"
    exchange_calls_after = sum(1 for c in transport.calls if c[0] == "/item/public_token/exchange")
    assert exchange_calls_after == exchange_calls_before == 1


def test_exchange_retries_twice_on_timeout_with_same_public_token(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    base = _default_handler()
    exchange_attempts: list[str] = []

    def handler(path: str, body: dict[str, Any]) -> tuple[int, str]:
        if path == "/item/public_token/exchange":
            exchange_attempts.append(body["public_token"])
            if len(exchange_attempts) <= 2:
                raise PlaidTransportError(path, "timeout")
        return base(path, body)

    transport = FakeTransport(handler)
    source = _make_source(transport)
    start_link(db_session, source, cipher, conn)

    calls_before_complete = len(transport.calls)
    res = complete_link(db_session, source, cipher, conn)
    assert res.status == "active"
    assert exchange_attempts == [PUBLIC_TOKEN, PUBLIC_TOKEN, PUBLIC_TOKEN]
    complete_paths = [c[0] for c in transport.calls[calls_before_complete:]]
    assert "/link/token/create" not in complete_paths


# --- Verify product checks & accounts ---


def test_verify_purpose_problems_stay_unverified(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    conn.status = "unverified"
    db_session.commit()

    # Missing investments
    src_missing = _make_source(FakeTransport(_default_handler(products=[], billed_products=[])))
    res1 = verify(db_session, src_missing, cipher, conn)
    assert res1.status == "unverified"
    assert res1.problems
    assert conn.status == "unverified"

    # Billed transactions
    src_billed = _make_source(
        FakeTransport(
            _default_handler(
                products=["investments"],
                billed_products=["investments", "transactions"],
            )
        )
    )
    res2 = verify(db_session, src_billed, cipher, conn)
    assert res2.status == "unverified"
    assert any("transactions" in p for p in res2.problems)
    assert conn.status == "unverified"


def test_verify_account_defaults_and_preserves_manual_disable(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    conn.status = "unverified"
    db_session.commit()

    source = _make_source(FakeTransport(_default_handler()))
    res = verify(db_session, source, cipher, conn)
    assert res.status == "active"
    assert res.accounts_enabled == 1
    assert res.accounts_total == 3

    by_id = {
        row.source_account_id: row
        for row in db_session.query(BrokerConnectionAccount).filter_by(connection_id=conn.id).all()
    }
    assert by_id["acct-inv-0001"].enabled is True
    assert by_id["acct-chk-0002"].enabled is False
    assert by_id["acct-cc-0003"].enabled is False

    # Manually disable the investment account, then verify again
    set_account_enabled(db_session, conn, "acct-inv-0001", False)
    res2 = verify(db_session, source, cipher, conn)
    assert res2.status == "active"
    assert res2.accounts_enabled == 0

    inv = (
        db_session.query(BrokerConnectionAccount)
        .filter_by(connection_id=conn.id, source_account_id="acct-inv-0001")
        .one()
    )
    assert inv.enabled is False


def test_one_automatic_connection_per_broker_and_unique_index(db_session):
    cipher = _make_cipher()
    source = _make_source(FakeTransport(_default_handler()), env="production")

    c1 = preflight(db_session, cipher, broker="SCHWAB", environment="production")
    c1.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    c1.status = "unverified"
    db_session.commit()

    r1 = verify(db_session, source, cipher, c1)
    assert r1.status == "active"
    assert r1.automatic is True

    c2 = preflight(db_session, cipher, broker="SCHWAB", environment="production")
    c2.access_token_enc = cipher.encrypt("access-production-test-0002")
    c2.status = "unverified"
    db_session.commit()

    r2 = verify(db_session, source, cipher, c2)
    assert r2.status == "active"
    assert r2.automatic is False
    assert r2.automatic_reason is not None

    # Setting automatic=True on both by hand violates the partial unique index
    c2.automatic = True
    with pytest.raises(sa.exc.IntegrityError):
        db_session.commit()
    db_session.rollback()


# --- Relink & Part B stubs ---


def test_relink_uses_access_token_without_products_and_refuses_missing_token(db_session):
    cipher = _make_cipher()
    transport = FakeTransport(_default_handler())
    source = _make_source(transport)

    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    with pytest.raises(MissingTokenError):
        start_relink(db_session, source, cipher, conn)
    assert transport.calls == []

    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    db_session.commit()

    url = start_relink(db_session, source, cipher, conn)
    assert url == HOSTED_URL
    assert [c[0] for c in transport.calls] == ["/link/token/create"]
    body = transport.calls[0][2]
    assert body["access_token"] == ACCESS_TOKEN
    assert "products" not in body


def test_fetch_methods_require_account_ids():
    from datetime import date

    source = _make_source(FakeTransport(_default_handler()))
    with pytest.raises(ValueError, match="account_ids"):
        source.fetch_transactions(ACCESS_TOKEN, date(2026, 1, 1), date(2026, 1, 2), [])
    with pytest.raises(ValueError, match="account_ids"):
        source.fetch_holdings(ACCESS_TOKEN, [])


# --- Guards added in review ---


def _linked(db_session, cipher, *, status="active", environment="sandbox"):
    conn = preflight(db_session, cipher, broker="SCHWAB", environment=environment)
    conn.link_token_enc = cipher.encrypt(LINK_TOKEN)
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    conn.item_id_enc = cipher.encrypt(ITEM_ID)
    conn.status = status
    db_session.commit()
    return conn


def _plaid_error(code: str, status: int = 400, error_type: str = "ITEM_ERROR") -> tuple[int, str]:
    return status, json.dumps(
        {"error_type": error_type, "error_code": code, "error_message": "x", "request_id": "req-test-0009"}
    )


def test_complete_never_replaces_a_stored_token(db_session):
    cipher = _make_cipher()
    conn = _linked(db_session, cipher)
    stored = conn.access_token_enc
    transport = FakeTransport(_default_handler())

    with pytest.raises(AlreadyLinked):
        complete_link(db_session, _make_source(transport), cipher, conn)

    assert transport.calls == []
    db_session.refresh(conn)
    assert conn.access_token_enc == stored
    assert cipher.decrypt(conn.access_token_enc) == ACCESS_TOKEN


@pytest.mark.parametrize(
    "code, expected",
    [("ITEM_LOGIN_REQUIRED", "login_required"), ("ITEM_LOCKED", "login_required"), ("ITEM_NOT_FOUND", "unverified")],
)
def test_verify_item_level_error_marks_the_connection_and_keeps_the_token(db_session, code, expected):
    cipher = _make_cipher()
    conn = _linked(db_session, cipher)
    base = _default_handler()

    def handler(path, body):
        if path == "/item/get":
            return _ok({"item": {"institution_id": "ins_11", "products": ["investments"],
                                 "billed_products": ["investments"], "consented_products": [],
                                 "error": {"error_type": "ITEM_ERROR", "error_code": code}}})
        return base(path, body)

    res = verify(db_session, _make_source(FakeTransport(handler)), cipher, conn)

    assert (res.status, res.error_code) == (expected, code)
    db_session.refresh(conn)
    assert (conn.status, conn.last_error_code) == (expected, code)
    assert cipher.decrypt(conn.access_token_enc) == ACCESS_TOKEN


@pytest.mark.parametrize(
    "code, expected",
    [("ITEM_LOGIN_REQUIRED", "login_required"), ("INVALID_ACCESS_TOKEN", "unverified")],
)
def test_verify_api_error_on_accounts_marks_the_connection_and_keeps_the_token(db_session, code, expected):
    cipher = _make_cipher()
    conn = _linked(db_session, cipher)
    base = _default_handler()

    def handler(path, body):
        if path == "/accounts/get":
            return _plaid_error(code, error_type="INVALID_INPUT" if code.startswith("INVALID") else "ITEM_ERROR")
        return base(path, body)

    res = verify(db_session, _make_source(FakeTransport(handler)), cipher, conn)

    assert (res.status, res.error_code) == (expected, code)
    db_session.refresh(conn)
    assert (conn.status, conn.last_error_code) == (expected, code)
    assert cipher.decrypt(conn.access_token_enc) == ACCESS_TOKEN
    assert db_session.query(BrokerConnectionAccount).filter_by(connection_id=conn.id).count() == 0


def test_verify_after_login_required_brings_the_connection_back(db_session):
    cipher = _make_cipher()
    conn = _linked(db_session, cipher, status="login_required")
    conn.last_error_code = "ITEM_LOGIN_REQUIRED"
    db_session.commit()

    res = verify(db_session, _make_source(FakeTransport(_default_handler())), cipher, conn)

    assert res.status == "active"
    db_session.refresh(conn)
    assert (conn.status, conn.last_error_code) == ("active", None)


def test_verify_demotes_an_active_connection_whose_products_no_longer_fit(db_session):
    cipher = _make_cipher()
    conn = _linked(db_session, cipher, status="active")
    src = _make_source(FakeTransport(_default_handler(billed_products=["investments", "transactions"])))

    res = verify(db_session, src, cipher, conn)

    assert res.status == "unverified"
    db_session.refresh(conn)
    assert conn.status == "unverified"


def test_verify_refuses_a_disabled_connection_without_calling_plaid(db_session):
    cipher = _make_cipher()
    conn = _linked(db_session, cipher, status="disabled")
    transport = FakeTransport(_default_handler())

    with pytest.raises(ConnectionDisabled):
        verify(db_session, _make_source(transport), cipher, conn)

    assert transport.calls == []
    db_session.refresh(conn)
    assert conn.status == "disabled"


def test_link_answer_with_an_unreadable_expiration_still_stores_the_link_token(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")

    def handler(path, body):
        return _ok({"link_token": LINK_TOKEN, "hosted_link_url": HOSTED_URL, "expiration": "soon"})

    url = start_link(db_session, _make_source(FakeTransport(handler)), cipher, conn)

    assert url == HOSTED_URL
    db_session.refresh(conn)
    assert cipher.decrypt(conn.link_token_enc) == LINK_TOKEN
    assert conn.link_expires_at is None


# --- The Item must belong to the ledger broker's institution ---


def _item_get_with(institution, base=None):
    base = base or _default_handler()

    def handler(path, body):
        if path == "/item/get":
            return _ok({"item": {"institution_id": institution, "products": ["investments"],
                                 "billed_products": ["investments"], "consented_products": [], "error": None}})
        return base(path, body)

    return handler


@pytest.mark.parametrize(
    "broker, institution, expected_text",
    [
        ("SCHWAB", "ins_120188", "expected=ins_11 actual=ins_120188"),    # the other broker's institution
        ("FIRSTRADE", "ins_11", "expected=ins_120188 actual=ins_11"),
        ("SCHWAB", "ins_999999", "expected=ins_11 actual=ins_999999"),
        ("SCHWAB", None, "expected=ins_11 actual=-"),                     # Plaid names no institution
        ("IB", "ins_11", "expected=- actual=ins_11"),                     # broker without a mapping
    ],
)
def test_verify_refuses_an_item_of_another_institution(db_session, broker, institution, expected_text):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker=broker, environment="sandbox")
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    conn.status = "unverified"
    db_session.commit()

    res = verify(db_session, _make_source(FakeTransport(_item_get_with(institution))), cipher, conn)

    assert res.status == "unverified"
    assert res.automatic is False
    assert any(expected_text in p for p in res.problems)
    db_session.refresh(conn)
    assert (conn.status, conn.automatic) == ("unverified", False)
    assert cipher.decrypt(conn.access_token_enc) == ACCESS_TOKEN
    assert db_session.query(BrokerConnectionAccount).filter_by(connection_id=conn.id).count() == 0


@pytest.mark.parametrize("broker, institution", [("SCHWAB", "ins_11"), ("FIRSTRADE", "ins_120188")])
def test_verify_accepts_the_institution_on_record(db_session, broker, institution):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker=broker, environment="sandbox")
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    conn.status = "unverified"
    db_session.commit()

    res = verify(db_session, _make_source(FakeTransport(_item_get_with(institution))), cipher, conn)

    assert res.status == "active"


def test_an_automatic_production_connection_loses_automatic_when_its_institution_no_longer_fits(db_session):
    cipher = _make_cipher()
    conn = _linked(db_session, cipher, status="active", environment="production")
    conn.automatic = True
    db_session.commit()

    src = _make_source(FakeTransport(_item_get_with("ins_120188")), env="production")
    res = verify(db_session, src, cipher, conn)

    assert res.status == "unverified"
    db_session.refresh(conn)
    assert (conn.status, conn.automatic) == ("unverified", False)
    assert cipher.decrypt(conn.access_token_enc) == ACCESS_TOKEN


# --- A new link is refused while a stored token cannot be read ---


def test_preflight_refuses_when_a_stored_token_cannot_be_read_with_the_key_in_use(db_session):
    old_cipher = _make_cipher()
    _linked(db_session, old_cipher)
    before = db_session.query(BrokerConnection).count()

    with pytest.raises(StoredTokenUnreadable) as excinfo:
        preflight(db_session, _make_cipher(), broker="FIRSTRADE", environment="sandbox")

    assert "connection" in str(excinfo.value)
    assert ACCESS_TOKEN not in str(excinfo.value)
    assert db_session.query(BrokerConnection).count() == before


def test_preflight_goes_on_when_every_stored_token_reads(db_session):
    cipher = _make_cipher()
    _linked(db_session, cipher)
    conn = preflight(db_session, cipher, broker="FIRSTRADE", environment="sandbox")
    assert conn.status == "pending"


# --- One link session, several Items ---

ITEMS = {
    "public-sandbox-test-000a": ("access-sandbox-test-000a", "item-test-000a"),
    "public-sandbox-test-000b": ("access-sandbox-test-000b", "item-test-000b"),
    "public-sandbox-test-000c": ("access-sandbox-test-000c", "item-test-000c"),
}


def _multi_handler(items, *, fail_once=()):
    base = _default_handler(public_tokens=list(items))
    failed: set[str] = set()

    def handler(path, body):
        if path == "/item/public_token/exchange":
            token = body["public_token"]
            if token in fail_once and token not in failed:
                failed.add(token)
                return _plaid_error("INTERNAL_SERVER_ERROR", status=500, error_type="API_ERROR")
            access, item = items[token]
            return _ok({"access_token": access, "item_id": item})
        return base(path, body)

    return handler


def _group(db_session, conn):
    return db_session.query(BrokerConnection).filter_by(link_group=conn.id).order_by(BrokerConnection.id).all()


def test_several_items_are_all_exchanged_and_stored_and_none_is_used(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    transport = FakeTransport(_multi_handler(ITEMS))
    source = _make_source(transport)
    start_link(db_session, source, cipher, conn)

    res = complete_link(db_session, source, cipher, conn)

    assert res.status == "multiple_items"
    assert res.failed_exchanges == ()
    rows = _group(db_session, conn)
    assert [r.status for r in rows] == ["choice_pending"] * 3
    assert rows[0].id == conn.id
    assert {r.environment for r in rows} == {"sandbox"} and {r.broker for r in rows} == {"SCHWAB"}
    assert {(cipher.decrypt(r.access_token_enc), cipher.decrypt(r.item_id_enc)) for r in rows} == set(ITEMS.values())
    assert not any(r.automatic for r in rows)
    exchanged = [c[2]["public_token"] for c in transport.calls if c[0] == "/item/public_token/exchange"]
    assert exchanged == list(ITEMS)
    # what the owner is shown: row number, institution, masks. No token, no source account id.
    assert [c.connection_id for c in res.candidates] == [r.id for r in rows]
    assert all(c.institution_id == "ins_11" and ("1111", "Brokerage", "investment") in c.accounts for c in res.candidates)
    shown = repr(res)
    for access, item in ITEMS.values():
        assert access not in shown and item not in shown
    assert "acct-inv-0001" not in shown
    # nothing is usable before the choice
    with pytest.raises(ChoicePending):
        verify(db_session, source, cipher, rows[1])
    assert db_session.query(BrokerConnectionAccount).count() == 0


def test_choosing_one_item_disables_the_others_and_keeps_their_tokens(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    source = _make_source(FakeTransport(_multi_handler(ITEMS)))
    start_link(db_session, source, cipher, conn)
    complete_link(db_session, source, cipher, conn)
    rows = _group(db_session, conn)

    disabled = choose_connection(db_session, rows[1])
    res = verify(db_session, source, cipher, rows[1])

    assert disabled == [rows[0].id, rows[2].id]
    assert res.status == "active"
    for row in rows:
        db_session.refresh(row)
    assert [r.status for r in rows] == ["disabled", "active", "disabled"]
    assert {cipher.decrypt(r.access_token_enc) for r in rows} == {a for a, _ in ITEMS.values()}
    with pytest.raises(Exception, match="not waiting for a choice"):
        choose_connection(db_session, rows[0])


def test_a_failed_exchange_keeps_the_others_and_a_second_run_stores_only_what_is_missing(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    transport = FakeTransport(_multi_handler(ITEMS, fail_once=("public-sandbox-test-000b",)))
    source = _make_source(transport)
    start_link(db_session, source, cipher, conn)

    first = complete_link(db_session, source, cipher, conn)

    assert first.status == "multiple_items"
    assert first.failed_exchanges == ("INTERNAL_SERVER_ERROR",)
    stored = {cipher.decrypt(r.item_id_enc) for r in _group(db_session, conn)}
    assert stored == {"item-test-000a", "item-test-000c"}

    db_session.refresh(conn)
    second = complete_link(db_session, source, cipher, conn)   # allowed again: still waiting for a choice

    assert second.failed_exchanges == ()
    rows = _group(db_session, conn)
    assert sorted(cipher.decrypt(r.item_id_enc) for r in rows) == ["item-test-000a", "item-test-000b", "item-test-000c"]

    db_session.refresh(conn)
    complete_link(db_session, source, cipher, conn)             # a third run changes nothing
    assert len(_group(db_session, conn)) == 3


def test_when_the_first_exchange_fails_the_first_row_takes_the_next_item(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    two = dict(list(ITEMS.items())[:2])
    source = _make_source(FakeTransport(_multi_handler(two, fail_once=("public-sandbox-test-000a",))))
    start_link(db_session, source, cipher, conn)

    res = complete_link(db_session, source, cipher, conn)

    rows = _group(db_session, conn)
    assert len(rows) == 1 and cipher.decrypt(rows[0].item_id_enc) == "item-test-000b"
    assert res.failed_exchanges == ("INTERNAL_SERVER_ERROR",)


# --- relink with account selection: same Item, same token, accounts re-listed by verify ---

_INV_1 = {"account_id": "acct-inv-0001", "mask": "1111", "name": "Brokerage", "type": "investment", "subtype": "brokerage"}
_INV_2 = {"account_id": "acct-inv-0044", "mask": "4444", "name": "Second Brokerage", "type": "investment", "subtype": "ira"}
_CHK = {"account_id": "acct-chk-0002", "mask": "2222", "name": "Checking", "type": "depository", "subtype": "checking"}


def _verified(db_session, cipher, accounts):
    conn = _linked(db_session, cipher, status="unverified")
    res = verify(db_session, _make_source(FakeTransport(_default_handler(accounts=accounts))), cipher, conn)
    assert res.status == "active"
    return conn


def _accounts(db_session, conn):
    rows = db_session.query(BrokerConnectionAccount).filter_by(connection_id=conn.id).all()
    return {r.source_account_id: r for r in rows}


def test_relink_with_account_selection_asks_for_it_and_sends_no_products(db_session):
    cipher = _make_cipher()
    conn = _verified(db_session, cipher, [_INV_1, _CHK])
    transport = FakeTransport(_default_handler())

    url = start_relink(db_session, _make_source(transport), cipher, conn, select_accounts=True)

    assert url == HOSTED_URL
    (path, _headers, body), = transport.calls
    assert path == "/link/token/create"
    assert body["access_token"] == ACCESS_TOKEN
    assert body["update"] == {"account_selection_enabled": True}
    assert "products" not in body


def test_an_account_added_through_relink_is_stored_disabled_and_no_item_is_created(db_session):
    cipher = _make_cipher()
    conn = _verified(db_session, cipher, [_INV_1, _CHK])
    token_before, item_before = conn.access_token_enc, conn.item_id_enc
    connections_before = db_session.query(BrokerConnection).count()
    transport = FakeTransport(_default_handler(accounts=[_INV_1, _CHK, _INV_2]))
    source = _make_source(transport)

    start_relink(db_session, source, cipher, conn, select_accounts=True)
    res = verify(db_session, source, cipher, conn)

    assert res.status == "active"
    rows = _accounts(db_session, conn)
    assert rows["acct-inv-0001"].enabled is True            # the old account keeps its setting
    assert rows["acct-inv-0044"].enabled is False           # a new investment account waits for the owner
    assert [(n[1], n[3]) for n in res.new_accounts] == [("4444", "investment")]
    assert res.unshared_accounts == ()
    assert (res.accounts_enabled, res.accounts_total) == (1, 3)
    # same Item, same token: nothing was exchanged and no connection was added
    paths = [c[0] for c in transport.calls]
    assert "/item/public_token/exchange" not in paths and "/link/token/get" not in paths
    db_session.refresh(conn)
    assert (conn.access_token_enc, conn.item_id_enc) == (token_before, item_before)
    assert db_session.query(BrokerConnection).count() == connections_before
    # and `complete` is refused, so nothing can be exchanged by mistake afterwards
    with pytest.raises(AlreadyLinked):
        complete_link(db_session, source, cipher, conn)

    acc = set_account_enabled(db_session, conn, "acct-inv-0044", True)   # the owner's own step
    assert acc.enabled is True


def test_an_account_left_unticked_is_disabled_and_keeps_its_history(db_session):
    cipher = _make_cipher()
    conn = _verified(db_session, cipher, [_INV_1, _INV_2, _CHK])
    rows = _accounts(db_session, conn)
    assert rows["acct-inv-0001"].enabled and rows["acct-inv-0044"].enabled   # first listing
    token_before = conn.access_token_enc
    connections_before = db_session.query(BrokerConnection).count()
    transport = FakeTransport(_default_handler(accounts=[_INV_2, _CHK]))      # the first account was left out
    source = _make_source(transport)

    start_relink(db_session, source, cipher, conn, select_accounts=True)
    res = verify(db_session, source, cipher, conn)

    assert res.status == "active"
    rows = _accounts(db_session, conn)
    assert len(rows) == 3                                   # the row is kept
    gone = rows["acct-inv-0001"]
    assert gone.enabled is False and gone.unshared_at is not None
    assert rows["acct-inv-0044"].enabled is True and rows["acct-inv-0044"].unshared_at is None
    assert [(n[1], n[3]) for n in res.unshared_accounts] == [("1111", "investment")]
    assert "/item/public_token/exchange" not in [c[0] for c in transport.calls]
    db_session.refresh(conn)
    assert conn.access_token_enc == token_before
    assert db_session.query(BrokerConnection).count() == connections_before
    # it cannot be switched back on while the source does not share it
    with pytest.raises(BrokerSyncError, match="no longer shared"):
        set_account_enabled(db_session, conn, "acct-inv-0001", True)

    # shared again later: the mark goes, it stays disabled until the owner enables it
    verify(db_session, _make_source(FakeTransport(_default_handler(accounts=[_INV_1, _INV_2, _CHK]))), cipher, conn)
    back = _accounts(db_session, conn)["acct-inv-0001"]
    assert back.unshared_at is None and back.enabled is False
    assert verify(db_session, _make_source(FakeTransport(_default_handler(accounts=[_INV_1, _INV_2, _CHK]))),
                  cipher, conn).new_accounts == ()


def test_relink_is_refused_for_a_disabled_connection(db_session):
    cipher = _make_cipher()
    conn = _linked(db_session, cipher, status="disabled")
    transport = FakeTransport(_default_handler())
    with pytest.raises(ConnectionDisabled):
        start_relink(db_session, _make_source(transport), cipher, conn, select_accounts=True)
    assert transport.calls == []


# --- review round: an unstored Item blocks the choice; one command at a time; accounts; item id


def test_no_item_can_be_chosen_while_another_item_of_the_login_is_not_stored(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    transport = FakeTransport(_multi_handler(ITEMS, fail_once=("public-sandbox-test-000b",)))
    source = _make_source(transport)
    start_link(db_session, source, cipher, conn)

    first = complete_link(db_session, source, cipher, conn)
    assert first.failed_exchanges == ("INTERNAL_SERVER_ERROR",)
    db_session.refresh(conn)
    assert conn.link_unresolved == 1

    # choosing now would end the session and the third Item's token could never be stored
    for row in _group(db_session, conn):
        with pytest.raises(UnexchangedTokens):
            choose_connection(db_session, row)
    assert {r.status for r in _group(db_session, conn)} == {"choice_pending"}

    second = complete_link(db_session, source, cipher, conn)          # the retry stores the missing one
    assert second.failed_exchanges == ()
    db_session.refresh(conn)
    assert conn.link_unresolved == 0 and len(_group(db_session, conn)) == 3
    disabled = choose_connection(db_session, conn)
    assert len(disabled) == 2


def test_the_owner_can_give_up_on_an_item_that_can_no_longer_be_stored(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")

    def handler(path, body):
        if path == "/item/public_token/exchange" and body["public_token"] == "public-sandbox-test-000b":
            return _plaid_error("INVALID_PUBLIC_TOKEN", error_type="INVALID_INPUT")   # expired for good
        return _multi_handler(ITEMS)(path, body)

    source = _make_source(FakeTransport(handler))
    start_link(db_session, source, cipher, conn)
    complete_link(db_session, source, cipher, conn)
    complete_link(db_session, source, cipher, conn)
    db_session.refresh(conn)
    assert conn.link_unresolved == 1
    with pytest.raises(UnexchangedTokens):
        choose_connection(db_session, conn)

    disabled = choose_connection(db_session, conn, abandon_unexchanged=True)

    db_session.refresh(conn)
    assert conn.status == "unverified" and len(disabled) == 1
    assert all(r.access_token_enc for r in _group(db_session, conn))


def test_two_commands_cannot_work_on_one_link_session_at_once(db_session):
    from app.services.broker_sync.locks import connection_sync_lock

    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    transport = FakeTransport(_multi_handler(ITEMS))
    source = _make_source(transport)
    start_link(db_session, source, cipher, conn)
    transport.calls.clear()

    with connection_sync_lock(db_session, conn.id) as held:
        assert held
        with pytest.raises(LinkBusy):
            complete_link(db_session, source, cipher, conn)
    assert transport.calls == []                                   # nothing was read or exchanged
    db_session.refresh(conn)
    assert conn.access_token_enc is None and conn.status == "pending"

    complete_link(db_session, source, cipher, conn)                # works once the other has finished
    with connection_sync_lock(db_session, conn.id):
        with pytest.raises(LinkBusy):
            choose_connection(db_session, conn)
    db_session.refresh(conn)
    assert conn.status == "choice_pending"


def test_complete_reads_the_row_again_under_the_lock(db_session):
    """A token stored by another command since this one loaded the row is never overwritten."""
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    transport = FakeTransport(_default_handler())
    source = _make_source(transport)
    start_link(db_session, source, cipher, conn)
    assert conn.access_token_enc is None and conn.status == "pending"   # this command's picture of the row
    # another command (its own database session) finishes the link in the meantime
    other = sa.orm.sessionmaker(bind=db_session.get_bind())()
    other.execute(
        sa.text("UPDATE broker_connection SET access_token_enc = :t, item_id_enc = :i, status = 'unverified' WHERE id = :id"),
        {"t": cipher.encrypt("access-sandbox-test-other"), "i": cipher.encrypt("item-test-other"), "id": conn.id},
    )
    other.commit()
    other.close()
    assert sa.inspect(conn).attrs.access_token_enc.loaded_value is None   # still the old picture
    transport.calls.clear()

    with pytest.raises(AlreadyLinked):
        complete_link(db_session, source, cipher, conn)

    assert transport.calls == []
    db_session.refresh(conn)
    assert cipher.decrypt(conn.access_token_enc) == "access-sandbox-test-other"


def _without_account_list(base):
    def handler(path, body):
        if path == "/accounts/get":
            return _ok({"request_id": "req-test-0031"})             # no "accounts" at all
        return base(path, body)
    return handler


def test_an_answer_without_an_account_list_changes_nothing(db_session):
    cipher = _make_cipher()
    conn = _verified(db_session, cipher, [_INV_1, _CHK])
    before = {k: (r.enabled, r.unshared_at) for k, r in _accounts(db_session, conn).items()}

    res = verify(db_session, _make_source(FakeTransport(_without_account_list(_default_handler()))), cipher, conn)

    assert (res.status, res.error_code) == ("retry_later", "bad_response")
    db_session.expire_all()
    assert {k: (r.enabled, r.unshared_at) for k, r in _accounts(db_session, conn).items()} == before
    assert conn.status == "active"


def test_accounts_that_show_up_after_an_empty_first_listing_are_not_enabled_by_default(db_session):
    cipher = _make_cipher()
    conn = _linked(db_session, cipher, status="unverified")
    first = verify(db_session, _make_source(FakeTransport(_default_handler(accounts=[]))), cipher, conn)
    assert first.status == "active" and _accounts(db_session, conn) == {}
    assert conn.accounts_listed_at is not None

    second = verify(db_session, _make_source(FakeTransport(_default_handler(accounts=[_INV_1]))), cipher, conn)

    assert second.status == "active"
    assert _accounts(db_session, conn)["acct-inv-0001"].enabled is False
    assert [(n[1], n[3]) for n in second.new_accounts] == [("1111", "investment")]


def test_account_selection_before_the_first_listing_leaves_every_account_disabled(db_session):
    cipher = _make_cipher()
    conn = _linked(db_session, cipher, status="unverified")
    # the first verify never got as far as the accounts
    failed = verify(db_session, _make_source(FakeTransport(_item_get_with("ins_999"))), cipher, conn)
    assert failed.status == "unverified" and conn.accounts_listed_at is None
    source = _make_source(FakeTransport(_default_handler(accounts=[_INV_1, _INV_2])))

    start_relink(db_session, source, cipher, conn, select_accounts=True)
    res = verify(db_session, source, cipher, conn)

    assert res.status == "active" and conn.account_selection_at is not None
    assert [r.enabled for r in _accounts(db_session, conn).values()] == [False, False]
    assert res.accounts_enabled == 0


def test_a_plain_first_listing_still_enables_investment_accounts_only(db_session):
    cipher = _make_cipher()
    conn = _verified(db_session, cipher, [_INV_1, _CHK])
    rows = _accounts(db_session, conn)
    assert (rows["acct-inv-0001"].enabled, rows["acct-chk-0002"].enabled) == (True, False)


def test_preflight_refuses_when_a_stored_item_id_cannot_be_read(db_session):
    cipher = _make_cipher()
    conn = _linked(db_session, cipher)
    conn.item_id_enc = TokenCipher(Fernet.generate_key()).encrypt("item-test-other-key")
    db_session.commit()
    with pytest.raises(StoredTokenUnreadable):
        preflight(db_session, cipher, broker="FIRSTRADE", environment="sandbox")
    assert db_session.query(BrokerConnection).count() == 1


def test_a_link_session_that_was_interrupted_midway_cannot_be_chosen_from(db_session):
    """The first Item is stored, then the command dies before the second token is exchanged."""
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    base = _multi_handler(ITEMS)
    state = {"die": True}

    def handler(path, body):
        if path == "/item/public_token/exchange" and body["public_token"] == "public-sandbox-test-000b" and state["die"]:
            raise RuntimeError("the process was stopped here")
        return base(path, body)

    source = _make_source(FakeTransport(handler))
    start_link(db_session, source, cipher, conn)
    with pytest.raises(RuntimeError):
        complete_link(db_session, source, cipher, conn)
    conn_id = conn.id
    db_session.rollback()

    # a new command, a new database session: one Item is stored, the session is not finished
    fresh = sa.orm.sessionmaker(bind=db_session.get_bind())()
    row = fresh.get(BrokerConnection, conn_id)
    assert row.status == "choice_pending" and row.access_token_enc is not None
    assert row.link_unresolved == 3                         # unresolved from the first commit on
    with pytest.raises(UnexchangedTokens):
        choose_connection(fresh, row)
    assert fresh.get(BrokerConnection, conn_id).status == "choice_pending"

    state["die"] = False
    done = complete_link(fresh, source, cipher, row)        # the whole round, this time to the end
    assert done.failed_exchanges == () and fresh.get(BrokerConnection, conn_id).link_unresolved == 0
    assert len(choose_connection(fresh, row)) == 2
    fresh.close()


def test_a_session_without_a_number_on_record_counts_as_unresolved(db_session):
    cipher = _make_cipher()
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    source = _make_source(FakeTransport(_multi_handler(ITEMS)))
    start_link(db_session, source, cipher, conn)
    complete_link(db_session, source, cipher, conn)
    conn.link_unresolved = None
    db_session.commit()
    with pytest.raises(UnexchangedTokens):
        choose_connection(db_session, conn)
