import json
import logging
from decimal import Decimal

import pytest
import requests

from shared_lib.plaid_link.client import (
    ALLOWED_PATHS,
    EndpointNotAllowed,
    PlaidApiError,
    PlaidClient,
    PlaidTransportError,
)

FORBIDDEN_PATHS = [
    "/identity/get",
    "/identity/match",
    "/auth/get",
    "/transactions/get",
    "/transactions/sync",
    "/asset_report/create",
    "/credit/bank_income/get",
    "/item/remove",
    "/sandbox/public_token/create",
]


@pytest.mark.parametrize("path", FORBIDDEN_PATHS)
def test_forbidden_paths_rejected_before_transport(path):
    calls = []

    def fake_transport(url, headers, body_bytes, timeout):
        calls.append((url, headers, body_bytes, timeout))
        return 200, "{}"

    client = PlaidClient(
        env="sandbox",
        client_id="client-test-0001",
        secret="secret-test-0001",
        transport=fake_transport,
    )

    with pytest.raises(EndpointNotAllowed):
        client.post(path, {})

    assert calls == []


@pytest.mark.parametrize("path", sorted(ALLOWED_PATHS))
def test_every_allowed_path_reaches_transport(path):
    calls = []

    def fake_transport(url, headers, body_bytes, timeout):
        calls.append((url, headers, body_bytes, timeout))
        return 200, json.dumps({"request_id": "req-test-0001"})

    client = PlaidClient(
        env="sandbox",
        client_id="client-test-0001",
        secret="secret-test-0001",
        transport=fake_transport,
    )

    resp = client.post(path, {"example": 1})
    assert resp.status == 200
    assert resp.request_id == "req-test-0001"
    assert len(calls) == 1
    url, headers, body_bytes, _ = calls[0]
    assert url == f"https://sandbox.plaid.com{path}"
    assert headers["PLAID-CLIENT-ID"] == "client-test-0001"
    assert headers["PLAID-SECRET"] == "secret-test-0001"
    sent_body = json.loads(body_bytes.decode("utf-8"))
    assert "client_id" not in sent_body
    assert "secret" not in sent_body


def test_decimal_parsing_preserves_exact_numbers():
    raw_text = (
        '{"quantity": 1.2345678901234567, '
        '"amount": 49.999999544999994, '
        '"n": 3, '
        '"request_id": "req-dec-0001"}'
    )

    def fake_transport(url, headers, body_bytes, timeout):
        return 200, raw_text

    client = PlaidClient(
        env="sandbox",
        client_id="client-test-0001",
        secret="secret-test-0001",
        transport=fake_transport,
    )
    resp = client.post("/investments/transactions/get", {})
    assert resp.text == raw_text
    assert isinstance(resp.data["quantity"], Decimal)
    assert resp.data["quantity"] == Decimal("1.2345678901234567")
    assert isinstance(resp.data["amount"], Decimal)
    assert resp.data["amount"] == Decimal("49.999999544999994")
    assert type(resp.data["n"]) is int
    assert resp.data["n"] == 3


def test_api_error_excludes_error_message_and_body():
    echoed_secret = "access-sandbox-test-0001-echoed"
    body = json.dumps(
        {
            "error_type": "ITEM_ERROR",
            "error_code": "ITEM_LOGIN_REQUIRED",
            "error_message": f"login needed for {echoed_secret}",
            "request_id": "req-err-0001",
        }
    )

    def fake_transport(url, headers, body_bytes, timeout):
        return 400, body

    client = PlaidClient(
        env="sandbox",
        client_id="client-test-0001",
        secret="secret-test-0001",
        transport=fake_transport,
    )

    with pytest.raises(PlaidApiError) as exc_info:
        client.post("/item/get", {"access_token": echoed_secret})

    err = exc_info.value
    assert err.status == 400
    assert err.error_type == "ITEM_ERROR"
    assert err.error_code == "ITEM_LOGIN_REQUIRED"
    assert err.request_id == "req-err-0001"
    assert str(err) == "/item/get: HTTP 400 ITEM_ERROR ITEM_LOGIN_REQUIRED (request_id req-err-0001)"
    assert echoed_secret not in str(err)
    assert "login needed" not in str(err)


