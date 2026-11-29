# 淨值走勢 區間損益 badge (D3) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The 淨值走勢 badge shows 區間損益 as an amount with deposits taken out; the 累計損益 chart's 3M / 1Y ranges hug the data; the dashboard card's 累計損益 row gets a small bracket and a safe wrap.

**Architecture:** `GET /api/portfolio/history` gains a cumulative net flow per point (`net_flow_twd`, `net_flow_known`), computed on read by a new `net_flow_service` from recorded deposits / withdrawals, the futures 累計淨入金 (Part 1 service) and a synthetic flow for trades with no settlement leg. The SPA computes `V_end − V_start − (F_end − F_start)` over the points the chart shows. No migration, no new route.

**Tech Stack:** FastAPI + SQLAlchemy (stock-portfolio-service), Angular 21 + PrimeNG `p-chart` (Chart.js 4), Vitest.

**Spec:** `docs/superpowers/specs/2026-11-28-futures-cumulative-pnl-design.md` — Part 2 (D3), "D3 builder's calls", Part 3 (owner follow-ups 2026-11-29).

## Global Constraints

- Amount only; **no percentage anywhere** on the badge.
- Wording, verbatim: 「區間損益（扣掉出入金）」; fallback 「區間損益（期貨資料接不上）」 with chip 「—」.
- The 帳戶總值 line, the chart's line colour and the legend do not change (`periodReturn` keeps driving the swatch and line colour; it is no longer displayed).
- API amounts are 4-decimal strings (`f"{value:.4f}"`); `Decimal` arithmetic and `==` only, no floats in the backend.
- Nothing is stored: no snapshot column, no alembic revision.
- Gain / loss colour as the futures card: `up` = red, `down` = green (existing classes).
- Fixtures are fictional (`範例期貨`, round numbers). No real amounts, dates of real statements or account names in tests, docs or commit messages.
- Backend tests: from `services/stock-portfolio-service`, env from the main checkout's `.env` DB keys only, `PYTHONPATH=$PWD/../shared-python-lib .venv/bin/python -m pytest tests -q -p no:cacheprovider`. SPA: `cd frontend && npx ng test --watch=false [--include <spec>]`. Never `npm run config` / `npm run build` / `npm start` in the worktree; never copy `.env`.
- Commit trailer: `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`.

## Review Focus

1. A trade that gets a cash leg after it was counted: the synthetic flow must disappear on the next read (nothing cached or stored). Test in Task 1.
2. A flow in a currency with no FX rate on or before its date: left out, `net_flow_known` stays true, no exception. Test in Task 1.
3. Week / month downsampling: the kept row carries the cumulative flow of its own date, not of the bucket's first day. Test in Task 2.
4. A range whose end sits after the futures series ended early (`ends_early`): `net_flow_known` false there, the badge reads 「—」 with the fallback text and never a number. Tests in Task 1 (flag) and Task 3 (badge).
5. A 3M / 1Y range where every point has the same value, and one whose padded axis just reaches $0: finite axis, labels present, no division by zero. Tests in Task 4.

---

### Task 1: `net_flow_service` — cumulative net flow per date

**Files:**
- Create: `services/stock-portfolio-service/app/services/net_flow_service.py`
- Test: `services/stock-portfolio-service/tests/unit/test_net_flow_service.py`, `services/stock-portfolio-service/tests/integration/test_net_flow_service.py`

**Interfaces:**
- Consumes: `futures_cumulative_service.series(db) -> CumulativeSeries` (`points[*].date`, `.net_in`); `sinopac_futures_series.source_dates(db) -> set[date]`; `fx_rate_service.get_rate(session, date_, base, quote) -> Decimal | None`; models `CashTransaction` (`type`, `txn_date`, `amount`, `currency`, `account_id`, `related_transaction_id`), `CashTxnType`, `BrokerAccount.is_active`, `Transaction` (`type`, `quantity`, `price`, `fee`, `tax`, `currency`, `fx_rate_to_twd`, `trade_date`).
- Produces:

