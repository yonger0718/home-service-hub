# 期貨累計損益 (PR D) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show 累計損益 = 權益 − 累計淨入金 as a 「累計損益」 card with a line chart on 期貨明細 (D1), and as one row on the dashboard 永豐期貨 card (D2).

**Architecture:** A new pure service turns the stored daily / monthly statement rows into connectable points by the spec's point rule (「接得上」, rules 1–5, builder's calls 1–3). One reader feeds a new `GET /api/portfolio/futures/cumulative` and a `cumulative` field on `/futures/summary`. In the SPA, a chart component (true time axis, $0 line, keyboard) sits inside a card component above the 期貨明細 month stepper. The dashboard card reads `summary.cumulative`.

**Tech Stack:** FastAPI + SQLAlchemy + pydantic (stock-portfolio-service), Angular 21 standalone components with signals, PrimeNG `p-chart` on Chart.js 4.5, Vitest.

**Spec:** `docs/superpowers/specs/2026-11-28-futures-cumulative-pnl-design.md`, **Part 1 only** (rev 1.1). Part 2 (D3) is a later PR and is not built here.

## Global Constraints

- Copy strings come from the spec verbatim: 「累計損益」, 「權益扣掉出入金 · YYYY/MM 起」, 「到 MM/DD」, 「3M」 / 「1Y」 / 「全部」, 「點數不足，還畫不出走勢」, 「YYYY/MM 缺月對帳單，之後的累計損益無法計算」, 「累計損益載入失敗」, 「重試」, 「累計損益（扣掉出入金）」, 「—」, the aria-label pattern 「累計損益走勢，2024/08 到 11/25，最低 −$1,000，最新 +$2,000，使用左右鍵檢視各點」.
- Gain/loss colour works as on the futures card (red = up, green = down, through the existing `.up` / `.down` classes). Use it only for the D1 top-right value and the D2 row value. The chart line uses the normal text colour.
- Use existing colour tokens only (`--app-text`, `--app-text-muted`, `--app-accent-soft`, `--app-border`, `.up` / `.down`). No new hex values. Light and dark must both work.
- Range buttons are 44px high (`min-height: 44px`, set by a page-level class through `::ng-deep .seg-toggle button`, as `settings.scss` already does). Do not change `app-seg-toggle`.
- No horizontal page scroll at 390px.
- The API sends amounts as 4-decimal strings (`f"{Decimal(v):.4f}"`), dates as `YYYY-MM-DD` and months as `YYYY-MM`.
- No migration and no writes. Every response has an explicit pydantic response model. Do not change `sinopac_futures_series`, the snapshot, net worth or the month summary.
- Fixtures are fictional (範例期貨 / 範例選, round amounts). The repo is public.
- Never run `npm run config`, `set-env.js`, `npm run build` or `npm start` in the worktree. SPA tests: `cd frontend && npx ng test --watch=false --include <spec>`. Full suite: `npx ng test --watch=false`.
- Backend tests, from `services/stock-portfolio-service`: `set -a; eval "$(grep -E '^(POSTGRES_(HOST|PORT|USER|PASSWORD|DB)|DB_HOST|ACCOUNTING_DB)=' ~/workspace/home-hub/.env)"; set +a; PYTHONPATH=$PWD/../shared-python-lib .venv/bin/python -m pytest <file> -q -p no:cacheprovider`. Tests run on in-memory SQLite. Never print `.env` values and never run alembic.
- Commits end with `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`. Never commit `.superpowers/`, `.venv`, `node_modules` or `frontend/src/environments/`.

## Review Focus

