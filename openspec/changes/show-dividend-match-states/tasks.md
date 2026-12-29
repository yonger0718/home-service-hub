## 1. Models & Pure Mapping

- [x] 1.1 Add `DividendMatchLine`, `DividendMatchState`, `DividendMatchReason`, `Dividend.match_lines`, and `PagedDividends.broker_only_lines` to `portfolio.model.ts` and update `PortfolioService.getDividends()`
- [x] 1.2 Add pure helpers in `dividend-math.ts` and `dividend-rows.ts` for the seven state tags, seven Chinese reason phrases, `formatMoney`-based line amounts/tax/gross/pre-tax labels, legacy tag suppression, and `brokerOnlyLineView`

## 2. Dividends Page UI

- [x] 2.1 Render foreign rows with `match_lines` showing after-tax net, withheld tax, gross, pre-tax estimate labels, and separate per-broker lines without blending; remove 「舊資料 · 未核實」 from rows with match lines; keep Taiwan rows and rows without match lines unchanged
- [x] 2.2 Render state tags via `app-tag` using existing semantic tones and plain Chinese reason labels for `ambiguous` and `tax_without_dividend`
- [x] 2.3 Drive the 已記錄股利 card from `PortfolioService.getSummary().total_dividends`, showing 「—」 while loading and 「—」 with 「讀取失敗」 on failure
- [x] 2.4 Render non-empty `broker_only_lines` in the unpaged 「券商入帳、未對上估算」 block and render nothing when empty; ensure phone layout (< 760px) wraps cleanly without horizontal overflow

## 3. Verification

- [x] 3.1 Unit tests in `dividend-math.spec.ts` and `dividend-rows.spec.ts`
- [x] 3.2 Component tests in `dividend-list.spec.ts` covering matched, estimated, overdue, ambiguous, multi-broker, Taiwan unchanged, API summary total (success/loading/failure), and `broker_only_lines` (populated/empty/phone)
- [x] 3.3 Run `dashboard.spec.ts`, `dashboard-math.spec.ts`, and theme scan specs (`token-conformance`, `contrast`, `line-icons`, `reduced-motion`)
