## MODIFIED Requirements

### Requirement: Summary row

The dividends screen SHALL render summary cards using the `CONTEXT.md` vocabulary: 已確認收款 (count; footnote 已寫入現金帳), 有效待收 (count; value in `--app-primary`; footnote 納入預估含息損益), 舊資料帳面 (count; footnote 收款未核實; swatch drawn dashed), and 已記錄股利 (value in `var(--app-dividend)`; footnote 依核對規則計入). When 舊資料帳面 is 0 its card SHALL be omitted and three cards render. At < 760px only 已確認收款 and 有效待收 SHALL be shown. 已記錄股利 SHALL display `total_dividends` from `GET /api/portfolio/summary` (reusing `PortfolioService.getSummary()`) formatted through `formatMoney`, and SHALL NEVER be computed by summing dividend rows in the browser. While `GET /api/portfolio/summary` is loading, 已記錄股利 SHALL show 「—」 (meta 「—」); if it fails, 已記錄股利 SHALL show 「—」 with meta 「讀取失敗」 and SHALL NOT fall back to a browser-side sum. The remaining cards (已確認收款, 有效待收, 舊資料帳面) SHALL continue to aggregate the active filter's rows with the 100-row paging, 50-request cap and notes (`⋯ 僅載入前 5,000 筆`, `不含外幣 n 筆`). A note SHALL explain that pending dividends count toward 預估含息損益 but not toward available cash, that amounts under review are excluded, and that legacy receipts are unverified. The 即將除權息提醒 strip SHALL stay on the page, below the note.

#### Scenario: Recorded dividends come from the portfolio summary API
- **GIVEN** the filtered dividend rows sum to 58,920 TWD and `GET /api/portfolio/summary` returns `total_dividends` 44,321.40
- **WHEN** the summary renders at desktop width
- **THEN** 已記錄股利 SHALL display `$44,321` in `var(--app-dividend)` with footnote `依核對規則計入`

#### Scenario: Summary API fails
- **GIVEN** `GET /api/portfolio/summary` errors after the dividend list has loaded
- **WHEN** the summary renders at desktop width
- **THEN** 已記錄股利 SHALL display 「—」 with footnote 「讀取失敗」 and SHALL NOT show a browser-side sum

#### Scenario: No legacy receipts
- **GIVEN** no legacy dividend rows
- **WHEN** the summary renders at 1440 px
- **THEN** three summary cards SHALL render (已確認收款, 有效待收, 已記錄股利)

### Requirement: Violet dividend timeline

Dividend records SHALL render as a list (a table-like grid at ≥ 1024px (the `panes` layout mode; phone and sheet widths use the compact rows)) with: stock square, name + code, 除息日, 發放 / 收款, `per-share × qty` with deductions beneath, net amount, and a status tag. Taiwan rows and rows without `match_lines` SHALL keep their existing net formatting, colours (`var(--app-dividend)` for received and legacy rows, `--app-primary` for pending rows), and receipt status tags (待收, 已收款, 舊資料 · 未核實, 待人工釐清). Foreign rows whose API item carries one or more `match_lines` SHALL drop the 「舊資料 · 未核實」 label and display their match lines instead. The list SHALL continue to use `<app-filter-bar>`: search and the status `SegToggle` (全部 / 待收 / 已收款 / 舊資料) inline; date range, 股利來源 and sort behind 篩選, with the active date range and source as removable chips.

#### Scenario: Taiwan dividend row stays unchanged
- **GIVEN** a Taiwan dividend row with `receipt_status = confirmed` and no `match_lines`
- **WHEN** the list renders
- **THEN** its net amount SHALL render in `var(--app-dividend)` and its tag SHALL read `已收款`

#### Scenario: Foreign row with match lines drops legacy label
- **GIVEN** a foreign dividend row for `ZZA` with `receipt_status = legacy_unknown` and one `matched` match line
- **WHEN** the list renders
- **THEN** the row SHALL NOT display `舊資料 · 未核實`

## ADDED Requirements

### Requirement: Foreign dividend match lines and state tags

