"""Unit tests for the broker_sync CLI commands, key guards, URL handling, and log hygiene."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import pytest
from cryptography.fernet import Fernet
from sqlalchemy.orm import sessionmaker

from shared_lib.plaid_link.cipher import TokenCipher, generate_key_file
from shared_lib.plaid_link.client import PlaidClient

from app.cli.broker_sync import LOGIN_REMINDER, main
from app.cli.broker_sync import _stdout_is_terminal as _real_terminal_check  # before the fixture replaces it
from app.models.broker_sync import BrokerConnection, BrokerConnectionAccount
from app.services.broker_sync.connections import preflight
from app.services.broker_sync.plaid_source import PlaidSource

LINK_TOKEN = "link-sandbox-test-0001"
PUBLIC_TOKEN = "public-sandbox-test-0001"
ACCESS_TOKEN = "access-sandbox-test-0001"
ITEM_ID = "item-test-0001"
HOSTED_URL = "https://hosted.plaid.com/link/test-session-cli-0001"

@pytest.fixture(autouse=True)
def _stdout_is_a_terminal(monkeypatch):
    """`link` and `relink` print the login address only to a terminal; the tests stand in for one."""
    monkeypatch.setattr("app.cli.broker_sync._stdout_is_terminal", lambda: True)



class RecordingTransport:
    def __init__(self, *, fail_path: str | None = None):
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail_path = fail_path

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
        if self.fail_path == path:
            return 400, json.dumps(
                {
                    "error_type": "INVALID_INPUT",
                    "error_code": "INVALID_PRODUCT",
                    "error_message": f"secret echo {ACCESS_TOKEN}",
                    "request_id": "req-err-0001",
                }
            )
        if path == "/link/token/create":
            return 200, json.dumps(
                {
                    "link_token": LINK_TOKEN,
                    "hosted_link_url": HOSTED_URL,
                    "expiration": "2026-12-22T12:00:00Z",
                    "request_id": "req-1",
                }
            )
        if path == "/link/token/get":
            return 200, json.dumps(
                {
                    "link_sessions": [
                        {
                            "finished_at": "2026-12-22T11:05:00Z",
                            "results": {
                                "item_add_results": [{"public_token": PUBLIC_TOKEN}]
                            },
                        }
                    ],
                    "request_id": "req-2",
                }
            )
        if path == "/item/public_token/exchange":
            return 200, json.dumps(
                {
                    "access_token": ACCESS_TOKEN,
                    "item_id": ITEM_ID,
                    "request_id": "req-3",
                }
            )
        if path == "/item/get":
            return 200, json.dumps(
                {
                    "item": {
                        "item_id": ITEM_ID,
                        "institution_id": "ins_11",
                        "products": ["investments"],
                        "billed_products": ["investments"],
                        "consented_products": ["investments", "identity"],
                        "error": None,
                    },
                    "request_id": "req-4",
                }
            )
        if path == "/accounts/get":
            return 200, json.dumps(
                {
                    "accounts": [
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
                    ],
                    "request_id": "req-5",
                }
            )
        raise AssertionError(f"unexpected path: {path}")


def _session_factory(db_session):
    return sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())


def _make_source(transport: RecordingTransport, *, env: str = "sandbox") -> PlaidSource:
    return PlaidSource(
        PlaidClient(
            env=env,
            client_id="client-id-test-0001",
            secret="secret-test-0001",
            transport=transport,
        )
    )


def test_cli_link_complete_verify_status_accounts_and_log_hygiene(
    db_session, capsys, caplog
):
    cipher = TokenCipher(Fernet.generate_key())
    transport = RecordingTransport()
    source = _make_source(transport)
    factory = _session_factory(db_session)

    with caplog.at_level(logging.DEBUG):
        rc = main(
            ["link", "--broker", "SCHWAB"],
            db_factory=factory,
            source=source,
            cipher=cipher,
        )
        assert rc == 0
        out = capsys.readouterr().out
        assert HOSTED_URL in out
        assert LOGIN_REMINDER in out
        assert LINK_TOKEN not in out

        conn = db_session.query(BrokerConnection).one()
        # Hosted URL must not be stored in clear text in the DB
        for col in (conn.link_token_enc, conn.access_token_enc, conn.item_id_enc):
            assert col is None or HOSTED_URL not in col

        rc = main(
            ["complete", "--connection", str(conn.id)],
            db_factory=factory,
            source=source,
            cipher=cipher,
        )
        assert rc == 0
        capsys.readouterr()

        rc = main(
            ["verify", "--connection", str(conn.id)],
            db_factory=factory,
            source=source,
            cipher=cipher,
        )
        assert rc == 0
        capsys.readouterr()

        rc = main(
            ["relink", "--connection", str(conn.id)],
            db_factory=factory,
            source=source,
            cipher=cipher,
        )
        assert rc == 0
        relink_out = capsys.readouterr().out
        assert HOSTED_URL in relink_out

    # Logs at DEBUG must not contain any token, item id, or hosted link URL
    all_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    for forbidden in (ACCESS_TOKEN, PUBLIC_TOKEN, LINK_TOKEN, ITEM_ID, HOSTED_URL):
        assert forbidden not in all_logs

    # status output shows environment and hides tokens, ciphertext, and item id
    db_session.expire_all()
    conn = db_session.query(BrokerConnection).one()
    rc = main(["status"], db_factory=factory)
    assert rc == 0
    status_out = capsys.readouterr().out
    assert "environment=sandbox" in status_out
    assert "accounts=1/2" in status_out
    for secret in (
        ACCESS_TOKEN,
        PUBLIC_TOKEN,
        LINK_TOKEN,
        ITEM_ID,
        conn.access_token_enc,
        conn.item_id_enc,
        conn.link_token_enc,
    ):
        assert secret and secret not in status_out

    # accounts list and toggle
    rc = main(["accounts", "--connection", str(conn.id)], db_factory=factory)
    assert rc == 0
    accounts_out = capsys.readouterr().out
    assert "mask=1111" in accounts_out
    assert "acct-inv-0001" not in accounts_out  # the source's account id is never printed
    inv_row = db_session.query(BrokerConnectionAccount).filter_by(source_account_id="acct-inv-0001").one()

    rc = main(
        ["accounts", "--connection", str(conn.id), "--disable", str(inv_row.id)],
        db_factory=factory,
    )
    assert rc == 0
    assert "enabled=False" in capsys.readouterr().out


def test_cli_production_link_prints_counts_and_requires_flag(db_session, capsys):
    cipher = TokenCipher(Fernet.generate_key())
    preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")

    transport = RecordingTransport()
    source = _make_source(transport, env="production")
    factory = _session_factory(db_session)

    rc = main(
        ["link", "--broker", "SCHWAB"],
        db_factory=factory,
        source=source,
        cipher=cipher,
    )
    assert rc == 2
    assert transport.calls == []
    captured = capsys.readouterr()
    assert "--new-production-item" in captured.err
    # refused before the preflight: no pending production row is left behind
    assert db_session.query(BrokerConnection).filter_by(environment="production").count() == 0

    rc = main(
        ["link", "--broker", "SCHWAB", "--new-production-item"],
        db_factory=factory,
        source=source,
        cipher=cipher,
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "total=1" in out
    assert "sandbox=1" in out
    assert "production=0" in out
    assert HOSTED_URL in out
    assert LOGIN_REMINDER in out


def test_cli_plaid_error_exits_2_with_code(db_session, capsys):
    cipher = TokenCipher(Fernet.generate_key())
    transport = RecordingTransport(fail_path="/link/token/create")
    source = _make_source(transport)
    factory = _session_factory(db_session)

    rc = main(
        ["link", "--broker", "SCHWAB"],
        db_factory=factory,
        source=source,
        cipher=cipher,
    )
    assert rc == 2
    err = capsys.readouterr().err
    assert "error: /link/token/create INVALID_INPUT INVALID_PRODUCT (request_id req-err-0001)" in err
    assert ACCESS_TOKEN not in err


@pytest.mark.parametrize("command", ["link", "complete", "verify", "relink"])
@pytest.mark.parametrize("problem", ["missing_key", "bad_permissions", "wrong_key"])
def test_key_problems_stop_before_plaid_is_called(
    db_session, tmp_path, monkeypatch, capsys, command, problem
):
    good_key_path = generate_key_file(tmp_path / "good.key")
    good_cipher = TokenCipher.from_key_file(good_key_path)

    conn = preflight(db_session, good_cipher, broker="SCHWAB", environment="sandbox")
    orig_link_enc = good_cipher.encrypt(LINK_TOKEN)
    orig_access_enc = good_cipher.encrypt(ACCESS_TOKEN)
    orig_item_enc = good_cipher.encrypt(ITEM_ID)
    conn.link_token_enc = orig_link_enc
    conn.access_token_enc = orig_access_enc
    conn.item_id_enc = orig_item_enc
    conn.status = "unverified"
    db_session.commit()

    if problem == "missing_key":
        monkeypatch.setenv("BROKER_TOKEN_KEY_FILE", str(tmp_path / "does_not_exist.key"))
    elif problem == "bad_permissions":
        open_key = tmp_path / "open.key"
        open_key.write_bytes(Fernet.generate_key())
        os.chmod(open_key, 0o644)
        monkeypatch.setenv("BROKER_TOKEN_KEY_FILE", str(open_key))
    elif problem == "wrong_key":
        if command == "link":
            # For link there is no stored token yet; an invalid key file stops before Plaid.
            bad_key = tmp_path / "corrupt.key"
            bad_key.write_bytes(b"not-a-valid-fernet-key\n")
            os.chmod(bad_key, 0o600)
            monkeypatch.setenv("BROKER_TOKEN_KEY_FILE", str(bad_key))
        else:
            other_key = generate_key_file(tmp_path / "other.key")
            monkeypatch.setenv("BROKER_TOKEN_KEY_FILE", str(other_key))

    transport = RecordingTransport()
    source = _make_source(transport)
    factory = _session_factory(db_session)

    argv = (
        ["link", "--broker", "SCHWAB"]
        if command == "link"
        else [command, "--connection", str(conn.id)]
    )
    rc = main(argv, db_factory=factory, source=source)

    assert rc == 2
    assert transport.calls == []
    err = capsys.readouterr().err
    assert "error:" in err

    # Stored ciphertext must remain byte-for-byte unchanged
    db_session.expire_all()
    reloaded = db_session.query(BrokerConnection).filter_by(id=conn.id).one()
    assert reloaded.link_token_enc == orig_link_enc
    assert reloaded.access_token_enc == orig_access_enc
    assert reloaded.item_id_enc == orig_item_enc


# --- added with the institution check, the stored-token check and the several-Items flow ---


class _ScriptedTransport:
    """Answers from a path -> callable table; records every call."""

    def __init__(self, table):
        self.table = table
        self.calls = []

    def __call__(self, url, headers, body_bytes, timeout):
        path = "/" + url.split(".com/", 1)[1]
        body = json.loads(body_bytes.decode("utf-8"))
        self.calls.append((path, body))
        return 200, json.dumps({"request_id": "req-test-0002", **self.table[path](body)})


def _item(institution):
    return lambda body: {"item": {"institution_id": institution, "products": ["investments"],
                                  "billed_products": ["investments"], "consented_products": [], "error": None}}


_ONE_ACCOUNT = lambda body: {"accounts": [{"account_id": "acct-inv-0009", "mask": "9911", "name": "Brokerage",
                                            "type": "investment", "subtype": "brokerage"}]}


def test_cli_verify_prints_expected_and_actual_institution(db_session, capsys):
    cipher = TokenCipher(Fernet.generate_key())
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    conn.status = "unverified"
    db_session.commit()
    transport = _ScriptedTransport({"/item/get": _item("ins_120188"), "/accounts/get": _ONE_ACCOUNT})

    rc = main(["verify", "--connection", str(conn.id)], db_factory=_session_factory(db_session),
              source=_make_source(transport), cipher=cipher)

    out = capsys.readouterr().out
    assert rc == 1
    assert "unverified" in out and "stored token kept" in out
    assert "expected=ins_11 actual=ins_120188" in out


def test_cli_link_stops_before_plaid_when_a_stored_token_cannot_be_read(db_session, capsys):
    old_cipher = TokenCipher(Fernet.generate_key())
    conn = preflight(db_session, old_cipher, broker="SCHWAB", environment="sandbox")
    conn.access_token_enc = old_cipher.encrypt(ACCESS_TOKEN)
    conn.status = "active"
    db_session.commit()
    transport = RecordingTransport()

    rc = main(["link", "--broker", "FIRSTRADE"], db_factory=_session_factory(db_session),
              source=_make_source(transport), cipher=TokenCipher(Fernet.generate_key()))

    captured = capsys.readouterr()
    assert rc == 2
    assert transport.calls == []
    assert f"connection {conn.id}" in captured.err
    assert db_session.query(BrokerConnection).count() == 1


def test_cli_link_reminds_to_log_in_once(db_session, capsys):
    cipher = TokenCipher(Fernet.generate_key())
    rc = main(["link", "--broker", "SCHWAB"], db_factory=_session_factory(db_session),
              source=_make_source(RecordingTransport()), cipher=cipher)
    assert rc == 0
    out = capsys.readouterr().out
    assert "ONE time" in out
    assert "right after the login" in out and "30 minutes" in out


def test_cli_refused_exchange_says_not_to_link_again(db_session, capsys):
    cipher = TokenCipher(Fernet.generate_key())
    factory = _session_factory(db_session)
    assert main(["link", "--broker", "SCHWAB"], db_factory=factory,
                source=_make_source(RecordingTransport()), cipher=cipher) == 0
    conn = db_session.query(BrokerConnection).one()
    capsys.readouterr()

    rc = main(["complete", "--connection", str(conn.id)], db_factory=factory,
              source=_make_source(RecordingTransport(fail_path="/item/public_token/exchange")), cipher=cipher)

    err = capsys.readouterr().err
    assert rc == 2
    assert "INVALID_PRODUCT" in err                      # the code Plaid gave is shown as it is
    assert "do not start a new link" in err
    db_session.expire_all()
    assert db_session.query(BrokerConnection).one().access_token_enc is None


def test_cli_several_items_are_listed_then_one_is_chosen(db_session, capsys):
    cipher = TokenCipher(Fernet.generate_key())
    items = {"public-sandbox-test-00x1": ("access-sandbox-test-00x1", "item-test-00x1"),
             "public-sandbox-test-00x2": ("access-sandbox-test-00x2", "item-test-00x2")}
    transport = _ScriptedTransport({
        "/link/token/create": lambda b: {"link_token": LINK_TOKEN, "hosted_link_url": HOSTED_URL,
                                         "expiration": "2026-12-22T12:00:00Z"},
        "/link/token/get": lambda b: {"link_sessions": [{"results": {"item_add_results": [
            {"public_token": t} for t in items]}}]},
        "/item/public_token/exchange": lambda b: dict(zip(("access_token", "item_id"), items[b["public_token"]])),
        "/item/get": _item("ins_11"),
        "/accounts/get": _ONE_ACCOUNT,
    })
    source = _make_source(transport)
    factory = _session_factory(db_session)
    assert main(["link", "--broker", "SCHWAB"], db_factory=factory, source=source, cipher=cipher) == 0
    conn = db_session.query(BrokerConnection).one()
    capsys.readouterr()

    rc = main(["complete", "--connection", str(conn.id)], db_factory=factory, source=source, cipher=cipher)

    captured = capsys.readouterr()
    assert rc == 1
    assert "more than one Item" in captured.out
    assert "ONE time" in captured.out
    assert captured.out.count("institution=ins_11") == 2 and "mask=9911" in captured.out
    for secret in ("access-sandbox-test-00x1", "access-sandbox-test-00x2", "item-test-00x1", "item-test-00x2",
                   "public-sandbox-test-00x1", "public-sandbox-test-00x2", "acct-inv-0009", LINK_TOKEN):
        assert secret not in captured.out + captured.err
    db_session.expire_all()
    rows = db_session.query(BrokerConnection).order_by(BrokerConnection.id).all()
    assert [r.status for r in rows] == ["choice_pending", "choice_pending"]

    # verify is refused until a choice is made
    assert main(["verify", "--connection", str(rows[0].id)], db_factory=factory, source=source, cipher=cipher) == 2
    assert "choose" in capsys.readouterr().err

    rc = main(["choose", "--connection", str(rows[1].id)], db_factory=factory, source=source, cipher=cipher)

    out = capsys.readouterr().out
    assert rc == 0
    assert f"disabled: {rows[0].id}" in out and "status=active" in out
    db_session.expire_all()
    rows = db_session.query(BrokerConnection).order_by(BrokerConnection.id).all()
    assert [r.status for r in rows] == ["disabled", "active"]
    assert cipher.decrypt(rows[0].access_token_enc) == "access-sandbox-test-00x1"


def test_cli_database_error_prints_no_statement_values(db_session, capsys, monkeypatch):
    from sqlalchemy.exc import IntegrityError

    cipher = TokenCipher(Fernet.generate_key())

    def boom(*args, **kwargs):
        raise IntegrityError("INSERT INTO t VALUES (%s)", {"amount": "9876.54", "symbol": "ZZZT"}, Exception("x"))

    monkeypatch.setattr("app.cli.broker_sync.list_connections", boom)

    rc = main(["status"], db_factory=_session_factory(db_session), cipher=cipher)

    captured = capsys.readouterr()
    assert rc == 2
    assert "database error (IntegrityError" in captured.err
    assert "9876.54" not in captured.err and "ZZZT" not in captured.err and "INSERT" not in captured.err


def test_cli_relink_select_accounts_reminds_to_keep_old_accounts_then_verify_lists_changes(db_session, capsys):
    cipher = TokenCipher(Fernet.generate_key())
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    conn.status = "active"
    db_session.add(BrokerConnectionAccount(connection_id=conn.id, source_account_id="acct-inv-0009", mask="9911",
                                           name="Brokerage", type="investment", subtype="brokerage", enabled=True))
    db_session.add(BrokerConnectionAccount(connection_id=conn.id, source_account_id="acct-inv-0008", mask="8822",
                                           name="Old Brokerage", type="investment", subtype="brokerage", enabled=True))
    db_session.commit()
    stored = conn.access_token_enc
    two = lambda body: {"accounts": [
        {"account_id": "acct-inv-0009", "mask": "9911", "name": "Brokerage", "type": "investment", "subtype": "brokerage"},
        {"account_id": "acct-inv-0077", "mask": "7733", "name": "New Brokerage", "type": "investment", "subtype": "ira"}]}
    transport = _ScriptedTransport({
        "/link/token/create": lambda b: {"link_token": LINK_TOKEN, "hosted_link_url": HOSTED_URL,
                                         "expiration": "2026-12-22T12:00:00Z"},
        "/item/get": _item("ins_11"), "/accounts/get": two})
    source = _make_source(transport)
    factory = _session_factory(db_session)

    rc = main(["relink", "--connection", str(conn.id), "--select-accounts"], db_factory=factory, source=source, cipher=cipher)

    out = capsys.readouterr().out
    assert rc == 0
    assert HOSTED_URL in out
    assert "keep EVERY account that is already shared ticked" in out and "stops being shared" in out
    assert "do not run complete" in out
    # the enabled accounts are named before the address: the selection screen starts with nothing ticked
    assert "starts with NOTHING ticked" in out
    listing, address = out.index("[ ] Brokerage  ending 9911"), out.index(HOSTED_URL)
    assert listing < address and out.index("[ ] Old Brokerage  ending 8822") < address
    assert "acct-inv-0009" not in out and "acct-inv-0008" not in out
    assert transport.calls[0][1]["update"] == {"account_selection_enabled": True}
    assert "products" not in transport.calls[0][1]

    rc = main(["verify", "--connection", str(conn.id)], db_factory=factory, source=source, cipher=cipher)

    out = capsys.readouterr().out
    assert rc == 0
    assert "mask=7733" in out and "stored DISABLED" in out and "--enable" in out
    assert "mask=8822" in out and "no longer shared" in out and "history is kept" in out
    assert "acct-inv-0077" not in out and "acct-inv-0008" not in out
    # it was enabled until now: said loudly, with what to do
    assert "WARNING: 1 account(s) that were ENABLED are no longer shared" in out
    assert "!! account" in out and "Old Brokerage  ending 8822" in out and "NOT fetched any more" in out
    assert [c[0] for c in transport.calls] == ["/link/token/create", "/item/get", "/accounts/get"]
    db_session.expire_all()
    assert db_session.query(BrokerConnection).count() == 1
    assert db_session.query(BrokerConnection).one().access_token_enc == stored

    rc = main(["accounts", "--connection", str(conn.id)], db_factory=factory)
    assert "NO LONGER SHARED" in capsys.readouterr().out


def test_cli_relink_lists_only_enabled_accounts_and_verify_stays_quiet_about_disabled_ones(db_session, capsys):
    cipher = TokenCipher(Fernet.generate_key())
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    conn.status = "active"
    db_session.add(BrokerConnectionAccount(connection_id=conn.id, source_account_id="acct-inv-0009", mask="9911",
                                           name="Brokerage", type="investment", subtype="brokerage", enabled=True))
    db_session.add(BrokerConnectionAccount(connection_id=conn.id, source_account_id="acct-bank-0005", mask="5544",
                                           name="Cash Account", type="depository", subtype="checking", enabled=False))
    db_session.commit()
    one = lambda body: {"accounts": [
        {"account_id": "acct-inv-0009", "mask": "9911", "name": "Brokerage", "type": "investment", "subtype": "brokerage"}]}
    transport = _ScriptedTransport({
        "/link/token/create": lambda b: {"link_token": LINK_TOKEN, "hosted_link_url": HOSTED_URL,
                                         "expiration": "2026-12-22T12:00:00Z"},
        "/item/get": _item("ins_11"), "/accounts/get": one})
    source = _make_source(transport)
    factory = _session_factory(db_session)

    assert main(["relink", "--connection", str(conn.id), "--select-accounts"], db_factory=factory, source=source, cipher=cipher) == 0
    out = capsys.readouterr().out
    assert "[ ] Brokerage  ending 9911" in out and "Cash Account" not in out      # a disabled account is not listed

    assert main(["relink", "--connection", str(conn.id)], db_factory=factory, source=source, cipher=cipher) == 0
    assert "NOTHING ticked" not in capsys.readouterr().out                         # no selection screen, no list

    assert main(["verify", "--connection", str(conn.id)], db_factory=factory, source=source, cipher=cipher) == 0
    out = capsys.readouterr().out
    assert "mask=5544" in out and "no longer shared" in out                        # noted,
    assert "WARNING" not in out and "!!" not in out                                # but it was not enabled: no alarm


# --- review round: the login address goes to a terminal only


def test_cli_link_refuses_when_its_output_is_not_a_terminal(db_session, capsys, monkeypatch):
    monkeypatch.setattr("app.cli.broker_sync._stdout_is_terminal", lambda: False)
    transport = RecordingTransport()
    cipher = TokenCipher(Fernet.generate_key())

    rc = main(["link", "--broker", "SCHWAB"], db_factory=_session_factory(db_session),
              source=_make_source(transport), cipher=cipher)

    captured = capsys.readouterr()
    assert rc == 2 and "terminal only" in captured.err
    assert "https://" not in captured.out + captured.err
    assert transport.calls == []                                   # no link was created for nothing
    assert db_session.query(BrokerConnection).count() == 0


def test_cli_relink_refuses_when_its_output_is_not_a_terminal(db_session, capsys, monkeypatch):
    cipher = TokenCipher(Fernet.generate_key())
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="sandbox")
    conn.access_token_enc = cipher.encrypt("access-sandbox-test-0001")
    conn.status = "active"
    db_session.commit()
    monkeypatch.setattr("app.cli.broker_sync._stdout_is_terminal", lambda: False)
    transport = RecordingTransport()

    rc = main(["relink", "--connection", str(conn.id), "--select-accounts"],
              db_factory=_session_factory(db_session), source=_make_source(transport), cipher=cipher)

    captured = capsys.readouterr()
    assert rc == 2 and "terminal only" in captured.err and "https://" not in captured.out
    assert transport.calls == []
    db_session.refresh(conn)
    assert conn.link_token_enc is None and conn.account_selection_at is None


def test_the_terminal_check_itself(monkeypatch):
    import io

    class Terminal(io.StringIO):
        def isatty(self):
            return True

    closed = io.StringIO()
    closed.close()
    for stream, expected in ((Terminal(), True), (io.StringIO(), False), (closed, False), (None, False)):
        monkeypatch.setattr("sys.stdout", stream)
        assert _real_terminal_check() is expected