- **Decimal scale and type in the link test.** A `prev_balance` of `Decimal("1000")` must link to a stored `balance` of `Decimal("1000.0000")`, including after a SQLite round trip, and `Decimal("1000.0001")` must not link. Compare with `Decimal ==`, never `str` or `float` (Task 1 `test_link_ignores_decimal_scale`, Task 2 `test_cumulative_links_after_db_round_trip`).
- **A daily dated on a `month_end` while that monthly row is missing.** It is an ordinary mid-month point, and it can be the last daily of L+1 that the bridge links to. Call 3 drops a daily only when a monthly row for that month exists (Task 1 `test_daily_on_month_end_without_monthly_is_a_point`).
- **The bridge when L+1 has no dailies at all.** There is no last daily to link to, so L+2's dailies are skipped, `latest` is L's month-end point and `ends_early` stays null. No crash, and no link to L's `m` (Task 1 `test_bridge_refused_when_l1_has_no_dailies`).
- **`/summary?as_of=` earlier than the newest source during a bridge.** The rule runs on the sources dated on or before `as_of`. A daily in L+3 after `as_of` must not trigger call 1 at that `as_of` (Task 2 `test_summary_cumulative_as_of_inside_bridge`).
- **Dark mode line colour.** The line and fill colours are read from CSS variables when the chart is built. A theme switch after the first render must rebuild them, or the line stays near-black on the dark surface (Task 3 `rebuilds line colours when the theme switches`).

---

### Task 1: `futures_cumulative_service` — the point rule

**Files:**
- Create: `services/stock-portfolio-service/app/services/futures_cumulative_service.py`
- Test: `services/stock-portfolio-service/tests/unit/test_futures_cumulative.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class CumulativePoint: date: date; total_equity: Decimal; net_in: Decimal`, with property `pnl -> Decimal` (`total_equity - net_in`).
  - `@dataclass(frozen=True) class CumulativeSeries: start: date | None; points: tuple[CumulativePoint, ...]; ends_early: date | None`, with property `latest -> CumulativePoint | None`. `start` and `ends_early` are first-of-month dates.
  - `build(days: Sequence[FuturesStatementDay], months: Sequence[FuturesStatementMonth]) -> CumulativeSeries`. It is pure, takes rows in any order and reads only `statement_date`, `prev_balance`, `deposits_net`, `balance`, `total_equity` (daily) and `month`, `month_end`, `a`, `b`, `m`, `total_equity` (monthly).
  - `series(db: Session, as_of: date | None = None) -> CumulativeSeries` loads daily rows with `statement_date <= as_of` and monthly rows with `month_end <= as_of` (all rows when `as_of` is None), then calls `build`.
  - For D3, later: 累計淨入金 at the source that applies on date t is the `net_in` of the point dated `equity_at(t).source_date`, and it is known iff that point exists. Build nothing for this now.

