"""The provider side of the card feed: one page of the transaction feed, and a whole update read page by page.

Nothing here touches the database. Numbers arrive as ``Decimal`` (the shared client parses them so) and are never
rounded; the provider's amount is positive for money leaving the account and is turned once, here, so a purchase
is negative like every ledger expense.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from shared_lib.plaid_link.client import PlaidApiError, PlaidClient, PlaidTransportError
from shared_lib.plaid_link.link import (
    ExchangedItem,
    HostedLink,
    ItemStatus,
    LinkedAccount,
    exchange_public_token,
    item_status,
    list_accounts,
    read_public_tokens,
)

from .settings import SYNC_ENDPOINT

PAGE_SIZE = 500  # the endpoint's maximum
MAX_PAGES = 400  # far beyond two years of one card; a feed that never ends is an error, not a loop
HISTORY_DAYS_REQUESTED = 730  # maximum transaction history depth fixed at Link
MUTATION_DURING_PAGINATION = "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"
NOT_READY = "NOT_READY"
UPDATE_STATUSES = frozenset(
    {"TRANSACTIONS_UPDATE_STATUS_UNKNOWN", NOT_READY, "INITIAL_UPDATE_COMPLETE", "HISTORICAL_UPDATE_COMPLETE"}
)
BAD_RESPONSE = "bad_response"
TOO_MANY_PAGES = "too_many_pages"
UNKEYED_ROW = "unkeyed_row"

_MAX_ID = 128
_MAX_TEXT = 500
_AMOUNT_SCALE = -4            # feed_transaction.amount is Numeric(20, 4)
_AMOUNT_LIMIT = Decimal(10) ** 16
_CURRENCY = re.compile(r"[A-Z0-9]{2,8}")


@dataclass(frozen=True)
class RawPage:
    seq: int
    endpoint: str
    text: str = field(repr=False)


@dataclass(frozen=True)
class FeedRow:
    """One provider transaction as read. ``bad_fields`` names what could not be read; such a field is None."""

    provider_transaction_id: str | None
    provider_account_id: str | None
    pending: bool
    pending_transaction_id: str | None
    authorized_date: date | None
    provider_date: date | None
    amount: Decimal | None  # ledger sign
    currency: str | None
    merchant: str | None
    description: str | None
    category: str | None
    category_detail: str | None
    bad_fields: tuple[str, ...] = ()

    @property
    def keyed(self) -> bool:
        return self.provider_transaction_id is not None and self.provider_account_id is not None


@dataclass(frozen=True)
class RemovedRow:
    provider_transaction_id: str | None
    provider_account_id: str | None


@dataclass(frozen=True)
class FeedPage:
    added: tuple[FeedRow, ...]
    modified: tuple[FeedRow, ...]
    removed: tuple[RemovedRow, ...]
    next_cursor: str
    has_more: bool
    update_status: str | None
    raw: RawPage


@dataclass(frozen=True)
class Changes:
    """A whole update: every page from one start cursor until the provider said there is no more.

    ``complete`` False: the update could not be read to its end; ``error_code`` says why and nothing of it may be
    applied. ``raw_pages`` holds every answer that arrived, of an abandoned attempt too.
    """

    added: tuple[FeedRow, ...] = ()
    modified: tuple[FeedRow, ...] = ()
    removed: tuple[RemovedRow, ...] = ()
    next_cursor: str | None = None
    update_status: str | None = None
    pages: int = 0
    restarts: int = 0
    raw_pages: tuple[RawPage, ...] = ()
    complete: bool = True
    error_code: str | None = None


def _text(value: Any, limit: int = _MAX_TEXT) -> str | None:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        return None
    return value.strip()[:limit]


def _identifier(value: Any) -> str | None:
    if not isinstance(value, str) or not value or len(value) > _MAX_ID or "\x00" in value:
        return None
    return value


def _iso_date(value: Any) -> date | None:
    if not isinstance(value, str) or len(value) != 10 or value[4] != "-" or value[7] != "-":
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _ledger_amount(value: Any) -> Decimal | None:
    """The provider's amount in ledger sign, or None when it is not a number the amount column holds exactly."""
    if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
        return None
    number = Decimal(value)
    if not number.is_finite() or number.as_tuple().exponent < _AMOUNT_SCALE or abs(number) >= _AMOUNT_LIMIT:
        return None
    return Decimal("0") if number == 0 else -number


