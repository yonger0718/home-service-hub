## MODIFIED Requirements

### Requirement: Summary row

The dividends screen SHALL render summary cards using the `CONTEXT.md` vocabulary: 已確認收款 (count; footnote 已寫入現金帳), 有效待收 (count; value in `--app-primary`; footnote 納入預估含息損益), 舊資料帳面 (count; footnote 收款未核實; swatch drawn dashed), and 已記錄股利 (value in `var(--app-dividend)`; footnote 全部期間 · 不隨篩選). When 舊資料帳面 is 0 its card SHALL be omitted and three cards render. 已記錄股利 SHALL display `total_dividends` from `GET /api/portfolio/summary` (reusing `PortfolioService.getSummary()`) formatted through `formatMoney`, MUST NOT include 有效待收, and SHALL NEVER be computed by summing dividend rows in the browser; while loading it SHALL show 「—」 (footnote 「—」), and if it fails it SHALL show 「—」 with footnote 「讀取失敗」 without falling back to a browser-side sum. At < 760px only 已確認收款 and 有效待收 SHALL be shown. A note SHALL explain that pending dividends count toward 預估含息損益 but not toward available cash, that amounts under review are excluded, and that legacy receipts are unverified. The remaining figures (已確認收款, 有效待收, 舊資料帳面) SHALL be TWD totals computed client-side over every row of the active filter without `match_lines`, each dividend converted by its own `fx_rate_to_twd`, with the same 100-row paging, 50-request cap and notes (`⋯ 僅載入前 5,000 筆`, `不含外幣 n 筆`) as the transactions cards. Rows carrying non-empty `match_lines` SHALL NOT be counted in 舊資料帳面 (neither amount nor row count) or in any of the three client-side status cards (their money is counted in 已記錄股利 from the API). 有效待收 SHALL be the sum of rows without `match_lines` whose `receipt_status = pending` (owner decision) and MAY differ from the dashboard's server figure `total_pending_dividends_net`. The 即將除權息提醒 strip SHALL stay on the page, below the note.

#### Scenario: Recorded dividends exclude pending
- **GIVEN** confirmed 37,578, legacy 21,342, pending 14,600, and `GET /api/portfolio/summary` returns `total_dividends` 58,920
- **WHEN** the summary renders
- **THEN** 已記錄股利 SHALL show `$58,920` and SHALL NOT include pending 14,600

#### Scenario: No legacy receipts
- **GIVEN** no legacy dividend rows
- **WHEN** the summary renders at 1440 px
- **THEN** three summary cards SHALL render (已確認收款, 有效待收, 已記錄股利)

#### Scenario: Foreign rows with match lines are excluded from 舊資料帳面
- **GIVEN** a page with a matched foreign row (`ZZA`), an estimated foreign row (`ZZB`), a legacy foreign row without `match_lines` (`ZZC`, 300 TWD), and a confirmed Taiwan row (`0000T1`)
- **WHEN** the summary renders at 1440 px
- **THEN** 舊資料帳面 SHALL show `$300` and `1 筆 · 收款未核實`, counting only `ZZC`

#### Scenario: Cumulative dividend uses violet
- **WHEN** the summary renders
- **THEN** the 已記錄股利 value uses `var(--app-dividend)`

#### Scenario: Recorded dividends come from the portfolio summary API
- **GIVEN** the filtered dividend rows sum to 58,920 TWD and `GET /api/portfolio/summary` returns `total_dividends` 44,321.40
- **WHEN** the summary renders at desktop width, including after a filter or search is applied
- **THEN** 已記錄股利 SHALL display `$44,321` in `var(--app-dividend)` with footnote `全部期間 · 不隨篩選`

#### Scenario: Summary API fails
- **GIVEN** `GET /api/portfolio/summary` errors after the dividend list has loaded
- **WHEN** the summary renders at desktop width
- **THEN** 已記錄股利 SHALL display 「—」 with footnote 「讀取失敗」 and SHALL NOT show a browser-side sum

### Requirement: Violet dividend timeline

