# 累計損益 tick bands, round ticks, 淨值走勢 trend colour — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Three display follow-ups the owner asked for after the D3 screenshots, plus one test assertion.

**Architecture:** SPA only for the three display items (`cumulative-math.ts` `fitAxis`, `cumulative-chart.ts` options, `dashboard.ts` / `dashboard.html` colour source); one backend test file. No API change, no migration.

**Tech Stack:** Angular 21, Chart.js 4.5 through PrimeNG `p-chart`, Vitest; pytest.

**Spec:** `docs/superpowers/specs/2026-11-28-futures-cumulative-pnl-design.md` — "Part 4 — owner follow-ups after the D3 screenshots".

## Global Constraints

- 「全部」 on the 累計損益 card does not change. "$0 inside the axis range" rendering does not change (dashed line, 「$0」 label, area to $0).
- Two-label mode: no backdrop on the labels; an 18px band above and an 18px band below the plot; the line, the points and the area's top edge stay between them. Labels keep the 「$0」 label's style (11px, muted), signed (「+$30,000」, 「−$40,000」).
- Tick unit: 1, 2 or 5 × 10^k, k ≥ 0; the smallest unit with at most 10 cells; ends floored / ceiled to the unit.
- 淨值走勢: colour follows 區間損益 only when the badge shows an amount other than $0 (as displayed); otherwise the old rule (`periodReturn() >= 0`).
- The top-right figure, tooltip and keyboard behaviour of the 累計損益 chart do not change. The 淨值走勢 badge text and the 帳戶總值 line do not change.
- Fictional round-number fixtures; public repo. Never run `npm run config` / `set-env.js` / `npm run build` / `npm start`.

## Review Focus

- A range whose data sits exactly on a tick multiple (max = +$42,000): the line touches the plot's top edge — the top label must still be clear of it (it is in the band above).
- Lowest point at the left edge in two-label mode: nothing covers the line's start; the bottom label is below the plot.
- Negative ranges and `-0` (`[-1150, -150]` → max 0, not −0; that range has $0 inside).
- Tiny spans and non-integer values (`[100.2, 100.7]`): unit never below 1; no endless loop; `[0, 0]`.
- 淨值走勢: the colour must change when only the range changes (cache hit), and fall back when the badge is 「—」 or hidden.

---

### Task 1: `fitAxis` on 1-2-5 units; two labels in bands, no backdrop

> **Amended after screenshots round 1:** the bottom band comes from the x scale's grid `tickLength` (18, grid hidden), not from `x.ticks.padding` as Steps 4 and 6 first said — the padding counts twice in the axis height and insets the plot sideways. The tests assert `x.grid` and that `x.ticks.padding` is undefined.

**Files:**
- Modify: `frontend/src/app/components/portfolio/futures-detail/cumulative/cumulative-math.ts` (`fitAxis`)
- Modify: `frontend/src/app/components/portfolio/futures-detail/cumulative/cumulative-chart.ts` (`buildOptions`, `fittedY`)
- Test: `cumulative-math.spec.ts`, `cumulative-chart.spec.ts` in the same folder

**Interfaces:**
- Produces: `fitAxis(values: readonly number[]): CumulativeAxis` — same signature and `{ min, max, zero }` shape as today.

- [ ] **Step 1: failing `fitAxis` tests** (replace the pad-based vectors; `toEqual` on the full result):

| input | result |
|---|---|
| `[30100, 40900]` | `{ min: 30000, max: 42000, zero: false }` |
| `[18000, 38000]` | `{ min: 18000, max: 38000, zero: false }` |
| `[-40000, -31000]` | `{ min: -40000, max: -31000, zero: false }` |
| `[100, 1100]` | `{ min: 100, max: 1100, zero: false }` |
| `[-500, 1200]` | `{ min: -600, max: 1200, zero: true }` |
| `[-1150, -150]` | `{ min: -1200, max: 0, zero: true }` and `Object.is(max, -0)` is false |
| `[30000, 30000]` | `{ min: 28000, max: 32000, zero: false }` |
| `[0, 0]` | `{ min: -1, max: 1, zero: true }` |
| `[7]` | `{ min: 6, max: 8, zero: false }` |
| `[100.2, 100.7]` | `{ min: 100, max: 101, zero: false }` |
| `[1234567, 9876543]` | `{ min: 1000000, max: 10000000, zero: false }` |

Plus a property test over a few hundred seeded pseudo-random pairs (lo < hi, magnitudes 1 … 1e9, both signs): `min <= lo`, `max >= hi`, `(max - min) / unit` is an integer between 1 and 10 where `unit` is recovered as the 1-2-5 unit the rule picks, and for spans of at least 10 the cell count is at least 4.

- [ ] **Step 2: run** `cd frontend && npx ng test --watch=false --include src/app/components/portfolio/futures-detail/cumulative/cumulative-math.spec.ts` — the new vectors fail.

- [ ] **Step 3: implement `fitAxis`.** Units in ascending order 1, 2, 5, 10, 20, 50, …; for `lo < hi` take the first unit `u` with `Math.ceil(hi / u) - Math.floor(lo / u) <= 10`; `min = Math.floor(lo / u) * u`, `max = Math.ceil(hi / u) * u`. For `lo === hi`: `u` = the largest unit `<= Math.max(Math.abs(hi) / 10, 1)`; `min = Math.floor(lo / u) * u - u`, `max = Math.ceil(hi / u) * u + u`. Normalise `-0`. `zero = min <= 0 && 0 <= max`.