def parse_row(raw: Any) -> FeedRow:
    """Read one transaction object. Never raises: what cannot be read is named in ``bad_fields``."""
    if not isinstance(raw, dict):
        raw = {}
    bad: list[str] = []

    pending = raw.get("pending")
    if not isinstance(pending, bool):
        bad.append("pending")
        pending = False

    amount = _ledger_amount(raw.get("amount"))
    if amount is None:
        bad.append("amount")

    currency = raw.get("iso_currency_code") or raw.get("unofficial_currency_code")
    if not isinstance(currency, str) or not _CURRENCY.fullmatch(currency):
        bad.append("currency")
        currency = None

    provider_date = _iso_date(raw.get("date"))
    if provider_date is None:
        bad.append("date")

    authorized_raw = raw.get("authorized_date")
    authorized = _iso_date(authorized_raw)
    if authorized_raw is not None and authorized is None:
        bad.append("authorized_date")

    pending_id_raw = raw.get("pending_transaction_id")
    pending_id = _identifier(pending_id_raw)
    if pending_id_raw is not None and pending_id is None:
        bad.append("pending_transaction_id")

    category = raw.get("personal_finance_category")
    if not isinstance(category, dict):
        category = {}

    return FeedRow(
        provider_transaction_id=_identifier(raw.get("transaction_id")),
        provider_account_id=_identifier(raw.get("account_id")),
        pending=pending,
        pending_transaction_id=pending_id,
        authorized_date=authorized,
        provider_date=provider_date,
        amount=amount,
        currency=currency,
        merchant=_text(raw.get("merchant_name")),
        description=_text(raw.get("name")),
        category=_text(category.get("primary"), 96),
        category_detail=_text(category.get("detailed"), 128),
        bad_fields=tuple(bad),
    )


def _rows(data: dict[str, Any], key: str) -> list[Any]:
    value = data.get(key)
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise PlaidTransportError(SYNC_ENDPOINT, BAD_RESPONSE)
    return value


