## Why

`GET /api/portfolio/dividends` now answers per-broker `match_lines` for every foreign dividend row and `broker_only_lines` for broker cash rows that sit on no estimate, and `GET /api/portfolio/summary` computes `total_dividends` using the same match rules. The dividends page still showed foreign rows as gross estimates labelled 「舊資料 · 未核實」, summed 已記錄股利 in the browser from gross rows, counted rows with match lines as 舊資料, displayed foreign match lines only in native currency without TWD valuation, and hid counted loose tax amounts under 「—」.

## What Changes

- **Portfolio service (`GET /api/portfolio/dividends`)**:
  - `dividend_match_service.Line` adds optional `broker_currency` (the broker row's currency token, or `None` on a share line without a broker row), without altering line membership, order, `amount`, `counted`, `rate_source`, or totals.
  - `DividendMatchLine` exposes `fx_rate_to_twd`, `amount_twd` (from `dividend_match_service.twd(line)` quantised to cents with `ROUND_HALF_UP`, or `null` when `rate_source` is `none`), and `broker_currency` on both `match_lines` and `broker_only_lines`.
- **Dividends page (`frontend-dividend-records`)**:
  - Rows carrying non-empty `match_lines` are no longer 舊資料: they drop 「舊資料 · 未核實」 and the row `⋯` menu, are excluded from the 舊資料帳面 card (amount and count) and from the 舊資料 status filter, and remain visible under 全部 and under source / date / search filters.
  - Foreign match lines display the TWD figure from `amount_twd` on top via `formatMoney` (same sign rule as Taiwan rows, never multiplied in the browser) with the native amount and FX rate underneath (e.g. `70.00 USD · 匯率 32.00`), plus withheld tax and gross on `matched` lines (`扣稅 30.00 · 稅前 100.00 USD`) or `稅前估算` on `estimated` / `overdue` lines. Broker figures use `broker_currency` when present (`GBp` → `GBP` fallback only when absent). When `amount_twd` is null or omitted, the native amount stays the main figure with `未計入` when uncounted.
  - Every match line renders an `<app-tag>` using existing semantic tones with explicit Chinese text for all seven states and plain Chinese reason phrases for `ambiguous` and `tax_without_dividend`.
  - The top-right 已記錄股利 card reads `total_dividends` from `GET /api/portfolio/summary` via `PortfolioService.getSummary()`, showing footnote `全部期間 · 不隨篩選` when ready, `—` while loading, and `—` with `讀取失敗` on failure (hidden below 760 px).
  - Non-empty `broker_only_lines` render in an unpaged `券商入帳、未對上估算` block showing the two-level TWD + native layout in the `淨額` column when `amount_twd` is present; counted `tax_without_dividend` lines display the negative TWD amount from `amount_twd` with the negative native figure beneath, while uncounted `tax_without_dividend` lines keep `—`.
  - Taiwan rows and foreign rows without `match_lines` keep their existing display.

Not in this change: any change to the dashboard files, global styles, shared UI components, migrations, or stored data.

## Removed on purpose

- Removed from `frontend-dividend-records` ("Summary row"): the requirement sentence `已記錄股利 MUST equal 已確認收款 + 舊資料帳面`. Because 已記錄股利 now displays portfolio-wide `total_dividends` from `GET /api/portfolio/summary` (applying backend match rules across all periods, unaffected by active list filters or search), it no longer equals the client-side sum of filtered 已確認收款 and 舊資料帳面 rows.

## Impact

- Specs: `stock-portfolio-dividend-broker-match` (added requirement for `fx_rate_to_twd`, `amount_twd`, `broker_currency` on match lines; added as ADDED because `match-broker-dividends` is not archived yet) and `frontend-dividend-records` (modified summary row and timeline requirements; added foreign match lines and broker-only lines requirements).
- Code: `services/stock-portfolio-service/app/{services/dividend_match_service.py,schemas/portfolio.py,routers/portfolio.py}`, `services/stock-portfolio-service/tests/unit/`, `services/stock-portfolio-service/README.md`, `frontend/src/app/models/portfolio.model.ts`, `frontend/src/app/services/portfolio.service.ts`, `frontend/src/app/components/portfolio/dividend-list/` and its unit/component tests.
- Deploy: safe with an older API (absent `match_lines`, `broker_only_lines`, `fx_rate_to_twd`, `amount_twd`, and `broker_currency` fall back cleanly to native figures and the previous display).
