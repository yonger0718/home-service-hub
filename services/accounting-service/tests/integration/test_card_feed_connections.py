"""Card feed connection lifecycle integration tests (keygen, link, complete, verify, relink).

Every identifier, card name, mask and token here is invented.
"""
from __future__ import annotations

import io
import json
import logging
import stat
import threading
from datetime import date, datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from shared_lib.plaid_link.cipher import TokenCipher, generate_key_file
from sqlalchemy.orm import sessionmaker

from app.cli import card_feed as cli
from app.models import FeedConnection, FeedConnectionAccount, FeedSyncRaw, FeedSyncRun, FeedTransaction, LedgerEntry
from app.services.card_feed.connections import (
    CONSENT_REMINDER_DAYS,
    AccountConfigError,
    AlreadyLinked,
    ConnectionBusy,
    ConnectionDisabled,
    HistoryNotReady,
    LinkSessionExpired,
    MissingToken,
    ProductionItemNotConfirmed,
    complete_link,
    confirm_history,
    consent_reminder_due,
    map_account,
    preflight,
    prune_raw,
    send_consent_reminder,
    set_account_enabled,
    set_automatic,
    start_link,
    start_relink,
    verify,
)
from app.services.card_feed.sync import sync_connection
from tests.card_feed_fakes import (
    ACCESS_TOKEN,
    CLIENT_ID,
    HOSTED_URL,
    ITEM_ID,
    LINK_TOKEN,
    PUBLIC_TOKEN,
    SECRET,
    FakeFeed,
    accounts_get,
    api_error,
    exchanged,
    item_get,
    link_created,
    link_get,
    make_source,
    page,
    plaid_account,
    tx,
)
from tests.helpers import make_account, wait_until_blocked


@pytest.fixture()
def cipher(tmp_path):
    key = tmp_path / "feed.key"
    generate_key_file(str(key))
    return TokenCipher.from_key_file(str(key))


@pytest.fixture(autouse=True)
def _enable_loggers_and_terminal(monkeypatch):
    for name in (
        "app.services.card_feed.connections",
        "app.services.card_feed.sync",
        "shared_lib.plaid_link.client",
    ):
        monkeypatch.setattr(logging.getLogger(name), "disabled", False)
    monkeypatch.setattr(cli, "_is_terminal", lambda _stream: True)


@pytest.fixture()
def run_cli(pg_engine, db_session, cipher):
    def run(*argv, feed=None, env="sandbox", environ=None, use_cipher=True, **kwargs):
        out = io.StringIO()
        feed = feed if feed is not None else FakeFeed()
        code = cli.main(
            list(argv),
            db_factory=sessionmaker(bind=pg_engine, autoflush=False),
            source=make_source(feed, env),
            cipher=cipher if use_cipher else None,
            environ=environ or {},
            out=out,
            **kwargs,
        )
        db_session.expire_all()
        return code, out.getvalue(), feed

    return run


def _log_text(records) -> str:
    parts = []
    for record in records:
        parts.append(record.getMessage())
        parts.append(repr({k: v for k, v in record.__dict__.items() if k not in ("msg", "args")}))
    return "\n".join(parts)


# --- keygen ---

def test_keygen_creates_mode_600_key_file_and_refuses_overwrite(tmp_path):
    key_path = tmp_path / "card-feed-0000.key"
    out = io.StringIO()
    code = cli.main(["keygen"], environ={"CARD_FEED_TOKEN_KEY_FILE": str(key_path)}, out=out)

    assert code == 0
    raw_bytes = key_path.read_bytes()
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
    assert out.getvalue().strip() == f"{key_path} created"
    assert raw_bytes.decode("ascii").strip() not in out.getvalue()
    loaded = TokenCipher.from_key_file(key_path)
    loaded.self_test()

    # Second run must refuse and leave the existing key untouched.
    out2 = io.StringIO()
    code2 = cli.main(["keygen"], environ={"CARD_FEED_TOKEN_KEY_FILE": str(key_path)}, out=out2)
    assert code2 == 2 and "already exists" in out2.getvalue()
    assert key_path.read_bytes() == raw_bytes

    # Missing env variable is refused cleanly.
    out3 = io.StringIO()
    code3 = cli.main(["keygen"], environ={}, out=out3)
    assert code3 == 2 and "CARD_FEED_TOKEN_KEY_FILE" in out3.getvalue()


# --- link ---

def test_link_creates_pending_connection_and_prints_hosted_url_only_to_terminal(
    run_cli, db_session, cipher, pg_engine, monkeypatch
):
    code, text, feed = run_cli("link", "--label", "Vellmoor Card", feed=FakeFeed(link_created()))

    assert code == 0
    assert text.splitlines()[0].startswith(f"database: {pg_engine.url.database} @ ")
    assert HOSTED_URL in text
    assert LINK_TOKEN not in text

    conn = db_session.query(FeedConnection).one()
    assert (conn.label, conn.environment, conn.status, conn.purpose) == (
        "Vellmoor Card", "sandbox", "pending", "credit_card",
    )
    assert conn.link_token_enc is not None and conn.link_token_enc != LINK_TOKEN
    assert cipher.decrypt(conn.link_token_enc) == LINK_TOKEN
    assert conn.link_expires_at is not None
    assert HOSTED_URL not in conn.link_token_enc

    url, body = feed.requests[0]
    assert url == "https://sandbox.plaid.com/link/token/create"
    assert body["products"] == ["transactions"]
    assert body["transactions"] == {"days_requested": 730}
    assert "hosted_link" in body
    assert "optional_products" not in body and "additional_consented_products" not in body

    # Non-terminal stdout is refused before Plaid or DB writes.
    monkeypatch.setattr(cli, "_is_terminal", lambda _stream: False)
    code_pipe, text_pipe, feed_pipe = run_cli("link", "--label", "Blocked Card", feed=FakeFeed())
    assert code_pipe == 2 and "terminal" in text_pipe and feed_pipe.requests == []
    assert db_session.query(FeedConnection).count() == 1


def test_link_refuses_production_without_production_ok_flag(run_cli, db_session, cipher):
    preflight(db_session, cipher, label="Sandbox Card", environment="sandbox")

    code, text, feed = run_cli("link", "--label", "Prod Card", env="production", feed=FakeFeed())
    assert code == 2 and "--production-ok" in text and feed.requests == []
    assert db_session.query(FeedConnection).filter_by(environment="production").count() == 0

    # Defense in depth at the service layer too.
    prod_conn = preflight(db_session, cipher, label="Direct Prod", environment="production")
    with pytest.raises(ProductionItemNotConfirmed):
        start_link(db_session, make_source(FakeFeed(), "production"), cipher, prod_conn, production_ok=False)

    code_ok, text_ok, feed_ok = run_cli(
        "link", "--label", "Prod Card", "--production-ok", env="production", feed=FakeFeed(link_created())
    )
    assert code_ok == 0 and HOSTED_URL in text_ok
    assert "existing connections: total=2 sandbox=1 production=1" in text_ok
    assert [url for url, _ in feed_ok.requests] == ["https://production.plaid.com/link/token/create"]


# --- complete & store-then-verify & no raw/secrets ---

