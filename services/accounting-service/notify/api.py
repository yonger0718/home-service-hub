"""Read-only HomeHub API client and the daily/weekly snapshots.

GET only: there is no method that can issue another verb, and no response body
or token ever reaches an exception message.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

import httpx

from .cycles import Calendar

PAGE = 500
CASE_CAP = 1000
SKIPPED_EVENT = "auto_pay_skipped"  # the only audit event the daily and the weekly read (debits.SKIPPED)
READ_DAYS = 120  # entries are read over [today − 120, today]
TZ = timezone(timedelta(hours=8))


class ApiError(Exception):
    def __init__(self, status: int | None, path: str, reason: str | None = None):
        super().__init__(f"{status} {path}" if status is not None else f"{path}: {reason}")
        self.status, self.path, self.reason = status, path, reason


class CappedRead(ApiError):
    """A capped list came back full and may hide rows the run needs."""


def _list_of_dicts(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(v, dict) for v in value)


class ReadClient:
    def __init__(self, client: httpx.Client, token: str):
        self._client = client
        self._headers = {"Authorization": f"Bearer {token}"}

    def _get(self, path: str, params: Any = None) -> Any:
        try:
            response = self._client.get(path, params=params, headers=self._headers)
        except httpx.HTTPError as exc:
            raise ApiError(None, path, type(exc).__name__) from None
        if response.status_code >= 400:
            raise ApiError(response.status_code, path)
        try:
            return response.json()
        except ValueError:
            raise ApiError(response.status_code, path, "invalid JSON") from None

    def settings(self) -> dict:
        return self._get("/settings/reconciliation")

    def reward_rules_active(self) -> dict:
        path = "/reward-rules"
        data = self._get(path, {"state": "active"})
        if not isinstance(data, dict) or not _list_of_dicts(data.get("accounts")):
            raise ApiError(None, path, "unexpected shape")
        return data

    def account_reward_rules(self, account_id: int) -> list[dict]:
        path = f"/accounts/{account_id}/reward-rules"
        data = self._get(path)
        rules = data.get("rules") if isinstance(data, dict) else data
        if not _list_of_dicts(rules):
            raise ApiError(None, path, "unexpected shape")
        return rules

    def calendar(self, date_from: date, date_to: date) -> Calendar:
        data = self._get("/calendar/business-days", {"from": date_from.isoformat(), "to": date_to.isoformat()})
        return Calendar(
            holidays=frozenset(date.fromisoformat(d) for d in data["holidays"]),
            workdays=frozenset(date.fromisoformat(d) for d in data["workdays"]),
            last_known_day=date.fromisoformat(data["last_known_day"]),
        )

    def accounts(self, as_of: date) -> list[dict]:
        return self._get("/accounts", {"include_archived": "false", "as_of": as_of.isoformat()})

    def statements(self, account_id: int) -> list[dict]:
        return self._get(f"/accounts/{account_id}/statements")

    def entries(self, account_ids: list[int], kind: str | None, date_from: date, date_to: date) -> list[dict]:
        """Every page of the matching entries; `kind=None` reads all kinds."""
        path, out, offset = "/entries", [], 0
        while True:
            params = [("account_id", str(i)) for i in account_ids] + ([("kind", kind)] if kind else []) + [
                ("date_from", date_from.isoformat()), ("date_to", date_to.isoformat()),
                ("limit", str(PAGE)), ("offset", str(offset))]
            page = self._get(path, params)
            items = page["items"]
            out.extend(items)
            offset += len(items)
            if offset >= page["total"]:
                return out
            if not items:
                raise CappedRead(None, path, reason="entries page ended early")

    def pending_instances(self, until: date) -> list[dict]:
        return self._get("/schedules/instances", {"status": "pending", "until": until.isoformat()})

    def audit(self, limit: int = 1000, *, since: datetime | None = None, event: str | None = None) -> list[dict]:
        """Newest first. `since`/`event` narrow the page server-side (#201); an older API ignores them and returns
        the unfiltered newest page, which the §7 cap check still guards."""
        params: dict[str, str] = {"limit": str(limit)}
        if since is not None:
            params["since"] = since.isoformat()
        if event is not None:
            params["event"] = event
        return self._get("/reconciliation/audit", params)

    def open_cases(self, account_id: int) -> list[dict]:
        return self._get("/reconciliation/cases",
                         {"status": "open", "account_id": str(account_id), "limit": str(CASE_CAP)})

    def inbox(self) -> dict:
        return self._get("/reconciliation/inbox", {"limit": str(CASE_CAP)})

    def breakdown(self, date_from: date, date_to: date) -> dict:
        path = "/reports/breakdown"
        data = self._get(path, {"group_by": "category", "metric": "expense",
                                "date_from": date_from.isoformat(), "date_to": date_to.isoformat()})
        if not isinstance(data, dict) or not isinstance(data.get("totals"), dict) or not _list_of_dicts(data.get("rows")):
            raise ApiError(None, path, "unexpected shape")
        return data

    def budget_status(self, month: str) -> dict:
        path = "/reports/budgets/status"
        data = self._get(path, {"month": month})
        if not isinstance(data, dict) or not _list_of_dicts(data.get("budgets")):
            raise ApiError(None, path, "unexpected shape")
        return data


@dataclass(frozen=True)
class Snapshot:
    today: date
    settings: dict
    calendar: Calendar
    accounts: list[dict]
    statements: dict[int, list[dict]]
    payments: dict[int, list[dict]]
    source_entries: dict[int, list[dict]]
    pending: list[dict]
    audit: list[dict]
    open_cases: dict[int, list[dict]] = field(default_factory=dict)
    inbox: dict | None = None
    # every entry of each credit group (keyed by the master) over the read window, any kind; None = not read, and
    # then no cycle is ever judged quiet (debits.no_bill_expected)
    card_activity: dict[int, list[dict]] | None = None


def created_at_of(row: dict) -> datetime:
    value = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=TZ)


def _checked_audit(client: ReadClient, since: datetime) -> list[dict]:
    rows = client.audit(1000, since=since, event=SKIPPED_EVENT)
    if len(rows) >= 1000 and min(created_at_of(r) for r in rows) >= since:
        raise CappedRead(None, "/reconciliation/audit", reason="audit page full inside the window")
    return rows


def _groups(accounts: list[dict]) -> dict[int, list[int]]:
    """Credit accounts grouped under their master (combined_account_id); the master's own id is the key."""
    groups: dict[int, list[int]] = {}
    for a in accounts:
        if a.get("is_credit") and not a.get("is_archived"):
            master = a.get("combined_account_id") or a["id"]
            groups.setdefault(master, [master])
            if a["id"] != master:
                groups[master].append(a["id"])
    return groups


def _fetch(client: ReadClient, today: date, *, weekly: bool) -> Snapshot:
    settings = client.settings()
    calendar = client.calendar(today - timedelta(days=40), today + timedelta(days=60))
    accounts = [a for a in client.accounts(today) if not a.get("is_archived")]
    stmt_accounts = accounts if weekly else [a for a in accounts if a.get("is_credit")]
    statements = {a["id"]: client.statements(a["id"]) for a in stmt_accounts}
    start = today - timedelta(days=READ_DAYS)
    groups = _groups(accounts)
    payments = {m: client.entries(ids, "transfer_in", start, today) for m, ids in groups.items()}
    card_activity = {m: client.entries(ids, None, start, today) for m, ids in groups.items()}
    sources = sorted({a["auto_pay_account_id"] for a in accounts if a.get("is_credit") and a.get("auto_pay_account_id")})
    source_entries = {x: client.entries([x], "transfer_out", start, today) + client.entries([x], "expense", start, today)
                      for x in sources}
    pending = client.pending_instances(today + timedelta(days=60))
    since = (datetime.combine(today - timedelta(days=7), time(0), TZ) if weekly
             else datetime.combine(today - timedelta(days=1), time(6), TZ))
    audit = _checked_audit(client, since)
    open_cases: dict[int, list[dict]] = {}
    inbox = None
    if weekly:
        inbox = client.inbox()
        if sum(len(a.get("items", [])) for a in inbox.get("accounts", [])) >= CASE_CAP:
            raise CappedRead(None, "/reconciliation/inbox", reason="inbox page full")
        for acct in inbox.get("accounts", []):
            if acct.get("items"):
                cases = client.open_cases(acct["id"])
                if len(cases) >= CASE_CAP:
                    raise CappedRead(None, "/reconciliation/cases", reason="cases page full")
                open_cases[acct["id"]] = cases
    return Snapshot(today, settings, calendar, accounts, statements, payments, source_entries, pending, audit,
                    open_cases, inbox, card_activity)


def fetch_daily(client: ReadClient, today: date) -> Snapshot:
    return _fetch(client, today, weekly=False)


def fetch_weekly(client: ReadClient, today: date) -> Snapshot:
    return _fetch(client, today, weekly=True)


Period = tuple[date, date]


def finance_windows(today: date) -> tuple[Period, Period, Period]:
    """(W, B, M): the last 7 days, the 28 days before them, and the month to date, all ending yesterday."""
    yesterday = today - timedelta(days=1)
    return ((today - timedelta(days=7), yesterday), (today - timedelta(days=35), today - timedelta(days=8)),
            (yesterday.replace(day=1), yesterday))


@dataclass(frozen=True)
class FinanceSnapshot:
    week: dict      # BreakdownOut over W, group_by=category
    baseline: dict  # BreakdownOut over B, group_by=category
    month: dict     # BreakdownOut over M, group_by=category
    budgets: dict   # BudgetStatusListOut for the month of M


def fetch_finance(client: ReadClient, today: date) -> FinanceSnapshot:
    week, baseline, month = finance_windows(today)
    return FinanceSnapshot(client.breakdown(*week), client.breakdown(*baseline), client.breakdown(*month),
                           client.budget_status(month[0].strftime("%Y-%m")))