- [ ] **Step 1: Write the failing tests.** Use transient ORM rows (no session) from two helpers: `_d(day, prev, bal, dep="0", eq=None)` (`eq` defaults to `bal`) and `_m(month_end, a, b, m, eq=None)`. Use round fictional amounts. Assert on `[(p.date, p.net_in, p.pnl) for p in s.points]`, `s.latest` and `s.ends_early`.
  - `test_empty`: `build([], [])` gives `start None, points (), ends_early None, latest None`.
  - `test_chain_intact_month_end_and_mid_month_points`: two months, each with a monthly row and two linked dailies. A mid-month `net_in` is anchor + the earlier months' `b` + this month's `deposits_net` up to that day. A month-end `net_in` is anchor + Σ `b` through this month.
  - `test_break_mid_month_skips_rest_of_month_only`: the second daily's `prev_balance` ≠ the first's `balance`. The second and third dailies are absent, the month-end point is present, and the next month's dailies are drawn.
  - `test_first_daily_not_linked_skips_whole_month_keeps_month_end`
  - `test_monthly_arrives_later_keeps_skipped_points_skipped`: the same daily rows with and without the later monthly row. The skipped dates stay absent, and only the month-end point is added.
  - `test_newest_daily_skipped_latest_is_last_connectable`: `latest.date` is the older connectable date.
  - `test_same_date_daily_and_monthly_one_point_monthly_figures`: one point on `month_end`, with the monthly `total_equity` and `b`.
  - `test_missing_monthly_ends_early_keeps_gap_month_chained_dailies`: months 08 ✓, 09 dailies only, 10 ✓. `ends_early == date(…, 9, 1)`. September's chained dailies are drawn. Nothing dated in October is drawn.
  - `test_monthly_a_mismatch_ends_early`: September's `a` ≠ August's `m`, so `ends_early` = September and nothing after September's chained dailies is drawn.
  - `test_bridge_links_l2_points`: L monthly, L+1 dailies only, L+2's first `prev_balance` = L+1's last `balance`. L+2 points have `net_in` = anchor + Σ `b` through L + Σ of all L+1 `deposits_net` + L+2 `deposits_net` up to that day. `ends_early is None`.
  - `test_bridge_refused_l1_broke_mid_month`: L+2 dailies are absent, `latest` is the last L+1 connectable point and `ends_early is None`.
  - `test_bridge_refused_prev_balance_mismatch`: same assertions as the previous test.
  - `test_two_months_late_ends_early_l1`: dailies in L+1, L+2 and L+3, no monthly rows after L. `ends_early` = L+1, L+1's chained dailies are drawn, and nothing from L+2 on.
  - `test_monthly_after_missing_one_no_bridge`: L+1 dailies, L+2 monthly row plus a linked L+2 daily. `ends_early` = L+1 and no L+2 point.
  - `test_l1_monthly_arrives_l2_relinks_to_its_m`: L+1 monthly with `a` = L's `m` and a `b` that differs from the L+1 daily sum. L+2 `net_in` follows the monthly `b`, and L+1's month-end point is present.
  - `test_l1_monthly_mismatch_after_bridge_ends_early`: L+1 monthly `a` ≠ L's `m`, so `ends_early` = L+1.
  - `test_first_month_anchor_zero` and `test_first_month_anchor_non_zero`: anchor = first monthly `a` (0 and 100000). The first daily links to `a`. `start` = the earliest statement's month.
  - `test_first_month_without_monthly_anchors_on_first_prev_balance`: call 2's fallback. The first month then behaves as L+1 of a virtual L whose `m` is the anchor.
  - `test_calendar_month_with_no_rows_is_a_missing_monthly`: monthly rows for 08 and 10 only, nothing in 09, so `ends_early` = September.
  - Review Focus: `test_link_ignores_decimal_scale`, `test_daily_on_month_end_without_monthly_is_a_point`, `test_bridge_refused_when_l1_has_no_dailies`.
- [ ] **Step 2:** Run `tests/unit/test_futures_cumulative.py`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement `build` and `series`.** The loop the tests pin is below. "Chain from x" means: walk the dailies in date order, stop at the first one whose `prev_balance != x`, add `deposits_net` to the running `net_in` before each point, and set `x = balance` after each point. The chain keeps its own running total that starts from the `net` it is given; it never writes the outer `net`, which changes only on a linked monthly (`net += M.b`). An empty L+2 list makes the bridge do nothing; it must not raise (review AGENT-646).

```
F = earliest month with any row; start = F
if F has a monthly row: anchor = F.a   else: anchor = earliest daily's prev_balance   # call 2
m_prev, net, L = anchor, anchor, F - 1 month                                       # virtual L when F lacks a monthly row
for M = F, F+1, ... up to the last month with any row:
    eligible = M's dailies, minus those dated on or after M's month_end when a monthly row for M exists   # call 3
    draw chain(eligible from m_prev, net)
    if M has a monthly row and M.a == m_prev:
        draw (M.month_end, M.total_equity, net + M.b); m_prev = M.m; net += M.b; L = M; continue
    # M is L+1, the gap month
    if M has no monthly row and no monthly row after L exists and no daily is dated in L+3 or later:   # rule 5
        ends_early = None
        if M's eligible dailies all chained (non-empty) and L+2's first daily.prev_balance == M's last daily.balance:
            draw chain(L+2 dailies from that balance, net + Σ all M deposits_net)
    else:
        ends_early = M                                                                  # call 1
    stop
```