def test_complete_exchanges_stores_encrypted_then_verifies_with_no_raw_or_secrets(
    run_cli, db_session, cipher, caplog
):
    code, _, _ = run_cli("link", "--label", "Vellmoor Card", feed=FakeFeed(link_created()))
    assert code == 0
    conn = db_session.query(FeedConnection).one()

    with caplog.at_level(logging.DEBUG):
        code, text, feed = run_cli(
            "complete", "--connection", str(conn.id),
            feed=FakeFeed(link_get(), exchanged(), item_get(), accounts_get()),
        )

    assert code == 0
    assert [url.split(".com", 1)[1] for url, _ in feed.requests] == [
        "/link/token/get", "/item/public_token/exchange", "/item/get", "/accounts/get",
    ]
    db_session.refresh(conn)
    assert conn.status == "active"
    assert cipher.decrypt(conn.access_token_enc) == ACCESS_TOKEN
    assert cipher.decrypt(conn.item_id_enc) == ITEM_ID
    assert conn.consent_expires_at == datetime(2027, 6, 1, 0, 0, tzinfo=timezone.utc)
    assert conn.consent_checked_at is not None
    assert db_session.query(FeedSyncRaw).count() == 0

    accounts = db_session.query(FeedConnectionAccount).order_by(FeedConnectionAccount.id).all()
    assert [(a.source_account_id, a.mask, a.name, a.type, a.enabled) for a in accounts] == [
        ("acct-0000-card-01", "0001", "Vellmoor Rewards", "credit", False),
        ("acct-0000-chk-02", "0002", "Vellmoor Checking", "depository", False),
    ]
    assert "Vellmoor Rewards (..0001)" in text and "Vellmoor Checking (..0002)" in text
    assert "acct-0000-card-01" not in text and "acct-0000-chk-02" not in text

    logs = _log_text(caplog.records)
    for secret in (
        ACCESS_TOKEN, ITEM_ID, PUBLIC_TOKEN, LINK_TOKEN, HOSTED_URL, CLIENT_ID, SECRET,
        conn.access_token_enc, conn.item_id_enc, conn.link_token_enc,
    ):
        assert secret not in text
        assert secret not in logs


@pytest.mark.parametrize("verify_failure", ["timeout", "extra_product"])
def test_complete_store_then_verify_order_keeps_tokens_when_verify_fails(
    db_session, cipher, pg_engine, verify_failure
):
    conn = preflight(db_session, cipher, label="Vellmoor Card", environment="sandbox")
    start_link(db_session, make_source(FakeFeed(link_created())), cipher, conn)
    observed: dict[str, str] = {}

    def spy_transport(url: str, headers: dict, body_bytes: bytes, timeout: float) -> tuple[int, str]:
        path = "/" + url.split(".com/", 1)[1]
        if path == "/link/token/get":
            status, payload = link_get()
            return status, json.dumps(payload)
        if path == "/item/public_token/exchange":
            status, payload = exchanged()
            return status, json.dumps(payload)
        if path == "/item/get":
            # Read in a separate session to prove the tokens were already committed before /item/get ran.
            probe = sessionmaker(bind=pg_engine)()
            try:
                stored = probe.get(FeedConnection, conn.id)
                observed["status"] = stored.status
                observed["access_token"] = cipher.decrypt(stored.access_token_enc)
                observed["item_id"] = cipher.decrypt(stored.item_id_enc)
            finally:
                probe.close()
            if verify_failure == "timeout":
                raise TimeoutError("timed out")
            status, payload = item_get(products=["transactions", "auth"], billed_products=["transactions"])
            return status, json.dumps(payload)
        raise AssertionError(f"unexpected path: {path}")

    from shared_lib.plaid_link.client import PlaidClient
    from app.services.card_feed.settings import ALLOWED_PATHS
    from app.services.card_feed.source import PlaidCardSource

    source = PlaidCardSource(
        PlaidClient(env="sandbox", client_id=CLIENT_ID, secret=SECRET, transport=spy_transport,
                    allowed_paths=ALLOWED_PATHS)
    )
    res = complete_link(db_session, source, cipher, conn)

    assert observed == {"status": "unverified", "access_token": ACCESS_TOKEN, "item_id": ITEM_ID}
    db_session.refresh(conn)
    assert conn.status == "unverified"
    assert cipher.decrypt(conn.access_token_enc) == ACCESS_TOKEN
    assert cipher.decrypt(conn.item_id_enc) == ITEM_ID
    assert res.status == ("retry_later" if verify_failure == "timeout" else "unverified")
    assert db_session.query(FeedSyncRaw).count() == 0

    # Recovering via verify needs no second exchange.
    recover_feed = FakeFeed(item_get(), accounts_get())
    v_res = verify(db_session, make_source(recover_feed), cipher, conn)
    assert v_res.status == "active"
    assert [url.split(".com", 1)[1] for url, _ in recover_feed.requests] == ["/item/get", "/accounts/get"]


def test_complete_refuses_expired_unknown_missing_and_already_linked_sessions(run_cli, db_session, cipher):
    # Unknown connection id
    code, text, feed = run_cli("complete", "--connection", "999")
    assert code == 2 and "connection 999 not found" in text and feed.requests == []

    # Connection with no link token
    bare = preflight(db_session, cipher, label="Bare Card", environment="sandbox")
    with pytest.raises(MissingToken):
        complete_link(db_session, make_source(FakeFeed()), cipher, bare)

    # Expired link session (no completed sessions returned and link_expires_at in the past)
    past = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    start_link(db_session, make_source(FakeFeed(link_created(expiration=past.isoformat()))), cipher, bare)
    code_exp, text_exp, _ = run_cli(
        "complete", "--connection", str(bare.id),
        feed=FakeFeed(link_get(public_tokens=[])),
        now=past + timedelta(minutes=1),
    )
    assert code_exp == 2 and "expired" in text_exp
    db_session.refresh(bare)
    assert bare.status == "pending" and bare.access_token_enc is None

    with pytest.raises(LinkSessionExpired):
        complete_link(
            db_session, make_source(FakeFeed(link_get(public_tokens=[]))), cipher, bare,
            now=past + timedelta(minutes=1),
        )

    # Unknown / expired link token reported by Plaid
    code_api, text_api, _ = run_cli(
        "complete", "--connection", str(bare.id),
        feed=FakeFeed(api_error("INVALID_LINK_TOKEN", error_type="INVALID_INPUT")),
    )
    assert code_api == 2 and "INVALID_LINK_TOKEN" in text_api and LINK_TOKEN not in text_api

    # Already-linked connection refuses complete with zero Plaid calls
    bare.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    bare.item_id_enc = cipher.encrypt(ITEM_ID)
    bare.status = "active"
    db_session.commit()
    empty_feed = FakeFeed()
    with pytest.raises(AlreadyLinked):
        complete_link(db_session, make_source(empty_feed), cipher, bare)
    assert empty_feed.requests == []


# --- verify ---