def test_transport_errors_and_is_transient():
    def timeout_transport(url, headers, body_bytes, timeout):
        raise requests.Timeout("timed out")

    client = PlaidClient(
        env="sandbox",
        client_id="client-test-0001",
        secret="secret-test-0001",
        transport=timeout_transport,
    )
    with pytest.raises(PlaidTransportError) as exc_info:
        client.post("/item/get", {})
    assert exc_info.value.kind == "timeout"
    assert exc_info.value.is_transient is True

    def server_html_transport(url, headers, body_bytes, timeout):
        return 502, "<html>bad gateway</html>"

    client_502 = PlaidClient(
        env="sandbox",
        client_id="client-test-0001",
        secret="secret-test-0001",
        transport=server_html_transport,
    )
    with pytest.raises(PlaidTransportError) as exc_info:
        client_502.post("/item/get", {})
    assert exc_info.value.kind == "server"
    assert exc_info.value.is_transient is True

    assert PlaidApiError(429, "RATE_LIMIT_EXCEEDED", "LIMIT", "r1").is_transient is True
    assert PlaidApiError(500, "API_ERROR", "INTERNAL_SERVER_ERROR", "r2").is_transient is True
    assert PlaidApiError(503, "OTHER", "UNAVAILABLE", "r3").is_transient is True
    assert PlaidApiError(400, "RATE_LIMIT_EXCEEDED", "LIMIT", "r4").is_transient is True
    assert PlaidApiError(400, "API_ERROR", "INTERNAL_SERVER_ERROR", "r5").is_transient is True
    assert PlaidApiError(400, "INVALID_REQUEST", "INVALID_FIELD", "r6").is_transient is False


def test_repr_and_logging_never_leak_tokens_or_credentials(caplog):
    def fake_transport(url, headers, body_bytes, timeout):
        return 200, json.dumps({"request_id": "req-log-0001"})

    client = PlaidClient(
        env="production",
        client_id="client-secret-id-999",
        secret="super-secret-value-999",
        transport=fake_transport,
    )

    rep = repr(client)
    assert "production" in rep
    assert "client-secret-id-999" not in rep
    assert "super-secret-value-999" not in rep

    token = "access-sandbox-test-0001"
    with caplog.at_level(logging.DEBUG, logger="shared_lib.plaid_link.client"):
        client.post("/item/get", {"access_token": token})

    assert len(caplog.records) == 1
    record = caplog.records[0]
    assert record.levelno == logging.INFO
    rendered = record.getMessage()
    assert "/item/get" in rendered
    assert "200" in rendered
    assert "req-log-0001" in rendered
    assert token not in rendered
    assert "client-secret-id-999" not in rendered
    assert "super-secret-value-999" not in rendered


# --- added in review ---


def test_default_transport_never_follows_a_redirect(monkeypatch):
    seen = {}

    class _Resp:
        status_code = 200
        text = '{"request_id": "req-test-0001"}'

    def fake_post(url, **kwargs):
        seen.update(kwargs, url=url)
        return _Resp()

    monkeypatch.setattr(requests, "post", fake_post)
    client = PlaidClient(env="sandbox", client_id="client-test-0001", secret="secret-test-0001")
    client.post("/item/get", {"access_token": "access-sandbox-test-0001"})

    # the credential headers must not travel to wherever a 3xx points
    assert seen["allow_redirects"] is False
    assert seen["url"] == "https://sandbox.plaid.com/item/get"


@pytest.mark.parametrize("text", ['{"quantity": NaN}', '{"amount": Infinity}', '{"amount": -Infinity}'])
def test_non_finite_numbers_are_an_unreadable_answer(text):
    client = PlaidClient(env="sandbox", client_id="c", secret="s", transport=lambda *a: (200, text))
    with pytest.raises(PlaidTransportError) as excinfo:
        client.post("/investments/holdings/get", {})
    assert excinfo.value.kind == "bad_response"
