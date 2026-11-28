# 期貨累計損益 (PR D) + 淨值走勢扣出入金 (D3) — design (short)

Status: rev 1.0 2026-11-28 — draft for owner review. Part 1 (PR D) writes up the owner-approved requirements as the
spec and adds the builder's calls the owner asked for. Part 2 (D3) is a separate, later PR; this doc only carries its
design and a data verdict. Builds on the 永豐期貨 statement import (`2026-11-25-sinopac-futures-statement-design.md`)
and the 期貨明細 page (`2026-11-27-futures-detail-page-design.md`).

Examples use fictional products (範例期貨 / 範例選) and round fictional amounts.

---

# Part 1 — 期貨累計損益 (PR D)

## Intent

The owner can see how much the futures account has made or lost since it opened, with deposits and withdrawals taken
out: **累計損益 = 權益 − 累計淨入金**. Today the 期貨明細 page shows one month at a time and the dashboard card shows only
this month; 權益總值 alone mixes gains with money moved in.

## Goals

- **D1 — 「累計損益」 card on 期貨明細**, above the month switcher:
  - Line = 權益 − 累計淨入金 at each point; a dashed $0 line.
  - Top right: the latest point's value (gain/loss colour, as the futures card: red = up, green = down) and
    「到 MM/DD」 (that point's date) under it, **always shown**.
  - Subtitle 「權益扣掉出入金 · YYYY/MM 起」, start = the month of the earliest statement.
  - The line uses the normal text colour (not gain/loss colour) with a faint area below it.
  - Range buttons 3M / 1Y / 全部, default 全部, each 44px high.
  - Points only on statement dates. The X axis is a true time axis (distance = days, not equal spacing); points are
    joined by straight lines, never forward-filled. X axis labels: only the first and last date.
- **D2 — dashboard futures card** (`dashboard/futures-card/`): a new row 「累計損益（扣掉出入金）」 directly under
  「其中期貨已平倉」 (the row that reads 「本月期貨平倉損益」 on main today; if the rename has not landed when PR D is
  built, place it under that row). Value = D1's last point. 「—」 when it cannot be computed. When that point's date
  differs from the equity's `source_date`, add small muted text 「到 MM/DD」 after the label; same date → nothing.
  The row does not exist before D1 ships (same PR).
- The API returns each point's date.

## Non-goals

- No new table, no migration, no writes. Computed on read from `futures_statement_day` / `futures_statement_month`.
- No change to the equity series (`sinopac_futures_series`), the snapshot, net worth or the month summary.
- No backfill of skipped mid-month points once a monthly statement arrives (owner ruling).
- No per-product breakdown and no annualised return.

## The point rule (「接得上」, owner-approved)

Terms: monthly row `a` = opening balance, `b` = 存提淨額 (deposits_net), `m` = closing balance 帳戶餘額, `total_equity`
= 權益總值. Daily row: `prev_balance`, `deposits_net`, `balance`, `total_equity`.

1. **Month-end point** from each monthly statement: date = `month_end`, equity = `total_equity`, 累計淨入金 = anchor +
   Σ monthly `b` of every month up to and including this one.
2. **Mid-month point** from a daily statement, drawn only when the chain is intact from the start of its month to that
   day: the month's first daily `prev_balance` = the previous month's monthly `m`, and each later daily `prev_balance`
   = the previous stored daily's `balance`. 累計淨入金 = anchor + Σ monthly `b` of all earlier months + Σ that month's
   daily `deposits_net` up to and including that day. Once a link breaks, that daily and every later daily of the same
   month are skipped; the next month starts fresh from its own link to the monthly `m`.
3. A monthly statement that arrives later does not bring skipped mid-month points back; its month-end point is enough.
4. If the newest source is skipped, the chart ends at the last connectable point (hence 「到 MM/DD」).

Why it is sound: a missing daily on a day with no activity does not break the chain (the balance does not move), and
a missing daily with activity almost always does. The rare miss — a missing day whose cash moves net to exactly zero
— is accepted.

### Builder's calls (decided here, with the reason)

1. **Month-to-month link.** A monthly row is used only when its `a` equals the previous monthly `m` (or it is the
   first month). When a monthly statement is missing, or `a` ≠ previous `m`, that month's `b` is unknown, so every
   later 累計淨入金 is unknown: **the series ends at the last point before the gap** — no later monthly or daily point
   is drawn, even if later months link among themselves. The user sees the line stop, 「到 MM/DD」 showing that older
   date (chart and card), and one muted line under the chart: 「YYYY/MM 缺月對帳單，之後的累計損益無法計算」. No bridge
   from daily statements: monthly statements have had no gaps so far, and a missing one is an import problem to fix,
   not something to paper over.
2. **First month anchor.** The first monthly row's `a` counts as initial capital (anchor), so the line starts from 0
   when `a` is 0 (it is 0 for the live account). The first month's first daily links to that same `a`. If the earliest month
   has no monthly row (cannot happen with the current data), the earliest daily's `prev_balance` is the anchor.
3. **Same-date daily and monthly.** The monthly row wins, as in `sinopac_futures_series`; the daily dated on
   `month_end` is not a separate point. It is the month's last day, so no later daily
   of that month depends on it.
4. **Endpoint.** `GET /api/portfolio/futures/cumulative` (same router, read scope, explicit pydantic models in a new
   `app/schemas/futures_cumulative.py`):
   `{"start": "YYYY-MM" | null, "points": [{"date": "YYYY-MM-DD", "pnl": "<amount>"}], "latest": {"date", "pnl"} | null,
   "ends_early": "YYYY-MM" | null}` — points oldest first, amounts as 4-decimal strings like the summary endpoint,
   `ends_early` = the first month that could not be linked (rule 1), `latest` = the last point. Also add
   `"cumulative": {"date", "pnl"} | null` to `GET /futures/summary`, computed with sources on or before its `as_of`,
   so the card does not fetch the series. One service (`futures_cumulative_service.py`) feeds both.
5. **Ranges** are cut relative to the latest point's date, not today: 3M = points dated on or after latest − 3
   months, 1Y = latest − 1 year, 全部 = all. A stale series then still shows its last months. Cut in the SPA (the
   series is small: one point per statement); the endpoint has no range parameter.
6. **Empty states.** No statements: the page already shows its own empty state, so the card is not rendered; the
   dashboard card is the compact 「尚無期貨對帳單」 line. One point: the value and 「到 MM/DD」 show, the chart area
   says 「點數不足，還畫不出走勢」. A range with fewer than 2 points: same text, range buttons stay. `latest` null
   (sources exist but none is connectable): card row 「—」; page card shows 「—」 and the 「缺月對帳單」 line. Load
   failure: the card alone shows 「累計損益載入失敗」 with 重試; the rest of the page loads as today.
7. **Chart approach: reuse the 淨值走勢 approach** (`dashboard.ts` / `dashboard.html`, `networth-chart`): PrimeNG
   `p-chart` on Chart.js 4.5 (already a dependency; no new library). The existing chart **has keyboard support**
   (`tabindex="0"`, `role="img"`, ←/→ move the tooltip, a live region reads the point), so D1 must have it too and
   reuses that pattern. True time axis: a `linear` x scale on day numbers (Chart.js `time` scale needs a date
   adapter, which is not installed), `tension: 0`, `{x, y}` data, tick callback that labels only min and max. The $0
   line is a second dashed two-point dataset, excluded from tooltip and keys. `aria-label` summarises the range, the
   low and the latest, e.g. 「累計損益走勢，2024/08 到 11/25，最低 −$1,000，最新 +$2,000，使用左右鍵檢視各點」 (fictional
   amounts). An inline SVG was considered: smaller, but it would duplicate tooltip, theme and keyboard code.
8. **Range buttons**: `app-seg-toggle` (its buttons are about 36px today); give this use a page-level class that sets
   `min-height: 44px` rather than changing the shared component.

## What the live data looks like (checked read-only; exact counts are kept out of this public repo)

- Monthly statements run from the account's first month with no gap, and every monthly `a` equals the previous
  monthly `m`, so the month-end points form one unbroken series. The first monthly `a` is 0.
- Most months have daily statements. In nearly every month the first daily links to the previous monthly `m`; a few
  months break inside the month (missing dailies), so a small share of mid-month points is skipped, in a handful of
  months. A few dailies fall on a `month_end` (monthly wins).
- The newest daily is connectable today, so `latest` is the newest statement.

## Approaches considered

1. **Compute on read from the statement tables (chosen).** About 120 rows; no staleness after a re-import; no
   migration.
2. Store a cumulative column on each statement row at import. Rejected: re-imports and acks would need to rewrite
   later rows, and it adds a migration for a value that is cheap to compute.
3. Forward-fill a daily series like `equity_by_date`. Rejected by the owner's rule: points only on statement dates,
   straight lines between them.

## Tests the PR must include

Backend (`futures_cumulative_service`, plus the two endpoints):

- Chain intact: month-end and mid-month points with the right 累計淨入金 (earlier months' `b` + this month's daily
  `deposits_net`).
- A break mid-month skips that daily and the later dailies of the same month only; the next month is drawn again.
- The month's first daily not linked to the previous monthly `m`: the whole month's dailies are skipped, its
  month-end point (if any) is drawn.
- Monthly arrives later: the month-end point appears, the skipped mid-month points stay skipped.
- Newest daily skipped: `latest` is the last connectable point, with its date.
- Same-date daily and monthly: one point, monthly figures.
- Missing monthly (and a monthly whose `a` ≠ previous `m`): series ends before it, `ends_early` set, later points
  absent.
- First month anchored on `a` (non-zero `a` case too).
- Empty: `{start: null, points: [], latest: null, ends_early: null}`; `/summary` `cumulative` null; `/summary` with
  an `as_of` before the newest source uses only sources on or before it.
- Response models drop anything not in the schema.

SPA:

- D1 labels: title, subtitle with 「YYYY/MM 起」, top-right value with gain/loss class and 「到 MM/DD」 always present.
- Range buttons: default 全部; 3M / 1Y cut relative to the latest point's date; 44px.
- True time axis: x values are day numbers (unequal gaps preserved); only first and last tick labelled; no
  forward-filled points.
- Empty and one-point states; 「缺月對帳單」 line when `ends_early` is set; load failure with 重試.
- Keyboard: focus shows the latest point, ←/→ move, live region text; `aria-label` content.
- D2 card: the row appears under the right row; 「—」 when `cumulative` is null; 「到 MM/DD」 only when its date ≠
  `value.source_date`.

## Rollout

One PR (API + SPA). API first (release checkout, no migration), then SPA. No new SPA route, so no Caddy change.
Screenshots at 390 / 1100 / 1440, light and dark, with fictional data (page card and dashboard card, including the
「到 MM/DD」 case) before the SPA goes out.

## Open questions

- **The first days of a month, before the previous month's monthly statement has arrived.** Under rule 2 the new
  month's dailies cannot link (there is no monthly `m` yet), so the chart and the card stay on the previous month's
  last connectable daily (「到 MM/DD」 shows it) until the monthly statement is imported, then catch up. The
  alternative is to let the month's first daily link to the previous month's last connectable daily `balance` while
  the monthly is missing, and switch to the monthly basis once it arrives; the figure for those days could then move
  slightly if the monthly `b` differs from the daily sum. This doc keeps the strict rule; the owner decides.
- Should the tooltip say which statement a point comes from (月對帳單 / 日對帳單)? Not needed for PR D; easy to add
  with a `kind` field later.

---

# Part 2 — 淨值走勢扣出入金 (D3, later PR)

## Intent

The 淨值走勢 badge on 投資概覽 (`dashboard.ts` `periodReturn`) is `last / first − 1` of the 帳戶總值 series (stocks +
交割戶 cash + futures equity, `GET /api/portfolio/history`), so deposits count as gains. Owner's direction:

- 損益 = 期末帳戶總值 − 期初帳戶總值 − 區間內淨入金（交割戶＋期貨）
- 百分比 = 損益 ÷（期初 + 區間內淨入金）; when the denominator ≤ 0, show only the amount.
- The line itself does not change.

## What the data says (checked read-only; exact counts are kept out of this public repo)

The 帳戶總值 cash part is `cash_account_service.get_total_balance_in`: per `broker_account`, `opening_balance` + Σ
`cash_transaction.amount` up to the date, USD converted at that day's rate. Nothing else (not `broker_cash_flows`)
reaches it.

- **Transaction types** (`CashTxnType`): external = `deposit`, `withdraw`. Internal = `buy_settle`, `sell_settle`,
  `fee`, `tax`, `wire_fee`, `margin_interest`, `interest_in`, `dividend_cash`, `fx_convert` (return or cost, never a
  flow). There is no "transfer between own accounts" type. Only a handful of deposits / withdrawals are recorded.
- **The TWD 交割戶 ledger is self-financing, not complete.** Nearly every TW trade has a settlement leg (the
  exceptions are points-paid buys). Bank inflows are mostly not recorded, so the recorded cash balance is below zero
  over a long stretch. This does **not** break the 損益 formula: an unrecorded inflow is missing from both the value
  and the flows, so their difference is still the gain; a later catch-up `deposit` raises the value and is subtracted
  as a flow. It **does** weaken the percentage: 期初 is understated while cash is below zero, so the % runs high in
  that period (and the total can even be ≤ 0).
- **Foreign holdings change without cash.** Most foreign-broker trades have no cash leg. A buy raises 持股 with no
  cash debit and no flow, so the badge would count it as profit (a sell as loss). Their real deposits sit in
  `broker_cash_flows`, which the value never reads. Foreign dividends and interest in `broker_cash_flows` are also
  missing from the value (small understatement).
- **Opening balances**: every account has `opening_balance` 0. `get_balance` adds it on every date regardless of
  `opening_date`, so a non-zero opening balance would be part of the value from the first snapshot — not a flow.
- **Futures**: equity enters the snapshot as `equity_at(date)` (the latest source, forward-filled). Futures 累計淨入金
  is known only at connectable sources (Part 1 rule). A small share of snapshot dates sits on a skipped daily, so
  their futures flow is unknown; after a missing monthly (Part 1 call 1) every later date would be unknown.
- **交割戶 ↔ futures transfers**: the cash side of a transfer into futures is normally not recorded. Counting each
  account's own recorded flows handles both cases: unrecorded cash side → the futures deposit is the flow (correct,
  the value rose); recorded as a `withdraw` → −X and +X net to 0 and the value does not move (no double count). A
  transfer wrongly recorded as a cash `deposit` would double count; the cash ledger UI should keep that direction
  obvious.