@pytest.mark.parametrize(
    "products, billed, expected_snippet",
    [
        (["transactions", "auth"], ["transactions"], "auth"),
        ([], [], "missing required product: transactions"),
        (["transactions"], ["transactions", "identity"], "identity"),
    ],
)
def test_verify_refuses_extra_or_missing_product_and_keeps_token(
    run_cli, db_session, cipher, products, billed, expected_snippet
):
    conn = preflight(db_session, cipher, label="Vellmoor Card", environment="sandbox")
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    conn.item_id_enc = cipher.encrypt(ITEM_ID)
    conn.status = "unverified"
    db_session.commit()

    code, text, feed = run_cli(
        "verify", "--connection", str(conn.id),
        feed=FakeFeed(item_get(products=products, billed_products=billed)),
    )

    assert code == 1 and "unverified" in text and expected_snippet in text
    assert [url.split(".com", 1)[1] for url, _ in feed.requests] == ["/item/get"]
    db_session.refresh(conn)
    assert conn.status == "unverified" and conn.automatic is False
    assert cipher.decrypt(conn.access_token_enc) == ACCESS_TOKEN
    assert db_session.query(FeedConnectionAccount).count() == 0


def test_verify_stores_null_consent_when_api_gives_none_and_prints_names_and_masks_only(
    run_cli, db_session, cipher
):
    conn = preflight(db_session, cipher, label="Vellmoor Card", environment="sandbox")
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    conn.item_id_enc = cipher.encrypt(ITEM_ID)
    conn.status = "unverified"
    db_session.commit()

    code, text, _ = run_cli(
        "verify", "--connection", str(conn.id),
        feed=FakeFeed(
            item_get(consent_expiration_time=None, consented_products=["transactions", "identity", "auth"]),
            accounts_get([plaid_account(account_id="acct-0000-secret-id", mask="0009", name="Vellmoor Gold")]),
        ),
    )

    assert code == 0
    db_session.refresh(conn)
    assert conn.status == "active"
    assert conn.consent_expires_at is None and conn.consent_checked_at is not None
    assert "Vellmoor Gold (..0009)" in text
    assert "acct-0000-secret-id" not in text
    assert ACCESS_TOKEN not in text and ITEM_ID not in text


def test_reverify_disables_enabled_non_credit_account_and_next_sync_imports_nothing(
    run_cli, db_session, cipher, caplog
):
    conn = _verified_connection(
        db_session,
        cipher,
        accounts=[
            plaid_account(account_id="acct-0000-c1", mask="0001", name="Vellmoor One", acc_type="credit"),
            plaid_account(account_id="acct-0000-c2", mask="0002", name="Vellmoor Two", acc_type="credit"),
        ],
    )
    card_one = make_account(db_session, name="Card One", currency="USD", is_credit=True)
    card_two = make_account(db_session, name="Card Two", currency="USD", is_credit=True)
    db_session.commit()
    map_account(db_session, conn, "acct-0000-c1", card_one.id)
    set_account_enabled(db_session, conn, "acct-0000-c1", True)
    map_account(db_session, conn, "acct-0000-c2", card_two.id)
    set_account_enabled(db_session, conn, "acct-0000-c2", True)

    # Re-verify reports acct-0000-c1 as depository instead of credit: it must be disabled and recorded.
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        res = verify(
            db_session,
            make_source(
                FakeFeed(
                    item_get(),
                    accounts_get([
                        plaid_account(
                            account_id="acct-0000-c1",
                            mask="0001",
                            name="Vellmoor One",
                            acc_type="depository",
                            subtype="checking",
                        ),
                        plaid_account(account_id="acct-0000-c2", mask="0002", name="Vellmoor Two", acc_type="credit"),
                    ]),
                )
            ),
            cipher,
            conn,
        )

    assert res.status == "active"
    assert res.accounts_enabled == 1
    assert res.disabled_non_credit_accounts == (("Vellmoor One", "0001"),)

    acc1 = db_session.query(FeedConnectionAccount).filter_by(source_account_id="acct-0000-c1").one()
    acc2 = db_session.query(FeedConnectionAccount).filter_by(source_account_id="acct-0000-c2").one()
    assert acc1.enabled is False and acc1.type == "depository" and acc1.unshared_at is None
    assert acc2.enabled is True and acc2.type == "credit"

    warnings = [r for r in caplog.records if r.getMessage().startswith("card_feed.account_disabled_non_credit")]
    assert len(warnings) == 1
    assert warnings[0].reason == "non_credit_type"
    assert warnings[0].type == "depository"
    assert "acct-0000-c1" not in _log_text(caplog.records)

    # Next sync imports only the remaining enabled credit card and skips the disabled non-credit account.
    sync_res = sync_connection(
        db_session,
        make_source(
            FakeFeed(
                page(
                    [
                        tx("tx-0000-skip", 15, "2026-03-01", account="acct-0000-c1"),
                        tx("tx-0000-keep", 9, "2026-03-02", account="acct-0000-c2"),
                    ],
                    cursor="cursor-0000-1",
                )
            )
        ),
        cipher,
        conn,
    )
    assert (sync_res.result, sync_res.rows_added, sync_res.rows_skipped) == ("ok", 1, 1)
    stored_ids = [r.provider_transaction_id for r in db_session.query(FeedTransaction).all()]
    assert stored_ids == ["tx-0000-keep"]

    # CLI verify also warns when the second enabled card flips to non-credit, leaving no enabled accounts to sync.
    code, text, _ = run_cli(
        "verify",
        "--connection",
        str(conn.id),
        feed=FakeFeed(
            item_get(),
            accounts_get([
                plaid_account(
                    account_id="acct-0000-c1", mask="0001", name="Vellmoor One", acc_type="depository", subtype="checking"
                ),
                plaid_account(
                    account_id="acct-0000-c2", mask="0002", name="Vellmoor Two", acc_type="depository", subtype="checking"
                ),
            ]),
        ),
    )
    assert code == 0
    assert "disabled (no longer a credit account): Vellmoor Two (..0002)" in text
    assert "WARNING: enabled account(s) are no longer credit accounts and were disabled" in text
    assert "acct-0000-c2" not in text

    empty_feed = FakeFeed()
    sync_res2 = sync_connection(db_session, make_source(empty_feed), cipher, conn)
    assert sync_res2.result == "no_enabled_accounts" and empty_feed.requests == []


# --- relink ---

def test_relink_creates_update_mode_url_without_new_item(run_cli, db_session, cipher, monkeypatch):
    conn = preflight(db_session, cipher, label="Vellmoor Card", environment="sandbox")
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    conn.item_id_enc = cipher.encrypt(ITEM_ID)
    conn.status = "login_required"
    db_session.commit()
    token_before, item_before = conn.access_token_enc, conn.item_id_enc

    code, text, feed = run_cli("relink", "--connection", str(conn.id), feed=FakeFeed(link_created()))

    assert code == 0 and HOSTED_URL in text and ACCESS_TOKEN not in text and LINK_TOKEN not in text
    assert db_session.query(FeedConnection).count() == 1
    db_session.refresh(conn)
    assert (conn.access_token_enc, conn.item_id_enc) == (token_before, item_before)
    url, body = feed.requests[0]
    assert url == "https://sandbox.plaid.com/link/token/create"
    assert body["access_token"] == ACCESS_TOKEN
    assert "products" not in body and "transactions" not in body

    # Non-terminal refused before calling Plaid
    monkeypatch.setattr(cli, "_is_terminal", lambda _stream: False)
    code_pipe, _, feed_pipe = run_cli("relink", "--connection", str(conn.id), feed=FakeFeed())
    assert code_pipe == 2 and feed_pipe.requests == []

    # Disabled connection refused
    conn.status = "disabled"
    db_session.commit()
    with pytest.raises(ConnectionDisabled):
        start_relink(db_session, make_source(FakeFeed()), cipher, conn)


