# 永豐期貨 card and 期貨明細 round 2 (PR C) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rebuild the dashboard 永豐期貨 card and the 期貨明細 page to the owner's second-round drafts, with two additive API fields.

**Architecture:** The detail API gains `opened` per position and `findings_count` in the summary. The SPA card derives one "stale" rule from the summary (reading the optional `prev_trading_day`) and tells the dashboard; the detail page keeps its component and gets a stepper, summary tiles, fill-day cards, quiet-day lists and grouped 留倉.

**Tech Stack:** FastAPI + pydantic (stock-portfolio-service), Angular 21 standalone components with signals, Vitest.

**Spec:** `docs/superpowers/specs/2026-11-28-futures-card-detail-c-design.md` (binding; every copy string is there and is used verbatim).

## Global Constraints

- Copy strings, colours rules and the fill-kind table come from the spec verbatim. Gain/loss colour only where the spec says so; everything else is plain text colour.
- Colours and spacing use existing tokens (`--app-primary`, `--app-banner-warn`, `--app-banner-warn-soft`, `--app-up` / `--app-down` or the classes `.up` / `.down` already used in these components); no new hex values. Light and dark both work.
- Touch targets (stepper arrows, 平倉明細 toggle) are at least 44px high; links and buttons are real `<a>` / `<button>` elements with visible focus.
- No horizontal page scroll at 390px.
- `prev_trading_day` is optional on the summary type: missing, `undefined` and `null` all mean "not stale".
- Fixtures and test data are fictional (`範例期貨`, `範例選`); the repo is public.
- Never run `npm run config`, `set-env.js`, `npm run build` or `npm start` in the worktree. SPA tests: `cd frontend && npx ng test --watch=false --include <spec>`; full suite `npx ng test --watch=false`.
- Backend tests: from `services/stock-portfolio-service`, `set -a; eval "$(grep -E '^(POSTGRES_(HOST|PORT|USER|PASSWORD|DB)|DB_HOST|ACCOUNTING_DB)=' ~/workspace/home-hub/.env)"; set +a; PYTHONPATH=$PWD/../shared-python-lib .venv/bin/python -m pytest tests/integration/test_futures_detail.py -q -p no:cacheprovider` (tests run on in-memory SQLite). Never print `.env` values, never run alembic.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.superpowers/`, `.venv`, `node_modules` or `frontend/src/environments/`.

## Review Focus

- A summary without `prev_trading_day` (the API before PR B) must render the normal C1 line, never the banner.
- A position group whose lots are not adjacent in the API list still forms one group.
- A month whose newest days are all quiet, or all fill days, or a single day: the quiet-run grouping must not drop or duplicate a day.
- An option closing fill (平買 / 平賣 with `right`) is 收 / 付權利金 by sign and still gets the toggle.
- `fills_total` null on a day with fills: no 當日合計 row, no crash.

---

### Task 1: API fields `opened` and `findings_count`

**Files:**
- Modify: `services/stock-portfolio-service/app/schemas/futures_detail.py`, `app/services/futures_detail_service.py`
- Test: `services/stock-portfolio-service/tests/integration/test_futures_detail.py`

**Interfaces:**
- Produces: `PositionOut.opened: str` (`YYYY-MM-DD`, from the stored position's `opened`); `DetailSummaryOut.findings_count: int` (daily_sum: number of the month's daily rows with truthy `findings`; monthly: 0).

- [ ] Write failing tests: `test_positions_carry_opened_date`, `test_findings_count_daily_sum` (two of three days carry findings → 2, `complete` false), `test_findings_count_zero_without_findings`, `test_findings_count_monthly_is_zero` (monthly row present, a daily with findings → 0). Run, see them fail.
- [ ] Add the two fields to the models and the service. Run the file: all pass.
- [ ] Update `services/stock-portfolio-service/README.md` if it lists the detail response fields.
- [ ] Commit `feat(portfolio): futures detail returns lot opened date and findings count`.

### Task 2: Dashboard card (C1–C5)

**Files:**
- Modify: `frontend/src/app/models/portfolio.model.ts` (`prev_trading_day?: string | null` on the futures summary type), `frontend/src/app/components/portfolio/dashboard/futures-card/futures-card.{ts,html,scss,spec.ts}`, `frontend/src/app/components/portfolio/dashboard/dashboard.{ts,html,scss,spec.ts}`

**Interfaces:**
- Produces: exported pure function `futuresStaleSince(summary): string | null` (the stale `source_date`, else null) in the card's `.ts`; card output `staleSince = output<string | null>()`, emitted after every load (null on error / no data); dashboard signal holding it, used by the legend chip.

- [ ] Tests first (card spec): the stale table from the spec's Tests section; C1 line (留倉中 / 沒有留倉 chip, 「資料到 MM/DD」, 「 · 月對帳單」); banner title / body / link and that it replaces the C1 line; 「—」 alone for `pnl === null`; 「其中期貨已平倉」 row; 保證金 heading, three labels, 「資料到 MM/DD」 only when the dates differ; the 追繳 tag still works; `staleSince` emissions. Dashboard spec: chip 「停在 MM/DD」 under 期貨權益 only when the card reported stale.
- [ ] Implement markup and styles per the spec (banner stacked when the card is narrow, one row with the link right in the existing wide container rule). Keep the compact loading / error / no-statement card as is.
- [ ] Run both specs, then commit `feat(spa): 永豐期貨 card states, stale banner and legend mark`.

### Task 3: 期貨明細 top of page (C7, C8)

**Files:**
- Modify: `frontend/src/app/models/portfolio.model.ts` (`findings_count`, `opened`), `frontend/src/app/components/portfolio/futures-detail/futures-detail.{ts,html,scss,spec.ts}`

**Interfaces:**
- Produces: `olderMonth()` / `newerMonth()` computed (string | null) used by the stepper; `summaryTiles()` replacing `summaryRows()`.

- [ ] Tests first: stepper label 「2026 年 10 月」, ‹ / › navigate and update `?month=`, disabled state and aria-label at both ends, a `?month=` not in the list steps to its nearest listed neighbours; chip text by source; warning block with N and its link only for `reason === 'findings'`; four tile labels, values and colour classes; the 缺 N 天 note still shows.
- [ ] Implement; remove the `<select>`. Run the spec. Commit `feat(spa): 期貨明細 month stepper and summary tiles`.

### Task 4: 期貨明細 days and 留倉 (C9–C11, 留倉 decision)

**Files:**
- Modify: `frontend/src/app/components/portfolio/futures-detail/futures-detail.{ts,html,scss,spec.ts}`

**Interfaces:**
- Consumes: `opened` from Task 1's model field.
- Produces: `dayBlocks()` computed: an ordered list of `{ kind: 'fills', day }` and `{ kind: 'quiet', rows: [{ date, text, amount }] }` (consecutive quiet days merged, API order kept); `positionGroups()` computed: `[{ name, side, qty, mark_price, unrealized, lots: [{ opened, qty, entry_price, unrealized }] }]`; `fillKind(fill)` returning label, amount text and colour sign per the spec table; `price(text)` adding thousands separators without touching decimals.

- [ ] Tests first: the Review Focus cases; fill kinds table; phone three-line fill, toggle `aria-expanded`, chevron direction, expanded lines 「平掉 MM/DD 新買 …」 with the opposite action, one line per closed lot; desktop table equivalents; 當日合計 row and its absence when `fills_total` is null; quiet rows text, deposit rows signed (入金 +, 出金 −) and uncoloured; a deposit on a fill day inside that card; 留倉 header, group sums of qty and 未平倉損益, lot rows, single-lot row without an amount, non-adjacent lots grouped, 權利金市值 gone, 「月底留倉可能不同」 and the empty text kept.
- [ ] Implement phone and desktop markup per the spec. Run the spec, then the full SPA suite. Commit `feat(spa): 期貨明細 day cards, quiet days and grouped 留倉`.

### Task 5: Sidebar icon and dashboard wording (C6, C13)

**Files:**
- Modify: `frontend/src/app/components/shell/navigation.{ts,spec.ts}`, the sidebar template that renders nav icons (find it from `navigation.ts` users), `frontend/src/app/components/portfolio/dashboard/dashboard.{html,spec.ts}`

**Interfaces:**
- Produces: optional `svgPath?: string` on `NavItem`; when set, the sidebar renders an inline stroke SVG (`viewBox="0 0 24 24"`, `stroke="currentColor"`, `fill="none"`, `aria-hidden="true"`) in place of the PrimeIcons `<i>`; every other place that renders `icon` keeps working for items without `svgPath`.

- [ ] Tests first: the 期貨明細 nav item carries the spec's path and the sidebar renders an `<svg>` for it and `<i>` for the others; 預估含息損益 footer starts with 「股票 · 價差」; XIRR footer is 「{range} · 股票 · 全市場」.
- [ ] Implement. Run the touched specs and the full SPA suite. Commit `feat(spa): 期貨明細 candlestick icon; stock-only notes on 預估含息損益 and XIRR`.
