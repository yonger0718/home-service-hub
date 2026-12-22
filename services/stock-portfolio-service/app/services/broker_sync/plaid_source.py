"""Plaid implementation of BrokerSource."""

from __future__ import annotations

from datetime import date
from typing import Any

from shared_lib.plaid_link import link as plaid_link
from shared_lib.plaid_link.client import PlaidClient
from shared_lib.plaid_link.link import ItemStatus, LinkedAccount

from .source import (
    HoldingsSnapshot,
    LinkedItem,
    LinkMode,
    LinkSession,
    NotReady,
    TransactionsPage,
)


# The Plaid institution each ledger broker must be linked to. A connection whose Item belongs to
# any other institution (or to a broker missing here) is never verified.
INSTITUTION_BY_BROKER: dict[str, str] = {
    "SCHWAB": "ins_11",
    "FIRSTRADE": "ins_120188",
}


class PlaidSource:
    """BrokerSource backed by shared_lib.plaid_link."""

    name: str = "plaid"

    def __init__(self, client: PlaidClient) -> None:
        self._client = client

    @property
    def env(self) -> str:
        return self._client.env

    def __repr__(self) -> str:
        return f"PlaidSource(env={self._client.env!r})"

    def expected_institution(self, broker: str) -> str | None:
        return INSTITUTION_BY_BROKER.get(broker)

    def create_link(
        self,
        *,
        mode: LinkMode,
        purpose: str,
        client_user_id: str,
        access_token: str | None = None,
        url_lifetime_seconds: int = 3600,
    ) -> LinkSession:
        if mode is LinkMode.UPDATE:
            if not access_token:
                raise ValueError("update-mode link requires an access token")
            token_arg: str | None = access_token
        elif mode is LinkMode.NEW:
            token_arg = None
        else:
            raise ValueError(f"unsupported link mode: {mode!r}")

        hosted = plaid_link.create_hosted_link(
            self._client,
            purpose=purpose,
            client_user_id=client_user_id,
            access_token=token_arg,
            url_lifetime_seconds=url_lifetime_seconds,
        )
        return LinkSession(
            link_token=hosted.link_token,
            hosted_link_url=hosted.hosted_link_url,
            expiration=hosted.expiration,
            mode=mode,
        )

    def read_public_tokens(self, link_token: str) -> list[str]:
        return plaid_link.read_public_tokens(self._client, link_token)

    def complete_link(self, public_token: str) -> LinkedItem:
        exchanged = plaid_link.exchange_public_token(self._client, public_token)
        return LinkedItem(
            access_token=exchanged.access_token,
            item_id=exchanged.item_id,
        )

    def item_status(self, access_token: str) -> ItemStatus:
        return plaid_link.item_status(self._client, access_token)

    def list_accounts(self, access_token: str) -> list[LinkedAccount]:
        return plaid_link.list_accounts(self._client, access_token)

    def fetch_transactions(
        self,
        connection: Any,
        start: date,
        end: date,
    ) -> TransactionsPage | NotReady:
        raise NotImplementedError("fetch_transactions is not implemented yet")

    def fetch_holdings(self, connection: Any) -> HoldingsSnapshot:
        raise NotImplementedError("fetch_holdings is not implemented yet")