# --- failure error hygiene ---

def test_failure_modes_print_error_codes_only_and_never_leak_secrets(run_cli, db_session, cipher, caplog):
    conn = preflight(db_session, cipher, label="Vellmoor Card", environment="sandbox")
    conn.link_token_enc = cipher.encrypt(LINK_TOKEN)
    db_session.commit()

    echo_error = (
        400,
        {
            "error_type": "INVALID_INPUT",
            "error_code": "INVALID_PUBLIC_TOKEN",
            "error_message": f"echo {ACCESS_TOKEN} {PUBLIC_TOKEN} {LINK_TOKEN} {ITEM_ID} {SECRET}",
            "request_id": "rqErr00001",
        },
    )
    with caplog.at_level(logging.DEBUG):
        code, text, _ = run_cli(
            "complete", "--connection", str(conn.id),
            feed=FakeFeed(link_get(), echo_error),
        )

    assert code == 2
    assert "INVALID_PUBLIC_TOKEN" in text and "rqErr00001" in text
    assert db_session.query(FeedSyncRaw).count() == 0
    logs = _log_text(caplog.records)
    for secret in (ACCESS_TOKEN, PUBLIC_TOKEN, LINK_TOKEN, ITEM_ID, SECRET, CLIENT_ID):
        assert secret not in text
        assert secret not in logs


# --- accounts ---

def _verified_connection(db_session, cipher, *, accounts=None, environment="sandbox", label="Vellmoor Card"):
    conn = preflight(db_session, cipher, label=label, environment=environment)
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    conn.item_id_enc = cipher.encrypt(ITEM_ID)
    conn.status = "unverified"
    db_session.commit()
    res = verify(
        db_session,
        make_source(FakeFeed(item_get(), accounts_get(accounts)), environment),
        cipher,
        conn,
    )
    assert res.status == "active"
    return conn


def test_accounts_list_map_enable_disable_and_cursor_reset(run_cli, db_session, cipher):
    conn = _verified_connection(
        db_session,
        cipher,
        accounts=[
            plaid_account(account_id="acct-0000-c1", mask="0001", name="Vellmoor One", acc_type="credit"),
            plaid_account(account_id="acct-0000-c2", mask="0002", name="Vellmoor Two", acc_type="credit"),
            plaid_account(account_id="acct-0000-d1", mask="0003", name="Vellmoor Checking", acc_type="depository"),
        ],
    )
    card_one = make_account(db_session, name="Card One", currency="USD", is_credit=True)
    card_two = make_account(db_session, name="Card Two", currency="USD", is_credit=True)
    db_session.commit()

    code, text, _ = run_cli("accounts", "--connection", str(conn.id))
    assert code == 0
    assert "acct-0000-c1" in text and "Vellmoor One (..0001)" in text and "enabled=no" in text

    # Map and enable in one command
    code, text, _ = run_cli(
        "accounts", "--connection", str(conn.id),
        "--map", f"acct-0000-c1={card_one.id}",
        "--enable", "acct-0000-c1",
    )
    assert code == 0 and "enabled=yes" in text and f"ledger_account={card_one.id}" in text
    acc1 = db_session.query(FeedConnectionAccount).filter_by(source_account_id="acct-0000-c1").one()
    assert acc1.ledger_account_id == card_one.id and acc1.enabled is True

    # Disable keeps mapping
    code, text, _ = run_cli("accounts", "--connection", str(conn.id), "--disable", "acct-0000-c1")
    assert code == 0 and "enabled=no" in text
    db_session.refresh(acc1)
    assert acc1.enabled is False and acc1.ledger_account_id == card_one.id

    # Enabling a second account later resets sync_cursor and confirmed history
    conn.sync_cursor = "cursor-0000-old"
    conn.history_status = "complete"
    conn.history_ready_at = datetime(2026, 3, 1, tzinfo=timezone.utc)
    conn.history_confirmed_at = datetime(2026, 3, 2, tzinfo=timezone.utc)
    db_session.commit()

    code, _, _ = run_cli(
        "accounts", "--connection", str(conn.id),
        "--map", f"acct-0000-c2={card_two.id}",
        "--enable", "acct-0000-c2",
    )
    assert code == 0
    db_session.refresh(conn)
    assert conn.sync_cursor is None and conn.history_status == "partial" and conn.history_confirmed_at is None
    assert db_session.query(LedgerEntry).count() == 0


def test_accounts_refusals_non_credit_unmapped_bad_ledger_and_duplicate_mapping(run_cli, db_session, cipher):
    conn = _verified_connection(
        db_session,
        cipher,
        accounts=[
            plaid_account(account_id="acct-0000-c1", mask="0001", name="Vellmoor One", acc_type="credit"),
            plaid_account(account_id="acct-0000-c2", mask="0002", name="Vellmoor Two", acc_type="credit"),
            plaid_account(account_id="acct-0000-d1", mask="0003", name="Vellmoor Checking", acc_type="depository"),
        ],
    )
    card_one = make_account(db_session, name="Card One", currency="USD", is_credit=True)
    card_two = make_account(db_session, name="Card Two", currency="USD", is_credit=True)
    checking = make_account(db_session, name="Checking One", currency="USD", is_credit=False)
    db_session.commit()

    # Enabling an unmapped credit account is refused
    code, text, _ = run_cli("accounts", "--connection", str(conn.id), "--enable", "acct-0000-c1")
    assert code == 2 and "mapped" in text

    # Mapping to a non-existent ledger account is refused
    code, text, _ = run_cli("accounts", "--connection", str(conn.id), "--map", "acct-0000-c1=999999")
    assert code == 2 and "not found" in text

    # Mapping to a non-credit ledger account is refused
    code, text, _ = run_cli("accounts", "--connection", str(conn.id), "--map", f"acct-0000-c1={checking.id}")
    assert code == 2 and "credit" in text

    # Enabling a non-credit provider account is refused even when mapped to a credit ledger account
    map_account(db_session, conn, "acct-0000-d1", card_two.id)
    code, text, _ = run_cli("accounts", "--connection", str(conn.id), "--enable", "acct-0000-d1")
    assert code == 2 and "only credit accounts" in text
    with pytest.raises(AccountConfigError):
        set_account_enabled(db_session, conn, "acct-0000-d1", True)

    # Mapping a second provider account to the same ledger account is refused (same or other connection)
    map_account(db_session, conn, "acct-0000-c1", card_one.id)
    code, text, _ = run_cli("accounts", "--connection", str(conn.id), "--map", f"acct-0000-c2={card_one.id}")
    assert code == 2 and "already mapped" in text

    other_conn = _verified_connection(
        db_session,
        cipher,
        label="Orrin Card",
        accounts=[plaid_account(account_id="acct-0000-other", mask="0009", name="Orrin One", acc_type="credit")],
    )
    with pytest.raises(AccountConfigError, match="already mapped"):
        map_account(db_session, other_conn, "acct-0000-other", card_one.id)

    # Malformed --map spec is refused
    code, text, _ = run_cli("accounts", "--connection", str(conn.id), "--map", "not-a-mapping")
    assert code == 2 and "SOURCE_ID=LEDGER_ACCOUNT_ID" in text


