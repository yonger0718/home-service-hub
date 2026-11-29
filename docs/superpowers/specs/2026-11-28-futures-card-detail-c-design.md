# 永豐期貨 card and 期貨明細, round 2 (PR C)

Owner request 2026-11-28 (items C1–C13, plus the 留倉 decision and the C9 correction of the same day).
Design drafts: canvas `FuturesCardSpec` and `FuturesDetailPhone` (light and dark; all numbers on them are fictional).
The phone draft is the content reference; the desktop page shows the same content in the page's existing desktop layout.

Not in this PR: the 累計損益 card and the card's 累計損益 row (PR D), the 淨值走勢 badge (D3), `prev_trading_day`
itself (PR B, another branch).

## Approaches

1. **Frontend only, as asked.** Not possible as written: two things the drafts show are not in the API today. The
   留倉 lots need each lot's 新倉 date (`opened` is stored but not returned), and 「有 N 份對帳單有差異」 needs N (the
   API only says yes / no).
2. **Frontend plus two additive API fields (picked).** `positions.items[].opened` and `summary.findings_count`. No
   migration, no behaviour change for old clients. Release order stays backend → SPA.
3. Frontend only, leaving out the lot date and N. Rejected: both are in the owner's text.

## API (stock-portfolio-service, `GET /api/portfolio/futures/detail`)

- `positions.items[].opened`: `YYYY-MM-DD`, the lot's 新倉 date as stored. Every stored position has one.
- `summary.findings_count`: integer. `daily_sum`: the number of this month's daily statements that carry findings
  (acked or not, the same rule `complete` uses). `monthly`: 0.
- Both fields are in the explicit response models.

`GET /api/portfolio/futures/summary` is not changed here. PR B adds a top-level `prev_trading_day: string | null`
to it; the SPA reads it as optional.

## Dashboard card 「永豐期貨」

Data: the existing summary (`value`, `latest_daily`, `month`) plus the optional `prev_trading_day`.

- **Stale** (one shared rule, used by C2 and C5): `value.positions_open` and `prev_trading_day` is a date and
  `value.source_date < prev_trading_day`. A missing or null `prev_trading_day` is never stale. 沒有留倉 is never
  stale. `value.frozen` is no longer read by the SPA. The import page's 永豐期貨對帳單 card uses the same rule and shows
  「留倉中，MM/DD 之後沒有新對帳單」 on its own line in the warning ink (`--app-banner-warn`) with the warning triangle in
  front, not as grey small text; its date line reads 「資料到 MM/DD」 in every state. *(Owner, 2026-11-29.)*
- **C1.** The first line under the title, when not stale: a chip 「留倉中」 (primary tint) or 「沒有留倉」 (neutral),
  then 「資料到 MM/DD」 (`value.source_date`); when `source_kind` is `monthly`: 「資料到 MM/DD · 月對帳單」. It
  replaces 「資料日 …」 and 「留倉中，數字停在 …」.
