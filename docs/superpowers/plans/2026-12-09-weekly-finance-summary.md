# Weekly Finance Summary Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Saturday digest (`python -m notify weekly`) opens with a computed finance summary (this week, month to date, budgets, next 7 days, net worth, a trust line) and the existing to-do sections follow unchanged.

**Architecture:** The notifier reads two more existing GET endpoints (`/reports/breakdown` three times, `/reports/budgets/status` once) into a `FinanceSnapshot`, a new pure module `notify/finance.py` turns it and the weekly `Snapshot` into a `FinanceReport`, and `render_weekly` prints it as the first block. The finance step is isolated in the CLI: any failure becomes a one-line notice and the to-do digest is still sent.

**Tech Stack:** Python 3.13, httpx, dataclasses, pytest. No server, SPA or migration change.

**Spec:** `docs/superpowers/specs/2026-12-09-weekly-finance-summary-design.md`

All paths below are relative to `services/accounting-service/`. Run every command from that directory.

A fresh worktree has no `.venv` there. Create it once before Task 1 as the service README does (`uv venv --python 3.13 .venv`, then `uv pip install --python .venv/bin/python -r requirements.txt`). The notify tests need no database.

## Global Constraints

- Notifier only: no change under `app/`, `frontend/` or `alembic/`.
- The notifier stays GET-only (`ReadClient` has no other verb) and no response body or token reaches an exception message.
- Every line is computed; no language model call.
- Amounts are in the main currency and formatted with the existing `render.fmt_amount`.
- Windows, with `today` the run's as-of day: week `W` = `today − 7 … today − 1`; baseline `B` = `today − 35 … today − 8`; month to date `M` = the first day of the calendar month of `today − 1` … `today − 1`. The 4-week average is the `B` figure divided by 4.
- Thresholds: a category is unusual at ≥ 1.5 × its 4-week average **and** an excess ≥ `weekly_anomaly_min` (default 500), or with no baseline at ≥ `weekly_anomaly_min`; at most 3. A budget is flagged when `over`; a budget of `scope` `total` or `category` also when `ratio − time_progress > weekly_budget_lead` (default 0.10). A `project` budget is flagged only when `over`.
- Every spending and income figure comes from `GET /reports/breakdown`; `GET /entries/summary` is not read (it does not apply `exclude_from_reports`).
- `weekly_finance = false` makes no finance request and the message is byte-for-byte today's. The existing golden files `weekly.txt` and `weekly_empty.txt` must not change.
- A finance failure never changes the exit code and never stops the to-do sections.
- The repository is public: tests, docs and commit messages use invented names, dates and amounts only.
- Tests: `.venv/bin/pytest -q tests/notify` must pass after every task.

## Review Focus

1. A run on the 1st of a month: the month line reports the whole month that just ended. A run on the 2nd to the 7th: `W` spans two months and `M` holds only the new month's days.
2. A ledger with no baseline (4-week average 0): no division error, the percent is left out.
3. A card billed in a foreign currency with a debit in the next 7 days: its amount is not added to the main-currency total.
4. A finance response of an unexpected shape (a missing key, a non-numeric amount): the notice line is printed and the to-do sections are sent.
5. A state file written before this change (no `last_weekly_net_worth` key), or one holding `null` for it: it loads, with nothing else lost.

Each has a test in the task that owns the code (Tasks 4, 4, 3, 6, 1).

---

### Task 1: Settings and state

**Files:**
- Modify: `notify/config.py`, `notify/state.py`, `deploy/notify/homehub-notify.example.toml`
- Test: `tests/notify/test_notify_config.py`, `tests/notify/test_state.py`

**Interfaces:**
- Produces: `NotifyConfig.weekly_finance: bool = True`, `NotifyConfig.weekly_anomaly_min: Decimal = Decimal("500")`, `NotifyConfig.weekly_budget_lead: float = 0.10`; `State.last_weekly_net_worth: Decimal | None = None`.

- [ ] **Step 1: Write the failing tests**

In `test_notify_config.py`, following that file's existing way of loading a TOML text:

```python
def test_weekly_finance_defaults(...):          # no keys given
    assert cfg.weekly_finance is True
    assert cfg.weekly_anomaly_min == Decimal("500") and cfg.weekly_budget_lead == 0.10

def test_weekly_finance_values(...):            # weekly_finance = false, weekly_anomaly_min = "1200", weekly_budget_lead = 0.25
    assert cfg.weekly_finance is False
    assert cfg.weekly_anomaly_min == Decimal("1200") and cfg.weekly_budget_lead == 0.25

@pytest.mark.parametrize("line,key", [
    ('weekly_finance = "yes"', "weekly_finance"),
    ('weekly_anomaly_min = "-1"', "weekly_anomaly_min"),
    ('weekly_anomaly_min = "abc"', "weekly_anomaly_min"),
    ("weekly_budget_lead = 1.5", "weekly_budget_lead"),
    ("weekly_budget_lead = true", "weekly_budget_lead"),
])
def test_weekly_finance_bad_values_name_the_key(..., line, key):
    with pytest.raises(ConfigError, match=key): ...
```

In `test_state.py`:

```python
def test_net_worth_roundtrip(tmp_path):
    st = State.empty(); st.last_weekly_net_worth = Decimal("1234000.50")
    save_state(tmp_path / "s.json", st)
    assert load_state(tmp_path / "s.json").last_weekly_net_worth == Decimal("1234000.50")

def test_state_file_without_net_worth_key_loads(tmp_path, capsys):   # Review Focus 5
    # save a state with a last_daily_run, delete the "last_weekly_net_worth" key from the JSON on disk, load
    assert loaded.last_weekly_net_worth is None and loaded.last_daily_run == original.last_daily_run
    assert capsys.readouterr().err == ""

def test_state_file_with_a_null_net_worth_loads(tmp_path, capsys):   # Review Focus 5: what every save without a figure writes
    st = State.empty(); st.last_daily_run = datetime(2026, 11, 20, 7, 0, tzinfo=TZ8); st.last_send = LastSend(date(2026, 11, 20), frozenset({"k"}))
    save_state(path, st)                      # writes "last_weekly_net_worth": null
    loaded = load_state(path)
    assert (loaded.last_weekly_net_worth, loaded.last_daily_run, loaded.last_send) == (None, st.last_daily_run, st.last_send)
    assert capsys.readouterr().err == ""
```

- [ ] **Step 2: Run** `.venv/bin/pytest -q tests/notify/test_notify_config.py tests/notify/test_state.py` — the new tests FAIL (unknown attribute).

- [ ] **Step 3: Implement**

`config.py`: the three fields on `NotifyConfig` and their parsing in the loader. `weekly_finance` must be a TOML boolean. `weekly_anomaly_min` accepts a string or an integer, parsed as `min_buffer` is, and must be ≥ 0. `weekly_budget_lead` accepts an int or float (not a bool) in `0 … 1`. Each failure raises `ConfigError(<key>)`.

`state.py`: the field on `State`; `_to_json` writes it as a string or `null`; `_from_json` reads it with `raw.get("last_weekly_net_worth")` and turns only a non-null value into a `Decimal`: a missing key and a JSON `null` both give `None`. Any exception in `_from_json` makes `load_state` start empty and lose `last_daily_run` and `last_send`, so this read must not raise on either.

Example TOML, after `expected_statement_grace_days`:

```toml
weekly_finance = true                              # finance summary at the top of the weekly digest
weekly_anomaly_min = "500"                         # a category is listed as unusual only when it exceeds its usual week by this much
weekly_budget_lead = 0.10                          # a budget is listed when its use is this far ahead of the month's progress
```

- [ ] **Step 4: Run** `.venv/bin/pytest -q tests/notify` — PASS.

- [ ] **Step 5: Commit** `feat(notify): settings and state for the weekly finance summary`

---

### Task 2: Finance reads

**Files:**
- Modify: `notify/api.py`
- Test: `tests/notify/test_notify_api.py`

**Interfaces:**
- Produces, all in `notify/api.py`:

```python
Period = tuple[date, date]

def finance_windows(today: date) -> tuple[Period, Period, Period]:
    """(W, B, M) — W = today−7…today−1, B = today−35…today−8, M = the 1st of the month of today−1 … today−1."""

@dataclass(frozen=True)
class FinanceSnapshot:
    week: dict       # BreakdownOut over W, group_by=category
    baseline: dict   # BreakdownOut over B, group_by=category
    month: dict      # BreakdownOut over M, group_by=category
    budgets: dict    # BudgetStatusListOut

class ReadClient:
    def breakdown(self, date_from: date, date_to: date) -> dict
    def budget_status(self, month: str) -> dict

def fetch_finance(client: ReadClient, today: date) -> FinanceSnapshot
```