def test_map_account_serialises_concurrent_mappings_across_connections(pg_engine, db_session, cipher):
    conn1 = _verified_connection(
        db_session,
        cipher,
        label="Vellmoor Card",
        accounts=[plaid_account(account_id="acct-0000-c1", mask="0001", name="Vellmoor One", acc_type="credit")],
    )
    conn2 = _verified_connection(
        db_session,
        cipher,
        label="Orrin Card",
        accounts=[plaid_account(account_id="acct-0000-c2", mask="0002", name="Orrin One", acc_type="credit")],
    )
    card = make_account(db_session, name="Shared Card", currency="USD", is_credit=True)
    db_session.commit()

    factory = sessionmaker(bind=pg_engine, autoflush=False)
    s1, s2 = factory(), factory()
    before_commit = threading.Event()
    allow_commit = threading.Event()
    outcomes: dict[str, object] = {}

    def pause_before_commit(_session):
        if not before_commit.is_set():
            before_commit.set()
            assert allow_commit.wait(timeout=5.0), "timed out waiting to release first map_account"

    sa.event.listen(s1, "before_commit", pause_before_commit)
    t1 = None
    t2 = None
    try:
        # Pin each session to its Postgres backend so we can assert s2 blocks on s1's ledger row lock.
        s1_pid = s1.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
        s2_pid = s2.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
        c1 = s1.get(FeedConnection, conn1.id)
        c2 = s2.get(FeedConnection, conn2.id)

        def run_first():
            try:
                map_account(s1, c1, "acct-0000-c1", card.id)
                outcomes["first"] = "ok"
            except Exception as exc:  # noqa: BLE001
                outcomes["first"] = exc

        def run_second():
            try:
                map_account(s2, c2, "acct-0000-c2", card.id)
                outcomes["second"] = "ok"
            except Exception as exc:  # noqa: BLE001
                outcomes["second"] = exc

        t1 = threading.Thread(target=run_first, daemon=True)
        t2 = threading.Thread(target=run_second, daemon=True)
        t1.start()
        assert before_commit.wait(timeout=5.0), f"first session never reached commit (outcome={outcomes.get('first')!r})"

        t2.start()
        wait_until_blocked(pg_engine, s2_pid, blocker_pid=s1_pid)
        allow_commit.set()

        t1.join(timeout=5.0)
        t2.join(timeout=5.0)
        assert not t1.is_alive() and not t2.is_alive()
    finally:
        allow_commit.set()
        if t1 is not None and t1.is_alive():
            t1.join(timeout=5.0)
        if t2 is not None and t2.is_alive():
            t2.join(timeout=5.0)
        sa.event.remove(s1, "before_commit", pause_before_commit)
        s1.close()
        s2.close()

    assert outcomes["first"] == "ok"
    assert isinstance(outcomes["second"], AccountConfigError)
    assert "already mapped" in str(outcomes["second"])

    db_session.expire_all()
    acc1 = db_session.query(FeedConnectionAccount).filter_by(source_account_id="acct-0000-c1").one()
    acc2 = db_session.query(FeedConnectionAccount).filter_by(source_account_id="acct-0000-c2").one()
    assert acc1.ledger_account_id == card.id
    assert acc2.ledger_account_id is None


class _PausingFeed(FakeFeed):
    """Pause once on the first provider request until `release` is set."""

    def __init__(self, entered: threading.Event, release: threading.Event, *answers) -> None:
        super().__init__(*answers)
        self._entered = entered
        self._release = release

    def __call__(self, url: str, headers: dict, body_bytes: bytes, timeout: float) -> tuple[int, str]:
        if not self._entered.is_set():
            self._entered.set()
            assert self._release.wait(timeout=5.0), "timed out waiting to release paused provider fetch"
        return super().__call__(url, headers, body_bytes, timeout)


