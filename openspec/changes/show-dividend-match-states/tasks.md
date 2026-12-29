## 1. Portfolio Service Match Line Valuation & Currency

- [x] 1.1 Add optional `broker_currency` to `dividend_match_service.Line` (set on broker rows and loose tax rows, `None` on share lines without a broker row) without altering line order, amounts, `counted`, `rate_source`, or totals
- [x] 1.2 Add `fx_rate_to_twd`, `amount_twd` (via `dividend_match_service.twd(line)`, quantised to cents with `ROUND_HALF_UP`, or `None` when `rate_source` is `none`), and `broker_currency` to `schemas.DividendMatchLine` and populate them in `GET /api/portfolio/dividends` for both `match_lines` and `broker_only_lines`
- [x] 1.3 Add unit tests covering USD broker-rate pair, estimate-rate pair, `GBp`/`GBP` pair, no-rate line, counted loose tax line, and sum of counted `amount_twd` matching existing totals; document the three fields in `services/stock-portfolio-service/README.md`

## 2. Models & Pure Mapping

- [x] 2.1 Add `DividendMatchLine` (including optional `fx_rate_to_twd`, `amount_twd`, `broker_currency`), `DividendMatchState`, `DividendMatchReason`, `Dividend.match_lines`, and `PagedDividends.broker_only_lines` to `portfolio.model.ts` and update `PortfolioService.getDividends()`
- [x] 2.2 Exclude rows with non-empty `match_lines` from `dividendStatus` / `dividendTotals` (舊資料帳面) and from the 舊資料 status filter while keeping them under 全部 and source / date / search filters
- [x] 2.3 Update pure helpers in `dividend-math.ts` and `dividend-rows.ts` for TWD main + native/rate/tax/gross captions, `broker_currency` with `GBp` → `GBP` fallback, native fallback without browser multiplication when `amount_twd` is null/absent, and counted/uncounted `tax_without_dividend` net display

## 3. Dividends Page UI

- [x] 3.1 Render foreign rows with `match_lines` showing TWD main amount and native/rate/tax/gross or pre-tax caption per broker without blending; remove 「舊資料 · 未核實」 and `⋯` menu from rows with match lines; keep Taiwan rows and rows without match lines unchanged
- [x] 3.2 Render state tags via `app-tag` using existing semantic tones and plain Chinese reason labels for `ambiguous` and `tax_without_dividend`
- [x] 3.3 Drive the 已記錄股利 card from `PortfolioService.getSummary().total_dividends` with footnote `全部期間 · 不隨篩選`, showing `—` while loading and `—` with `讀取失敗` on failure
- [x] 3.4 Render non-empty `broker_only_lines` in the unpaged `券商入帳、未對上估算` block with two-level TWD + native `淨額` (including negative amounts for counted `tax_without_dividend` and `—` for uncounted) and render nothing when empty; ensure table columns at ≥ 760 px and two-line layout below 760 px

## 4. Verification

- [x] 4.1 Unit tests in `dividend-math.spec.ts` and `dividend-rows.spec.ts`
- [x] 4.2 Component tests in `dividend-list.spec.ts` covering legacy card/filter exclusion, TWD + native match lines, `GBp`/`GBP`, null `amount_twd` fallback, multi-broker, Taiwan unchanged, API summary total, and `broker_only_lines` (counted/uncounted tax-only, populated/empty/phone/paging)
- [x] 4.3 Run dividend & theme specs (`dividend-list`, `dividend-math`, `dividend-rows`, `token-conformance`, `contrast`) and validate OpenSpec change with `openspec validate show-dividend-match-states --strict`
