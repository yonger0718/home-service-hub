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
        return 200, json.dumps({"request_id": "rq7Kd2mXw9Pa"})

    client = PlaidClient(
        env="sandbox",
        client_id="client-test-0001",
        secret="secret-test-0001",
        transport=fake_transport,
    )

    resp = client.post(path, {"example": 1})
    assert resp.status == 200
    assert resp.request_id == "rq7Kd2mXw9Pa"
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
        text = '{"request_id": "rq7Kd2mXw9Pa"}'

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


@pytest.mark.parametrize(
    "request_id, error_code, logged_id",
    [
        ("req-ok-0001", "ITEM_LOGIN_REQUIRED", "req-ok-0001"),
        ("access-sandbox-test-0001 echoed back", "ITEM_LOGIN_REQUIRED", None),   # not an identifier
        ("r" * 65, "ITEM_LOGIN_REQUIRED", None),
        (12345, "ITEM_LOGIN_REQUIRED", None),
    ],
)
def test_a_request_id_that_is_not_a_short_identifier_is_dropped(caplog, request_id, error_code, logged_id):
    body = json.dumps({"error_type": "ITEM_ERROR", "error_code": error_code, "request_id": request_id})
    client = PlaidClient(env="sandbox", client_id="client-test-0001", secret="secret-test-0001",
                         transport=lambda url, headers, body_bytes, timeout: (400, body))
    with caplog.at_level("INFO"), pytest.raises(PlaidApiError) as exc_info:
        client.post("/item/get", {"access_token": "access-sandbox-test-0001"})
    assert exc_info.value.request_id == logged_id
    text = " ".join(r.getMessage() + repr(r.__dict__) for r in caplog.records) + str(exc_info.value)
    assert "echoed back" not in text and "r" * 65 not in text


def test_an_error_code_that_is_not_a_short_identifier_is_not_logged_or_raised_as_given(caplog):
    echoed = "access-sandbox-test-0001 is not valid"
    body = json.dumps({"error_type": "ITEM_ERROR", "error_code": echoed, "request_id": "req-ok-0002"})
    client = PlaidClient(env="sandbox", client_id="client-test-0001", secret="secret-test-0001",
                         transport=lambda url, headers, body_bytes, timeout: (400, body))
    with caplog.at_level("INFO"), pytest.raises(PlaidTransportError) as exc_info:
        client.post("/item/get", {"access_token": "access-sandbox-test-0001"})
    assert exc_info.value.kind == "bad_response"
    text = " ".join(r.getMessage() + repr(r.__dict__) for r in caplog.records) + str(exc_info.value)
    assert "access-sandbox-test-0001" not in text


def test_a_success_answer_keeps_only_a_well_formed_request_id():
    body = json.dumps({"request_id": "x y z", "item": {}})
    client = PlaidClient(env="sandbox", client_id="client-test-0001", secret="secret-test-0001",
                         transport=lambda url, headers, body_bytes, timeout: (200, body))
    assert client.post("/item/get", {"access_token": "access-sandbox-test-0001"}).request_id is None


def _client_answering(status, payload):
    body = json.dumps(payload)
    return PlaidClient(env="sandbox", client_id="client-test-0001", secret="secret-test-0001",
                       transport=lambda url, headers, body_bytes, timeout: (status, body))


def _everything_logged_or_raised(caplog, exc=None):
    return " ".join(r.getMessage() + repr(r.__dict__) for r in caplog.records) + (str(exc) + repr(exc) if exc else "")


@pytest.mark.parametrize(
    "echoed",
    [
        "access-sandbox-test-9001",            # the access token itself, exactly as it was sent
        "secret-test-0001",                    # the client secret
        "client-test-0001",
        "public-sandbox-test-7001",            # token-shaped, although it was not in this request
        "x.access-sandbox-test-9001.y",        # the sent value inside something longer
        "sandbox-test-9001",                   # a piece of the sent value
        "acct-inv-777001",                     # any other string of the request body
        "SECRET-TEST-0001",                    # the client secret in another case
        "Client-Test-0001",
        "ACCESS-SANDBOX-TEST-9001",
        "ACCT-INV-777001",
        "x.test-0001",                         # a piece of the secret inside something else
        "t-9001",                              # six characters of the token's secret part
        "SECRET_TEST",                         # reads like an error code, is a piece of the secret
        "x.test-9001.y",                       # a piece of the token from the body inside something else
        "ref-main-42",                         # a body string that was sent with capitals, echoed without
        "REF-MAIN-42",
    ],
)
def test_a_value_that_was_sent_never_comes_back_as_a_request_id_or_error_code(caplog, echoed):
    request = {"access_token": "access-sandbox-test-9001", "options": {"account_ids": ["acct-inv-777001"]},
               "client_user_id": "Ref-Main-42"}

    with caplog.at_level("INFO"):
        ok = _client_answering(200, {"request_id": echoed, "item": {}}).post("/item/get", request)
    assert ok.request_id is None
    assert echoed not in _everything_logged_or_raised(caplog)

    caplog.clear()
    with caplog.at_level("INFO"), pytest.raises(PlaidApiError) as as_request_id:
        _client_answering(400, {"error_type": "ITEM_ERROR", "error_code": "ITEM_LOGIN_REQUIRED",
                                "request_id": echoed}).post("/item/get", request)
    assert as_request_id.value.request_id is None
    assert echoed not in _everything_logged_or_raised(caplog, as_request_id.value)

    for field in ("error_code", "error_type"):
        caplog.clear()
        payload = {"error_type": "ITEM_ERROR", "error_code": "ITEM_LOGIN_REQUIRED", "request_id": "req-ok-1", field: echoed}
        with caplog.at_level("INFO"), pytest.raises(PlaidTransportError) as as_error:
            _client_answering(400, payload).post("/item/get", request)
        assert as_error.value.kind == "bad_response"
        assert echoed not in _everything_logged_or_raised(caplog, as_error.value)