def test_verify_and_sync_share_connection_lock_and_block_concurrent_non_credit_import(
    pg_engine, db_session, cipher
):
    conn = _verified_connection(
        db_session,
        cipher,
        accounts=[
            plaid_account(account_id="acct-0000-c1", mask="0001", name="Vellmoor One", acc_type="credit"),
            plaid_account(account_id="acct-0000-c2", mask="0002", name="Vellmoor Two", acc_type="credit"),
        ],
    )
    card_one = make_account(db_session, name="Card One", currency="USD", is_credit=True)
    card_two = make_account(db_session, name="Card Two", currency="USD", is_credit=True)
    db_session.commit()
    map_account(db_session, conn, "acct-0000-c1", card_one.id)
    set_account_enabled(db_session, conn, "acct-0000-c1", True)
    map_account(db_session, conn, "acct-0000-c2", card_two.id)
    set_account_enabled(db_session, conn, "acct-0000-c2", True)

    factory = sessionmaker(bind=pg_engine, autoflush=False)
    s1, s2 = factory(), factory()
    sync_entered, sync_release = threading.Event(), threading.Event()
    verify_entered, verify_release = threading.Event(), threading.Event()
    outcomes: dict[str, object] = {}
    t_sync = None
    t_verify = None
    try:
        # 1) Sync holds the connection lock and pauses during provider fetch: concurrent verify is refused
        #    with ConnectionBusy and does not call the provider or commit before sync finishes.
        c1 = s1.get(FeedConnection, conn.id)
        c2 = s2.get(FeedConnection, conn.id)
        sync_feed = _PausingFeed(
            sync_entered,
            sync_release,
            page([tx("tx-0000-initial", 12, "2026-03-01", account="acct-0000-c2")], cursor="cursor-0000-1"),
        )

        def run_sync():
            try:
                outcomes["sync"] = sync_connection(s1, make_source(sync_feed), cipher, c1)
            except Exception as exc:  # noqa: BLE001
                outcomes["sync"] = exc

        t_sync = threading.Thread(target=run_sync, daemon=True)
        t_sync.start()
        assert sync_entered.wait(timeout=5.0), f"sync never reached provider fetch (outcome={outcomes.get('sync')!r})"

        concurrent_verify_feed = FakeFeed(
            item_get(),
            accounts_get([
                plaid_account(
                    account_id="acct-0000-c1", mask="0001", name="Vellmoor One", acc_type="depository", subtype="checking"
                ),
                plaid_account(account_id="acct-0000-c2", mask="0002", name="Vellmoor Two", acc_type="credit"),
            ]),
        )
        with pytest.raises(ConnectionBusy):
            verify(s2, make_source(concurrent_verify_feed), cipher, c2)
        assert concurrent_verify_feed.requests == []

        s2.expire_all()
        acc1_during = (
            s2.query(FeedConnectionAccount)
            .filter_by(connection_id=conn.id, source_account_id="acct-0000-c1")
            .one()
        )
        assert acc1_during.enabled is True and acc1_during.type == "credit"

        sync_release.set()
        t_sync.join(timeout=5.0)
        assert not t_sync.is_alive()
        assert outcomes["sync"].result == "ok"

        # 2) Verify holds the connection lock and pauses during provider fetch: concurrent sync sees
        #    already_running (zero provider calls); once verify disables acct-0000-c1 as depository and
        #    commits, the next sync imports nothing for the non-credit account.
        s1.expire_all()
        s2.expire_all()
        c1 = s1.get(FeedConnection, conn.id)
        c2 = s2.get(FeedConnection, conn.id)
        verify_feed = _PausingFeed(
            verify_entered,
            verify_release,
            item_get(),
            accounts_get([
                plaid_account(
                    account_id="acct-0000-c1", mask="0001", name="Vellmoor One", acc_type="depository", subtype="checking"
                ),
                plaid_account(account_id="acct-0000-c2", mask="0002", name="Vellmoor Two", acc_type="credit"),
            ]),
        )

        def run_verify():
            try:
                outcomes["verify"] = verify(s1, make_source(verify_feed), cipher, c1)
            except Exception as exc:  # noqa: BLE001
                outcomes["verify"] = exc

        t_verify = threading.Thread(target=run_verify, daemon=True)
        t_verify.start()
        assert verify_entered.wait(timeout=5.0), (
            f"verify never reached provider fetch (outcome={outcomes.get('verify')!r})"
        )

        blocked_sync_feed = FakeFeed()
        busy = sync_connection(s2, make_source(blocked_sync_feed), cipher, c2)
        assert busy.result == "already_running" and blocked_sync_feed.requests == []

        verify_release.set()
        t_verify.join(timeout=5.0)
        assert not t_verify.is_alive()
        assert outcomes["verify"].status == "active"
        assert outcomes["verify"].disabled_non_credit_accounts == (("Vellmoor One", "0001"),)

        after_feed = FakeFeed(
            page(
                [
                    tx("tx-0000-noncredit", 25, "2026-03-02", account="acct-0000-c1"),
                    tx("tx-0000-credit", 18, "2026-03-03", account="acct-0000-c2"),
                ],
                cursor="cursor-0000-2",
            )
        )
        after_res = sync_connection(s2, make_source(after_feed), cipher, c2)
        assert (after_res.result, after_res.rows_added, after_res.rows_skipped) == ("ok", 1, 1)
    finally:
        sync_release.set()
        verify_release.set()
        if t_sync is not None and t_sync.is_alive():
            t_sync.join(timeout=5.0)
        if t_verify is not None and t_verify.is_alive():
            t_verify.join(timeout=5.0)
        s1.close()
        s2.close()

    db_session.expire_all()
    non_credit_rows = (
        db_session.query(FeedTransaction)
        .filter_by(connection_id=conn.id, provider_account_id="acct-0000-c1")
        .all()
    )
    assert non_credit_rows == []
    stored_ids = [
        r.provider_transaction_id
        for r in db_session.query(FeedTransaction).order_by(FeedTransaction.id).all()
    ]
    assert stored_ids == ["tx-0000-initial", "tx-0000-credit"]


def test_sync_rechecks_account_enabled_and_credit_before_writing(pg_engine, db_session, cipher, caplog):
    conn = _verified_connection(
        db_session,
        cipher,
        accounts=[
            plaid_account(account_id="acct-0000-c1", mask="0001", name="Vellmoor One", acc_type="credit"),
            plaid_account(account_id="acct-0000-c2", mask="0002", name="Vellmoor Two", acc_type="credit"),
            plaid_account(account_id="acct-0000-c3", mask="0003", name="Vellmoor Three", acc_type="credit"),
        ],
    )
    card_one = make_account(db_session, name="Card One", currency="USD", is_credit=True)
    card_two = make_account(db_session, name="Card Two", currency="USD", is_credit=True)
    card_three = make_account(db_session, name="Card Three", currency="USD", is_credit=True)
    db_session.commit()
    map_account(db_session, conn, "acct-0000-c1", card_one.id)
    set_account_enabled(db_session, conn, "acct-0000-c1", True)
    map_account(db_session, conn, "acct-0000-c2", card_two.id)
    set_account_enabled(db_session, conn, "acct-0000-c2", True)
    map_account(db_session, conn, "acct-0000-c3", card_three.id)
    set_account_enabled(db_session, conn, "acct-0000-c3", True)

    factory = sessionmaker(bind=pg_engine, autoflush=False)
    s1, s2 = factory(), factory()
    sync_entered, sync_release = threading.Event(), threading.Event()
    outcomes: dict[str, object] = {}
    t_sync = None
    caplog.clear()
    try:
        c1 = s1.get(FeedConnection, conn.id)
        sync_feed = _PausingFeed(
            sync_entered,
            sync_release,
            page(
                [
                    tx("tx-0000-disabled", 30, "2026-03-04", account="acct-0000-c1"),
                    tx("tx-0000-noncredit", 20, "2026-03-05", account="acct-0000-c2"),
                    tx("tx-0000-keep", 14, "2026-03-06", account="acct-0000-c3"),
                ],
                cursor="cursor-0000-1",
            ),
        )

        def run_sync():
            try:
                outcomes["sync"] = sync_connection(s1, make_source(sync_feed), cipher, c1)
            except Exception as exc:  # noqa: BLE001
                outcomes["sync"] = exc

        with caplog.at_level(logging.WARNING):
            t_sync = threading.Thread(target=run_sync, daemon=True)
            t_sync.start()
            assert sync_entered.wait(timeout=5.0), (
                f"sync never reached provider fetch (outcome={outcomes.get('sync')!r})"
            )

            # Out-of-band change while sync is waiting on the provider: c1 disabled & non-credit,
            # c2 non-credit while still enabled.
            acc1 = (
                s2.query(FeedConnectionAccount)
                .filter_by(connection_id=conn.id, source_account_id="acct-0000-c1")
                .one()
            )
            acc2 = (
                s2.query(FeedConnectionAccount)
                .filter_by(connection_id=conn.id, source_account_id="acct-0000-c2")
                .one()
            )
            acc1.type = "depository"
            acc1.enabled = False
            acc2.type = "depository"
            s2.commit()

            sync_release.set()
            t_sync.join(timeout=5.0)
            assert not t_sync.is_alive()
    finally:
        sync_release.set()
        if t_sync is not None and t_sync.is_alive():
            t_sync.join(timeout=5.0)
        s1.close()
        s2.close()

    res = outcomes["sync"]
    assert (res.result, res.rows_added, res.rows_skipped) == ("ok", 1, 2)

    db_session.expire_all()
    non_credit_rows = (
        db_session.query(FeedTransaction)
        .filter(
            FeedTransaction.connection_id == conn.id,
            FeedTransaction.provider_account_id.in_(("acct-0000-c1", "acct-0000-c2")),
        )
        .all()
    )
    assert non_credit_rows == []
    stored_ids = [
        r.provider_transaction_id
        for r in db_session.query(FeedTransaction).order_by(FeedTransaction.id).all()
    ]
    assert stored_ids == ["tx-0000-keep"]

    warnings = [r for r in caplog.records if r.getMessage().startswith("card_feed.sync_account_skipped")]
    assert len(warnings) == 2
    assert {(w.enabled, w.type, w.rows_skipped) for w in warnings} == {
        (False, "depository", 1),
        (True, "depository", 1),
    }
    logs = _log_text(caplog.records)
    assert "acct-0000-c1" not in logs and "acct-0000-c2" not in logs


