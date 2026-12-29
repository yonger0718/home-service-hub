## Why

`GET /api/portfolio/dividends` now answers per-broker `match_lines` for every foreign dividend row and `broker_only_lines` for broker cash rows that sit on no estimate, and `GET /api/portfolio/summary` computes `total_dividends` using the same match rules. The dividends page still showed foreign rows as gross estimates labelled 「舊資料 · 未核實」, summed 已記錄股利 in the browser from gross rows, and hid unmatched broker rows.

## What Changes

- Foreign dividend rows with `match_lines` drop 「舊資料 · 未核實」 and render each broker share line separately (never blended): `matched` lines show the broker net as the main amount with withheld tax in words and figures (e.g. 「扣稅 1.23 USD」) and gross beside it; `estimated` and `overdue` lines show the pre-tax estimate labelled 「稅前估算」 without assuming any tax rate.
- Every match line renders an `<app-tag>` using existing semantic tones with explicit Chinese text for all seven states (`matched` 已對上, `estimated` 估算中, `overdue` 逾期, `received_no_estimate` 有入帳無估算, `ambiguous` 待確認, `no_symbol` 無代號, `tax_without_dividend` 只有扣稅), and shows plain Chinese reason phrases for `ambiguous` and `tax_without_dividend`.
- The top-right 已記錄股利 card reads `total_dividends` from `GET /api/portfolio/summary` via `PortfolioService.getSummary()` instead of summing rows in the browser, showing footnote 「全部期間 · 不隨篩選」 when ready, 「—」 while loading, and 「—」 with 「讀取失敗」 on failure.
- Non-empty `broker_only_lines` render in an unpaged 「券商入帳、未對上估算」 block showing date, symbol (or 無代號), broker, gross / tax / net in the line's currency, state tag (with reason when applicable), and whether the line counts toward totals (計入合計 / 未計入). An empty list renders nothing.
- Taiwan rows and foreign rows without `match_lines` keep their existing display.

Not in this change: any change to the portfolio backend service or to the dashboard lifetime XIRR note.

## Removed on purpose

- Removed from `frontend-dividend-records` ("Summary row"): the requirement sentence `已記錄股利 MUST equal 已確認收款 + 舊資料帳面`. Because 已記錄股利 now displays portfolio-wide `total_dividends` from `GET /api/portfolio/summary` (applying backend match rules across all periods, unaffected by active list filters or search), it no longer equals the client-side sum of filtered 已確認收款 and 舊資料帳面 rows.

## Impact

- Specs: `frontend-dividend-records` (modified summary row and timeline requirements; added foreign match lines and broker-only lines requirements).
- Code: `frontend/src/app/models/portfolio.model.ts`, `frontend/src/app/services/portfolio.service.ts`, `frontend/src/app/components/portfolio/dividend-list/` and its unit/component tests.
- Deploy: safe with an older API (absent `match_lines` and `broker_only_lines` fall back to the previous row display and hide the broker-only block).