- [ ] **Step 4:** Run the file. Expected: all pass.
- [ ] **Step 5:** Commit `feat(portfolio): futures cumulative P&L point rule`.

### Task 2: Endpoint `/futures/cumulative` and `cumulative` on `/futures/summary`

**Files:**
- Create: `services/stock-portfolio-service/app/schemas/futures_cumulative.py`
- Modify: `app/schemas/futures_summary.py`, `app/routers/futures.py`, `app/services/futures_summary_service.py`, `app/services/futures_cumulative_service.py`
- Test: `services/stock-portfolio-service/tests/integration/test_futures_cumulative.py`, `tests/integration/test_futures_summary.py`

**Interfaces:**
- Consumes: `series`, `CumulativeSeries`, `CumulativePoint` from Task 1.
- Produces:
  - Schemas: `CumulativePointOut(BaseModel): date: str; pnl: str` and `FuturesCumulative(BaseModel): start: Optional[str]; points: list[CumulativePointOut]; latest: Optional[CumulativePointOut]; ends_early: Optional[str]`. `FuturesSummary.cumulative: Optional[CumulativePointOut]` imports `CumulativePointOut` from `futures_cumulative`.
  - Service helpers in `futures_cumulative_service`: `point_out(p: CumulativePoint | None) -> dict | None` (`{"date": "YYYY-MM-DD", "pnl": "<4dp>"}`) and `response(s: CumulativeSeries) -> dict` (months as `YYYY-MM`).
  - Route `GET /api/portfolio/futures/cumulative`, `response_model=FuturesCumulative`, handler `get_futures_cumulative(db)`. It has no query parameters and needs read scope (GET; the token middleware maps it).
  - `futures_summary_service.summary` adds `"cumulative": point_out(series(db, as_of).latest)`. The early return for "no value" carries `"cumulative": None` too.

- [ ] **Step 1: Write the failing tests.** Reuse the `_day` / `_month` helper style of `test_futures_detail.py`, setting `prev_balance`, `balance`, `deposits_net`, `total_equity`, `a`, `b`, `m` explicitly.
  - `test_cumulative_empty`: the body equals `{"start": None, "points": [], "latest": None, "ends_early": None}`.
  - `test_cumulative_shape_and_order`: points come oldest first with keys exactly `{"date", "pnl"}`. Amounts are 4-decimal strings (e.g. `"2000.0000"`, `"-1000.0000"`), `start` is `"YYYY-MM"`, and `latest` equals the last point.
  - `test_cumulative_ends_early_month_key`: `ends_early == "2026-09"`.
  - `test_cumulative_response_model_drops_extra_keys`: monkeypatch `futures_cumulative_service.response` to add a top-level `"debug"` key and a per-point `"net_in"` key. Neither appears in the body.
  - Summary (`test_futures_summary.py`): update `test_summary_empty` to expect `"cumulative": None`. Add `test_summary_cumulative_latest` (the date and pnl of the last connectable point, which differ from `value.source_date` when the newest daily is skipped) and `test_summary_cumulative_as_of_uses_sources_up_to_it` (an `as_of` before the newest source returns the point at or before it).
  - Review Focus: `test_cumulative_links_after_db_round_trip`: stored `balance` `"1234.5600"`, next `prev_balance` `"1234.56"`. Both points are drawn. `test_summary_cumulative_as_of_inside_bridge`: L monthly, L+1 dailies, L+2 bridged daily, L+3 daily. With `as_of` in L+2, `cumulative` is the L+2 point. With `as_of` after the L+3 daily, it is L+1's last daily.
