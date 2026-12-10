"""The weekly finance summary (pure): `FinanceSnapshot` + `Snapshot` -> `FinanceReport`, no I/O."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from .api import FinanceSnapshot, Snapshot, finance_windows
from .config import NotifyConfig
from .debits import upcoming

MAX_ANOMALIES = 3
UNUSUAL_RATIO = Decimal("1.5")
UNCATEGORISED = "未分類"
SCHEDULED_DAYS = 7


@dataclass(frozen=True)
class Anomaly:
    label: str
    amount: Decimal       # this week's expense of the category
    usual: Decimal        # its 4-week average; 0 = no baseline


@dataclass(frozen=True)
class BudgetFlag:
    label: str
    ratio: float
    over: bool


@dataclass(frozen=True)
class FinanceReport:
    week: tuple[date, date]
    month: tuple[date, date]          # M; its end is printed in the month header
    week_expense: Decimal
    week_average: Decimal
    week_income: Decimal
    anomalies: list[Anomaly]
    month_expense: Decimal            # positive magnitude
    month_income: Decimal
    month_net: Decimal                # signed
    budget_flags: list[BudgetFlag]
    budgets_on_pace: int
    time_progress: float | None       # None = there are no budgets
    debit_count: int
    auto_debit_count: int             # how many of them are cls == "auto"; the balance sentence exists only when > 0
    debit_total: Decimal              # main-currency cards only
    debit_foreign: list[tuple[str, Decimal]]   # (currency, amount) per foreign currency, sorted
    scheduled_count: int
    scheduled_total: Decimal
    shortfalls: list[tuple[str, Decimal | None]]
    net_worth: Decimal
    net_worth_change: Decimal | None
    net_worth_missing: int
    open_cases: int
    missing_rates: list[str]


def _dec(value) -> Decimal:
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError("not a finite number")
    return number


def _anomalies(fin: FinanceSnapshot, cfg: NotifyConfig) -> list[Anomaly]:
    usual_by_key = {r["key"]: _dec(r["amount"]) / 4 for r in fin.baseline["rows"]}
    found = []
    for row in fin.week["rows"]:
        # a baseline of refunds only is no baseline
        amount, usual = _dec(row["amount"]), max(usual_by_key.get(row["key"], Decimal(0)), Decimal(0))
        if usual > 0:
            unusual = amount >= UNUSUAL_RATIO * usual and amount - usual >= cfg.weekly_anomaly_min
        else:
            unusual = amount >= cfg.weekly_anomaly_min
        if unusual:
            found.append(Anomaly(row["label"] or UNCATEGORISED, amount, usual))
    found.sort(key=lambda a: (-(a.amount - a.usual), a.label))
    return found[:MAX_ANOMALIES]


def _budgets(fin: FinanceSnapshot, cfg: NotifyConfig) -> tuple[list[BudgetFlag], int, float | None]:
    rows = fin.budgets["budgets"]
    if not rows:
        return [], 0, None
    progress = _dec(fin.budgets["time_progress"])
    lead = _dec(cfg.weekly_budget_lead)
    flags = []
    for row in rows:
        ratio = _dec(row["ratio"])
        ahead = row["scope"] in ("total", "category") and ratio - progress > lead
        if row["over"] or ahead:
            flags.append(BudgetFlag(row["label"], float(ratio), bool(row["over"])))
    return flags, len(rows) - len(flags), float(progress)


def _scheduled(snap: Snapshot, main: str) -> tuple[int, Decimal]:
    last = snap.today + timedelta(days=SCHEDULED_DAYS - 1)
    count, total = 0, Decimal(0)
    for inst in snap.pending:
        if not snap.today <= date.fromisoformat(str(inst["due_date"])) <= last:
            continue
        outflows = [ln for ln in inst["lines"]
                    if _dec(ln["amount"]) < 0 and not ln.get("to_account_id") and ln["kind"] != "receivable"]
        if not outflows:
            continue
        count += 1
        total += sum((-_dec(ln["amount"]) for ln in outflows if ln["currency"] == main), Decimal(0))
    return count, total


def build_finance(fin: FinanceSnapshot, snap: Snapshot, cfg: NotifyConfig, *,
                  last_net_worth: Decimal | None, open_cases: int) -> FinanceReport:
    main = fin.week["currency"]
    week, _, month = finance_windows(snap.today)
    month_expense, month_income = _dec(fin.month["totals"]["expense"]), _dec(fin.month["totals"]["income"])
    flags, on_pace, progress = _budgets(fin, cfg)

    up = upcoming(snap, cfg)
    debit_total, foreign = Decimal(0), {}
    for it in up.items:
        figure = it.amount if it.cls == "auto" else it.amount - it.paid
        if it.currency == main:
            debit_total += figure
        else:
            foreign[it.currency] = foreign.get(it.currency, Decimal(0)) + figure
    scheduled_count, scheduled_total = _scheduled(snap, main)

    held = [a for a in snap.accounts if a.get("include_in_total")]
    net_worth = sum((_dec(a["balance_main"]) for a in held if a.get("balance_main") is not None), Decimal(0))
    return FinanceReport(
        week=week, month=month,
        week_expense=_dec(fin.week["totals"]["expense"]),
        week_average=_dec(fin.baseline["totals"]["expense"]) / 4,
        week_income=_dec(fin.week["totals"]["income"]),
        anomalies=_anomalies(fin, cfg),
        month_expense=month_expense, month_income=month_income, month_net=month_income - month_expense,
        budget_flags=flags, budgets_on_pace=on_pace, time_progress=progress,
        debit_count=len(up.items), auto_debit_count=sum(1 for i in up.items if i.cls == "auto"),
        debit_total=debit_total, debit_foreign=sorted(foreign.items()),
        scheduled_count=scheduled_count, scheduled_total=scheduled_total,
        shortfalls=list(up.shortfalls),
        net_worth=net_worth,
        net_worth_change=None if last_net_worth is None else net_worth - last_net_worth,
        net_worth_missing=sum(1 for a in held if a.get("balance_main") is None),
        open_cases=open_cases,
        missing_rates=sorted({str(c) for part in (fin.week, fin.baseline, fin.month)
                              for c in part["missing_rates"]}),
    )