## Design

- **Where: the history endpoint returns a cumulative net flow per point** — `net_flow_twd` (string, Σ external
  flows from the beginning up to that date, TWD) and `net_flow_known` (bool). The SPA computes any range as
  `F_end − F_start`. Chosen over a dedicated endpoint because it works for every range and downsampling interval
  without a second query (a week or month bucket keeps its last row, and a cumulative value stays valid), and the
  badge always uses exactly the points the line shows. Computed on read (no snapshot column, no migration): one
  grouped query on `cash_transaction`, the futures cumulative service from Part 1, and the no-leg trades below.
- **Flow at date t** = Σ `deposit`/`withdraw` with `txn_date` ≤ t (USD at that day's rate, as the value converts
  balances) + futures 累計淨入金 at `equity_at(t)`'s source (Part 1 rule; anchor counts) + **a synthetic flow for each
  trade with no settlement leg**: a buy's gross cost (+fees) as money in, a sell's proceeds as money out, on its trade
  date, at that day's rate (covers the foreign trades and the points-paid buys). `net_flow_known` = false when
  the futures source is not connectable or an FX rate is missing.
- **Badge**: 損益 = V_end − V_start − (F_end − F_start); % = 損益 ÷ (V_start + F_end − F_start).

Fallbacks:

- Denominator ≤ 0 → amount only (owner rule).
- `net_flow_known` false at the first or last point of the range → hide the badge (「—」 with a tooltip saying the
  range starts or ends on futures data that cannot be linked). Today that is a small share of dates; the last point (today) is fine.