```python
@dataclass(frozen=True)
class NetFlow:
    amount: Decimal  # Σ external flows from the beginning through the date, TWD
    known: bool      # False only when the futures source at that date is not connectable

def accumulate(
    dates: Sequence[date],
    events: Sequence[tuple[date, Decimal]],          # (date, TWD amount), any order
    futures_sources: Sequence[date],                  # every futures source date, any order
    futures_net_in: Mapping[date, Decimal],           # connectable source date -> 累計淨入金
) -> dict[date, NetFlow]: ...

def flows_at(db: Session, dates: Sequence[date]) -> dict[date, NetFlow]: ...
```

Rules (`accumulate` is pure; `flows_at` gathers its inputs and calls it):

- Cash events: `CashTransaction` rows of type `DEPOSIT` / `WITHDRAW` in **active** accounts, amount as stored (a withdrawal is negative), on `txn_date`.
- Trade events: every `Transaction` with **no** `CashTransaction` whose `related_transaction_id` is its id. BUY → `+(quantity × price + fee + tax)`; SELL → `−(quantity × price − fee − tax)`; `fee` / `tax` null → 0. Date = `trade_date.date()` (as `networth_backfill_service._trade_date_of`).
- TWD conversion: `TWD` → as is. Cash row → `get_rate(db, txn_date, currency, "TWD")`. Trade → its `fx_rate_to_twd` when not null, else `get_rate(db, trade date, currency, "TWD")`. No rate → the event is left out.
- Futures at date `t`: `s` = the latest source date ≤ `t`. None → futures part 0, known. `s` in `futures_net_in` → that value, known. Otherwise → futures part 0, `known=False`.
- `amount` at `t` = Σ events dated ≤ `t` + futures part.

- [ ] **Step 1: Unit tests for `accumulate`** (`tests/unit/test_net_flow_service.py`), each asserting the returned `NetFlow`s:
  - `test_events_are_cumulative_through_each_date`: events `(2026-01-05, 1000)`, `(2026-01-10, -300)`; dates 01-04 / 01-05 / 01-09 / 01-10 → `0`, `1000`, `1000`, `700`, all known.
  - `test_before_the_first_futures_source_is_zero_and_known`: sources `[2026-02-02]`, net_in `{2026-02-02: 50000}`; date 02-01 → `0`, known; 02-02 and 02-03 → `50000`, known.
  - `test_unlinked_futures_source_is_unknown`: sources `[2026-02-02, 2026-02-03]`, net_in `{2026-02-02: 50000}`; date 02-03 → `known is False`, amount = events only; date 02-02 → known.
  - `test_cash_withdraw_and_futures_deposit_net_to_zero`: event `(2026-03-02, -20000)`, sources `[2026-03-01, 2026-03-02]`, net_in `{03-01: 50000, 03-02: 70000}`; `amount(03-02) − amount(03-01) == 0`.
  - `test_unsorted_inputs_and_repeated_dates` : shuffled events and dates give the same result as sorted ones.
