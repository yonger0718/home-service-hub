"""Card feed connection lifecycle integration tests (keygen, link, complete, verify, relink).

Every identifier, card name, mask and token here is invented.
"""
from __future__ import annotations

import io
import json
import logging
import stat
from datetime import datetime, timedelta, timezone

import pytest
from shared_lib.plaid_link.cipher import TokenCipher, generate_key_file
from sqlalchemy.orm import sessionmaker

from app.cli import card_feed as cli
from app.models import FeedConnection, FeedConnectionAccount, FeedSyncRaw
from app.services.card_feed.connections import (
    AlreadyLinked,
    ConnectionDisabled,
    LinkSessionExpired,
    MissingToken,
    ProductionItemNotConfirmed,
    complete_link,
    preflight,
    start_link,
    start_relink,
    verify,
)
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
    plaid_account,
)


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
