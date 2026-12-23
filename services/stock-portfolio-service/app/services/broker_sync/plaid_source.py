"""Plaid implementation of BrokerSource."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from shared_lib.plaid_link import link as plaid_link
from shared_lib.plaid_link.client import PlaidApiError, PlaidClient, PlaidTransportError
from shared_lib.plaid_link.link import ItemStatus, LinkedAccount

from .securities import cash_currency
from .source import (
    HoldingsSnapshot,
    LinkedItem,
    LinkMode,
    LinkSession,
    NotReady,
    RawPage,
    SourceHolding,
    SourceTransaction,
    TransactionsPage,
)

TRANSACTIONS_ENDPOINT = "/investments/transactions/get"
HOLDINGS_ENDPOINT = "/investments/holdings/get"
TRANSACTIONS_PAGE_SIZE = 500
PAGINATION_INCONSISTENT = "pagination_inconsistent"

# The Plaid institution each ledger broker must be linked to. A connection whose Item belongs to
# any other institution (or to a broker missing here) is never verified.
INSTITUTION_BY_BROKER: dict[str, str] = {
    "SCHWAB": "ins_11",
    "FIRSTRADE": "ins_120188",
}

# Plaid (type, subtype) -> internal staging kind. Unmapped pairs become "unknown" and are never guessed.
KIND_BY_TYPE_SUBTYPE: dict[tuple[str, str], str] = {
    ("buy", "buy"): "buy",
    ("sell", "sell"): "sell",
    ("cash", "dividend"): "dividend",
    ("cash", "qualified dividend"): "dividend",
    ("cash", "non-qualified dividend"): "dividend",
    ("cash", "interest"): "interest",
    ("cash", "deposit"): "deposit",
    ("cash", "contribution"): "deposit",
    ("cash", "withdrawal"): "withdrawal",
    ("cash", "tax"): "tax",
    ("cash", "tax withheld"): "tax",
    ("cash", "non-resident tax"): "tax",
    ("fee", "tax"): "tax",
    ("fee", "tax withheld"): "tax",
    ("fee", "non-resident tax"): "tax",
    ("fee", "account fee"): "fee",
    ("fee", "management fee"): "fee",
    ("fee", "legal fee"): "fee",
    ("fee", "transfer fee"): "fee",
    ("fee", "trust fee"): "fee",
    ("fee", "miscellaneous fee"): "fee",
    ("fee", "margin expense"): "fee",
}


TRANSFER = ("transfer", "transfer")
# The only currency a transfer is booked in on its own; any other goes to review.
TRANSFER_DEPOSIT_CURRENCY = "USD"


@dataclass(frozen=True)
class Security:
    ticker: str | None
    name: str | None
    type: str | None


def map_transaction_kind(source_type: str | None, source_subtype: str | None) -> str:
    if not isinstance(source_type, str) or not isinstance(source_subtype, str):
        return "unknown"
    return KIND_BY_TYPE_SUBTYPE.get((source_type.lower(), source_subtype.lower()), "unknown")


def transfer_kind(
    *,
    security_id: Any,
    security: Security | None,
    quantity: Decimal | None,
    amount: Decimal | None,
    currency: str | None,
) -> str:
    """The kind of a (transfer, transfer) row: ``deposit`` for money coming in, else ``unknown`` (review).

    A deposit is a US dollar row with quantity exactly 0 and a negative amount (the source's sign for money
    received), that names no security or names plain cash in the row's own currency. A positive amount, any
    quantity, any other security and anything that cannot be read stay ``unknown``: nothing is guessed.
    """
    if currency != TRANSFER_DEPOSIT_CURRENCY:
        return "unknown"
    if quantity is None or quantity != 0:
        return "unknown"
    if amount is None or not amount < 0:
        return "unknown"
    if security_id is None:
        return "deposit"
    if security is None or cash_currency(security.type, security.ticker) != currency:
        return "unknown"
    return "deposit"


def classify_transaction(
    source_type: str | None,
    source_subtype: str | None,
    *,
    security_id: Any,
    security: Security | None,
    quantity: Decimal | None,
    amount: Decimal | None,
    currency: str | None,
) -> str:
    """The internal kind of a source row. ``security`` is the one ``security_id`` names, None when not found."""
    if (
        isinstance(source_type, str)
        and isinstance(source_subtype, str)
        and (source_type.lower(), source_subtype.lower()) == TRANSFER
    ):
        return transfer_kind(
            security_id=security_id, security=security, quantity=quantity, amount=amount, currency=currency
        )
    return map_transaction_kind(source_type, source_subtype)


def _require_account_ids(account_ids: Sequence[str]) -> list[str]:
    if not account_ids:
        raise ValueError("account_ids must be a non-empty sequence")
    ids = list(account_ids)
    if any(not isinstance(a, str) or not a for a in ids):
        raise ValueError("account_ids must contain non-empty strings")
    return ids


def _to_decimal(value: Any, field: str, bad: list[str] | None = None) -> Decimal | None:
    """A JSON number as a Decimal, exactly as parsed. Never rounds, never guesses.

    Anything that is not a number (a string, a bool, a float that slipped past the parser) is
    not converted: the field name goes into `bad` so the caller can set that one row aside.
    """
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return Decimal(value)
    if bad is None:
        raise ValueError(f"unexpected numeric type for {field}: {type(value).__name__}")
    bad.append(field)
    return None


def _parse_iso_date(value: Any) -> date | None:
    if not isinstance(value, str) or len(value) != 10 or value[4] != "-" or value[7] != "-":
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _index_securities(data: dict[str, Any]) -> dict[str, Security]:
    result: dict[str, Security] = {}
    for sec in data.get("securities") or []:
        if not isinstance(sec, dict):
            continue
        sec_id = sec.get("security_id")
        if not isinstance(sec_id, str) or not sec_id:
            continue
        ticker = sec.get("ticker_symbol")
        name = sec.get("name")
        sec_type = sec.get("type")
        result[sec_id] = Security(
            ticker=ticker if isinstance(ticker, str) else None,
            name=name if isinstance(name, str) else None,
            type=sec_type if isinstance(sec_type, str) and sec_type else None,
        )
    return result


def _parse_transaction_row(
    raw_row: dict[str, Any],
    securities: dict[str, Security],
) -> SourceTransaction:
    sec_id = raw_row.get("security_id")
    security = securities.get(sec_id) if isinstance(sec_id, str) else None

    raw_tx_id = raw_row.get("investment_transaction_id")
    tx_id = raw_tx_id if isinstance(raw_tx_id, str) else None

    raw_acct_id = raw_row.get("account_id")
    acct_id = raw_acct_id if isinstance(raw_acct_id, str) else None

    raw_type = raw_row.get("type")
    source_type = raw_type if isinstance(raw_type, str) else None

    raw_subtype = raw_row.get("subtype")
    source_subtype = raw_subtype if isinstance(raw_subtype, str) else None

    raw_currency = raw_row.get("iso_currency_code")
    currency = raw_currency if isinstance(raw_currency, str) else None

    raw_date = raw_row.get("date")
    posting_date = raw_date if isinstance(raw_date, str) else None

    raw_dt = raw_row.get("transaction_datetime")
    transaction_datetime = raw_dt if isinstance(raw_dt, str) else None

    bad: list[str] = []
    quantity = _to_decimal(raw_row.get("quantity"), "quantity", bad)
    price = _to_decimal(raw_row.get("price"), "price", bad)
    amount = _to_decimal(raw_row.get("amount"), "amount", bad)
    fees = _to_decimal(raw_row.get("fees"), "fees", bad)
    return SourceTransaction(
        source_transaction_id=tx_id,
        source_account_id=acct_id,
        source_type=source_type,
        source_subtype=source_subtype,
        kind=classify_transaction(
            source_type,
            source_subtype,
            security_id=sec_id,
            security=security,
            quantity=quantity,
            amount=amount,
            currency=currency,
        ),
        symbol=security.ticker if security else None,
        security_name=security.name if security else None,
        quantity=quantity,
        price=price,
        amount=amount,
        fees=fees,
        currency=currency,
        posting_date=posting_date,
        transaction_datetime=transaction_datetime,
        raw_json=json.dumps(raw_row, default=str, sort_keys=True),
        bad_fields=tuple(bad),
        security_type=security.type if security else None,
    )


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
        select_accounts: bool = False,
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
            select_accounts=select_accounts,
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
        access_token: str,
        start: date,
        end: date,
        account_ids: Sequence[str],
    ) -> TransactionsPage | NotReady:
        ids = _require_account_ids(account_ids)
        all_rows: list[SourceTransaction] = []
        raw_pages: list[RawPage] = []
        seen_ids: set[str] = set()
        expected_total: int | None = None
        seq = 0

        while True:
            body: dict[str, Any] = {
                "access_token": access_token,
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
                "options": {
                    "count": TRANSACTIONS_PAGE_SIZE,
                    "offset": len(all_rows),
                    "account_ids": ids,
                },
            }
            try:
                resp = self._client.post(TRANSACTIONS_ENDPOINT, body)
            except PlaidApiError as exc:
                if seq == 0:
                    if exc.error_code == "PRODUCT_NOT_READY":
                        return NotReady(reason=exc.error_code)
                    raise
                return TransactionsPage(
                    transactions=tuple(all_rows),
                    total_transactions=expected_total or 0,
                    raw_pages=tuple(raw_pages),
                    complete=False,
                    error_code=exc.error_code,
                )
            except PlaidTransportError as exc:
                if seq == 0:
                    raise
                return TransactionsPage(
                    transactions=tuple(all_rows),
                    total_transactions=expected_total or 0,
                    raw_pages=tuple(raw_pages),
                    complete=False,
                    error_code=exc.kind,
                )

            raw_pages.append(RawPage(seq=seq, endpoint=TRANSACTIONS_ENDPOINT, text=resp.text))
            seq += 1

            data = resp.data
            page_total = data.get("total_investment_transactions")
            if not isinstance(page_total, int) or isinstance(page_total, bool) or page_total < 0:
                return TransactionsPage(
                    transactions=tuple(all_rows),
                    total_transactions=expected_total or 0,
                    raw_pages=tuple(raw_pages),
                    complete=False,
                    error_code=PAGINATION_INCONSISTENT,
                )

            if expected_total is None:
                expected_total = page_total
            elif page_total != expected_total:
                return TransactionsPage(
                    transactions=tuple(all_rows),
                    total_transactions=expected_total,
                    raw_pages=tuple(raw_pages),
                    complete=False,
                    error_code=PAGINATION_INCONSISTENT,
                )

            page_txs = data.get("investment_transactions")
            if not isinstance(page_txs, list):
                return TransactionsPage(
                    transactions=tuple(all_rows),
                    total_transactions=expected_total,
                    raw_pages=tuple(raw_pages),
                    complete=False,
                    error_code=PAGINATION_INCONSISTENT,
                )

            if len(page_txs) == 0:
                if len(all_rows) == expected_total:
                    return TransactionsPage(
                        transactions=tuple(all_rows),
                        total_transactions=expected_total,
                        raw_pages=tuple(raw_pages),
                        complete=True,
                        error_code=None,
                    )
                return TransactionsPage(
                    transactions=tuple(all_rows),
                    total_transactions=expected_total,
                    raw_pages=tuple(raw_pages),
                    complete=False,
                    error_code=PAGINATION_INCONSISTENT,
                )

            if len(all_rows) + len(page_txs) > expected_total:
                return TransactionsPage(
                    transactions=tuple(all_rows),
                    total_transactions=expected_total,
                    raw_pages=tuple(raw_pages),
                    complete=False,
                    error_code=PAGINATION_INCONSISTENT,
                )

            securities = _index_securities(data)
            for raw_row in page_txs:
                if not isinstance(raw_row, dict):
                    return TransactionsPage(
                        transactions=tuple(all_rows),
                        total_transactions=expected_total,
                        raw_pages=tuple(raw_pages),
                        complete=False,
                        error_code=PAGINATION_INCONSISTENT,
                    )
                tx = _parse_transaction_row(raw_row, securities)
                if tx.source_transaction_id:
                    if tx.source_transaction_id in seen_ids:
                        return TransactionsPage(
                            transactions=tuple(all_rows),
                            total_transactions=expected_total,
                            raw_pages=tuple(raw_pages),
                            complete=False,
                            error_code=PAGINATION_INCONSISTENT,
                        )
                    seen_ids.add(tx.source_transaction_id)
                all_rows.append(tx)

            if len(all_rows) == expected_total:
                return TransactionsPage(
                    transactions=tuple(all_rows),
                    total_transactions=expected_total,
                    raw_pages=tuple(raw_pages),
                    complete=True,
                    error_code=None,
                )

    def fetch_holdings(
        self,
        access_token: str,
        account_ids: Sequence[str],
    ) -> HoldingsSnapshot:
        ids = _require_account_ids(account_ids)
        resp = self._client.post(
            HOLDINGS_ENDPOINT,
            {
                "access_token": access_token,
                "options": {"account_ids": ids},
            },
        )
        raw_page = RawPage(seq=0, endpoint=HOLDINGS_ENDPOINT, text=resp.text)
        data = resp.data
        securities = _index_securities(data)
        holdings: list[SourceHolding] = []
        latest_as_of: date | None = None
        unusable = 0  # rows that cannot be stored as they are; the raw page still holds them

        for raw_row in data.get("holdings") or []:
            if not isinstance(raw_row, dict):
                unusable += 1
                continue
            acct_id = raw_row.get("account_id")
            if not isinstance(acct_id, str) or not acct_id:
                unusable += 1
                continue
            sec_id = raw_row.get("security_id")
            security = securities.get(sec_id) if isinstance(sec_id, str) else None
            bad: list[str] = []
            qty = _to_decimal(raw_row.get("quantity"), "quantity", bad)
            cost_basis = _to_decimal(raw_row.get("cost_basis"), "cost_basis", bad)
            institution_price = _to_decimal(raw_row.get("institution_price"), "institution_price", bad)
            institution_value = _to_decimal(raw_row.get("institution_value"), "institution_value", bad)
            as_of = _parse_iso_date(raw_row.get("institution_price_as_of"))
            if as_of is not None and (latest_as_of is None or as_of > latest_as_of):
                latest_as_of = as_of
            raw_currency = raw_row.get("iso_currency_code")
            currency = raw_currency if isinstance(raw_currency, str) and raw_currency else None
            holdings.append(
                SourceHolding(
                    source_account_id=acct_id,
                    symbol=security.ticker if security else None,
                    security_name=security.name if security else None,
                    quantity=qty,
                    cost_basis=cost_basis,
                    institution_price=institution_price,
                    institution_value=institution_value,
                    institution_price_as_of=as_of,
                    currency=currency,
                    bad_fields=tuple(bad),
                    raw_json=json.dumps(raw_row, default=str, sort_keys=True),
                    security_type=security.type if security else None,
                )
            )

        return HoldingsSnapshot(
            holdings=tuple(holdings),
            as_of=latest_as_of,
            raw_pages=(raw_page,),
            unusable_rows=unusable,
        )