def _required_str(data: dict[str, Any], key: str, path: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise PlaidTransportError(path, BAD_RESPONSE)
    return value


class PlaidCardSource:
    """The card feed's view of the provider: hosted link, item state, the account list, and the transaction feed."""

    name = "plaid"

    def __init__(self, client: PlaidClient) -> None:
        self._client = client

    @property
    def env(self) -> str:
        return self._client.env

    def __repr__(self) -> str:
        return f"PlaidCardSource(env={self._client.env!r})"

    def create_link(
        self,
        *,
        client_user_id: str,
        access_token: str | None = None,
        url_lifetime_seconds: int = 3600,
        select_accounts: bool = False,
    ) -> HostedLink:
        """Create a Hosted Link session: new credit-card link (transactions, 730 days) or update mode."""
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
            body["products"] = ["transactions"]
            body["transactions"] = {"days_requested": HISTORY_DAYS_REQUESTED}
        resp = self._client.post("/link/token/create", body)
        data = resp.data
        return HostedLink(
            link_token=_required_str(data, "link_token", "/link/token/create"),
            hosted_link_url=_required_str(data, "hosted_link_url", "/link/token/create"),
            expiration=str(data.get("expiration") or ""),
        )

    def read_public_tokens(self, link_token: str) -> list[str]:
        return read_public_tokens(self._client, link_token)

    def exchange_public_token(self, public_token: str) -> ExchangedItem:
        return exchange_public_token(self._client, public_token)

    def item_status(self, access_token: str) -> ItemStatus:
        return item_status(self._client, access_token)

    def list_accounts(self, access_token: str) -> list[LinkedAccount]:
        return list_accounts(self._client, access_token)

    def fetch_page(self, access_token: str, cursor: str | None, seq: int = 0) -> FeedPage:
        """One page after ``cursor`` (None: from the beginning). An answer without the fields the feed depends on
        is an unreadable answer (``PlaidTransportError``), never a short page."""
        body: dict[str, Any] = {"access_token": access_token, "count": PAGE_SIZE}
        if cursor:
            body["cursor"] = cursor
        resp = self._client.post(SYNC_ENDPOINT, body)
        data = resp.data
        added, modified, removed = _rows(data, "added"), _rows(data, "modified"), _rows(data, "removed")
        has_more, next_cursor = data.get("has_more"), data.get("next_cursor")
        if not isinstance(has_more, bool) or not isinstance(next_cursor, str):
            raise PlaidTransportError(SYNC_ENDPOINT, BAD_RESPONSE)
        status = data.get("transactions_update_status")
        return FeedPage(
            added=tuple(parse_row(row) for row in added),
            modified=tuple(parse_row(row) for row in modified),
            removed=tuple(
                RemovedRow(_identifier(row.get("transaction_id")), _identifier(row.get("account_id")))
                for row in removed
            ),
            next_cursor=next_cursor,
            has_more=has_more,
            update_status=status if status in UPDATE_STATUSES else None,
            raw=RawPage(seq=seq, endpoint=SYNC_ENDPOINT, text=resp.text),
        )


def read_changes(source: PlaidCardSource, access_token: str, start_cursor: str | None) -> Changes:
    """Read one whole update from ``start_cursor``.

    The provider asks for every page of an update before any of it is kept, and for the whole loop to start again
    from its first cursor when the data changed while paging. That restart happens once; a second change, or any
    other failure, ends the read as not complete. So does an update that holds rows and ends without a cursor.
    Nothing is raised for a provider or transport failure: the code is returned, with the pages that did arrive.
    """
    raw_pages: list[RawPage] = []
    restarts = 0
    while True:
        added: list[FeedRow] = []
        modified: list[FeedRow] = []
        removed: list[RemovedRow] = []
        cursor = start_cursor
        pages = 0
        status: str | None = None

        def stopped(code: str) -> Changes:
            return Changes(
                pages=pages, restarts=restarts, raw_pages=tuple(raw_pages), update_status=status,
                complete=False, error_code=code,
            )

        try:
            while True:
                if pages >= MAX_PAGES:
                    return stopped(TOO_MANY_PAGES)
                page = source.fetch_page(access_token, cursor, seq=len(raw_pages))
                raw_pages.append(page.raw)
                pages += 1
                status = page.update_status or status
                added.extend(page.added)
                modified.extend(page.modified)
                removed.extend(page.removed)
                if not page.has_more:
                    cursor = page.next_cursor
                    break
                if not page.next_cursor or page.next_cursor == cursor:
                    # "More" with nowhere to go on from would be the same page for ever.
                    return stopped(BAD_RESPONSE)
                cursor = page.next_cursor
        except PlaidApiError as exc:
            if exc.error_code == MUTATION_DURING_PAGINATION and restarts == 0:
                restarts += 1
                continue
            return stopped(exc.error_code)
        except PlaidTransportError as exc:
            return stopped(exc.kind)

        if not cursor and (added or modified or removed):
            # Rows without a cursor to go on from: applying them would leave the old cursor in place, and the
            # next run would be handed the same rows as new. Only an update with nothing in it may end like this.
            return stopped(BAD_RESPONSE)
        if any(not row.keyed for row in added + modified) or any(
            row.provider_transaction_id is None for row in removed
        ):
            # A row that cannot be told from another cannot be stored, and moving the cursor past it would lose it.
            return stopped(UNKEYED_ROW)
        return Changes(
            added=tuple(added), modified=tuple(modified), removed=tuple(removed), next_cursor=cursor or None,
            update_status=status, pages=pages, restarts=restarts, raw_pages=tuple(raw_pages),
        )
