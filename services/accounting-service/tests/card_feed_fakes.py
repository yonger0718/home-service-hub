"""A scripted stand-in for the provider's HTTP side. Every id, merchant and amount here is invented."""
from __future__ import annotations

import json

from shared_lib.plaid_link.client import PlaidClient

from app.services.card_feed.settings import ALLOWED_PATHS
from app.services.card_feed.source import PlaidCardSource

CARD = "acct-card-vell-01"
OTHER_CARD = "acct-card-vell-02"
ACCESS_TOKEN = "access-sandbox-0f1e2d3c-invented-token"
LINK_TOKEN = "link-sandbox-0000-invented-token"
PUBLIC_TOKEN = "public-sandbox-0000-invented-token"
ITEM_ID = "item-0000-invented-id"
HOSTED_URL = "https://hosted.plaid.com/link/0000-invented-session"
CLIENT_ID = "client-test-0001"
SECRET = "secret-test-0001"
SYNC_URL = "https://{env}.plaid.com/transactions/sync"


def tx(tx_id: str, amount, day: str, *, account: str = CARD, pending: bool = False, pending_id: str | None = None,
       merchant: str | None = "Quillfern Books", name: str = "QUILLFERN BOOKS 0042", currency: str | None = "USD",
       authorized: str | None = None, **extra) -> dict:
    return {
        "transaction_id": tx_id, "account_id": account, "amount": amount, "iso_currency_code": currency,
        "unofficial_currency_code": None, "date": day, "authorized_date": authorized, "name": name,
        "merchant_name": merchant, "pending": pending, "pending_transaction_id": pending_id,
        "personal_finance_category": {"primary": "GENERAL_MERCHANDISE", "detailed": "GENERAL_MERCHANDISE_BOOKSTORES"},
        "payment_channel": "in store", **extra,
    }


def page(added=(), modified=(), removed=(), *, cursor: str = "cursor-01", more: bool = False,
         status: str | None = "HISTORICAL_UPDATE_COMPLETE", **extra) -> tuple[int, dict]:
    body = {
        "added": list(added), "modified": list(modified),
        "removed": [r if isinstance(r, dict) else {"transaction_id": r, "account_id": CARD} for r in removed],
        "next_cursor": cursor, "has_more": more, "request_id": "rq7Kd2mXw9Pa", "accounts": [], **extra,
    }
    if status is not None:
        body["transactions_update_status"] = status
    return 200, body


def api_error(code: str, error_type: str = "TRANSACTIONS_ERROR", status: int = 400) -> tuple[int, dict]:
    return status, {"error_type": error_type, "error_code": code, "error_message": "x", "request_id": "rqErr4Tz81"}


def link_created(
    *,
    link_token: str = LINK_TOKEN,
    url: str = HOSTED_URL,
    expiration: str = "2099-01-01T12:00:00Z",
) -> tuple[int, dict]:
    return 200, {
        "link_token": link_token,
        "hosted_link_url": url,
        "expiration": expiration,
        "request_id": "rqLink0001",
    }


def link_get(public_tokens: tuple[str, ...] | list[str] = (PUBLIC_TOKEN,)) -> tuple[int, dict]:
    sessions = (
        [
            {
                "finished_at": "2026-12-22T11:05:00Z",
                "results": {"item_add_results": [{"public_token": tok} for tok in public_tokens]},
            }
        ]
        if public_tokens
        else []
    )
    return 200, {"link_sessions": sessions, "request_id": "rqLinkGet0001"}


def exchanged(*, access_token: str = ACCESS_TOKEN, item_id: str = ITEM_ID) -> tuple[int, dict]:
    return 200, {"access_token": access_token, "item_id": item_id, "request_id": "rqExch0001"}


def item_get(
    *,
    products: tuple[str, ...] | list[str] = ("transactions",),
    billed_products: tuple[str, ...] | list[str] = ("transactions",),
    consented_products: tuple[str, ...] | list[str] = ("transactions", "identity"),
    institution_id: str | None = "ins_00001",
    consent_expiration_time: str | None = "2027-06-01T00:00:00Z",
    error: dict | None = None,
    item_id: str = ITEM_ID,
) -> tuple[int, dict]:
    return 200, {
        "item": {
            "item_id": item_id,
            "institution_id": institution_id,
            "products": list(products),
            "billed_products": list(billed_products),
            "consented_products": list(consented_products),
            "consent_expiration_time": consent_expiration_time,
            "error": error,
        },
        "request_id": "rqItem0001",
    }


def plaid_account(
    *,
    account_id: str = "acct-0000-card-01",
    mask: str | None = "0001",
    name: str = "Vellmoor Rewards",
    acc_type: str = "credit",
    subtype: str | None = "credit card",
) -> dict:
    return {
        "account_id": account_id,
        "mask": mask,
        "name": name,
        "type": acc_type,
        "subtype": subtype,
    }


def accounts_get(accounts: list[dict] | None = None) -> tuple[int, dict]:
    if accounts is None:
        accounts = [
            plaid_account(),
            plaid_account(
                account_id="acct-0000-chk-02",
                mask="0002",
                name="Vellmoor Checking",
                acc_type="depository",
                subtype="checking",
            ),
        ]
    return 200, {"accounts": accounts, "request_id": "rqAcct0001"}


class FakeFeed:
    """Answers in the order given; records every request. An exception as an answer is raised by the transport."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.requests: list[tuple[str, dict]] = []

    def __call__(self, url: str, headers: dict, body_bytes: bytes, timeout: float) -> tuple[int, str]:
        self.requests.append((url, json.loads(body_bytes)))
        if not self.answers:
            raise AssertionError("the feed was asked for more than the test scripted")
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, payload = answer
        return status, payload if isinstance(payload, str) else json.dumps(payload)

    @property
    def cursors(self) -> list[str | None]:
        return [body.get("cursor") for _url, body in self.requests]


def make_source(feed: FakeFeed, env: str = "sandbox") -> PlaidCardSource:
    client = PlaidClient(env=env, client_id=CLIENT_ID, secret=SECRET, transport=feed, allowed_paths=ALLOWED_PATHS)
    return PlaidCardSource(client)