- [ ] **Step 2:** Run `pytest tests/unit/test_net_flow_service.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement `NetFlow` and `accumulate` (sorted events + prefix sums + `bisect_right`).
- [ ] **Step 4:** Run the unit file. Expected: PASS.
- [ ] **Step 5: Integration tests for `flows_at`** (`tests/integration/test_net_flow_service.py`, the DB fixtures `tests/integration/test_history_endpoint.py` and `test_futures_cumulative.py` use):
  - `test_recorded_deposit_and_withdraw_count`: deposit 10000 on day 1, withdraw −4000 on day 3 → 10000 / 10000 / 6000.
  - `test_internal_cash_types_are_not_flows`: one row each of `buy_settle`, `sell_settle`, `fee`, `tax`, `dividend_cash`, `interest_in`, `margin_interest`, `wire_fee`, `fx_convert` (the first four linked to a trade) → 0.
  - `test_trade_without_a_leg_is_a_flow`: BUY 10 × 100, fee 20, tax 0, no cash row → +1020 on its trade date; SELL 4 × 150, fee 10, tax 5, no cash row → −585.
  - `test_points_paid_buy_counts`: `paid_with_points=True`, no cash row → counted as a no-leg buy.
  - `test_only_the_trade_without_a_leg_gets_a_synthetic_flow`: two BUYs in one account, one with a `buy_settle` row pointing at it → only the other counts; then add a `buy_settle` row for it → 0 on the next call.
  - `test_foreign_trade_uses_its_row_rate_then_the_lookup`: USD BUY 1 × 100 with `fx_rate_to_twd=32` → 3200; with `fx_rate_to_twd=None` and an `fx_rates` USD/TWD row 31 dated before the trade → 3100; with neither → 0 and `known is True`.
  - `test_usd_deposit_converts_on_its_own_date`: USD account, deposit 100 on a day with rate 30, a later rate 33 → 3000 on both dates.
  - `test_inactive_account_flows_are_left_out`.
  - `test_futures_part_and_unknown_flag`: one monthly row (`a=50000`, `b=20000`, `m` consistent) and one daily whose `prev_balance` does not chain → at the month end `70000` known; at the unlinked daily's date `known is False`; a date before the first statement → `0`, known.
- [ ] **Step 6:** Run. Expected: FAIL (`flows_at` missing).
- [ ] **Step 7:** Implement `flows_at`: one query for the cash rows, one for the no-leg trades (`NOT EXISTS`), `futures_cumulative_service.series(db)`, `sinopac_futures_series.source_dates(db)`; FX lookups memoised per `(date, currency)` inside the call.
- [ ] **Step 8:** Run both files, then the whole backend suite. Expected: PASS.
- [ ] **Step 9:** Commit `feat(portfolio): cumulative net flow per date`.

### Task 2: history endpoint fields

**Files:**
- Modify: `services/stock-portfolio-service/app/routers/history.py` (`_serialize_snapshot`, `get_networth_history`, `trigger_snapshot`)
- Test: `services/stock-portfolio-service/tests/integration/test_history_endpoint.py`

**Interfaces:**
- Consumes: `net_flow_service.flows_at`, `NetFlow` (Task 1).
- Produces: every object of `GET /api/portfolio/history` and the `POST /api/portfolio/history/snapshot` response carries `"net_flow_twd": "<4-decimal string>"` and `"net_flow_known": <bool>`; all existing keys unchanged.

- [ ] **Step 1: Tests**
  - `test_history_points_carry_cumulative_net_flow`: snapshots on three dates, a deposit 10000 between the first two → `net_flow_twd` `"0.0000"`, `"10000.0000"`, `"10000.0000"`, `net_flow_known` true; the key set is the old one plus the two new keys.
  - `test_downsampling_keeps_the_kept_rows_own_cumulative_flow`: daily rows across two ISO weeks and two months with deposits inside; `interval=week` and `interval=month` → each returned point's `net_flow_twd` equals the `interval=day` value for the same date.
  - `test_unlinked_futures_source_marks_the_point_unknown`: → `net_flow_known` false on that date only.
  - `test_range_starting_before_the_first_futures_statement`: first point before any futures statement → `net_flow_known` true and its flow excludes futures; a later point includes the futures 累計淨入金.
  - `test_snapshot_trigger_response_has_the_flow_fields`.
- [ ] **Step 2:** Run. Expected: FAIL (keys missing).
- [ ] **Step 3:** `_serialize_snapshot(row, flow: NetFlow)`; the list endpoint calls `flows_at(db, [r.date for r in rows])` once (empty list → no call); the trigger calls it for its one date.
- [ ] **Step 4:** Run the file, then the whole backend suite. Expected: PASS.
- [ ] **Step 5:** Commit `feat(portfolio): history points carry the cumulative net flow`.

### Task 3: SPA badge 「區間損益（扣掉出入金）」

**Files:**
- Modify: `frontend/src/app/models/portfolio.model.ts` (`NetworthPoint`), `frontend/src/app/components/portfolio/dashboard/dashboard-math.ts`, `dashboard.ts`, `dashboard.html`, `dashboard.scss`
- Create: `frontend/src/app/components/ui/amount-badge/amount-badge.ts` (+ `.spec.ts`)
- Test: `dashboard-math.spec.ts`, `dashboard.spec.ts`, `amount-badge.spec.ts`

**Interfaces:**
- Consumes: the Task 2 fields.
- Produces:

```ts
// portfolio.model.ts, on NetworthPoint
/** Σ external flows through this date, TWD (4-decimal string); absent on responses cached before D3. */
net_flow_twd?: string;
net_flow_known?: boolean;

// dashboard-math.ts
/** null = no badge; amount null = 「—」 with the 期貨資料接不上 text. */
export function periodPnl(points: readonly NetworthPoint[]): { amount: number | null } | null;