- [ ] **Step 2:** Run both files. Expected: FAIL (404 / missing key).
- [ ] **Step 3:** Implement the schemas, helpers, route and summary field. The service README lists no futures routes today, so leave it unchanged.
- [ ] **Step 4:** Run both files, then `tests/integration/test_futures_detail.py` and `tests/integration/test_futures_series.py`. Expected: all pass.
- [ ] **Step 5:** Commit `feat(portfolio): futures cumulative endpoint and summary field`.

### Task 3: SPA model, service, and the cumulative chart

The chart comes before the card because the card consumes it. A separate component keeps the keyboard and theme code out of the card.

**Files:**
- Modify: `frontend/src/app/models/portfolio.model.ts`, `frontend/src/app/services/portfolio.service.ts`, `frontend/src/app/services/portfolio.service.spec.ts`
- Create: `frontend/src/app/components/portfolio/futures-detail/cumulative/cumulative-math.ts`, `cumulative-math.spec.ts`, `cumulative-chart.ts`, `cumulative-chart.html`, `cumulative-chart.scss`, `cumulative-chart.spec.ts`

**Interfaces:**
- Produces:
  - Model: `interface FuturesCumulativePoint { date: string; pnl: string }`, `interface FuturesCumulative { start: string | null; points: FuturesCumulativePoint[]; latest: FuturesCumulativePoint | null; ends_early: string | null }`, and `FuturesSummary.cumulative?: FuturesCumulativePoint | null` (missing means null, for an API older than this PR).
  - Service: `getFuturesCumulative(): Observable<FuturesCumulative>` (`GET /api/portfolio/futures/cumulative`).
  - Math (pure, exported):
    - `type CumulativeRange = '3M' | '1Y' | 'ALL'`
    - `dayNumber(date: string): number` (UTC days since epoch)
    - `dayLabel(day: number): string` (`YYYY/MM/DD`)
    - `rangeStart(latest: string, range: '3M' | '1Y'): string` (calendar months back, day clamped to the target month's length)
    - `cutRange(points: FuturesCumulativePoint[], range: CumulativeRange): FuturesCumulativePoint[]` (dated on or after `rangeStart(last.date, range)`; `'ALL'` returns the input)
    - `cumulativeAria(points: FuturesCumulativePoint[]): string` (the spec's pattern: first point as `YYYY/MM`, last as `MM/DD`, low and latest via `formatMoney(…, { sign: 'change' })`)
  - Chart: `FuturesCumulativeChartComponent`, selector `app-futures-cumulative-chart`, `points = input.required<FuturesCumulativePoint[]>()` (≥ 2 points; the card guarantees it).

- [ ] **Step 1: Write the failing tests.**
  - math: `dayNumber('2026-11-25') - dayNumber('2026-11-20') === 5`, and the same across a month end. `rangeStart('2026-11-25','3M') === '2026-08-25'`, `rangeStart('2026-05-31','3M') === '2026-02-28'`, `rangeStart('2028-02-29','1Y') === '2027-02-28'`. `cutRange` keeps a point dated exactly on the start. `cumulativeAria` returns 「累計損益走勢，2024/08 到 11/25，最低 −$1,000，最新 +$2,000，使用左右鍵檢視各點」 for a fixture with those values. For a negative-only series (−500, −1,500, −1,000) it returns 「…最低 −$1,500，最新 −$1,000…」 (the $0 line never counts as the low).
  - chart, with `p-chart` stubbed as in `dashboard.spec.ts` (`ChartStubComponent` with a `chart` of `vi.fn()`s, via `overrideComponent(..., { set: { imports: [ChartStubComponent] } })`):
    - `datasets[0].data` equals `points.map(p => ({ x: dayNumber(p.date), y: Number(p.pnl) }))`, so the length matches with no forward-fill and the gaps stay unequal. `tension: 0`.
    - `datasets[1]` is the $0 line: `[{ x: min, y: 0 }, { x: max, y: 0 }]` with `borderDash` set and `pointRadius: 0`.
    - `scales.x.type === 'linear'`. `scales.x.afterBuildTicks(scale)` leaves exactly the min and max ticks, and the tick callback labels them `YYYY/MM/DD`.
    - The line colour is `--app-text` and the fill is `--app-accent-soft` (set on `document.documentElement.style` in the test). `plugins.tooltip.filter` drops dataset 1. The tooltip title is `YYYY/MM/DD` and the label is 「累計損益 +$2,000」.
    - The wrapper has `tabindex="0"`, `role="img"` and an `aria-label` equal to `cumulativeAria(points)`.
    - Focus activates the last point (`setActiveElements([{ datasetIndex: 0, index: last }])`) and the `aria-live="polite"` text reads 「2026/11/25 · 累計損益 +$2,000」. ←/→ move and clamp at the ends. Blur clears both.
    - Review Focus: `rebuilds line colours when the theme switches`. Change `--app-text`, emit `AppearanceService.dark$.next(true)`, and `datasets[0].borderColor` takes the new value.
- [ ] **Step 2:** Run both specs. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Follow the 淨值走勢 pattern in `dashboard.ts`: `onChartFocus` / `onChartKeydown` / `onChartBlur` / `showChartPoint`, with `@ViewChild` `UIChart` and `hoverGuidePlugin` from `../../dashboard/chart-guide.plugin`. Only dataset 0 is ever made active.
  - Read colours through `getComputedStyle(document.documentElement)`, rebuild on `AppearanceService.dark$`, and call `markForCheck` then `chart.update('none')`.
  - Set `fill: 'origin'` on dataset 0.
  - Use `interaction: { mode: 'nearest', axis: 'x', intersect: false }` (with `'index'` mode the two-point $0 dataset would line up by index).
  - y ticks use `formatMoney(value)`.
  - The chart box has a fixed height (as `.networth-chart`), and `p-chart` is `display: block; height: 100%`.
  - Add `getFuturesCumulative`, with a test in `portfolio.service.spec.ts` next to the summary one.
- [ ] **Step 4:** Run both specs and `services/portfolio.service.spec.ts`. Expected: all pass.
- [ ] **Step 5:** Commit `feat(spa): futures cumulative chart with time axis and keyboard`.

### Task 4: 「累計損益」 card on 期貨明細 (D1)

**Files:**
- Create: `frontend/src/app/components/portfolio/futures-detail/cumulative/cumulative-card.ts`, `cumulative-card.html`, `cumulative-card.scss`, `cumulative-card.spec.ts`
- Modify: `frontend/src/app/components/portfolio/futures-detail/futures-detail.ts` (imports), `futures-detail.html`, `futures-detail.spec.ts`

**Interfaces:**
- Consumes: `getFuturesCumulative`, `FuturesCumulative`, `cutRange`, `CumulativeRange` and `FuturesCumulativeChartComponent` from Task 3.
- Produces: `FuturesCumulativeCardComponent`, selector `app-futures-cumulative-card`, with no inputs. It loads on init. Signals: `state: 'loading' | 'ready' | 'error'`, `data`, `range` (default `'ALL'`), computed `shown()` = `cutRange(data.points, range)`.

- [ ] **Step 1: Write the failing tests.** Stub `PortfolioService.getFuturesCumulative` with `of` / `throwError` (as `futures-card.spec.ts` does) and the chart with a stub component that exposes its `points` input.
  - The bento title is 「累計損益」. The subtitle is 「權益扣掉出入金 · 2024/08 起」 (from `start`).
  - Top right: `+$2,000` with `.up`, a negative value with `.down`, `$0` with neither. 「到 11/25」 is always present, including in the one-point state and when a range leaves one point.
  - Range: three `app-seg-toggle` options labelled 3M / 1Y / 全部, with 全部 `aria-checked` by default. Picking 3M passes `cutRange(points, '3M')` to the chart stub, and the top-right value stays the latest point. `cumulative-card.scss` (read with `readFileSync`, as `futures-detail.spec.ts` does) has `min-height: 44px` under the range class.
  - One point: the value and 「到 MM/DD」 show, there is no chart, and the text is 「點數不足，還畫不出走勢」.
  - A range with fewer than 2 points shows the same text, the buttons stay, and going back to 全部 brings the chart back.
  - `ends_early: '2026-09'` shows the muted line 「2026/09 缺月對帳單，之後的累計損益無法計算」 under the chart. The line is absent when `ends_early` is null.
  - `latest: null` (with `ends_early` set) shows 「—」 in place of the value, no 「到」 text, and the 缺月 line.
  - `start: null` (no statements) renders nothing.
  - On error, an `app-banner` with heading 「累計損益載入失敗」 and action 「重試」 appears inside the card. 重試 calls the service again and shows the card on success.
  - Page (`futures-detail.spec.ts`): replace the real card with a stub selector `app-futures-cumulative-card` (`overrideComponent`) so `HttpTestingController.verify()` still holds. The stub renders before `[data-testid="month-picker"]` once months load, and does not render in the 尚無期貨對帳單 state or the months error state.
- [ ] **Step 2:** Run both specs. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Markup: an `app-bento` titled 「累計損益」. The head row holds the subtitle on the left and the value plus 「到 MM/DD」 on the right. The value text uses `formatMoney(…, { sign: 'change' })` and its colour comes from `displayedSign`. The head row wraps on narrow widths (`flex-wrap`, `min-width: 0`), so there is no horizontal scroll at 390px.
  - Under the head (order changed during execution to follow the design draft): the chart when `shown().length >= 2`, else the 點數不足 text at the same height; then the 缺月 line (`--app-text-muted`); then `app-seg-toggle` with the class `fc-range`, `ariaLabel="累計損益區間"`, as the last row.
  - Page: place `<app-futures-cumulative-card />` inside the `@if (selected(); as current)` block, directly above `.fd-stepper`.
- [ ] **Step 4:** Run both specs, then the full SPA suite. Expected: all pass.
- [ ] **Step 5:** Commit `feat(spa): 期貨明細 累計損益 card`.

### Task 5: Dashboard futures card row (D2)

**Files:**
- Modify: `frontend/src/app/components/portfolio/dashboard/futures-card/futures-card.html`, `futures-card.scss`, `futures-card.spec.ts`

**Interfaces:**
- Consumes: `FuturesSummary.cumulative?` from Task 3, and the existing `md()`, `money()` and `sign()` helpers.
- Produces: a row `data-cell="l4"`, `data-testid="futures-cumulative-row"`, placed after the `@if (d.month; as m)` block inside `futures-col-main`. In the two-column layout it lands in grid row 4 through the existing `[data-cell$='4']` rule, so the grid needs no change.

- [ ] **Step 1: Write the failing tests.**
  - The row's previous sibling is `[data-testid="futures-realized-row"]`. Its label text is 「累計損益（扣掉出入金）」.
  - The value is `money(pnl, true)` with `.up` / `.down`.
  - The value is 「—」 when `cumulative` is `null`, and also when the key is missing.
  - 「到 MM/DD」 appears only when `cumulative.date !== value.source_date`, as small muted text after the label. Same date: no such text.
  - The no-statement compact line 「尚無期貨對帳單」 is unchanged.
- [ ] **Step 2:** Run the spec. Expected: FAIL.
- [ ] **Step 3:** Implement the row. The muted date reuses the `futures-label-note` style or a sibling class with `--app-text-muted`.
- [ ] **Step 4:** Run the spec, then the full SPA suite. Expected: all pass.
- [ ] **Step 5:** Commit `feat(spa): 永豐期貨 card 累計損益 row`.

---

## Release (after review, outside the worktree)

API first: a release checkout, no migration. Then the SPA. There is no new route, so no Caddy change. Before the SPA goes out, take screenshots at 390 / 1100 / 1440, light and dark, with fictional data: the page card, the dashboard card and the 「到 MM/DD」 case.
