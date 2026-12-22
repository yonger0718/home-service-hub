"""Pure Plaid-side link, exchange, status, and account listing helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .client import PlaidClient, PlaidTransportError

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
        # The URL lets its holder open the login session, so it stays out of logs and tracebacks too.
        return f"HostedLink(<redacted>, expiration={self.expiration!r})"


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
    # As received from /item/get. None means the source gave no date, NOT that consent never ends.
    consent_expiration_time: str | None = None


@dataclass(frozen=True)
class LinkedAccount:
    account_id: str
    mask: str | None
    name: str
    type: str
    subtype: str | None


def _required(data: dict[str, Any], key: str, path: str) -> str:
    """A 200 answer without a field we depend on is an unreadable answer, not a KeyError."""
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise PlaidTransportError(path, "bad_response")
    return value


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
    select_accounts: bool = False,
) -> HostedLink:
    products = products_for(purpose)
    if select_accounts and access_token is None:
        raise ValueError("account selection is an update-mode option; it needs an access token")
    body: dict[str, Any] = {
        "client_name": "HomeHub",
        "language": "en",
        "country_codes": ["US"],
        "user": {"client_user_id": client_user_id},
        "hosted_link": {"url_lifetime_seconds": url_lifetime_seconds},
    }
    if access_token is not None:
        # Update mode works on the existing Item: no products, and no new Item comes out of it.
        body["access_token"] = access_token
        if select_accounts:
            body["update"] = {"account_selection_enabled": True}
    else:
        body["products"] = list(products)

    resp = client.post("/link/token/create", body)
    data = resp.data
    return HostedLink(
        link_token=_required(data, "link_token", "/link/token/create"),
        hosted_link_url=_required(data, "hosted_link_url", "/link/token/create"),
        expiration=str(data.get("expiration") or ""),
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
        access_token=_required(data, "access_token", "/item/public_token/exchange"),
        item_id=_required(data, "item_id", "/item/public_token/exchange"),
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
        consent_expiration_time=(
            item.get("consent_expiration_time")
            if isinstance(item.get("consent_expiration_time"), str)
            else None
        ),
    )


def list_accounts(client: PlaidClient, access_token: str) -> list[LinkedAccount]:
    resp = client.post("/accounts/get", {"access_token": access_token})
    raw_accounts = resp.data.get("accounts")
    if not isinstance(raw_accounts, list):
        # No list is not "no accounts": callers decide from this list which accounts are new and
        # which are no longer shared.
        raise PlaidTransportError("/accounts/get", "bad_response")
    accounts: list[LinkedAccount] = []
    for acc in raw_accounts:
        if not isinstance(acc, dict):
            raise PlaidTransportError("/accounts/get", "bad_response")
        accounts.append(
            LinkedAccount(
                account_id=_required(acc, "account_id", "/accounts/get"),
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
