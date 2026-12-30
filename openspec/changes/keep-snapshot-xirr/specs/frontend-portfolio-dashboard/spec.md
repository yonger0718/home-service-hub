## MODIFIED Requirements

### Requirement: 總資產 hero

The dashboard SHALL open with a hero card: label 總資產 · TWD, the total in `--fs-value` or larger, a 今日 change pill in trend colour, and a composition bar 股票市值 / 交割戶現金 with a legend that also lists 待收股利 (dashed swatch, not part of the bar). The page header SHALL show the title, the quote time line, the market `SegToggle`, 匯入券商 and 刷新行情; below 760 px the header SHALL keep one row — 匯入券商 and 刷新行情 move into a ⋯ menu button and the market `SegToggle` renders under the header at full width. When a market filter is active the hero SHALL be hidden as today. The quote time line SHALL read `行情更新於 HH:mm · 盤中|台股收盤` (or `行情更新於 MM/DD HH:mm · 盤中|台股收盤` when that read happened on an earlier day in Asia/Taipei) ONLY when the latest successful summary read followed a successful quote refresh (`refreshQuotes` returned without error and without `refresh_scheduled`, or its `recalc/status` poll ended in state `completed`); otherwise it SHALL read `資料讀取於 HH:mm · 盤中|台股收盤` (or `資料讀取於 MM/DD HH:mm · 盤中|台股收盤` on an earlier day in Asia/Taipei) — including on initial page open, after a `partial`, `failed`, timed-out, `409`, or errored quote refresh, and after any later non-refresh summary read such as a summary-error 重試. A failed summary read SHALL leave the line unchanged, and no line SHALL be shown when no summary read has succeeded. The session tag is computed client-side as 盤中 for Mon–Fri 09:00 ≤ t < 13:30 Asia/Taipei (13:30 itself is 台股收盤) and 台股收盤 otherwise. The market `SegToggle` SHALL be hidden when only one market is present.

#### Scenario: Header contents
- **GIVEN** the owner holds Taiwan and US stocks and the viewport is at least 760 px
- **WHEN** the page opens during market hours (or after a non-refresh summary read or an unsuccessful quote refresh such as `partial`, `failed`, timeout, `409`, or HTTP error)
- **THEN** the header SHALL show 投資概覽, 資料讀取於 HH:mm · 盤中 (or 資料讀取於 MM/DD HH:mm · 盤中 when the read was on an earlier Taipei day), a `SegToggle` 全部 / 台股 / 美股, 匯入券商 and 刷新行情

#### Scenario: Header time line shows 行情更新於 after a successful quote refresh
- **GIVEN** the dashboard is open
- **WHEN** the user triggers 刷新行情 and either `refreshQuotes` returns without error and without `refresh_scheduled` or the scheduled `recalc/status` poll finishes with state `completed`, and the following summary reload succeeds
- **THEN** the header time line SHALL show 行情更新於 HH:mm · 盤中|台股收盤 (or 行情更新於 MM/DD HH:mm · 盤中|台股收盤 when on an earlier Taipei day)
- **AND** a subsequent successful non-refresh summary read (such as clicking 重試 on a summary-error banner) SHALL turn the line back to 資料讀取於 with the newer time

#### Scenario: Phone header
- **GIVEN** the owner holds Taiwan and US stocks
- **WHEN** `/portfolio` renders at 390 px
- **THEN** the header SHALL be one row with 投資概覽, a ⋯ menu holding 匯入券商 and 刷新行情, and the gear (only when the tab bar omits 設定, per the live Hideable groups and tab bar parity rule), and the 全部 / 台股 / 美股 toggle SHALL render under the header

#### Scenario: Single market hides the toggle
- **GIVEN** only Taiwan stocks are held
- **WHEN** the page renders
- **THEN** no market `SegToggle` SHALL be shown

#### Scenario: Pending dividends are not added to cash
- **GIVEN** cash 438,360 and pending dividends 14,600
- **WHEN** the hero renders
- **THEN** the composition bar SHALL use only 股票市值 and 438,360, and 14,600 SHALL appear only in the 待收股利 legend entry

## ADDED Requirements

### Requirement: Opening the dashboard sends no write request

Opening `/portfolio` SHALL be read-only and SHALL NOT post `POST /api/portfolio/imports/refresh-quotes`. The write request SHALL be sent only when the user explicitly clicks a refresh control (刷新行情, the 重試 link of the quote-failure notice, or the phone ⋯ menu item).

#### Scenario: Opening /portfolio sends no quote refresh and leaves today's snapshot untouched
- **WHEN** the user opens `/portfolio`
- **THEN** the page reads the portfolio summary, ex-dividends, pending dividends, and history without calling `POST /api/portfolio/imports/refresh-quotes` or `GET /api/portfolio/imports/recalc/status`
- **AND** today's `portfolio_snapshot` row is left as it was

#### Scenario: Explicit refresh controls each send one refresh request
- **WHEN** the user clicks 刷新行情, the 重試 link of the quote-failure notice, or the 刷新行情 item in the phone ⋯ menu
- **THEN** each click sends `POST /api/portfolio/imports/refresh-quotes` once, polls `GET /api/portfolio/imports/recalc/status` while scheduled, and reloads the portfolio summary

#### Scenario: Quote refresh request writes today's stored closes and snapshot row
- **WHEN** `POST /api/portfolio/imports/refresh-quotes` runs after an explicit user click
- **THEN** it writes today's Taiwan closes into `price_history` when they are not stored yet
- **AND** it replays today's `portfolio_snapshot` row from stored closes, `portfolio_xirr` included