- [ ] **Step 1: Write the failing tests** (with `make_client` from `notify_fakes`, as the file's other tests do)

```python
def test_finance_windows_on_a_saturday():
    assert finance_windows(date(2026, 12, 12)) == (
        (date(2026, 12, 5), date(2026, 12, 11)), (date(2026, 11, 7), date(2026, 12, 4)),
        (date(2026, 12, 1), date(2026, 12, 11)))

def test_finance_windows_on_the_first():
    w, b, m = finance_windows(date(2026, 12, 1))
    assert w == (date(2026, 11, 24), date(2026, 11, 30)) and m == (date(2026, 11, 1), date(2026, 11, 30))

def test_finance_windows_in_the_first_week():
    w, b, m = finance_windows(date(2026, 12, 3))
    assert w == (date(2026, 11, 26), date(2026, 12, 2)) and m == (date(2026, 12, 1), date(2026, 12, 2))

def test_fetch_finance_reads_four_times_with_these_parameters():   # W, B, M, budgets — the budget month is the month of today − 1
    # routes: /reports/breakdown and /reports/budgets/status with minimal valid bodies
    fin = fetch_finance(client, date(2026, 12, 12))
    sent = [(r.url.path, dict(r.url.params)) for r in log]
    assert sent == [
        ("/reports/breakdown", {"group_by": "category", "metric": "expense", "date_from": "2026-12-05", "date_to": "2026-12-11"}),
        ("/reports/breakdown", {"group_by": "category", "metric": "expense", "date_from": "2026-11-07", "date_to": "2026-12-04"}),
        ("/reports/breakdown", {"group_by": "category", "metric": "expense", "date_from": "2026-12-01", "date_to": "2026-12-11"}),
        ("/reports/budgets/status", {"month": "2026-12"}),
    ]
    assert all(r.method == "GET" for r in log)

@pytest.mark.parametrize("path,body", [
    ("/reports/breakdown", {"rows": []}),            # no totals
    ("/reports/breakdown", {"totals": {}, "rows": 3}),
    ("/reports/breakdown", []),
    ("/reports/budgets/status", {"month": "2026-12"}),   # no budgets list
])
def test_finance_unexpected_shape_is_api_error(path, body):
    # the route map always holds a healthy body for the other path: `make_client` is keyed by path and
    # /reports/breakdown is the first call, so without it the error under test would be its 404
    with pytest.raises(ApiError) as exc: fetch_finance(...)
    assert exc.value.path == path and exc.value.reason == "unexpected shape"
```

- [ ] **Step 2: Run** `.venv/bin/pytest -q tests/notify/test_notify_api.py` — new tests FAIL.

- [ ] **Step 3: Implement.** The two reads check only the top-level shape (`breakdown`: a dict whose `totals` is a dict and whose `rows` is a list of dicts; `budget_status`: a dict whose `budgets` is a list of dicts) and raise `ApiError(None, path, "unexpected shape")`, as `reward_rules_active` does. `fetch_finance` makes the four calls in the order the test pins.

- [ ] **Step 4: Run** `.venv/bin/pytest -q tests/notify` — PASS.

- [ ] **Step 5: Commit** `feat(notify): read the reports the weekly finance summary needs`

---

### Task 3: Debits of the next 7 days

**Files:**
- Modify: `notify/debits.py`, `tests/notify/notify_fixtures.py`
- Test: `tests/notify/test_debits.py`

**Interfaces:**
- Consumes: the private `_Run` (`card_items`, `accounts`, `pending_outflow`) and `_is_card` already in `debits.py`.
- Produces:

```python
@dataclass(frozen=True)
class Upcoming:
    items: list[DebitItem]                        # amount known, today <= debit_day <= today + days − 1; by (debit_day, card_name)
    shortfalls: list[tuple[str, Decimal | None]]  # (source account name, gap); gap None = the source has no known balance

def upcoming(snap: Snapshot, cfg: NotifyConfig, days: int = 7) -> Upcoming
```

A source is in `shortfalls` when it is the `source_id` of at least one `cls == "auto"` item in `items` and either its `balance` is `None` (gap `None`) or `balance − Σ(amount of its auto items) − pending_outflow(source_id, today + days − 1) < cfg.min_buffer` (gap = the difference to `min_buffer`). The **full** `amount` is subtracted, never `amount − paid`: the auto-pay job debits the whole statement total whatever was paid by hand, and `_Run.block` projects the same way (`debits.py`, `test_debits.py` partial-payment test). Sorted by name. `build_daily` is not changed.

`card_items` consults the business-day calendar and can raise `CalendarExhausted`; `upcoming` lets it through (Task 6 catches it).

- [ ] **Step 1: Write the failing tests** (default fixture world, see the docstring of `notify_fixtures.py`: today Tue 2026-11-03; 旅遊卡 48,200 debit 11/06 and 加油卡 8,000 debit 11/09, both auto from 薪轉戶 A with 52,300; 黑啤卡 4,378 manual due 11/06; 超市卡 rule-only)

```python
def test_upcoming_lists_every_dated_bill_in_seven_days(fx):
    up = upcoming(fx.snapshot(), fx.cfg())
    assert [(i.card_name, i.amount) for i in up.items] == [
        ("旅遊卡", Decimal("48200")), ("黑啤卡", Decimal("4378")), ("加油卡", Decimal("8000"))]
    # 超市卡 is rule-only (amount None) and is left out

def test_upcoming_shortfall_counts_every_auto_debit_of_the_window(fx):
    up = upcoming(fx.snapshot(), fx.cfg())
    assert up.shortfalls == [("薪轉戶 A", Decimal("3900"))]      # 52,300 − 48,200 − 8,000

def test_upcoming_window_is_inclusive_of_day_seven_only(fx):
    assert [i.card_name for i in upcoming(fx.snapshot(), fx.cfg(), days=4).items] == ["旅遊卡", "黑啤卡"]   # 11/03…11/06

def test_upcoming_shortfall_ignores_a_partial_payment_and_counts_pending_outflow(fx):
    # a transfer_in of 40,000 on 旅遊卡 dated 2026-10-20, and a pending instance of −1,000 on account 76 due 11/08
    assert up.shortfalls == [("薪轉戶 A", Decimal("4900"))]      # 52,300 − 48,200 − 8,000 − 1,000; the 40,000 changes nothing
    assert fx.find_upcoming(up, "旅遊卡").paid == Decimal("40000")   # the item still carries it, for Task 4

def test_upcoming_source_without_a_balance_is_unknown(fx):
    up = upcoming(fx.snapshot(source_overrides={76: {"balance": None}}), fx.cfg())
    assert up.shortfalls == [("薪轉戶 A", None)]

def test_upcoming_keeps_a_foreign_card_with_its_currency(fx):    # Review Focus 3, first half
    # extra_cards: a manual card id 120 "海外卡", currency "USD", closing 15, fixed_day 5, with a statement of 120.00 due 11/05
    assert ("海外卡", "USD", Decimal("120.00")) in [(i.card_name, i.currency, i.amount) for i in up.items]
```

- [ ] **Step 2: Run** `.venv/bin/pytest -q tests/notify/test_debits.py` — new tests FAIL.

- [ ] **Step 3: Implement `upcoming`** over `_Run.card_items` for every `_is_card` account. In `notify_fixtures.py`, `account()` gains `include_in_total: bool = True` and `balance_main: str | None = _UNSET` (default: the same value as `balance`), both written into the dict — Task 4 needs them and this is the file's only builder of accounts. Also add `find_upcoming(up: Upcoming, card_name: str) -> DebitItem` beside the existing `find`.

- [ ] **Step 4: Run** `.venv/bin/pytest -q tests/notify` — PASS.

- [ ] **Step 5: Commit** `feat(notify): debits of the next seven days, per source`

---

### Task 4: The finance builder

**Files:**
- Create: `notify/finance.py`
- Modify: `tests/notify/notify_fixtures.py`
- Test: `tests/notify/test_finance.py` (new)

**Interfaces:**
- Consumes: `FinanceSnapshot`, `finance_windows`, `Snapshot` (Task 2); `upcoming` (Task 3); the config fields (Task 1).
- Produces, in `notify/finance.py` (imports nothing from `digest.py` or `render.py`; binds `upcoming` at module level with `from .debits import upcoming`, so Task 6 can patch `notify.finance.upcoming`):

```python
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
    debit_total: Decimal              # main-currency cards only; see the Debits rule
    debit_foreign: list[tuple[str, Decimal]]   # (currency, amount) per foreign currency, sorted; same rule
    scheduled_count: int
    scheduled_total: Decimal
    shortfalls: list[tuple[str, Decimal | None]]
    net_worth: Decimal
    net_worth_change: Decimal | None
    net_worth_missing: int
    open_cases: int
    missing_rates: list[str]

def build_finance(fin: FinanceSnapshot, snap: Snapshot, cfg: NotifyConfig, *,
                  last_net_worth: Decimal | None, open_cases: int) -> FinanceReport
```

Rules the signature does not fix:

- Main currency = `fin.week["currency"]`.
- Week figures come from `fin.week["totals"]` (`expense`, `income`); `week_average` = `fin.baseline["totals"]["expense"] / 4`.
- Categories are matched between `fin.week["rows"]` and `fin.baseline["rows"]` by `key` (which may be `None` for 未分類); `usual` = the baseline row's `amount / 4`, or 0. An `Anomaly.label` is the week row's `label`, or `未分類` when that is empty (the API serves the null-key row with `""`). Unusual as in Global Constraints; ordered by `amount − usual` descending, then label; the first 3.
- Month figures come from `fin.month["totals"]`: `expense` and `income` as served (positive), `month_net` = `income − expense` computed here.
- Budgets: `fin.budgets["budgets"]` in served order; flagged per Global Constraints (the pace rule reads each row's `scope`; a `project` row is flagged only when `over`); `budgets_on_pace` = the rest; `time_progress` = `None` when the list is empty.
- Debits: `upcoming(snap, cfg)`; an item counts in `debit_count`, and in `auto_debit_count` when `item.cls == "auto"`. Its figure is the full `amount` when `item.cls == "auto"` and `amount − paid` when `"manual"`; it goes to `debit_total` when `item.currency` is the main currency, else to `debit_foreign`.
- Scheduled: instances of `snap.pending` with `today <= due_date <= today + 6`. An **outflow line** has `amount < 0`, no `to_account_id` (a transfer between own accounts is not spending) and a `kind` other than `receivable` (money lent is not spending); `expense`, `repayment`, `interest` and installment lines all qualify. An instance with at least one outflow line counts once in `scheduled_count`, whatever the line's currency; `scheduled_total` adds `−amount` of the outflow lines in the main currency only.
- Net worth: over `snap.accounts` with `include_in_total` true: the sum of `balance_main`; an account whose `balance_main` is `None` adds 1 to `net_worth_missing`. `net_worth_change` = `net_worth − last_net_worth`, or `None`.
- `missing_rates` = the sorted union of the `missing_rates` of `fin.week`, `fin.baseline` and `fin.month`.
- A valuation account whose row says `stale` but carries a `balance_main` is summed like any other.

- [ ] **Step 1: Add fixture builders** to `notify_fixtures.py`, and extend the existing `line()` with `currency: str = "TWD"` and `to_account_id: int | None = None` (today both are hardcoded, so a transfer line or a USD line cannot be built; existing callers keep working with the defaults):

```python
def breakdown(rows: dict[str, str] | None = None, *, expense: str | None = None, income: str = "0",
              missing_rates: list[str] | None = None) -> dict:
    """BreakdownOut shape (currency "TWD"); rows = {category label: amount}; key = the label, except the label ""
    whose key is None; totals.expense defaults to the sum of rows, totals.net = income − expense."""

def budget(label: str, ratio: float, *, over: bool = False, scope: str = "category") -> dict
def budget_status(budgets: list[dict] | None = None, *, time_progress: float = 0.39) -> dict

def finance_snapshot(**overrides) -> FinanceSnapshot:
    """Defaults: week {餐飲 5,100, 娛樂 3,100} income 0; baseline {餐飲 24,800, 娛樂 3,600};
    month = breakdown(expense "21400", income "60000"); budgets [餐飲 0.62, 交通 0.30, 日用 0.35, 娛樂 0.41] at 0.39."""
```

- [ ] **Step 2: Write the failing tests** in `tests/notify/test_finance.py`. One assertion group per rule, with these values:

```python
def test_week_totals_and_average(fx):
    rep = build(fx)                              # helper: build_finance(fx.finance_snapshot(), fx.snapshot(), fx.cfg(), last_net_worth=None, open_cases=0) — the daily world, where 超市卡 has no bill yet
    assert rep.week == (date(2026, 10, 27), date(2026, 11, 2))
    assert (rep.week_expense, rep.week_average, rep.week_income) == (Decimal("8200"), Decimal("7100"), Decimal("0"))

def test_anomaly_needs_both_the_ratio_and_the_excess(fx):
    # default: 娛樂 3,100 against 900 → listed; 餐飲 5,100 against 6,200 → not
    assert rep.anomalies == [Anomaly("娛樂", Decimal("3100"), Decimal("900"))]
    # week {咖啡 600}, baseline {咖啡 400} → 6 times the usual 100 but excess 500 → listed; week {咖啡 590} → excess 490 → not
    # week {房租 20,000}, baseline {房租 60,000} → 1.33 times → not

def test_anomaly_without_a_baseline(fx):         # Review Focus 2
    # week {3C 2,400}, baseline {} → Anomaly("3C", 2400, 0); week {雜支 499} → not
    # baseline totals 0 → rep.week_average == 0, no exception

def test_anomalies_are_capped_at_three_largest_excess_first(fx):
    # four unusual categories with excesses 900, 2,000, 1,500, 700 → the labels of 2,000, 1,500, 900

def test_uncategorised_rows_match_by_a_null_key(fx):
    # week {"": 3,000}, baseline {"": 11,600}: paired with itself (usual 2,900), so not unusual and not "new"
    # week {"": 3,000}, baseline {}: Anomaly("未分類", Decimal("3000"), Decimal("0"))

def test_month_on_the_first_reports_the_month_that_ended(fx):   # Review Focus 1
    # today 2026-12-01: rep.week == (11/24, 11/30); month figures are fin.month's totals, net computed
    assert (rep.month_expense, rep.month_income, rep.month_net) == (Decimal("21400"), Decimal("60000"), Decimal("38600"))

def test_budget_flags(fx):
    # default at 0.39: 餐飲 0.62 → flagged; 娛樂 0.41, 交通 0.30, 日用 0.35 → on pace
    assert rep.budget_flags == [BudgetFlag("餐飲", 0.62, False)] and rep.budgets_on_pace == 3
    # ratio 0.49 at 0.39 → not flagged (lead exactly 0.10); 0.50 → flagged; over=True with ratio 0.2 → flagged
    # cfg(weekly_budget_lead=0.30) → 餐飲 no longer flagged
    # no budgets → budget_flags == [], budgets_on_pace == 0, time_progress is None
    # budget("旅行", 0.80, scope="project") at 0.39 → on pace (a life-long ratio); with over=True → flagged

def test_next_seven_days(fx):
    # default world: 3 dated bills (48,200 + 4,378 + 8,000), shortfall 3,900 on 薪轉戶 A
    assert (rep.debit_count, rep.auto_debit_count, rep.debit_total, rep.debit_foreign) == (3, 2, Decimal("60578"), [])
    assert rep.month == (date(2026, 11, 1), date(2026, 11, 2))
    assert rep.shortfalls == [("薪轉戶 A", Decimal("3900"))]

def test_debit_total_takes_the_full_auto_bill_and_the_outstanding_manual_one(fx):
    # transfer_in 40,000 on 旅遊卡 (auto) and 1,378 on 黑啤卡 (manual), both dated 2026-10-20
    assert rep.debit_total == Decimal("59200")       # 48,200 + (4,378 − 1,378) + 8,000

def test_foreign_card_debit_is_not_added_to_the_total(fx):      # Review Focus 3
    # the USD card of Task 3 → debit_count 4, debit_total 60,578, debit_foreign [("USD", Decimal("120.00"))]

def test_scheduled_instances(fx):
    # pending, one instance each: −15,000 expense on 76 due 11/05; a transfer line −5,000 with to_account_id 100 due 11/06;
    # a receivable line −3,000 due 11/06; a repayment line −2,000 and an interest line −150 in one instance due 11/07;
    # an expense of −900 due 11/10 (day 8); a USD expense line −20 due 11/04
    assert (rep.scheduled_count, rep.scheduled_total) == (3, Decimal("17150"))   # 15,000; 2,150; the USD one counts, adds nothing

def test_net_worth(fx):
    # accounts: 76 balance_main 52,300; a card −10,000; one include_in_total False 999,999; one balance_main None
    assert (rep.net_worth, rep.net_worth_missing, rep.net_worth_change) == (Decimal("42300"), 1, None)
    # last_net_worth=Decimal("40000") → net_worth_change == Decimal("2300")

def test_trust_inputs(fx):
    # open_cases=4; week missing_rates ["USD"], month ["JPY", "USD"] → rep.open_cases == 4, rep.missing_rates == ["JPY", "USD"]
```

- [ ] **Step 3: Run** `.venv/bin/pytest -q tests/notify/test_finance.py` — FAIL (no module).

- [ ] **Step 4: Implement `notify/finance.py`.** All arithmetic in `Decimal(str(value))`.

- [ ] **Step 5: Run** `.venv/bin/pytest -q tests/notify` — PASS.

- [ ] **Step 6: Commit** `feat(notify): build the weekly finance summary`

---

### Task 5: Rendering

**Files:**
- Modify: `notify/digest.py` (`WeeklyReport` only), `notify/render.py`
- Create: `tests/notify/golden/weekly_finance.txt`
- Test: `tests/notify/test_render.py`

**Interfaces:**
- Consumes: `FinanceReport`, `Anomaly`, `BudgetFlag` (Task 4).
- Produces: `WeeklyReport.finance: FinanceReport | None = None` and `WeeklyReport.finance_error: bool = False` (after `futures`); `render_weekly` prints the finance block as the first block after the header.

The block's text, line by line (`·` joins the parts of a line with one space on each side; a part or line is left out when its condition fails):

| Line | Text | Condition |
|---|---|---|
| 1 | `**本週** MM/DD–MM/DD` | always |
| 2 | `支出 {week_expense} · 近 4 週平均 {week_average}（↑15%） · 收入 {week_income}` | the bracket only when the average is > 0; `↑` above, `↓` below, `（持平）` when the rounded percent is 0; the percent is rounded half up to an integer |
| 3 | `異常：娛樂 3,100（平常約 900）、3C 2,400（平常沒有）` | at least one anomaly |
| 4 | `**本月至今**（至 MM/DD，不含排除專案）` | always; the date is `month[1]`. The note is fixed text: the figures stop the day before the run and leave out projects flagged `exclude_from_reports`, so they can differ from the ledger page's month card |
| 5 | `支出 {month_expense} · 收入 {month_income} · 結餘 {month_net with + or −}` | always |
| 6 | `預算：餐飲 62%（月進度 39%）⚠ · 其餘 3 項在進度內` | `time_progress` is not None. Budget and month-progress percents are rounded half up to an integer, as on line 2. An `over` budget reads `餐飲 104% 超支`. `（月進度 N%）` appears once, after the first flag that is not `over`. With no flag: `預算：4 項皆在進度內`. With every budget flagged the `其餘` part is left out |
| 7 | `**未來 7 天**` | always |
| 8 | `卡費 60,578（3 筆） · 另 USD 120.00 · 排程 1 筆 15,000 · {balance part}` | `卡費` when `debit_count` > 0; `另 …` per foreign currency; `排程` when `scheduled_count` > 0, and without the amount (`排程 1 筆`) when `scheduled_total` is 0. Balance part, only when `auto_debit_count` > 0 (a week of hand-paid bills only says nothing about balances): `扣款帳戶餘額足夠` with no shortfall, else per shortfall `⚠ 薪轉戶 A 不足 3,900` or `薪轉戶 A 餘額未知`. With no debit and no instance the whole line is `沒有扣款` |
| 9 | `**淨值** 1,234,000（較上次週報 +9,800）` | the bracket only when `net_worth_change` is not None |
| 10 | `ⓘ 含 4 筆未對帳 · 缺匯率 JPY、USD · 淨值不含 1 個帳戶` | each part when its count is > 0; the line only when a part applies |

With `finance_error` and no `finance` the block is the single line `財務摘要這次無法產生`. With neither, there is no block. The clean-week line (`✅ 本週沒有待處理 …`) is decided by the to-do blocks alone and follows the finance block.

- [ ] **Step 1: Write the golden file** `tests/notify/golden/weekly_finance.txt` (one trailing newline, like the other golden files; the `golden()` helper strips it):

```
📋 帳務週報 2026-12-12

**本週** 12/05–12/11
支出 8,200 · 近 4 週平均 7,100（↑15%） · 收入 0
異常：娛樂 3,100（平常約 900）
**本月至今**（至 12/11，不含排除專案）
支出 21,400 · 收入 60,000 · 結餘 +38,600
預算：餐飲 62%（月進度 39%）⚠ · 其餘 3 項在進度內
**未來 7 天**
卡費 12,300（2 筆） · 排程 1 筆 15,000 · 扣款帳戶餘額足夠
**淨值** 1,234,000（較上次週報 +9,800）
ⓘ 含 4 筆未對帳

✅ 本週沒有待處理 · 最近一次每日檢查 12/11 07:00
```

- [ ] **Step 2: Write the failing tests** in `test_render.py`, building `FinanceReport` by hand through a local `_finance(**overrides)` helper whose defaults are the golden's figures (`debit_count=2`, `auto_debit_count=2`, `month=(date(2026, 12, 1), date(2026, 12, 11))`):

```python
def test_weekly_finance_matches_golden(fx):
    rep = replace(_empty(datetime(2026, 12, 11, 7, 0, tzinfo=TZ8)), today=date(2026, 12, 12), finance=_finance())
    assert render_weekly(rep, fx.cfg()) == [golden("weekly_finance.txt")]

def test_finance_block_precedes_the_todo_blocks(fx):
    # the report of test_weekly_matches_golden with finance=_finance(): "**本週**" comes before "**對不上的交易**",
    # and the text from "**對不上的交易**" on equals the same slice of golden("weekly.txt")

def test_finance_error_prints_the_notice_and_keeps_the_todo(fx):
    # finance=None, finance_error=True on the same report: line 3 is "財務摘要這次無法產生", the to-do slice is unchanged

def test_no_finance_is_todays_message(fx):
    # already covered by test_weekly_matches_golden and test_weekly_empty_line staying green; assert nothing new

@pytest.mark.parametrize("overrides,expected", [
    (dict(week_average=Decimal("0")), "支出 8,200 · 近 4 週平均 0 · 收入 0"),
    (dict(week_expense=Decimal("6035")), "近 4 週平均 7,100（↓15%）"),
    (dict(week_expense=Decimal("7120")), "近 4 週平均 7,100（持平）"),
    (dict(anomalies=[Anomaly("娛樂", Decimal("3100"), Decimal("900")), Anomaly("3C", Decimal("2400"), Decimal("0"))]),
     "異常：娛樂 3,100（平常約 900）、3C 2,400（平常沒有）"),
    (dict(month_net=Decimal("-1200")), "結餘 −1,200"),
    (dict(budget_flags=[BudgetFlag("餐飲", 1.04, True), BudgetFlag("娛樂", 0.6, False)], budgets_on_pace=0),
     "預算：餐飲 104% 超支 · 娛樂 60%（月進度 39%）⚠"),
    (dict(budget_flags=[], budgets_on_pace=4), "預算：4 項皆在進度內"),
    (dict(debit_count=0, auto_debit_count=0, debit_total=Decimal("0"), scheduled_count=0, scheduled_total=Decimal("0")), "**未來 7 天**\n沒有扣款"),
    (dict(debit_foreign=[("USD", Decimal("120.00"))]), "卡費 12,300（2 筆） · 另 USD 120.00 · 排程"),
    (dict(scheduled_count=2, scheduled_total=Decimal("0")), " · 排程 2 筆 · 扣款帳戶"),
    (dict(debit_count=0, auto_debit_count=0, debit_total=Decimal("0")), "**未來 7 天**\n排程 1 筆 15,000\n"),      # no card bill at all
    (dict(month=(date(2026, 11, 1), date(2026, 11, 30))), "**本月至今**（至 11/30，不含排除專案）"),
    (dict(budget_flags=[BudgetFlag("餐飲", 0.625, False)]), "餐飲 63%（月進度 39%）"),
    (dict(shortfalls=[("薪轉戶 A", Decimal("3900")), ("證券戶", None)]), "⚠ 薪轉戶 A 不足 3,900 · 證券戶 餘額未知"),
    (dict(net_worth_change=None), "**淨值** 1,234,000\n"),
    (dict(net_worth_change=Decimal("-500")), "（較上次週報 −500）"),
    (dict(open_cases=0, missing_rates=["JPY", "USD"], net_worth_missing=1), "ⓘ 缺匯率 JPY、USD · 淨值不含 1 個帳戶"),
])
def test_finance_line_variants(fx, overrides, expected):
    assert expected in render_weekly(replace(base, finance=_finance(**overrides)), fx.cfg())[0]

def test_hand_paid_bills_only_print_no_balance_sentence(fx):
    out = ...  # debit_count=2, auto_debit_count=0, shortfalls=[]
    assert "卡費 12,300（2 筆）" in out
    assert not any(word in out for word in ("扣款帳戶", "餘額足夠", "不足", "餘額未知"))

def test_no_anomaly_no_budget_no_trust_lines_are_left_out(fx):
    out = ...  # anomalies=[], time_progress=None, open_cases=0
    assert "異常" not in out and "預算" not in out and "ⓘ" not in out
```

- [ ] **Step 3: Run** `.venv/bin/pytest -q tests/notify/test_render.py` — new tests FAIL.

- [ ] **Step 4: Implement.** `digest.py` imports `FinanceReport` from `finance.py` for the field's type. In `render.py`, a `_finance_block(f: FinanceReport) -> str` and a `_signed(d: Decimal) -> str` (`+` for ≥ 0, the existing `−` form below); `render_weekly` inserts the block (or the notice) at index 0 of `blocks` **after** the empty check that adds the clean-week line.

- [ ] **Step 5: Run** `.venv/bin/pytest -q tests/notify` — PASS, with `weekly.txt` and `weekly_empty.txt` untouched (`git status --short tests/notify/golden` shows only the new file).

- [ ] **Step 6: Commit** `feat(notify): print the finance summary at the top of the weekly digest`

---

### Task 6: CLI wiring, isolation and docs

**Files:**
- Modify: `notify/cli.py`, `README.md` (the notifier section, near line 291), `tests/notify/test_cli.py`
- Test: `tests/notify/test_cli.py`

**Interfaces:**
- Consumes: `fetch_finance`, `ApiError` (Task 2); `build_finance` (Task 4); `WeeklyReport.finance` / `.finance_error` (Task 5); `State.last_weekly_net_worth`, `cfg.weekly_finance` (Task 1).
- Produces: nothing later tasks use.

Behaviour of the weekly branch of `cli._run`:

1. Build the to-do report as today.
2. When `cfg.weekly_finance`: call `fetch_finance` and `build_finance(fin, snap, cfg, last_net_worth=state.last_weekly_net_worth, open_cases=sum(a.count for a in weekly.open_cases))` inside one `try`. On `ApiError`, `CalendarExhausted`, `KeyError`, `TypeError`, `ValueError` or `ArithmeticError`: set `finance_error=True` and print `weekly: finance summary skipped ({type name})` to stderr — the type name only, never the exception's text.
3. After a successful `--send`, when a `FinanceReport` was built, save `state.last_weekly_net_worth = finance.net_worth`. A dry run, a finance failure and `weekly_finance = false` leave the stored figure as it was.

`CalendarExhausted` is in the module's `FAILURES`, which would write the failure file, skip the send and return 1; the finance `try` must catch it first. Nothing wider is caught: `OSError` from `save_state` and `SendError` stay hard failures.

The weekly snapshot must be fetched once and used for both the to-do report and the finance builder. The `try` is in the weekly branch only.

- [ ] **Step 1: Extend the test harness.** In `test_cli.py`, `Env` keeps the snapshot as `self.snap` (today it only closes over it), and gains `self.finance: dict = {}` (path → JSON value or `httpx.Response`, overriding a healthy default) and `self.finance_paths: list[str] = []`; its handler answers `/reports/breakdown` and `/reports/budgets/status` before delegating to `_routes`. The healthy defaults come from the Task 4 fixture builders (`fx.breakdown()`, `fx.budget_status()`). A forced `status` (the `cli_env_401` world) still fails every path.

- [ ] **Step 2: Write the failing tests**

```python
def test_weekly_sends_the_finance_summary_first(cli_env_quiet):
    text = _sent_text(cli_env_quiet, ["weekly", "--as-of", "2026-11-21", "--send", "--config", cli_env_quiet.cfg])
    assert text.index("**本週** 11/14–11/20") < text.index("✅ 本週沒有待處理")

def test_weekly_saves_net_worth_only_on_send(cli_env_quiet):
    main(["weekly", "--as-of", "2026-11-21", "--dry-run", "--config", cli_env_quiet.cfg])
    assert load_state(cli_env_quiet.state_path).last_weekly_net_worth is None
    main(["weekly", "--as-of", "2026-11-21", "--send", "--config", cli_env_quiet.cfg])
    assert load_state(cli_env_quiet.state_path).last_weekly_net_worth == Decimal("52300")

def test_second_weekly_shows_the_change(cli_env_quiet):
    # send once; then set balance and balance_main of account 76 to "53000" in cli_env_quiet.snap.accounts and send again
    assert "（較上次週報 +700）" in second_text

@pytest.mark.parametrize("path,value", [
    ("/reports/breakdown", httpx.Response(500)),
    ("/reports/budgets/status", httpx.Response(403)),
    ("/reports/budgets/status", {"month": "2026-11"}),                              # unexpected shape
    ("/reports/breakdown", {"currency": "TWD", "totals": {"income": "0"}, "rows": []}),   # a missing key: Review Focus 4
    ("/reports/breakdown", {"totals": {"expense": "n/a", "income": "0"}, "rows": []}),  # not a number: Review Focus 4
])
def test_finance_failure_still_sends_the_todo_digest(cli_env, capsys, path, value):
    cli_env.finance[path] = value
    rc = main(["weekly", "--as-of", "2026-11-07", "--send", "--config", cli_env.cfg])
    text = "\n".join(t for _, t in cli_env.sent)
    assert rc == 0 and "財務摘要這次無法產生" in text and "**本週**" not in text
    assert not cli_env.failure_file.exists()
    assert load_state(cli_env.state_path).last_weekly_run is not None
    assert load_state(cli_env.state_path).last_weekly_net_worth is None
    err = capsys.readouterr().err
    assert "finance summary skipped" in err and SECRET not in err

def test_calendar_exhausted_in_the_summary_still_sends_the_todo_digest(cli_env, monkeypatch, capsys):
    # monkeypatch notify.finance.upcoming to raise CalendarExhausted("x"); same assertions as the test above,
    # and "CalendarExhausted" is in stderr

def test_weekly_finance_off_makes_no_finance_request(cli_env_quiet):
    # append "weekly_finance = false\n" to the config file
    text = _sent_text(...)
    assert cli_env_quiet.finance_paths == [] and "**本週**" not in text and "財務摘要" not in text

def test_daily_makes_no_finance_request(cli_env):
    main(["daily", "--as-of", "2026-11-03", "--send", "--config", cli_env.cfg])
    assert cli_env.finance_paths == []
```

- [ ] **Step 3: Run** `.venv/bin/pytest -q tests/notify/test_cli.py` — new tests FAIL.

- [ ] **Step 4: Implement** the weekly branch as described. No other branch changes.

- [ ] **Step 5: README.** In the notifier section: one sentence that the weekly digest opens with a finance summary and what its lines are; the three new keys in the config key list; one sentence that a summary failure prints `財務摘要這次無法產生` and the rest is sent. Invented figures only.

- [ ] **Step 6: Run** `.venv/bin/pytest -q tests/notify` — PASS. Then `.venv/bin/pytest -q` for the whole service — PASS.

- [ ] **Step 7: Commit** `feat(notify): weekly digest opens with a finance summary`

---

## After the last task

Preview against the real service before the PR (read-only, sends nothing):

```bash
~/releases/home-hub-notify/venv/bin/python -m notify weekly --dry-run
```

from a checkout of this branch, with the deployed config. Check that the figures agree with the SPA's reports page for the same window, and do not paste the output into the PR.