- **C2.** When stale, a warning banner (`--app-banner-warn` ink on `--app-banner-warn-soft`, warning triangle,
  `role="status"`) replaces the C1 line:
  - title 「留倉中，MM/DD 之後沒有新對帳單」
  - body 「權益和本月損益停在 MM/DD，總資產裡的期貨權益也是。」
  - link 「到匯入頁 ›」 → `/portfolio/import#sinopac-futures`
  - narrow card: icon, then title / body / link stacked. Wide card (the card's existing 600px container rule): one
    row, title and body inline, link at the right.
- **C3.** Rows: 「權益總值」; 「本月損益（含未平倉）」 (gain/loss colour; `month.pnl === null` → 「—」, nothing else);
  「其中期貨已平倉」 indented with a thin line at its left (gain/loss colour). The existing 「可能不完整」 note
  (`pnl_reason === 'findings'`) stays beside 本月損益.
- **C4.** A 「保證金」 small heading, then 「可動用（可出金）」, 「原始 / 維持」, 「超額 / 追繳」. When
  `latest_daily.statement_date` differs from `value.source_date`, 「資料到 MM/DD」 (the daily's date) sits at the
  right of the heading; it replaces 「保證金資料日 …」. The 追繳 / 超額 warning tag is unchanged. No daily
  statement: the three values stay 「—」.
- Wide card: 損益 rows left, 保證金 right, as today.
- **C5.** In the 總資產 legend, when stale, a small warning-colour chip 「⚠ 停在 MM/DD」 under 「期貨權益」. The card
  owns the summary request; it tells the dashboard (an output carrying the stale source date or null).

## 期貨明細 page

- **C7.** The month `<select>` becomes a stepper row 「‹ 2026 年 10 月 ›」. ‹ goes to the next older month in the
  months list, › to the next newer one; at either end the arrow is `disabled`, faded, with an aria-label that says
  there is no data (「上個月（沒有資料）」 / 「下個月（沒有資料）」). Arrows are 44×44. `?month=` works as before; a
  month that is not in the list steps to its nearest listed neighbours.
- **C8. 本月摘要.** A chip at the top right: 「依月對帳單」 (`source: monthly`) or 「依日對帳單加總」. When
  `reason === 'findings'`: a warning block 「有 N 份對帳單有差異，數字可能不完整。」 (N = `findings_count`) with
  「到匯入頁 ›」 → `/portfolio/import#sinopac-futures`; from 760px up the link sits on the same row at the right, as
  on the dashboard card's wide banner; below that the text and the link stack *(owner, 2026-11-29)*. Four tiles: 「期貨平倉損益」 (gain/loss colour),
  「權利金收支」 (signed, no colour), 「手續費＋期交稅」 (no sign, no colour), 「出入金」 (signed, no colour). Phone
  2×2, desktop four in a row. The 「缺 N 天日對帳單…」 note stays under the tiles.
- **C9. A day with fills** is one card: title 「MM/DD 週X」, right 「N 筆成交」. Each fill:
  - line 1 product name: `product month`, options add `strike Call|Put`
  - line 2 「{action} {qty} 口 · 成交價 {price}」 (prices get thousands separators; decimals as stored)
  - line 3 「期交稅 $x · 手續費 $y」
  - right: amount, and under it the kind:

    | fill | amount | kind |
    |---|---|---|
    | futures 平買 / 平賣 | `pnl`, signed, gain/loss colour | 平倉損益 |
    | futures 新買 / 新賣 | 「—」 | 新倉 |
    | option, `pnl` ≥ 0 | `pnl`, signed, no colour | 收權利金 |
    | option, `pnl` < 0 | `pnl`, signed, no colour | 付權利金 |

  - A fill with `closes` gets a button 「平倉明細」 with a chevron (down when closed, up when open),
    `aria-expanded`, primary colour, 44px hit height. It expands in place: under line 3, with a thin line at the
    left, one line per closed lot: 「平掉 MM/DD 新買 1 口 · 成交價 20,980」. The action is the opposite of the fill's
    (平賣 → 新買, 平買 → 新賣).
  - Desktop keeps the fills table; the 損益 cell shows amount and kind, the last column the button, the expansion
    is the row below.
- **C10.** The card's last row 「當日合計」: left small text 「期交稅 $x · 手續費 $y」 (`fills_total`), right
  `fills_total.pnl` signed, no colour, with 「權利金／平倉損益」 under it.
- **C11.** Days without fills get no card. A run of such days between two fill days is one compact list, one row
  per line: 「MM/DD 週X　沒有成交」, or for each deposit 「MM/DD 週X　入金　+$50,000」 / 「出金　−$…」 (no colour). A
  quiet day with deposits shows only its deposit rows.
- A deposit on a day that has fills is a row inside that day's card, above 當日合計: only 「入金」 / 「出金」 at the left (the card title already gives the day) and the signed amount at the right, phone and desktop.
  當日合計 does not include deposits.
- **留倉 (replaces C12).** Card title 「留倉」, right 「MM/DD 日對帳單」. Lots are grouped by contract and side
  (`product, month, strike, right, side`), in first-seen order:
  - line 1: product name; right: the group's 未平倉損益 sum (gain/loss colour) with small 「未平倉損益」 under it
  - line 2: 「買 2 口 · 行情價 21,056」 (qty summed; 行情價 is the lots' shared `mark_price`)
  - under it, indented with a thin line at the left, one row per lot: 「MM/DD 新倉 · 1 口 · 成交價 20,980」, right
    the lot's own 未平倉損益 in normal text colour, signed. A group with one lot still shows the lot row, with no
    amount at the right.
  - Only qty and 未平倉損益 are summed; nothing else is computed. 權利金市值 is no longer shown on the page (it
    would need a sum per group); the API keeps the field. *(Owner approved 2026-11-29; if it comes back it goes on the lot rows, never summed.)*
  - 「月底留倉可能不同」 and the empty text stay.
  - Desktop: a table with the group row and its lot rows under it (商品／買賣／口數／成交價／行情價／未平倉損益).
- States from PR A (load failure banner, no statement yet, not-found) are unchanged.

## Sidebar and dashboard wording

- **C6.** The sidebar 「期貨明細」 icon becomes two candlesticks, an inline stroke SVG:
  `M7 3v4 M7 15v6 M5 7h4v8H5z M17 3v6 M17 17v4 M15 9h4v8h-4z`.
- **C13.** 預估含息損益 footer: 「股票 · 價差 … · 股利 … · 待收 …」. 年化報酬率 XIRR footer:
  「{range} · 股票 · 全市場」. Numbers unchanged; futures are not added to either.

## Tests

Backend: `opened` returned; `findings_count` for daily_sum with 0 / 2 finding days and for a monthly month;
response models drop unknown keys.

SPA: stale rule table (留倉 × prev_trading_day missing / null / equal / later); C1 line variants; banner text and
link; legend chip on / off; `—` for a null pnl; margin date note; stepper ends and `?month=`; chip and warning
with N; tile colours; fill kinds table; toggle aria and expanded lines with the opposite action; 當日合計; quiet
runs and deposit rows; deposit inside a fill day; position grouping, sums, single-lot row; sidebar icon; C13 text.

## Rollout

Backend (no migration) → SPA. No new route, so no Caddy change. Screenshots with fictional data before the SPA
goes out: 390 / 1100 / 1440, light and dark; the card in four states (留倉中正常, 沒有留倉, 留倉中資料落後,
月對帳單先到); the phone detail page also scrolled to the end.
