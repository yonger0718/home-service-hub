"""Adapter protocol and source-neutral dataclasses for broker sync."""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from shared_lib.plaid_link.link import ItemStatus, LinkedAccount


class LinkMode(str, enum.Enum):
    NEW = "new"
    UPDATE = "update"


@dataclass(frozen=True)
class LinkSession:
    link_token: str
    hosted_link_url: str
    expiration: str
    mode: LinkMode = LinkMode.NEW

    def __repr__(self) -> str:
        return (
            f"LinkSession(mode={self.mode.value!r}, "
            f"expiration={self.expiration!r})"
        )


@dataclass(frozen=True)
class LinkedItem:
    access_token: str
    item_id: str

    def __repr__(self) -> str:
        return "LinkedItem(<redacted>)"


@dataclass(frozen=True)
class TransactionsPage:
    transactions: tuple[Any, ...]
    total_transactions: int
    raw_pages: tuple[Any, ...] = ()


@dataclass(frozen=True)
class NotReady:
    reason: str = "PRODUCT_NOT_READY"


@dataclass(frozen=True)
class HoldingsSnapshot:
    holdings: tuple[Any, ...]
    as_of: date | None = None
    raw_pages: tuple[Any, ...] = ()


class BrokerSource(Protocol):
    name: str

    @property
    def env(self) -> str: ...

    def expected_institution(self, broker: str) -> str | None:
        """The source's institution id for a ledger broker, or None when there is no mapping."""
        ...

    def create_link(
        self,
        *,
        mode: LinkMode,
        purpose: str,
        client_user_id: str,
        access_token: str | None = None,
        url_lifetime_seconds: int = 3600,
    ) -> LinkSession: ...

    def read_public_tokens(self, link_token: str) -> list[str]: ...

    def complete_link(self, public_token: str) -> LinkedItem: ...

    def item_status(self, access_token: str) -> ItemStatus: ...

    def list_accounts(self, access_token: str) -> list[LinkedAccount]: ...

    def fetch_transactions(
        self,
        connection: Any,
        start: date,
        end: date,
    ) -> TransactionsPage | NotReady: ...

    def fetch_holdings(self, connection: Any) -> HoldingsSnapshot: ...
