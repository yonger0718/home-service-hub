# 期貨累計損益 (PR D) + 淨值走勢扣出入金 (D3) — design (short)

Status: rev 1.1 2026-11-29 — owner decisions folded in (month-start bridge; D3 shows an amount only, with synthetic
flows; badge wording). Both parts are approved for implementation. Part 1 (PR D) and Part 2 (D3) are separate PRs. Builds on the 永豐期貨 statement import (`2026-11-25-sinopac-futures-statement-design.md`)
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
  - Dates on the chart read `YYYY/MM/DD` (first and last X label, tooltip). The tooltip shows the date as its title
    and 「累計損益 +$2,000」 under it; the screen-reader live region reads 「YYYY/MM/DD · 累計損益 +$2,000」.
    *(Builder's call; the draft labels the X axis `YYYY/MM`, the owner's text says dates.)*
  - From the design draft: the Y axis shows only a 「$0」 label at the dashed line (no other ticks, no grid, no axis
    lines); a dot marks the latest point; the area fills between the line and $0; the chart is 150px high on phone
    widths and 220px from 760px up; the range buttons are the card's last row, full width in three equal columns;
    the 「缺月對帳單」 line sits between the chart and the buttons. While loading the card keeps its full height
    (title and empty boxes), so the month switcher below does not move.
  - Subtitle 「權益扣掉出入金 · YYYY/MM 起」, start = the month of the earliest statement.
  - The line uses the normal text colour (not gain/loss colour) with a faint area below it.
  - Range buttons 3M / 1Y / 全部, default 全部, each 44px high.
  - Points only on statement dates. The X axis is a true time axis (distance = days, not equal spacing); points are
    joined by straight lines, never forward-filled. X axis labels: only the first and last date.