# --- confirm-history ---

def test_confirm_history_requires_ready_and_sets_complete(run_cli, db_session, cipher):
    conn = _verified_connection(
        db_session,
        cipher,
        accounts=[plaid_account(account_id="acct-0000-c1", mask="0001", name="Vellmoor One", acc_type="credit")],
    )
    card = make_account(db_session, name="Card One", currency="USD", is_credit=True)
    db_session.commit()
    map_account(db_session, conn, "acct-0000-c1", card.id)
    set_account_enabled(db_session, conn, "acct-0000-c1", True)

    # Before any sync: refused
    code, text, _ = run_cli("confirm-history", "--connection", str(conn.id))
    assert code == 2 and "not ready" in text
    db_session.refresh(conn)
    assert conn.history_status == "partial" and conn.history_confirmed_at is None

    # After INITIAL_UPDATE_COMPLETE only: still refused
    run_cli(
        "sync", "--connection", str(conn.id),
        feed=FakeFeed(page([tx("tx-0000-1", 10, "2026-03-01", account="acct-0000-c1")],
                           cursor="cursor-01", status="INITIAL_UPDATE_COMPLETE")),
    )
    with pytest.raises(HistoryNotReady):
        confirm_history(db_session, conn)

    # After HISTORICAL_UPDATE_COMPLETE: confirm succeeds
    run_cli(
        "sync", "--connection", str(conn.id),
        feed=FakeFeed(page([tx("tx-0000-2", 5, "2026-01-15", account="acct-0000-c1")],
                           cursor="cursor-02", status="HISTORICAL_UPDATE_COMPLETE")),
    )
    code, text, _ = run_cli("confirm-history", "--connection", str(conn.id))
    assert code == 0 and "history=complete" in text and "rows=2" in text and "earliest=2026-01-15" in text
    db_session.refresh(conn)
    assert conn.history_status == "complete" and conn.history_confirmed_at is not None


def test_enabling_second_card_clears_history_ready_while_partial_until_fresh_sync(run_cli, db_session, cipher):
    conn = _verified_connection(
        db_session,
        cipher,
        accounts=[
            plaid_account(account_id="acct-0000-c1", mask="0001", name="Vellmoor One", acc_type="credit"),
            plaid_account(account_id="acct-0000-c2", mask="0002", name="Vellmoor Two", acc_type="credit"),
        ],
    )
    card_one = make_account(db_session, name="Card One", currency="USD", is_credit=True)
    card_two = make_account(db_session, name="Card Two", currency="USD", is_credit=True)
    db_session.commit()
    map_account(db_session, conn, "acct-0000-c1", card_one.id)
    set_account_enabled(db_session, conn, "acct-0000-c1", True)

    # First sync reports HISTORICAL_UPDATE_COMPLETE while history_status is still partial.
    code, _, _ = run_cli(
        "sync",
        "--connection",
        str(conn.id),
        feed=FakeFeed(
            page(
                [tx("tx-0000-1", 10, "2026-03-01", account="acct-0000-c1")],
                cursor="cursor-0000-1",
                status="HISTORICAL_UPDATE_COMPLETE",
            )
        ),
    )
    assert code == 0
    db_session.refresh(conn)
    assert conn.history_status == "partial"
    assert conn.sync_cursor == "cursor-0000-1"
    assert conn.history_ready_at is not None
    assert conn.update_status == "HISTORICAL_UPDATE_COMPLETE"

    # Enabling a second card resets the cursor and invalidates stale history-ready markers.
    map_account(db_session, conn, "acct-0000-c2", card_two.id)
    set_account_enabled(db_session, conn, "acct-0000-c2", True)
    db_session.refresh(conn)
    assert conn.sync_cursor is None
    assert conn.history_status == "partial"
    assert conn.history_ready_at is None
    assert conn.update_status is None

    # confirm-history must refuse until a fresh sync reports HISTORICAL_UPDATE_COMPLETE again.
    with pytest.raises(HistoryNotReady):
        confirm_history(db_session, conn)
    code_refuse, text_refuse, _ = run_cli("confirm-history", "--connection", str(conn.id))
    assert code_refuse == 2 and "not ready" in text_refuse

    # A fresh sync that is only INITIAL_UPDATE_COMPLETE is still not enough.
    code_init, _, feed_init = run_cli(
        "sync",
        "--connection",
        str(conn.id),
        feed=FakeFeed(
            page(
                [tx("tx-0000-2", 8, "2026-02-20", account="acct-0000-c2")],
                cursor="cursor-0000-2",
                status="INITIAL_UPDATE_COMPLETE",
            )
        ),
    )
    assert code_init == 0 and feed_init.cursors == [None]
    with pytest.raises(HistoryNotReady):
        confirm_history(db_session, conn)

    # Once a fresh sync reports HISTORICAL_UPDATE_COMPLETE again, confirm-history succeeds.
    code_ready, _, _ = run_cli(
        "sync",
        "--connection",
        str(conn.id),
        feed=FakeFeed(
            page(
                [tx("tx-0000-3", 6, "2026-01-10", account="acct-0000-c2")],
                cursor="cursor-0000-3",
                status="HISTORICAL_UPDATE_COMPLETE",
            )
        ),
    )
    assert code_ready == 0
    code_ok, text_ok, _ = run_cli("confirm-history", "--connection", str(conn.id))
    assert code_ok == 0 and "history=complete" in text_ok
    db_session.refresh(conn)
    assert conn.history_status == "complete" and conn.history_confirmed_at is not None


# --- set-automatic ---

def test_set_automatic_on_off_and_sandbox_refusal(run_cli, db_session, cipher):
    sb = _verified_connection(db_session, cipher, environment="sandbox", label="Sandbox Card")
    code, text, _ = run_cli("set-automatic", "--connection", str(sb.id), "--on")
    assert code == 2 and "sandbox" in text
    db_session.refresh(sb)
    assert sb.automatic is False

    unverified_prod = preflight(db_session, cipher, label="Unverified Prod", environment="production")
    code, text, _ = run_cli("set-automatic", "--connection", str(unverified_prod.id), "--on")
    assert code == 2 and "active" in text

    prod = _verified_connection(db_session, cipher, environment="production", label="Prod Card")
    code, text, _ = run_cli("set-automatic", "--connection", str(prod.id), "--on")
    assert code == 0 and "automatic=yes" in text
    db_session.refresh(prod)
    assert prod.automatic is True

    code, text, _ = run_cli("set-automatic", "--connection", str(prod.id), "--off")
    assert code == 0 and "automatic=no" in text
    db_session.refresh(prod)
    assert prod.automatic is False


# --- prune-raw ---

