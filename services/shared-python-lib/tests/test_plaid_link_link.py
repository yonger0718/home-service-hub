import json

import pytest

from shared_lib.plaid_link.client import PlaidClient
from shared_lib.plaid_link.link import (
    ExchangedItem,
    HostedLink,
    ItemStatus,
    PurposeNotImplemented,
    check_purpose,
    create_hosted_link,
    exchange_public_token,
    item_status,
    list_accounts,
    products_for,
    read_public_tokens,
)


def _client_with(handler):
    return PlaidClient(
        env="sandbox",
        client_id="client-test-0001",
        secret="secret-test-0001",
        transport=handler,
    )


def test_products_for_purposes():
    assert products_for("brokerage") == ("investments",)
    with pytest.raises(PurposeNotImplemented):
        products_for("credit_card")
    with pytest.raises(ValueError):
        products_for("mystery")


def test_create_hosted_link_new_and_update_mode():
    sent = []

    def fake_transport(url, headers, body_bytes, timeout):
        sent.append((url, json.loads(body_bytes.decode("utf-8"))))
        return 200, json.dumps(
            {
                "link_token": "link-sandbox-test-0001",
                "expiration": "2026-12-22T12:00:00Z",
                "hosted_link_url": "https://hosted.plaid.com/link/test-0001",
                "request_id": "req-link-0001",
            }
        )

    client = _client_with(fake_transport)

    new_link = create_hosted_link(
        client,
        purpose="brokerage",
        client_user_id="conn-1",
        url_lifetime_seconds=1800,
    )
    assert isinstance(new_link, HostedLink)
    assert new_link.link_token == "link-sandbox-test-0001"
    assert new_link.hosted_link_url == "https://hosted.plaid.com/link/test-0001"
    assert "link-sandbox-test-0001" not in repr(new_link)

    assert sent[0][1] == {
        "client_name": "HomeHub",
        "language": "en",
        "country_codes": ["US"],
        "user": {"client_user_id": "conn-1"},
        "products": ["investments"],
        "hosted_link": {"url_lifetime_seconds": 1800},
    }

    update_link = create_hosted_link(
        client,
        purpose="brokerage",
        client_user_id="conn-1",
        access_token="access-sandbox-test-0001",
    )
    assert update_link.link_token == "link-sandbox-test-0001"
    assert sent[1][1] == {
        "client_name": "HomeHub",
        "language": "en",
        "country_codes": ["US"],
        "user": {"client_user_id": "conn-1"},
        "access_token": "access-sandbox-test-0001",
        "hosted_link": {"url_lifetime_seconds": 3600},
    }
    assert "products" not in sent[1][1]


def test_read_public_tokens_zero_one_two():
    responses = [
        {"link_sessions": [], "request_id": "r0"},
        {
            "link_sessions": [
                {
                    "finished_at": "2026-12-22T07:00:00Z",
                    "results": {
                        "item_add_results": [
                            {"public_token": "public-sandbox-test-0001"}
                        ]
                    },
                }
            ],
            "request_id": "r1",
        },
        {
            "link_sessions": [
                {
                    "finished_at": "2026-12-22T07:00:00Z",
                    "results": {
                        "item_add_results": [
                            {"public_token": "public-sandbox-test-0001"}
                        ]
                    },
                },
                {
                    "finished_at": "2026-12-22T07:05:00Z",
                    "results": {
                        "item_add_results": [
                            {"public_token": "public-sandbox-test-0002"}
                        ]
                    },
                },
            ],
            "request_id": "r2",
        },
    ]
    idx = 0

    def fake_transport(url, headers, body_bytes, timeout):
        nonlocal idx
        payload = responses[idx]
        idx += 1
        return 200, json.dumps(payload)

    client = _client_with(fake_transport)
    assert read_public_tokens(client, "link-sandbox-test-0001") == []
    assert read_public_tokens(client, "link-sandbox-test-0001") == ["public-sandbox-test-0001"]
    assert read_public_tokens(client, "link-sandbox-test-0001") == [
        "public-sandbox-test-0001",
        "public-sandbox-test-0002",
    ]


def test_exchange_item_status_and_accounts():
    def fake_transport(url, headers, body_bytes, timeout):
        if url.endswith("/item/public_token/exchange"):
            return 200, json.dumps(
                {
                    "access_token": "access-sandbox-test-0001",
                    "item_id": "item-sandbox-test-0001",
                    "request_id": "r-ex",
                }
            )
        if url.endswith("/item/get"):
            return 200, json.dumps(
                {
                    "item": {
                        "item_id": "item-sandbox-test-0001",
                        "institution_id": "ins_109508",
                        "products": ["investments"],
                        "billed_products": ["investments"],
                        "consented_products": ["investments", "identity", "identity_match"],
                        "error": None,
                    },
                    "request_id": "r-item",
                }
            )
        if url.endswith("/accounts/get"):
            return 200, json.dumps(
                {
                    "accounts": [
                        {
                            "account_id": "acc-inv-0001",
                            "mask": "4444",
                            "name": "Brokerage",
                            "type": "investment",
                            "subtype": "brokerage",
                        }
                    ],
                    "request_id": "r-acc",
                }
            )
        raise AssertionError(f"unexpected url: {url}")

    client = _client_with(fake_transport)
    exchanged = exchange_public_token(client, "public-sandbox-test-0001")
    assert isinstance(exchanged, ExchangedItem)
    assert exchanged.access_token == "access-sandbox-test-0001"
    assert exchanged.item_id == "item-sandbox-test-0001"
    assert "access-sandbox-test-0001" not in repr(exchanged)
    assert "item-sandbox-test-0001" not in repr(exchanged)

    status = item_status(client, exchanged.access_token)
    assert status.institution_id == "ins_109508"
    assert status.products == ("investments",)
    assert status.billed_products == ("investments",)
    assert status.consented_products == ("investments", "identity", "identity_match")
    assert status.error_code is None

    accounts = list_accounts(client, exchanged.access_token)
    assert len(accounts) == 1
    assert accounts[0].account_id == "acc-inv-0001"
    assert accounts[0].mask == "4444"
    assert accounts[0].type == "investment"