Dividend records SHALL render as a list (a table-like grid at ≥ 1024px (the `panes` layout mode; phone and sheet widths use the compact rows)) with: stock square, name + code, 除息日, 發放 / 收款 (預定 date with its source, or 收款 date with the receiving account), `per-share × qty` with deductions beneath, net amount, and a status tag. Net amounts SHALL use `var(--app-dividend)` for received and legacy rows and `--app-primary` for pending rows. Status tags SHALL read 待收, 已收款 or 舊資料 · 未核實. Foreign rows whose API item carries one or more `match_lines` SHALL drop the `舊資料 · 未核實` label, omit the row `⋯` menu button (every menu action is blocked for such rows), and render their match lines instead. The list SHALL use `<app-filter-bar>`: search and the status `SegToggle` (全部 / 待收 / 已收款 / 舊資料) inline; date range, 股利來源 and sort behind 篩選, with the active date range and source as removable chips. The status filter SHALL page the loaded filter-wide set client-side (the API has no status filter). Rows carrying non-empty `match_lines` SHALL NOT be listed under 舊資料 (or under 待收 / 已收款); they SHALL continue to appear under 全部 and under source, date, and search filters. Rows with `receipt_status = unresolved` SHALL carry a fourth tag 待人工釐清, count in none of the four figures and be listed only under 全部. No period is shown beside the name, since the dividend model has no such field.

#### Scenario: Dividend row uses violet
- **WHEN** a received dividend row renders
- **THEN** its amount is rendered in `var(--app-dividend)` and its tag reads 已收款

#### Scenario: Status filter
- **WHEN** the owner selects 待收
- **THEN** only pending rows SHALL be listed

#### Scenario: 舊資料 filter lists only legacy rows without match lines
- **GIVEN** a page with matched (`ZZA`), estimated (`ZZB`), legacy foreign (`ZZC`, no `match_lines`), and confirmed Taiwan (`0000T1`) rows
- **WHEN** the owner selects 舊資料
- **THEN** only `ZZC` SHALL be listed, while 全部 lists all four rows

#### Scenario: Source behind 篩選
- **WHEN** the owner picks 手動 under 股利來源 behind 篩選
- **THEN** only manual dividends SHALL be listed, the 篩選 button SHALL read `篩選 1` and a chip `來源：手動` SHALL appear under the bar

#### Scenario: Taiwan dividend row stays unchanged
- **GIVEN** a Taiwan dividend row with `receipt_status = confirmed` and no `match_lines`
- **WHEN** the list renders
- **THEN** its net amount SHALL render in `var(--app-dividend)`, its tag SHALL read `已收款`, and its `⋯` button SHALL remain rendered

#### Scenario: Foreign row with match lines drops legacy label
- **GIVEN** a foreign dividend row for `ZZA` with `receipt_status = legacy_unknown` and one `matched` match line
- **WHEN** the list renders
- **THEN** the row SHALL NOT display `舊資料 · 未核實` and SHALL NOT render the `⋯` menu button

## ADDED Requirements

### Requirement: Foreign dividend match lines and state tags

Foreign rows with `match_lines` SHALL render each broker line separately via `formatMoney` with `tabular-nums`, `<app-tag>` Chinese states, and reasons for `ambiguous` / `tax_without_dividend`. With `amount_twd`, TWD SHALL be main (same sign rule as Taiwan rows; no browser multiplication) over native + rate; without it, native stays main with `未計入` when uncounted. Broker figures SHALL use `broker_currency` (`GBp` → `GBP` fallback), omit zero tax, and wrap within two lines below 760 px.

#### Scenario: Matched foreign line with TWD amount, rate, tax and gross
- **GIVEN** a `ZZA` dividend row with one `matched` Firstrade line (`gross` 100.00, `tax` 30.00, `net` 70.00, `currency: USD`, `broker_currency: USD`, `fx_rate_to_twd: 32`, `amount_twd: 2240.00`, `paid_date` 2026-04-20, `counted: true`)
- **WHEN** the row renders
- **THEN** it SHALL display `+2,240` as the main amount, `70.00 USD · 匯率 32.00 · 扣稅 30.00 · 稅前 100.00 USD` on the caption line, and an `<app-tag>` reading `已對上`

#### Scenario: Matched GBp estimate with broker_currency GBP and zero tax
- **GIVEN** a `GBp` dividend row for `ZZF` matched by an IB broker line (`gross` 12.50, `tax` 0.00, `net` 12.50, `currency: GBp`, `broker_currency: GBP`, `fx_rate_to_twd: 41`, `amount_twd: 512.50`, `counted: true`)
- **WHEN** the row renders
- **THEN** it SHALL display `+513` as the main amount and `12.50 GBP · 匯率 41.00` on the caption line without printing `扣稅`, `稅前`, or `GBp`

