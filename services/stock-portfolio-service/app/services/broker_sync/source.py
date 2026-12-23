"""Adapter protocol and source-neutral dataclasses for broker sync."""

from __future__ import annotations

import enum
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol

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
class RawPage:
    seq: int
    endpoint: str
    text: str


@dataclass(frozen=True)
class SourceTransaction:
    source_transaction_id: str | None
    source_account_id: str | None
    source_type: str | None
    source_subtype: str | None
    kind: str
    symbol: str | None
    security_name: str | None
    quantity: Decimal | None
    price: Decimal | None
    amount: Decimal | None
    fees: Decimal | None
    currency: str | None
    posting_date: str | None
    transaction_datetime: str | None
    raw_json: str
    bad_fields: tuple[str, ...] = ()  # number fields that did not hold a number
    security_type: str | None = None  # the source's type of the row's security; None: no security, or not told


@dataclass(frozen=True)
class TransactionsPage:
    transactions: tuple[SourceTransaction, ...]
    total_transactions: int
    raw_pages: tuple[RawPage, ...] = ()
    complete: bool = True
    error_code: str | None = None


@dataclass(frozen=True)
class NotReady:
    reason: str = "PRODUCT_NOT_READY"


@dataclass(frozen=True)
class SourceHolding:
    source_account_id: str
    symbol: str | None
    security_name: str | None
    quantity: Decimal | None
    cost_basis: Decimal | None
    institution_price: Decimal | None
    institution_value: Decimal | None
    institution_price_as_of: date | None
    currency: str | None
    bad_fields: tuple[str, ...] = ()  # fields whose value was not a number
    raw_json: str | None = None  # the row as the source sent it
    security_type: str | None = None  # the source's type of the security; None when it did not say


@dataclass(frozen=True)
class HoldingsSnapshot:
    holdings: tuple[SourceHolding, ...]
    as_of: date | None = None
    raw_pages: tuple[RawPage, ...] = ()
    unusable_rows: int = 0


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
        select_accounts: bool = False,
    ) -> LinkSession: ...

    def read_public_tokens(self, link_token: str) -> list[str]: ...

    def complete_link(self, public_token: str) -> LinkedItem: ...

    def item_status(self, access_token: str) -> ItemStatus: ...

    def list_accounts(self, access_token: str) -> list[LinkedAccount]: ...

    def fetch_transactions(
        self,
        access_token: str,
        start: date,
        end: date,
        account_ids: Sequence[str],
    ) -> TransactionsPage | NotReady: ...

    def fetch_holdings(
        self,
        access_token: str,
        account_ids: Sequence[str],
    ) -> HoldingsSnapshot: ...