def test_check_purpose():
    ok_status = ItemStatus(
        institution_id="ins_1",
        products=("investments",),
        billed_products=("investments",),
        consented_products=("investments", "identity", "identity_match"),
        error_code=None,
    )
    assert check_purpose("brokerage", ok_status) == []

    missing_inv = ItemStatus(
        institution_id="ins_1",
        products=(),
        billed_products=(),
        consented_products=("identity",),
        error_code=None,
    )
    problems = check_purpose("brokerage", missing_inv)
    assert any("investments" in p for p in problems)

    billed_extra = ItemStatus(
        institution_id="ins_1",
        products=("investments",),
        billed_products=("investments", "transactions"),
        consented_products=("investments", "transactions", "identity"),
        error_code=None,
    )
    problems = check_purpose("brokerage", billed_extra)
    assert any("transactions" in p for p in problems)


# --- added in review ---

from shared_lib.plaid_link.client import PlaidTransportError  # noqa: E402


def test_hosted_link_repr_hides_the_url_as_well():
    link = HostedLink(link_token="link-sandbox-test-0001", hosted_link_url="https://hosted.example/test-0001",
                      expiration="2026-12-22T12:00:00Z")
    assert "hosted.example" not in repr(link)
    assert "link-sandbox-test-0001" not in repr(link)


@pytest.mark.parametrize(
    "call, answer",
    [
        (lambda c: create_hosted_link(c, purpose="brokerage", client_user_id="u"), {"hosted_link_url": "https://x"}),
        (lambda c: create_hosted_link(c, purpose="brokerage", client_user_id="u"), {"link_token": "link-test-1"}),
        (lambda c: exchange_public_token(c, "public-sandbox-test-0001"), {"item_id": "item-test-0001"}),
        (lambda c: exchange_public_token(c, "public-sandbox-test-0001"), {"access_token": ""}),
        (lambda c: list_accounts(c, "access-sandbox-test-0001"), {"accounts": [{"name": "Brokerage"}]}),
    ],
)
def test_a_200_answer_missing_a_field_is_an_unreadable_answer(call, answer):
    client = _client_with(lambda url, headers, body, timeout: (200, json.dumps(answer)))
    with pytest.raises(PlaidTransportError) as excinfo:
        call(client)
    assert excinfo.value.kind == "bad_response"
    assert "access-sandbox-test-0001" not in str(excinfo.value)


def test_update_mode_with_account_selection_sends_no_products():
    sent = []

    def handler(url, headers, body, timeout):
        sent.append(json.loads(body))
        return 200, json.dumps({"link_token": "link-test-2", "hosted_link_url": "https://hosted.example/x",
                                "expiration": "2026-12-22T12:00:00Z"})

    client = _client_with(handler)
    create_hosted_link(client, purpose="brokerage", client_user_id="u",
                       access_token="access-sandbox-test-0001", select_accounts=True)
    create_hosted_link(client, purpose="brokerage", client_user_id="u", access_token="access-sandbox-test-0001")

    assert sent[0]["update"] == {"account_selection_enabled": True}
    assert sent[0]["access_token"] == "access-sandbox-test-0001"
    assert "products" not in sent[0]
    assert "update" not in sent[1] and "products" not in sent[1]
    # account selection belongs to an existing Item; without a token it would be a new link
    with pytest.raises(ValueError):
        create_hosted_link(client, purpose="brokerage", client_user_id="u", select_accounts=True)
    assert len(sent) == 2


@pytest.mark.parametrize("payload", [{"request_id": "req-1"}, {"accounts": None, "request_id": "req-1"},
                                     {"accounts": {"a": 1}, "request_id": "req-1"},
                                     {"accounts": ["not a row"], "request_id": "req-1"}])
def test_an_accounts_answer_without_a_list_of_rows_is_an_unreadable_answer(payload):
    from shared_lib.plaid_link.link import list_accounts

    client = PlaidClient(env="sandbox", client_id="client-test-0001", secret="secret-test-0001",
                         transport=lambda url, headers, body, timeout: (200, json.dumps(payload)))
    with pytest.raises(PlaidTransportError) as exc_info:
        list_accounts(client, "access-sandbox-test-0001")
    assert (exc_info.value.path, exc_info.value.kind) == ("/accounts/get", "bad_response")


def test_an_empty_account_list_is_a_readable_answer():
    from shared_lib.plaid_link.link import list_accounts

    client = PlaidClient(env="sandbox", client_id="client-test-0001", secret="secret-test-0001",
                         transport=lambda url, headers, body, timeout: (200, json.dumps({"accounts": [], "request_id": "r"})))
    assert list_accounts(client, "access-sandbox-test-0001") == []