#### Scenario: Multi-broker foreign dividend is not blended and aligns to table columns
- **GIVEN** a `ZZA` dividend row with one `matched` Firstrade line (`net` 14.00 USD, `tax` 6.00 USD, `counted: true`) and one `estimated` IB line (`estimate` 10.00 USD, `counted: true`)
- **WHEN** the row renders at wide widths (1440 px and 820 px)
- **THEN** both lines SHALL render separately in table columns with amounts right-aligned in the net column and tags in the status column (`已對上` and `估算中`)
- **AND** no blended total (`24.00 USD`) SHALL be shown

#### Scenario: Estimated and overdue lines are labelled pre-tax
- **GIVEN** an `estimated` line of 12.00 USD (`counted: true`, `fx_rate_to_twd: 32`, `amount_twd: 384.00`) and an `overdue` line of 6.50 USD (`counted: true`, `fx_rate_to_twd: 30`, `amount_twd: 195.00`)
- **WHEN** the rows render
- **THEN** each SHALL display its TWD figure with `+`, its native figure and rate with `稅前估算`, and tags `估算中` and `逾期` respectively, with no assumed tax deduction

#### Scenario: Line without amount_twd keeps native amount as main and marks uncounted lines 未計入
- **GIVEN** a `matched` line with `amount_twd: null`, `fx_rate_to_twd: null`, `counted: false`, and an `ambiguous` line with `reason = amount_mismatch` and `counted: false`
- **WHEN** the rows render
- **THEN** neither amount SHALL carry a `+` sign, the native amount SHALL remain the main figure without browser multiplication, both SHALL display `未計入`, and the `ambiguous` line SHALL show `<app-tag>` `待確認` with `入帳金額與估算差距過大`

#### Scenario: Match lines stay compact without overflow below 760 px
- **GIVEN** a foreign dividend row with match lines at 390 px phone width
- **WHEN** the row renders
- **THEN** each match line SHALL render in at most two lines (broker and right-aligned TWD amount on line one; native/rate/detail caption on the left and `<app-tag>` on the right on line two) with no horizontal overflow

### Requirement: Unmatched broker dividend lines block

When `broker_only_lines` is non-empty, the page SHALL render an unpaged `券商入帳、未對上估算` section once across all pages showing date, symbol (or `無代號`), broker, `formatMoney` amounts, `<app-tag>` state (with reason when applicable), and `計入合計` / `未計入`. In `淨額`, lines with `amount_twd` SHALL show TWD over native + rate (native fallback when absent); counted `tax_without_dividend` lines SHALL show negative TWD over negative native `amount`, while uncounted ones keep `—`. Empty lists render nothing.

#### Scenario: Broker-only lines are shown with state and counted indicator
- **GIVEN** `broker_only_lines` contains a `received_no_estimate` line (`ZZB`, `counted: true`), a `no_symbol` line (`symbol: null`, `counted: false`), and an uncounted `tax_without_dividend` line (`ZZC`, `reason: no_dividend_row`, `counted: false`)
- **WHEN** the dividends page renders (including on page 2 of the paginated list)
- **THEN** the `券商入帳、未對上估算` block SHALL render once with all three rows showing their dates, symbols (`ZZB`, `無代號`, `ZZC`), brokers, amounts (`+` on counted net, no `+` on uncounted, `—` on uncounted `tax_without_dividend`), tags (`有入帳無估算`, `無代號`, `只有扣稅`), reason text (`同日查無對應股利入帳`), and counted labels (`計入合計`, `未計入`, `未計入`)

#### Scenario: Counted tax-only line displays negative TWD and native figure in 淨額
- **GIVEN** `broker_only_lines` contains a counted `tax_without_dividend` line (`ZZD`, `reason: several_dividend_rows`, `counted: true`, `amount: -3.00`, `currency: USD`, `broker_currency: USD`, `fx_rate_to_twd: 31`, `amount_twd: -93.00`)
- **WHEN** the dividends page renders
- **THEN** its `淨額` column SHALL show `−93` on top and `−3.00 USD · 匯率 31.00` beneath it, with `計入合計`

#### Scenario: Empty broker-only list renders nothing
- **GIVEN** `broker_only_lines` is `[]`
- **WHEN** the dividends page renders
- **THEN** no `券商入帳、未對上估算` section SHALL be present in the DOM