- [ ] **Step 4: failing chart tests** (`cumulative-chart.spec.ts`, two-label mode = `fit='data'` with every value above 0, and one with every value below 0):
  - no tick option has `showLabelBackdrop` true and none has `backdropColor` (on any y scale);
  - `options.scales.x.grid` equals `{ display: false, drawTicks: true, tickLength: 18 }` and `options.scales.x.ticks.padding` is unset (`fit='zero'` and `fit='data'` with $0 inside keep `{ display: false, drawTicks: false }`, padding unset);
  - the top label: scale `y` has exactly one tick, at `axis.max`, `labelOffset` −8, `mirror` true, callback text signed;
  - the bottom label: a second scale `yLow` (`position: 'left'`, same `min` / `max`, `grid` and `border` hidden, `mirror` true) has exactly one tick, at `axis.min`, `labelOffset` +9, callback text signed; it exists only in two-label mode;
  - the line dataset has `fill: 'start'`, uses scale `y`, and there is still exactly one dataset (no $0 dataset);
  - `layout.padding.top` is unchanged (18);
  - the existing theme-switch test for `backdropColor` is replaced by one that the two labels' `color` is re-read after a theme switch.

- [ ] **Step 5: run** the chart spec — the new tests fail.

- [ ] **Step 6: implement** in `cumulative-chart.ts`: `fittedY` returns the top-label scale for the two-label case without the backdrop options; `buildOptions` adds `yLow` and the x grid `tickLength` only in that case. A constant `LABEL_BAND = 18` next to `ZERO_LABEL_TOP`. Update the comments that describe the backdrop.

- [ ] **Step 7: run** both specs, then the whole SPA suite (`cd frontend && npx ng test --watch=false`).

- [ ] **Step 8: commit** `feat(spa): 累計損益 3M/1Y ticks on round units, labels in bands above and below the plot`

### Task 2: 淨值走勢 colour follows 區間損益

**Files:**
- Modify: `frontend/src/app/components/portfolio/dashboard/dashboard.ts` (new computed; `rebuildChart`), `dashboard.html` (legend swatch)
- Test: `dashboard.spec.ts`

**Interfaces:**
- Consumes: `periodPnl()` (`{ amount: number | null } | null`), `periodReturn()`, `displayedSign` / `formatMoney` from `components/ui/format` (the amount badge's zero rule: `displayedSign(n, formatMoney(n, { sign: 'change' }))`).
- Produces: `readonly trendUp = computed<boolean>(...)` on the dashboard component.

- [ ] **Step 1: failing tests** in `dashboard.spec.ts` (fixtures: fictional round numbers, points with stock data):
  - total rose, 區間損益 negative (flows larger than the rise) → legend swatch `.chart-swatch.holdings` has `.down`, and the 持股淨值 dataset's `borderColor` / `backgroundColor` are the `--app-trend-negative` / `--app-trend-negative-soft` values (replaces the D3 test that expected no `.down` here);
  - total fell, 區間損益 positive (net withdrawals) → no `.down`, positive colours;
  - badge 「—」 (`net_flow_known: false` at an end) with a falling total → `.down` (old rule); with a rising total → no `.down`;
  - no badge (points without `net_flow_twd`) → old rule;
  - 區間損益 displays 「$0」 (amount 0.4) with a falling total → `.down` (old rule);
  - switching to a cached range whose 區間損益 has the other sign changes the swatch and the dataset colours.

- [ ] **Step 2: run** `cd frontend && npx ng test --watch=false --include src/app/components/portfolio/dashboard/dashboard.spec.ts` — they fail.

- [ ] **Step 3: implement.** `trendUp`: when `periodPnl()?.amount` is a number whose displayed sign is not 0 → that sign is positive; otherwise `periodReturn() >= 0`. `rebuildChart` and the swatch's `[class.down]` read `trendUp()`. Make sure the chart is rebuilt after the raw points for the new range are set (the colour must not lag one range behind). Update the `periodReturn` comment.

- [ ] **Step 4: run** the dashboard specs, then the whole SPA suite.

- [ ] **Step 5: commit** `feat(spa): 淨值走勢 line and legend colour follow 區間損益`

### Task 3: snapshot-trigger test asserts the refresh

**Files:**
- Test: `services/stock-portfolio-service/tests/integration/test_history_endpoint.py` (`test_snapshot_trigger_relocks_and_refreshes_before_the_flow_read`)

- [ ] **Step 1:** in that test, wrap `db_session.refresh` (delegate to the real method) so the recorded order is `write_today_snapshot` → `lock:shared` → `refresh` → `flows_at`, and assert it. Check it fails when `db.refresh(row)` is removed from `app/routers/history.py` (remove the line locally, run, restore the line — do not commit the removal).
- [ ] **Step 2: run** the file, then the backend suite (recipe in the brief).
- [ ] **Step 3: commit** `test(portfolio): snapshot trigger test asserts the refresh before the flow read`

---

## After the tasks

- Whole-branch review; one Multica PR review (non-Claude) + one re-check.
- Fictional screenshots for the owner: 累計損益 3M / 1Y all-gain, all-loss, lowest point at the left edge (390 and 1440, light and dark for the first two); 淨值走勢 "total up, 區間損益 negative" (and the reverse). Measure: label boxes vs the line's nearest point (no overlap), bottom label vs date labels, card height equal to 全部.
- Rollout: SPA only (the backend change is a test).
