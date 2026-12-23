"""Read-only look at the accounting service: is a deposit the source reports there as a transfer in?

Informational only. The portfolio service never writes to the accounting service, and nothing here decides
whether a row is posted. Amounts are not expected to be equal: the transfer was converted from another
currency and may have paid fees on the way.

Off unless all three settings are present:

- ``BROKER_ACCOUNTING_URL``: base address of the accounting API;
- ``BROKER_ACCOUNTING_TOKEN_FILE``: file holding a token that may read it;
- ``BROKER_ACCOUNTING_ACCOUNTS``: which accounting account stands for a broker, as ``BROKER:id`` pairs
  separated by commas.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

import requests

WINDOW_DAYS = 5
_TIMEOUT_SECONDS = 10

MATCHED = "matched"
AMOUNT_DIFFERS = "amount_differs"
NOT_FOUND = "not_found"
NOT_CONFIGURED = "not_configured"
UNAVAILABLE = "unavailable"

# (base url, token, query parameters) -> the entries of the answer
Fetch = Callable[[str, str, Mapping[str, object]], list[dict]]


@dataclass(frozen=True)
class Deposit:
    staged_id: int
    day: date
    amount: Decimal     # positive
    currency: str


@dataclass(frozen=True)
class AccountingLine:
    staged_id: int
    outcome: str
    account_id: int | None = None
    entry_date: date | None = None      # of the transfer found
    difference: Decimal | None = None   # accounting amount minus the deposit, when they differ
    candidates: int = 0
    detail: str | None = None           # why it is not configured or not available


def _accounts(raw: str) -> dict[str, int]:
    accounts: dict[str, int] = {}
    for part in raw.split(","):
        broker, _, account = part.strip().partition(":")
        if broker and account.strip().isdigit():
            accounts[broker.strip().upper()] = int(account)
    return accounts


def _http_fetch(base_url: str, token: str, params: Mapping[str, object]) -> list[dict]:
    response = requests.get(
        f"{base_url.rstrip('/')}/entries",
        params=dict(params),
        headers={"Authorization": f"Bearer {token}"},
        timeout=_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    body = response.json()
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list):
        raise ValueError("unexpected answer")
    return [item for item in items if isinstance(item, dict)]


def _entry(item: dict, currency: str) -> tuple[date, Decimal] | None:
    try:
        if str(item.get("currency", "")).upper() != currency:
            return None
        return date.fromisoformat(str(item["entry_date"])), abs(Decimal(str(item["amount"])))
    except (KeyError, ValueError, InvalidOperation):
        return None


def check_deposits(
    broker: str,
    deposits: Sequence[Deposit],
    *,
    environ: Mapping[str, str] | None = None,
    fetch: Fetch | None = None,
) -> tuple[AccountingLine, ...]:
    """One line per deposit. Never raises: a deposit that could not be looked up says so."""
    if not deposits:
        return ()
    env = os.environ if environ is None else environ
    base_url = (env.get("BROKER_ACCOUNTING_URL") or "").strip()
    token_file = (env.get("BROKER_ACCOUNTING_TOKEN_FILE") or "").strip()
    account_id = _accounts(env.get("BROKER_ACCOUNTING_ACCOUNTS") or "").get(broker.upper())

    def every(outcome: str, detail: str) -> tuple[AccountingLine, ...]:
        return tuple(
            AccountingLine(staged_id=deposit.staged_id, outcome=outcome, account_id=account_id, detail=detail)
            for deposit in deposits
        )

    if not base_url or not token_file:
        return every(NOT_CONFIGURED, "the accounting address or token file is not set")
    if account_id is None:
        return every(NOT_CONFIGURED, f"no accounting account is named for {broker}")
    try:
        with open(token_file, encoding="utf-8") as handle:
            token = handle.read().strip()
    except (OSError, ValueError) as exc:  # ValueError: the file is not text
        return every(UNAVAILABLE, f"token file: {type(exc).__name__}")
    if not token:
        return every(UNAVAILABLE, "token file is empty")

    lines = []
    for deposit in deposits:
        params = {
            "account_id": account_id,
            "kind": "transfer_in",
            "date_from": (deposit.day - timedelta(days=WINDOW_DAYS)).isoformat(),
            "date_to": (deposit.day + timedelta(days=WINDOW_DAYS)).isoformat(),
            "limit": 100,
        }
        try:
            items = (fetch or _http_fetch)(base_url, token, params)
        except Exception as exc:  # noqa: BLE001 - informational; the message may carry the address, the class does not
            lines.append(AccountingLine(
                staged_id=deposit.staged_id, outcome=UNAVAILABLE, account_id=account_id,
                detail=type(exc).__name__,
            ))
            continue
        entries = [entry for entry in (_entry(item, deposit.currency) for item in items) if entry is not None]
        same = [entry for entry in entries if entry[1] == deposit.amount]
        if same:
            nearest = min(same, key=lambda entry: abs((entry[0] - deposit.day).days))
            lines.append(AccountingLine(
                staged_id=deposit.staged_id, outcome=MATCHED, account_id=account_id,
                entry_date=nearest[0], candidates=len(entries),
            ))
        elif entries:
            nearest = min(entries, key=lambda entry: (abs((entry[0] - deposit.day).days), abs(entry[1] - deposit.amount)))
            lines.append(AccountingLine(
                staged_id=deposit.staged_id, outcome=AMOUNT_DIFFERS, account_id=account_id,
                entry_date=nearest[0], difference=nearest[1] - deposit.amount, candidates=len(entries),
            ))
        else:
            lines.append(AccountingLine(staged_id=deposit.staged_id, outcome=NOT_FOUND, account_id=account_id))
    return tuple(lines)