// ui/amount-badge: <app-amount-badge [value]="number | null">
// same look as app-pct-badge (styleUrl '../pct-badge/pct-badge.scss', class `pct-badge`, `.down`, `.neutral`),
// text = formatMoney(value, { sign: 'change' }), null → 「—」 neutral.
```

`periodPnl` rule: fewer than 2 points, or `net_flow_twd` missing on the first or last point → `null`. `net_flow_known === false` on the first or last point → `{ amount: null }`. Else `amount = (assetsTotal(last) − assetsTotal(first)) − (Number(last.net_flow_twd) − Number(first.net_flow_twd))`.

- [ ] **Step 1: Tests**
  - `dashboard-math.spec.ts`: value 1,000,000 → 1,200,000 with flows 0 → 80,000 gives `120000`; one point → null; a missing `net_flow_twd` at either end → null; `net_flow_known: false` at the start, and at the end → `{ amount: null }`; a middle unknown point does not matter; `carryHoldings` output keeps both fields.
  - `amount-badge.spec.ts`: `120000` → 「+$120,000」 without `.down`; `-5000` → 「−$5,000」 formatted as `formatMoney` does, `.down`; `0` → `.neutral`; `null` → 「—」 `.neutral`.
  - `dashboard.spec.ts`: with history points carrying flows, `[data-testid="chart-period-pnl"]` reads 「區間損益（扣掉出入金）」 and the chip 「+$120,000」; the chart head contains no `%` and no 「帳戶總值」 badge label; unknown end → text 「區間損益（期貨資料接不上）」 and chip 「—」; one point, or old points without the fields → no `chart-period-pnl` element; the legend swatch's `.down` still follows `periodReturn`.
  - `dashboard.spec.ts` stylesheet test: `.chart-return` has `white-space: nowrap` (the pair wraps as one item of `.chart-head-left`, which already has `flex-wrap: wrap`).
- [ ] **Step 2:** Run the three spec files. Expected: FAIL.
- [ ] **Step 3:** Implement: model fields; `periodPnl`; `AmountBadgeComponent`; in `dashboard.ts` `readonly periodPnl = computed(() => periodPnl(this.chartPoints()))`; in `dashboard.html` replace the `.chart-return` block with `@if (periodPnl(); as p) { <span class="chart-return" data-testid="chart-period-pnl"><span class="chart-return-label">…</span><app-amount-badge [value]="p.amount" /></span> }`; scss `white-space: nowrap` on `.chart-return`.
- [ ] **Step 4:** Run the three files, then the whole SPA suite. Expected: PASS.
- [ ] **Step 5:** Commit `feat(spa): 淨值走勢 badge shows 區間損益 with deposits taken out`.

### Task 4: 累計損益 chart — 3M / 1Y hug the data

**Files:**
- Modify: `frontend/src/app/components/portfolio/futures-detail/cumulative/cumulative-math.ts`, `cumulative-chart.ts`, `cumulative-card.html`
- Test: `cumulative-math.spec.ts`, `cumulative-chart.spec.ts`, `cumulative-card.spec.ts`

**Interfaces:**
- Produces:

```ts
// cumulative-math.ts
export interface CumulativeAxis { min: number; max: number; zero: boolean }  // zero: min <= 0 && 0 <= max
/** Axis for the 3M / 1Y ranges (spec Part 3). */
export function fitAxis(values: readonly number[]): CumulativeAxis;