def test_ordinary_request_ids_and_error_codes_still_come_through(caplog):
    request = {"access_token": "access-sandbox-test-9001", "options": {"account_ids": ["acct-inv-777001"]}}
    assert _client_answering(200, {"request_id": "Aim3b2sZnQ8xyz9", "item": {}}).post("/item/get", request).request_id == "Aim3b2sZnQ8xyz9"
    with pytest.raises(PlaidApiError) as exc_info:
        _client_answering(400, {"error_type": "ITEM_ERROR", "error_code": "ITEM_LOGIN_REQUIRED",
                                "request_id": "req-err-0001"}).post("/item/get", request)
    assert (exc_info.value.error_code, exc_info.value.request_id) == ("ITEM_LOGIN_REQUIRED", "req-err-0001")
    # codes that only share the public words of a token's name with what was sent are not echoes
    for code in ("INVALID_ACCESS_TOKEN", "INVALID_PUBLIC_TOKEN", "NO_INVESTMENT_ACCOUNTS", "PRODUCT_NOT_READY"):
        with pytest.raises(PlaidApiError) as exc_info:
            _client_answering(400, {"error_type": "INVALID_INPUT", "error_code": code,
                                    "request_id": "req-err-0002"}).post(
                "/item/get", {**request, "public_token": "public-sandbox-test-7001", "products": ["investments"]})
        assert exc_info.value.error_code == code


@pytest.mark.parametrize("code", ["item_login_required", "Item_Login", "ITEM-LOGIN", "1ITEM", "X", "ITEM LOGIN"])
def test_an_error_code_that_is_not_in_the_documented_form_is_an_unreadable_answer(code):
    with pytest.raises(PlaidTransportError) as exc_info:
        _client_answering(400, {"error_type": "ITEM_ERROR", "error_code": code, "request_id": "req-1"}).post(
            "/item/get", {"access_token": "access-sandbox-test-9001"})
    assert exc_info.value.kind == "bad_response"


def test_a_deeply_nested_request_body_does_not_break_the_echo_check():
    body: dict = {"access_token": "access-sandbox-test-9001"}
    node = body
    for _ in range(5000):
        node["next"] = {}
        node = node["next"]
    node["account_id"] = "acct-inv-777001"
    from shared_lib.plaid_link.client import _sent_values

    secrets, others = _sent_values(body, ("client-test-0001", "secret-test-0001"))
    assert "access-sandbox-test-9001" in secrets and "acct-inv-777001" in others


# --- A client with its own allow-list (another purpose) ---

OTHER_PURPOSE_PATHS = frozenset({"/item/get", "/accounts/get", "/example/other_purpose"})


def _recording_client(**kwargs):
    calls = []

    def fake_transport(url, headers, body_bytes, timeout):
        calls.append(url)
        return 200, json.dumps({"request_id": "rq7Kd2mXw9Pa"})

    client = PlaidClient(
        env="sandbox", client_id="client-test-0001", secret="secret-test-0001", transport=fake_transport, **kwargs
    )
    return client, calls


def test_a_client_with_its_own_list_calls_only_that_list():
    client, calls = _recording_client(allowed_paths=OTHER_PURPOSE_PATHS)

    for path in sorted(OTHER_PURPOSE_PATHS):
        assert client.post(path, {}).status == 200
    assert calls == [f"https://sandbox.plaid.com{path}" for path in sorted(OTHER_PURPOSE_PATHS)]

    # The default list is replaced, not added to: what only the default purpose may call is refused here.
    for path in sorted(ALLOWED_PATHS - OTHER_PURPOSE_PATHS):
        with pytest.raises(EndpointNotAllowed):
            client.post(path, {})
    assert len(calls) == len(OTHER_PURPOSE_PATHS)


def test_the_default_client_does_not_gain_another_clients_paths():
    client, calls = _recording_client()
    with pytest.raises(EndpointNotAllowed):
        client.post("/example/other_purpose", {})
    assert calls == []


@pytest.mark.parametrize(
    "bad",
    [
        frozenset(),
        {"/item/get"},  # a set can be changed after the client was built
        ["/item/get"],
        frozenset({"item/get"}),
        frozenset({"/item/get?x=1"}),
        frozenset({"/item/../identity/get"}),
        frozenset({"//other.example/item/get"}),
        frozenset({"/item/get", 7}),
    ],
)
def test_a_malformed_allow_list_is_refused(bad):
    with pytest.raises(ValueError):
        PlaidClient(env="sandbox", client_id="client-test-0001", secret="secret-test-0001", allowed_paths=bad)