For each foreign dividend row whose API response includes non-empty `match_lines`, the list SHALL render every match line separately without blending amounts across brokers. All figures SHALL be formatted through `formatMoney` with `font-variant-numeric: tabular-nums`.
- For a `matched` line, the displayed amount SHALL be the broker's `net`, accompanied by the withheld tax in words and figures (e.g. `扣稅 1.23 USD`) and the broker's `gross` (`稅前 10.00 USD`).
- For an `estimated` or `overdue` line, the displayed amount SHALL be the broker share `estimate`, explicitly labelled `稅前估算`, without assuming any withholding tax rate.
- Every match line SHALL carry an `<app-tag>` using existing semantic tones and explicit text (never colour alone): `matched` → `已對上`, `estimated` → `估算中`, `overdue` → `逾期`, `received_no_estimate` → `有入帳無估算`, `ambiguous` → `待確認`, `no_symbol` → `無代號`, `tax_without_dividend` → `只有扣稅`.
- For `ambiguous` and `tax_without_dividend` lines, the `reason` code SHALL be displayed in plain Chinese (`several_candidates`, `amount_mismatch`, `currency_mismatch`, `payment_may_be_among_later_rows`, `holder_unknown`, `no_dividend_row`, `several_dividend_rows`).
- Below the 760 px phone boundary, match lines SHALL stack cleanly so tax text and tags wrap under the amount with no clipping or horizontal overflow at 390 px.

#### Scenario: Matched foreign line with tax
- **GIVEN** a `ZZA` dividend row with one `matched` Firstrade line (`gross` 10.00, `tax` 1.23, `net` 8.77 USD, `paid_date` 2026-04-20)
- **WHEN** the row renders
- **THEN** it SHALL display `+8.77 USD`, `扣稅 1.23 USD`, `稅前 10.00 USD`, and an `<app-tag>` reading `已對上`

#### Scenario: Multi-broker foreign dividend is not blended
- **GIVEN** a `ZZA` dividend row with one `matched` Firstrade line (`net` 14.00 USD, `tax` 6.00 USD) and one `estimated` IB line (`estimate` 10.00 USD)
- **WHEN** the row renders
- **THEN** both lines SHALL render separately with their broker names, amounts, details, and tags (`已對上` and `估算中`)
- **AND** no blended total (`24.00 USD`) SHALL be shown

#### Scenario: Estimated and overdue lines are labelled pre-tax
- **GIVEN** an `estimated` line of 12.00 USD and an `overdue` line of 6.50 USD
- **WHEN** the rows render
- **THEN** each SHALL display its estimate with `稅前估算` and tags `估算中` and `逾期` respectively, with no assumed tax deduction

#### Scenario: Ambiguous line shows plain Chinese reason
- **GIVEN** an `ambiguous` line with `reason = amount_mismatch`
- **WHEN** the row renders
- **THEN** its tag SHALL read `待確認` and the row SHALL show `入帳金額與估算差距過大`

### Requirement: Unmatched broker dividend lines block

When `GET /api/portfolio/dividends` returns a non-empty `broker_only_lines` array, the page SHALL render an unpaged section titled `券商入帳、未對上估算` displaying every returned line with: date (`YYYY/MM/DD`), symbol (or `無代號` when empty), broker name, `gross`, `tax`, and `net` formatted via `formatMoney` in the line's currency (`—` when absent), its `<app-tag>` state label (plus plain Chinese reason for `ambiguous` and `tax_without_dividend`), and whether it counts in the total (`計入合計` or `未計入`). When `broker_only_lines` is empty or omitted, the section SHALL render nothing.

#### Scenario: Broker-only lines are shown with state and counted indicator
- **GIVEN** `broker_only_lines` contains a `received_no_estimate` line (`ZZB`, `counted: true`), a `no_symbol` line (`symbol: null`, `counted: false`), and a `tax_without_dividend` line (`ZZC`, `reason: no_dividend_row`, `counted: false`)
- **WHEN** the dividends page renders
- **THEN** the `券商入帳、未對上估算` block SHALL display all three rows with their dates, symbols (`ZZB`, `無代號`, `ZZC`), brokers, currency amounts, tags (`有入帳無估算`, `無代號`, `只有扣稅`), reason text (`同日查無對應股利入帳`), and counted labels (`計入合計`, `未計入`, `未計入`)

#### Scenario: Empty broker-only list renders nothing
- **GIVEN** `broker_only_lines` is `[]`
- **WHEN** the dividends page renders
- **THEN** no `券商入帳、未對上估算` section SHALL be present in the DOM