// cumulative-chart.ts
readonly fit = input<'zero' | 'data'>('zero');
```

`fitAxis`: `lo` / `hi` = min / max of the values; `pad = (hi − lo) / 10`, or `max(|hi| / 10, 1)` when `hi === lo`; `step` = the largest power of ten ≤ `pad`, at least 1 (loop, no logarithm); `min = floor((lo − pad) / step) × step`, `max = ceil((hi + pad) / step) × step`.

Chart with `fit === 'data'`: `scales.y.min` / `.max` from `fitAxis` of the points' `pnl`. `zero` true → everything else as today ($0 dataset, single 「$0」 tick, `fill: 'origin'`). `zero` false → no `$0` dataset, line `fill: 'start'`, y ticks exactly `[max, min]`, labels `formatMoney(value, { sign: 'change' })`, the same tick style as the 「$0」 label (`mirror`, 11px, muted, `labelOffset: -8`). `fit === 'zero'` → today's options, no `y.min` / `y.max`. Tooltip filter, positioner, keyboard, aria text unchanged (the line stays dataset 0).

- [ ] **Step 1: Tests**
  - `cumulative-math.spec.ts` `fitAxis`: `[12345, 22345]` → `{ min: 11000, max: 24000, zero: false }`; `[-500, 1500]` → `{ min: -700, max: 1700, zero: true }`; `[5000, 5000]` → `{ min: 4500, max: 5500, zero: false }`; `[0, 0]` → `{ min: -1, max: 1, zero: true }`; `[100, 1000]` → `{ min: 10, max: 1090, zero: false }`; `[-22345, -12345]` → `{ min: -24000, max: -11000, zero: false }`.
  - `cumulative-chart.spec.ts`: `fit` default → options equal today's (no `y.min`); `fit='data'` with `[12345, 22345]` → `y.min` 11000, `y.max` 24000, one dataset, its `fill` `'start'`, ticks after `afterBuildTicks` are `[24000, 11000]`, tick callback gives 「+$24,000」 / 「+$11,000」; an all-negative range gives 「−$11,000」-style labels as `formatMoney` formats them; `fit='data'` with `[-500, 1500]` → two datasets, `fill` `'origin'`, ticks `[0]`, label 「$0」, `y.min` −700; tooltip label and the ← → keys behave as before in both modes.
  - `cumulative-card.spec.ts`: 全部 passes `fit='zero'`; 3M and 1Y pass `fit='data'`.
- [ ] **Step 2:** Run the three files. Expected: FAIL.
- [ ] **Step 3:** Implement `fitAxis`, the `fit` input (data and options computeds read it), and `[fit]="range() === 'ALL' ? 'zero' : 'data'"` on the card's chart.
- [ ] **Step 4:** Run the three files, then the whole SPA suite. Expected: PASS.
- [ ] **Step 5:** Commit `feat(spa): 累計損益 3M and 1Y ranges hug the data`.

### Task 5: dashboard card row — small bracket, safe wrap

**Files:**
- Modify: `frontend/src/app/components/portfolio/dashboard/futures-card/futures-card.html`, `futures-card.scss`
- Test: `futures-card.spec.ts`

**Interfaces:** none (markup and styles of the existing `data-testid="futures-cumulative-row"`).

- Label markup: `<span class="futures-label futures-label--cumulative"><span class="futures-label-main">累計損益<small class="futures-label-note">（扣掉出入金）</small></span>@if (…) {<small class="futures-label-note futures-label-cumulative-date" data-testid="futures-cumulative-date">到 MM/DD</small>}</span>`.
- Styles: `.futures-label--cumulative { display: inline-flex; flex-wrap: wrap; align-items: baseline; column-gap: 6px; min-width: 0; }`; `.futures-label-main`, `.futures-label-cumulative-date` and this row's `.futures-value` get `white-space: nowrap`; the value does not shrink (`flex-shrink: 0`); the old `margin-left: 6px` on the date goes (the gap replaces it).

- [ ] **Step 1: Tests** — the row label's text is still 「累計損益（扣掉出入金）」 (plus 「到 10/09」 when dates differ); 「（扣掉出入金）」 sits in a `small.futures-label-note`; the date element is a direct child of `.futures-label--cumulative`, not of `.futures-label-main`; stylesheet assertions for the five declarations above; the same-date and null cases unchanged.
- [ ] **Step 2:** Run `futures-card.spec.ts`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the file, then the whole SPA suite. Expected: PASS.
- [ ] **Step 5:** Commit `feat(spa): 累計損益 row bracket in small text, date wraps as a whole`.

---

## After the tasks

- Whole-branch review, then one Multica PR review (non-Claude reviewer) and one re-check.
- Screenshots with fictional data before the SPA goes out: the 淨值走勢 head at 390 / 1100 / 1440, light and dark (normal, negative, 「—」 fallback, no badge), plus 360; the 累計損益 card on 3M and 1Y with $0 inside and outside the range (positive and negative), 全部 unchanged; the dashboard card row at 360 with 「到 MM/DD」 and a seven-digit amount, and at 390 / 1100 / 1440.
- Rollout: backend (no migration) → SPA. No Caddy change.