- **D2 — dashboard futures card** (`dashboard/futures-card/`): a new row 「累計損益（扣掉出入金）」 directly under
  「其中期貨已平倉」 (the row PR #467 introduces; PR D is built on top of it). Value = D1's last point. It takes the gain/loss colour like the rows above it *(builder's call)*. 「—」 when it cannot be computed. When that point's date
  differs from the equity's `source_date`, add small muted text 「到 MM/DD」 after the label; same date → nothing.
  The row does not exist before D1 ships (same PR).
- The API returns each point's date.

## Non-goals

- No new table, no migration, no writes. Computed on read from `futures_statement_day` / `futures_statement_month`.
- No change to the equity series (`sinopac_futures_series`), the snapshot, net worth or the month summary.
- No backfill of skipped mid-month points once a monthly statement arrives (owner ruling).
- No per-product breakdown and no annualised return.
- The tooltip does not say which statement a point comes from (owner: not doing it).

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
5. **Month-start bridge (owner decision 2026-11-29).** While the previous month's monthly statement has not arrived,
   the new month's first daily may link to the previous month's last daily instead. Let L be the last month with a
   usable monthly row (builder's call 1). L+1's dailies link to L's `m` by rule 2. L+2's first daily links to L+1's
   last stored daily when both hold:
   - that last daily of L+1 is itself a connectable point (L+1's chain is intact from its start to it), and
   - L+2's first daily `prev_balance` = that daily's `balance`.

   If either fails, L+2's dailies are skipped as in rule 2. Later dailies of L+2 chain as usual. 累計淨入金 for a
   bridged point = anchor + Σ monthly `b` up to L + Σ L+1's daily `deposits_net` (all of them, up to its last daily)
   + Σ L+2's daily `deposits_net` up to that day.

   Where the bridge stops and call 1 takes over:
   - It applies only when the missing monthly is the newest one: no monthly row exists for any month after L. A
     monthly row for a later month with L+1 still missing is a gap (call 1).
   - It crosses one month boundary only. As soon as a daily exists in L+3 or later (two monthly statements in a row
     are missing), call 1 applies: `ends_early` = L+1, the series ends before the gap and the 「缺月對帳單」 line
     shows. L+2's bridged points are no longer drawn.
   - While the bridge applies (dailies no later than L+2), `ends_early` stays null and the 「缺月對帳單」 line is not
     shown — whether or not the bridge itself links.
   - When L+1's monthly arrives it is checked as usual (`a` = L's `m`). If it passes it becomes the basis: its
     month-end point is added and L+2's dailies link to its `m` by rule 2, so their figures are recomputed from the
     monthly `b`. Nothing marks that a figure moved. If it fails, call 1 applies.

   Why: when a whole month chains, its daily sum and its monthly statement should agree, so the chart need not stop
   for the first days of every month.

Why it is sound: a missing daily on a day with no activity does not break the chain (the balance does not move), and
a missing daily with activity almost always does. The rare miss — a missing day whose cash moves net to exactly zero
— is accepted.

### Builder's calls (approved by the owner 2026-11-29)

1. **Month-to-month link.** A monthly row is used only when its `a` equals the previous monthly `m` (or it is the
   first month). When a monthly statement is missing, or `a` ≠ previous `m`, that month's `b` is unknown, so every
   later 累計淨入金 is unknown: **the series ends at the last point before the gap** — no later monthly or daily point
   is drawn, even if later months link among themselves. The gap is that month's missing month-end figure: the
   month's own dailies that chain from the previous monthly `m` (rule 2) come before it and are drawn. The one
   exception is the newest month's late statement (rule 5). The user sees the line stop, 「到 MM/DD」 showing that older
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
   with statements present cannot happen (the first source is always a point, call 2); the SPA still renders 「—」
   without 「到 MM/DD」 if it ever receives one. Load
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
  absent; the gap month's own chained dailies are still drawn.
- Month-start bridge (rule 5): L+1 has no monthly, L+2's first daily links to L+1's last daily → L+2's points are
  drawn with the right 累計淨入金 and `ends_early` is null.
- Bridge refused: L+1's last daily is not connectable (L+1 broke mid-month), or L+2's first `prev_balance` ≠ that
  `balance` → L+2's dailies are skipped, `latest` is the older point, `ends_early` still null.
- Two months late: a daily in L+3 with no monthly for L+1 and L+2 → `ends_early` = L+1, L+1's chained dailies drawn,
  nothing from L+2 on.
- A monthly row exists after a missing one → no bridge, call 1.
- L+1's monthly arrives: month-end point added, L+2's dailies link to its `m` (figures follow the monthly `b`); a
  monthly whose `a` ≠ L's `m` → `ends_early` = L+1.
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

---

# Part 2 — 淨值走勢扣出入金 (D3, later PR)

## Intent

The 淨值走勢 badge on 投資概覽 (`dashboard.ts` `periodReturn`) is `last / first − 1` of the 帳戶總值 series (stocks +
交割戶 cash + futures equity, `GET /api/portfolio/history`), so deposits count as gains. Owner's direction:

- 區間損益 = 期末帳戶總值 − 期初帳戶總值 − 區間內淨入金（交割戶＋期貨）
- **Only the amount is shown, for every range. No percentage** (owner decision 2026-11-29): most bank transfers into
  the 交割戶 are not recorded, so the opening value is not a reliable base — not only while the recorded cash is
  below zero.
- The lines and the legend do not change.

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
  as a flow. It **does** rule out a percentage: 期初 is understated while cash is below zero (the total can even be
  ≤ 0), so any return on it would read high. This is why the badge shows an amount only.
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
  badge reads the same response as the line (which points: see the builder's calls below). Computed on read (no snapshot column, no migration): the
  recorded deposits and withdrawals, the futures cumulative service from Part 1, and the no-leg trades below.
- **Flow at date t** = Σ `deposit`/`withdraw` with `txn_date` ≤ t (USD at that day's rate, as the value converts
  balances) + futures 累計淨入金 at `equity_at(t)`'s source (Part 1 rule; anchor counts; **0 and known before the
  first futures statement**) + **a synthetic flow for each trade with no settlement leg** (owner decision
  2026-11-29): a buy's gross cost (+fees) as money in, a sell's proceeds as money out, on its trade date, at that
  day's rate (covers the foreign trades and the points-paid buys). The 帳戶總值 line is not touched.
- **Per trade, never per account.** A trade has a settlement leg when a `cash_transaction` row points at it
  (`related_transaction_id`). Trades with a leg are counted the normal way (their cash row is internal, not a flow)
  and get no synthetic flow, so nothing is counted twice. If a cash leg is added later, that trade stops getting a
  synthetic flow on the next read; nothing is stored.
- `net_flow_known` is false only when the futures source at that date is not connectable (Part 1). A flow in a
  currency with no FX rate yet does not make a second "unknown" state; see "Rate per flow" in the builder's calls
  below for when it is counted.
- **Badge** (owner wording): after the card title 「淨值走勢」, small muted text 「區間損益（扣掉出入金）」 and a chip
  with the signed amount, e.g. 「+$120,000」, in gain/loss colour. It replaces 「帳戶總值 +40.0%」. Amount =
  V_end − V_start − (F_end − F_start) over the points the chart shows. The figure includes futures (the value
  includes futures equity and the flows include futures deposits). When the title row is too narrow (phone), the
  small text and the chip move together to the line under the title; they are never split.

Fallbacks:

- `net_flow_known` false at the first or last point of the range → the chip shows 「—」 and the small text reads
  「區間損益（期貨資料接不上）」. The explanation is in the visible text, not only in a tooltip (phones have none).
- Fewer than 2 points → no badge, as today.

## Tests (for the D3 PR)

Recorded deposit/withdraw subtracted; buy/sell/fee/dividend not flows; a no-leg buy counted as a flow; a points-paid
buy counted; two trades in the same account, one with a cash leg and one without: only the one without gets a synthetic flow,
and it stops getting one once a leg is added; cash `withdraw` + futures deposit on the same day nets
to 0; futures unknown → `net_flow_known` false; **a range starting before the first futures statement:
`net_flow_known` true and the futures flow counts 0**; week/month downsampling keeps cumulative values. SPA: small
text and chip wording, gain/loss class, no percentage anywhere; 「—」 with 「區間損益（期貨資料接不上）」 when unknown at
either end; the pair wraps together under the title on a narrow card.

## Verdict

**Enough with these caveats.** The TWD 交割戶 ledger is self-consistent (every trade except points-paid buys has
its settlement leg), so value − recorded flows is the real gain even though most bank inflows are not recorded.
Futures flows are known at connectable sources (most dates). It is **not enough on its own** for foreign accounts:
most of their trades move holdings with no cash, so D3 ships with the synthetic no-leg flow and the fallback above.
No percentage is shown, because the opening value is not a reliable base.

## D3 builder's calls (2026-11-29, written with the plan; revised after the plan review)

- **Which trades get a synthetic flow.** A LONG trade with no `buy_settle` / `sell_settle` row **in an active
  account** pointing at it. The app writes a trade's cash rows as one set on the trade's date and manual rows cannot
  point at a trade, so a trade either has its whole set or none. SHORT trades never get one: the holdings value
  leaves short positions out, so there is no value movement to offset.
- **Amounts.** A no-leg buy: quantity × price + fee + tax (money in). A no-leg sell: quantity × price − fee − tax
  (money out).
- **Two rate lookups, each used where the value uses it.** Recorded cash flows convert with
  `app.services.fx_rate_service.get_rate` (table `fx_rate`), the lookup the cash total uses. A no-leg trade uses its
  own row's `fx_rate_to_twd` when it has one (the rate its cost basis is frozen at), else
  `app.services.quotes.fx_rate_service.get_rate` (table `fx_rates`, pence-aware), the lookup the holdings value uses.
- **Rate per flow**, on the flow's own date. A recorded cash flow with no rate on or before its date is counted from
  the first date that currency has a rate, at that rate — the day the value first counts that balance. A no-leg
  trade with neither a row rate nor a lookup rate is left out. The "first date" lookup reads direct
  currency → TWD rows only (the accounts are TWD and USD).
- **Same accounts as the value.** Cash flows count for active broker accounts only, as the snapshot's cash total.
- **Trade date** is the date the snapshot backfill places the trade on (`trade_date.date()` of the value as the
  session returns it); no separate time-zone conversion for flows.
- **`net_flow_known`** is false on every date whose latest futures source is not connectable, including the days
  that source is carried forward to.
- **Old or broken responses.** A point without `net_flow_twd` (cached before D3), or with a blank or non-numeric
  one, at either end of the range → no badge, the same as fewer than 2 points. It is not shown as
  「期貨資料接不上」. If the flow computation fails on the server, the history response still returns its points,
  without the two flow fields, so the chart keeps working and the badge is hidden.
- **Which points the badge reads.** The first and the last point of the range that carry stock data. A snapshot
  row with cash only (written when cash moves before the day's snapshot job) shows the previous row's stock value
  on the chart, so its total is not measured on its own date; reading the amount from it would count a buy made
  that morning as a loss until the afternoon. When no point in the range has stock data, all points are used.
- The chart's line colour and the legend swatch keep following the total's change over the range (owner: the lines
  and the legend do not change), so they can differ in sign from the chip. *(Replaced by Part 4: the colour now
  follows 區間損益.)*
- **Not changed by D3** (limits of the value itself): a cash row dated a day off its trade leaves a one-day step in
  the value; a short sale with cash rows raises cash while the value shows no short position; a no-leg trade typed
  in by hand changes the flow at once, while the stored value rows catch up at the next snapshot or backfill
  (imports replay them right away); a no-leg trade dated on a non-trading day has its flow on that day and its
  value on the next trading day.

---

# Part 3 — owner follow-ups 2026-11-29 (ship with D3)

## 累計損益 chart: 3M / 1Y hug the data

Reason (owner): the last three months read as a flat line because the axis always includes $0.

- 「全部」 is unchanged.
- 3M and 1Y: the Y axis runs from the lowest to the highest point in the range, with about a tenth of that span
  added at each end; $0 is not forced in. *(Builder's call for "about": pad = span ÷ 10, or a tenth of the value,
  at least 1, when every point is equal; then the lower end is rounded down and the upper end rounded up to the
  largest power of ten that is not above the pad, at least 1, so the two labels below are round numbers.)*
  *(Replaced by Part 4: 1-2-5 units, no pad.)*
- $0 inside the axis range: as today — the dashed line, the 「$0」 label, the area filled to $0.
- $0 outside the axis range: no $0 line; the area fills to the bottom of the chart; the left side shows two small
  amounts, the top and the bottom of the axis, in the 「$0」 label's style, signed (「+$24,000」). They are drawn
  above the line on a backdrop of the card's surface colour, so a low point at the left edge cannot run through
  the text. *(Replaced by Part 4: no backdrop; the labels sit in bands above and below the plot.)*
- The top-right figure, the tooltip and the keyboard behaviour do not change.

## Dashboard card row 「累計損益（扣掉出入金）」

- 「（扣掉出入金）」 is small text, the same size as 「（含未平倉）」 on 本月損益.
- At 360px with 「到 MM/DD」 the row must not break inside the label or the amount. When the three pieces do not
  fit on one line, 「到 MM/DD」 moves as a whole to the line under the label. The amount keeps its own column at
  the right and never drops to a second line.

# Part 4 — owner follow-ups after the D3 screenshots (2026-11-29, separate small PR)

These replace the matching lines of Part 2 and Part 3 where they differ.

## 3M / 1Y tick labels: no backdrop, the line stays clear of them

Reason (owner): the backdrop showed as a small rectangle on the area, and hid the start of the line when the lowest
point was at the left edge.

- $0 outside the axis range (two labels): the chart keeps a band about one label high (18px) free at the top and at
  the bottom. The line, the points and the top edge of the area stay in the part between the two bands. The top
  label sits in the top band, the bottom label in the bottom band. No backdrop.
- $0 inside the axis range: unchanged.
- *Builder's call (mechanism):* the top band is the 18px the chart already keeps above the plot. The bottom band is
  18px between the plot and the date labels (the date labels stay where they are; the plot is 18px shorter in this
  mode). The area fills to the bottom of the plot, so it ends above the bottom band. In Chart.js the band is the x
  scale's tick-mark length with the grid hidden, and the bottom label is the single tick of a second mirrored y
  scale; `ticks.padding` on the x scale is not used for it (it counts twice in the axis height and insets the plot
  sideways). No unit test runs real Chart.js layout, so re-check this band on a rendered chart after a Chart.js
  upgrade.

## Tick values: round numbers

- The unit is 1, 2 or 5 times a power of ten, at least 1: the smallest such unit for which the axis has at most 10
  cells. The lower end is rounded down and the upper end up to a multiple of the unit (data from +$30,100 to
  +$40,900 → +$30,000 and +$42,000). No separate "tenth each side" pad.
- *Builder's call:* when every point in the range is equal, the unit is the largest 1-2-5 unit not above a tenth of
  the value (at least 1), and the axis runs from one unit below the value rounded down to one unit above the value
  rounded up (every point at 31,000 → unit 2,000 → 28,000 to 34,000).
- "$0 inside the axis range" is decided on these rounded ends.

## 淨值走勢: line, area and legend colour follow 區間損益

Reason (owner): a rising red line next to a green negative amount gave two opposite signals on one card.

- The badge shows an amount other than $0: the 持股淨值 line, its area and its legend swatch take the gain / loss
  colour from the sign of 區間損益.
- The badge shows 「—」, is hidden, or shows $0: as before, from the rise or fall of 帳戶總值.
- *Builder's call:* "$0" means the amount as displayed (an amount that rounds to $0 counts as $0), the same rule
  the badge uses for its neutral look.

## Also in this PR

- The AGENT-652 re-check's minor: the snapshot-trigger test asserts the row refresh between the lock and the flow
  read.
