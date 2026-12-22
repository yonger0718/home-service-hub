"""Pure Plaid-side link, exchange, status, and account listing helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .client import PlaidClient

PRODUCTS_BY_PURPOSE: dict[str, tuple[str, ...]] = {
    "brokerage": ("investments",),
}

RESERVED_PURPOSES: frozenset[str] = frozenset({"credit_card"})


class PurposeNotImplemented(NotImplementedError):
    """Raised when a reserved connection purpose is requested."""


@dataclass(frozen=True)
class HostedLink:
    link_token: str
    hosted_link_url: str
    expiration: str

    def __repr__(self) -> str:
        return (
            f"HostedLink(hosted_link_url={self.hosted_link_url!r}, "
            f"expiration={self.expiration!r})"
        )


@dataclass(frozen=True)
class ExchangedItem:
    access_token: str
    item_id: str

    def __repr__(self) -> str:
        return "ExchangedItem(<redacted>)"


@dataclass(frozen=True)
class ItemStatus:
    institution_id: str | None
    products: tuple[str, ...]
    billed_products: tuple[str, ...]
    consented_products: tuple[str, ...]
    error_code: str | None


@dataclass(frozen=True)
class LinkedAccount:
    account_id: str
    mask: str | None
    name: str
    type: str
    subtype: str | None


def products_for(purpose: str) -> tuple[str, ...]:
    if purpose in RESERVED_PURPOSES:
        raise PurposeNotImplemented(f"connection purpose {purpose!r} is not implemented")
    if purpose not in PRODUCTS_BY_PURPOSE:
        raise ValueError(f"unknown connection purpose: {purpose!r}")
    return PRODUCTS_BY_PURPOSE[purpose]


def create_hosted_link(
    client: PlaidClient,
    *,
    purpose: str,
    client_user_id: str,
    access_token: str | None = None,
    url_lifetime_seconds: int = 3600,
) -> HostedLink:
    products = products_for(purpose)
    body: dict[str, Any] = {
        "client_name": "HomeHub",
        "language": "en",
        "country_codes": ["US"],
        "user": {"client_user_id": client_user_id},
        "hosted_link": {"url_lifetime_seconds": url_lifetime_seconds},
    }
    if access_token is not None:
        body["access_token"] = access_token
    else:
        body["products"] = list(products)

    resp = client.post("/link/token/create", body)
    data = resp.data
    return HostedLink(
        link_token=str(data["link_token"]),
        hosted_link_url=str(data["hosted_link_url"]),
        expiration=str(data["expiration"]),
    )


def read_public_tokens(client: PlaidClient, link_token: str) -> list[str]:
    resp = client.post("/link/token/get", {"link_token": link_token})
    tokens: list[str] = []
    for session in resp.data.get("link_sessions") or []:
        if not isinstance(session, dict):
            continue
        results = session.get("results") or {}
        if not isinstance(results, dict):
            continue
        for item_add in results.get("item_add_results") or []:
            if isinstance(item_add, dict) and item_add.get("public_token"):
                tokens.append(str(item_add["public_token"]))
    return tokens


def exchange_public_token(client: PlaidClient, public_token: str) -> ExchangedItem:
    resp = client.post("/item/public_token/exchange", {"public_token": public_token})
    data = resp.data
    return ExchangedItem(
        access_token=str(data["access_token"]),
        item_id=str(data["item_id"]),
    )


def item_status(client: PlaidClient, access_token: str) -> ItemStatus:
    resp = client.post("/item/get", {"access_token": access_token})
    item = resp.data.get("item") or {}
    error = item.get("error")
    error_code = error.get("error_code") if isinstance(error, dict) else None
    return ItemStatus(
        institution_id=item.get("institution_id"),
        products=tuple(item.get("products") or ()),
        billed_products=tuple(item.get("billed_products") or ()),
        consented_products=tuple(item.get("consented_products") or ()),
        error_code=str(error_code) if error_code is not None else None,
    )


def list_accounts(client: PlaidClient, access_token: str) -> list[LinkedAccount]:
    resp = client.post("/accounts/get", {"access_token": access_token})
    accounts: list[LinkedAccount] = []
    for acc in resp.data.get("accounts") or []:
        accounts.append(
            LinkedAccount(
                account_id=str(acc["account_id"]),
                mask=acc.get("mask"),
                name=str(acc.get("name") or ""),
                type=str(acc.get("type") or ""),
                subtype=acc.get("subtype"),
            )
        )
    return accounts


def check_purpose(purpose: str, status: ItemStatus) -> list[str]:
    expected = set(products_for(purpose))
    problems: list[str] = []
    for missing in sorted(expected - set(status.products)):
        problems.append(f"missing required product: {missing}")
    for extra in sorted(set(status.billed_products) - expected):
        problems.append(f"unexpected billed product outside purpose {purpose!r}: {extra}")
    return problems