def test_prune_raw_deletes_only_rows_older_than_n_days_and_touches_no_other_table(run_cli, db_session, cipher):
    conn = _verified_connection(db_session, cipher)
    run = FeedSyncRun(connection_id=conn.id, result="ok")
    db_session.add(run)
    db_session.flush()
    db_session.add(FeedTransaction(
        connection_id=conn.id,
        provider_transaction_id="tx-0000-keep",
        provider_account_id="acct-0000-card-01",
        pending=False,
        provider_pending=False,
        provider_date=datetime(2026, 1, 10, tzinfo=timezone.utc).date(),
        posted_date=datetime(2026, 1, 10, tzinfo=timezone.utc).date(),
        amount=-10,
        currency="USD",
        first_seen_run_id=run.id,
        last_seen_run_id=run.id,
        state="staged",
    ))
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    ages = (120, 91, 89, 10)
    for seq, age in enumerate(ages):
        db_session.add(FeedSyncRaw(
            run_id=run.id,
            seq=seq,
            endpoint="/transactions/sync",
            body="{}",
            sha256="0" * 64,
            created_at=now - timedelta(days=age),
        ))
    db_session.commit()

    # Default 90 days deletes 120d and 91d rows only
    code, text, _ = run_cli("prune-raw", now=now)
    assert code == 0 and "pruned 2 raw row(s) older than 90 day(s)" in text
    remaining = [r.seq for r in db_session.query(FeedSyncRaw).order_by(FeedSyncRaw.seq).all()]
    assert remaining == [2, 3]
    assert db_session.query(FeedSyncRun).count() == 1
    assert db_session.query(FeedTransaction).count() == 1
    assert db_session.query(FeedConnection).count() == 1
    assert db_session.query(FeedConnectionAccount).count() == 2

    # Custom --days 30 deletes the 89d row and keeps the 10d row
    code2, text2, _ = run_cli("prune-raw", "--days", "30", now=now)
    assert code2 == 0 and "pruned 1 raw row(s) older than 30 day(s)" in text2
    assert [r.seq for r in db_session.query(FeedSyncRaw).all()] == [3]

    # Invalid days refused
    code_bad, _, _ = run_cli("prune-raw", "--days", "0", now=now)
    assert code_bad == 2
    assert prune_raw(db_session, days=1, now=now) == 1


# --- consent reminders and status ---

def _consent_warnings(caplog):
    return [r for r in caplog.records if r.getMessage().startswith("card_feed.consent_expiring")]


def test_consent_reminders_fire_once_at_30_7_and_1_days_via_run_scheduled(run_cli, db_session, cipher, caplog):
    assert CONSENT_REMINDER_DAYS == (30, 7, 1)
    conn = _verified_connection(db_session, cipher, environment="production", label="Prod Card")
    expiry = date(2027, 3, 1)
    conn.consent_expires_at = datetime(2027, 3, 1, 0, 0, tzinfo=timezone.utc)
    db_session.commit()

    # Disabled switch sends nothing even on a due day
    with caplog.at_level(logging.INFO):
        code_off, _, _ = run_cli("run-scheduled", env="production", environ={}, today=date(2027, 1, 30))
    assert code_off == 0 and _consent_warnings(caplog) == []
    caplog.clear()

    sent_on: list[tuple[int, int]] = []
    for days_left in range(33, -2, -1):
        caplog.clear()
        with caplog.at_level(logging.INFO):
            code, _, feed = run_cli(
                "run-scheduled",
                env="production",
                environ={"CARD_FEED_SYNC_ENABLED": "1"},
                today=expiry - timedelta(days=days_left),
            )
        assert code == 0 and feed.requests == []  # non-automatic: reminder checked, no sync fetched
        for rec in _consent_warnings(caplog):
            sent_on.append((days_left, rec.threshold))
            assert (rec.connection_id, rec.label, rec.expires_on) == (conn.id, "Prod Card", "2027-03-01")

    assert sent_on == [(30, 30), (7, 7), (1, 1)]


def test_consent_reminder_missed_day_reset_on_changed_date_and_none_when_unknown(db_session, cipher, caplog):
    conn = _verified_connection(db_session, cipher, environment="production", label="Prod Card")
    conn.consent_expires_at = datetime(2027, 3, 1, 0, 0, tzinfo=timezone.utc)
    db_session.commit()

    def check(day: date) -> list[int]:
        caplog.clear()
        with caplog.at_level(logging.INFO):
            send_consent_reminder(db_session, conn, day)
        return [r.threshold for r in _consent_warnings(caplog)]

    assert check(date(2027, 1, 10)) == []     # 50 days left
    assert check(date(2027, 2, 24)) == [7]    # missed 30 and 7 -> 5 days left catches up 7
    assert check(date(2027, 2, 25)) == []     # not repeated; 30 is not sent late
    assert check(date(2027, 2, 28)) == [1]    # 1 day left
    assert check(date(2027, 2, 28)) == []     # second run same day

    # Changed expiry date resets reminders
    conn.consent_expires_at = datetime(2028, 3, 1, 0, 0, tzinfo=timezone.utc)
    db_session.commit()
    assert check(date(2027, 3, 2)) == []
    assert check(date(2028, 1, 31)) == [30]   # 30 days before 2028-03-01 (leap year)

    # Unknown (NULL) expiry never sends a reminder
    conn.consent_expires_at = None
    db_session.commit()
    assert consent_reminder_due(conn, date(2028, 2, 20)) is None
    assert check(date(2028, 2, 20)) == []


def test_status_shows_consent_expiry_or_unknown_automatic_history_and_enabled_accounts(
    run_cli, db_session, cipher
):
    conn = preflight(db_session, cipher, label="Prod Card", environment="production")
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    conn.item_id_enc = cipher.encrypt(ITEM_ID)
    conn.status = "unverified"
    db_session.commit()
    verify(
        db_session,
        make_source(
            FakeFeed(
                item_get(consent_expiration_time=None),
                accounts_get([
                    plaid_account(account_id="acct-0000-c1", mask="0001", name="Vellmoor One", acc_type="credit"),
                    plaid_account(account_id="acct-0000-d1", mask="0002", name="Vellmoor Checking", acc_type="depository"),
                ]),
            ),
            "production",
        ),
        cipher,
        conn,
    )

    code, text, _ = run_cli("status")
    assert code == 0
    assert "consent_expires=未知" in text
    assert "automatic=no history=partial" in text
    assert "enabled_accounts: -" in text

    # Set consent expiry, map & enable credit account, confirm history, turn automatic on
    card = make_account(db_session, name="Card One", currency="USD", is_credit=True)
    db_session.commit()
    map_account(db_session, conn, "acct-0000-c1", card.id)
    set_account_enabled(db_session, conn, "acct-0000-c1", True)
    conn.consent_expires_at = datetime(2027, 6, 1, 0, 0, tzinfo=timezone.utc)
    conn.history_ready_at = datetime(2026, 3, 1, 0, 0, tzinfo=timezone.utc)
    db_session.commit()
    confirm_history(db_session, conn)
    set_automatic(db_session, conn, True)

    code2, text2, _ = run_cli("status")
    assert code2 == 0
    assert "consent_expires=2027-06-01" in text2
    assert "automatic=yes history=complete" in text2
    assert "enabled_accounts: Vellmoor One (..0001)" in text2
    assert "acct-0000-c1" not in text2 and ACCESS_TOKEN not in text2 and ITEM_ID not in text2