- Fewer than 2 points → hide, as today.
- The range starts while the recorded 交割戶 cash is below zero → show the amount; the % is shown but flagged as an
  open question for the owner (it reads high there).

## Tests (for the D3 PR)

Recorded deposit/withdraw subtracted; buy/sell/fee/dividend not flows; a no-leg buy counted as a flow; a points-paid
buy counted; cash `withdraw` + futures deposit on the same day nets to 0; futures unknown → `net_flow_known` false;
week/month downsampling keeps cumulative values; SPA badge amount-only when denominator ≤ 0, hidden when unknown.

## Open questions (owner)

- Badge label text (e.g. 「扣出入金」 or 「損益」) and whether the amount, the %, or both lead.
- Synthetic flows for no-leg foreign trades, or first backfill real cash legs for Firstrade / IB from
  `broker_cash_flows` (`cash_backfill_service`) so the value and the flows both become complete? The backfill is the
  cleaner fix but changes the 帳戶總值 line, which this change promised not to touch.
- Show or hide the % for ranges starting in the negative-cash period.

## Verdict

**Enough with these caveats.** The TWD 交割戶 ledger is self-consistent (every trade except points-paid buys has
its settlement leg), so value − recorded flows is the real gain even though most bank inflows are not recorded.
Futures flows are known at connectable sources (most dates). It is **not enough on its own** for foreign accounts:
most of their trades move holdings with no cash, so D3 must ship with the synthetic no-leg flow (or a cash backfill)
and the fallbacks above; the % stays weak where the 交割戶 cash is below zero.
