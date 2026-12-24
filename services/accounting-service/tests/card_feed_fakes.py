"""A scripted stand-in for the provider's HTTP side. Every id, merchant and amount here is invented."""
from __future__ import annotations

import json

from shared_lib.plaid_link.client import PlaidClient

from app.services.card_feed.settings import ALLOWED_PATHS
from app.services.card_feed.source import PlaidCardSource

CARD = "acct-card-vell-01"
OTHER_CARD = "acct-card-vell-02"
ACCESS_TOKEN = "access-sandbox-0f1e2d3c-invented-token"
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
