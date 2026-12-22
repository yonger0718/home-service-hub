"""Exhaustive secret-leakage tests across happy path and failure modes."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
import requests
from cryptography.fernet import Fernet
from sqlalchemy.orm import sessionmaker

from shared_lib.plaid_link.cipher import TokenCipher
from shared_lib.plaid_link.client import PlaidClient

from app.cli.broker_sync import main
from app.models.broker_sync import BrokerConnection
from app.services.broker_sync.plaid_source import PlaidSource

ACCESS_TOKEN = "access-sandbox-test-9001"
PUBLIC_TOKEN = "public-sandbox-test-9001"
LINK_TOKEN = "link-sandbox-test-9001"
ITEM_ID = "item-test-9001"
CLIENT_ID = "client-id-test-9001"
CLIENT_SECRET = "client-secret-test-9001"
HOSTED_URL = "https://hosted.plaid.com/link/test-secret-check-9001"

@pytest.fixture(autouse=True)
def _stdout_is_a_terminal(monkeypatch):
    """`link` and `relink` print the login address only to a terminal; the tests stand in for one."""
    monkeypatch.setattr("app.cli.broker_sync._stdout_is_terminal", lambda: True)



def _make_transport(
    *,
    fail_path: str | None = None,
    fail_mode: str = "api_error",
):
    def transport(
        url: str,
        headers: dict[str, str],
        body_bytes: bytes,
        timeout: float,
    ) -> tuple[int, str]:
        path = "/" + url.split(".com/", 1)[1]
        if fail_path == path:
            if fail_mode == "timeout":
                raise requests.Timeout(f"timeout carrying {ACCESS_TOKEN} {CLIENT_SECRET}")
            return 400, json.dumps(
                {
                    "error_type": "INVALID_REQUEST",
                    "error_code": "INVALID_FIELD",
                    "error_message": (
                        f"echoed {ACCESS_TOKEN} {PUBLIC_TOKEN} {LINK_TOKEN} "
                        f"{ITEM_ID} {CLIENT_ID} {CLIENT_SECRET} {HOSTED_URL}"
                    ),
                    "request_id": "req-leak-test-0001",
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
                            "account_id": "acct-inv-9001",
                            "mask": "9001",
                            "name": "Brokerage",
                            "type": "investment",
                            "subtype": "brokerage",
                        }
                    ],
                    "request_id": "req-5",
                }
            )
        raise AssertionError(f"unexpected path: {path}")

    return transport


def _collect_ciphertexts(db_session) -> list[str]:
    db_session.expire_all()
    values: list[str] = []
    for row in db_session.query(BrokerConnection).all():
        for val in (row.access_token_enc, row.item_id_enc, row.link_token_enc):
            if val:
                values.append(val)
    return values



def _log_text(records) -> str:
    """Everything a handler could emit for these records: message, every extra field, traceback."""
    parts = []
    for record in records:
        parts.append(record.getMessage())
        parts.append(repr({k: v for k, v in record.__dict__.items() if k not in ("msg", "args")}))
        if record.exc_info:
            parts.append(logging.Formatter().formatException(record.exc_info))
    return "\n".join(parts)

def _assert_no_secrets(
    *,
    stdout: str,
    stderr: str,
    logs: str,
    exceptions: str,
    fernet_key_str: str,
    ciphertexts: list[str],
    allow_url_on_stdout: bool,
) -> None:
    always_forbidden = [
        ACCESS_TOKEN,
        PUBLIC_TOKEN,
        LINK_TOKEN,
        ITEM_ID,
        CLIENT_ID,
        CLIENT_SECRET,
        fernet_key_str,
        *ciphertexts,
    ]
    for channel_name, text in (
        ("stdout", stdout),
        ("stderr", stderr),
        ("logs", logs),
        ("exceptions", exceptions),
    ):
        for secret in always_forbidden:
            assert secret not in text, f"secret leaked in {channel_name}"

    # Hosted URL may appear on stdout only when explicitly allowed (link / relink)
    assert HOSTED_URL not in stderr
    assert HOSTED_URL not in logs
    assert HOSTED_URL not in exceptions
    if not allow_url_on_stdout:
        assert HOSTED_URL not in stdout


def test_happy_path_never_leaks_secrets(db_session, capsys, caplog):
    key_bytes = Fernet.generate_key()
    key_str = key_bytes.decode("ascii")
    cipher = TokenCipher(key_bytes)
    source = PlaidSource(
        PlaidClient(
            env="sandbox",
            client_id=CLIENT_ID,
            secret=CLIENT_SECRET,
            transport=_make_transport(),
        )
    )
    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())

    steps: list[tuple[list[str], bool]] = [
        (["link", "--broker", "SCHWAB"], True),
    ]

    with caplog.at_level(logging.DEBUG):
        # Step 1: link
        rc = main(steps[0][0], db_factory=factory, source=source, cipher=cipher)
        assert rc == 0
        captured = capsys.readouterr()
        assert HOSTED_URL in captured.out
        _assert_no_secrets(
            stdout=captured.out,
            stderr=captured.err,
            logs=_log_text(caplog.records),
            exceptions="",
            fernet_key_str=key_str,
            ciphertexts=_collect_ciphertexts(db_session),
            allow_url_on_stdout=True,
        )
        caplog.clear()

        conn_id = db_session.query(BrokerConnection).one().id

        for argv, allow_url in (
            (["complete", "--connection", str(conn_id)], False),
            (["verify", "--connection", str(conn_id)], False),
            (["relink", "--connection", str(conn_id)], True),
            (["status"], False),
            (["accounts", "--connection", str(conn_id)], False),
        ):
            rc = main(argv, db_factory=factory, source=source, cipher=cipher)
            assert rc == 0
            captured = capsys.readouterr()
            if allow_url:
                assert HOSTED_URL in captured.out
            _assert_no_secrets(
                stdout=captured.out,
                stderr=captured.err,
                logs=_log_text(caplog.records),
                exceptions="",
                fernet_key_str=key_str,
                ciphertexts=_collect_ciphertexts(db_session),
                allow_url_on_stdout=allow_url,
            )
            caplog.clear()


@pytest.mark.parametrize(
    ("command", "fail_path"),
    [
        ("link", "/link/token/create"),
        ("complete", "/link/token/get"),
        ("complete", "/item/public_token/exchange"),
        ("complete", "/item/get"),
        ("verify", "/item/get"),
        ("verify", "/accounts/get"),
        ("relink", "/link/token/create"),
    ],
)
@pytest.mark.parametrize("fail_mode", ["api_error", "timeout"])
def test_failure_modes_never_leak_secrets(
    db_session, capsys, caplog, command, fail_path, fail_mode
):
    key_bytes = Fernet.generate_key()
    key_str = key_bytes.decode("ascii")
    cipher = TokenCipher(key_bytes)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind())

    # Seed a connection with encrypted tokens so complete/verify/relink can run
    conn = BrokerConnection(
        purpose="brokerage",
        broker="SCHWAB",
        source="plaid",
        environment="sandbox",
        link_token_enc=cipher.encrypt(LINK_TOKEN),
        access_token_enc=cipher.encrypt(ACCESS_TOKEN),
        item_id_enc=cipher.encrypt(ITEM_ID),
        status="unverified",
    )
    db_session.add(conn)
    db_session.commit()
    conn_id = conn.id

    failing_source = PlaidSource(
        PlaidClient(
            env="sandbox",
            client_id=CLIENT_ID,
            secret=CLIENT_SECRET,
            transport=_make_transport(fail_path=fail_path, fail_mode=fail_mode),
        )
    )

    argv = (
        ["link", "--broker", "SCHWAB"]
        if command == "link"
        else [command, "--connection", str(conn_id)]
    )

    exc_text = ""
    with caplog.at_level(logging.DEBUG):
        try:
            main(argv, db_factory=factory, source=failing_source, cipher=cipher)
        except Exception as exc:  # pragma: no cover - CLI should catch, but check if raised
            exc_text = str(exc)

    captured = capsys.readouterr()
    logs = _log_text(caplog.records)
    _assert_no_secrets(
        stdout=captured.out,
        stderr=captured.err,
        logs=logs,
        exceptions=exc_text,
        fernet_key_str=key_str,
        ciphertexts=_collect_ciphertexts(db_session),
        allow_url_on_stdout=False,
    )
