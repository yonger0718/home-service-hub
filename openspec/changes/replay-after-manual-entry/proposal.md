## Why

CSV and broker-statement imports schedule the post-import recalculation chain (`post_import_orchestrator`) so `portfolio_snapshot` rows are replayed from the earliest affected date through today. Manual API writes for single transactions, dividends, and broker cash rows do not schedule the chain, so snapshots from the entry's date onward stay stale until a manual recalculation (`POST /api/portfolio/imports/recalc` or `POST /api/portfolio/history/backfill-networth`) is triggered.

Because net-worth history, period figures, and windowed XIRR (issue #610, which treats the opening snapshot row as end-of-day and only includes flows strictly after it) read `portfolio_snapshot`, a backdated manual entry—or a same-day entry made after the 15:30 snapshot—is missing from historical rows and can fall into neither the opening value nor the subsequent flows of a window.

## What Changes

- Schedule the existing post-import recalculation chain (`post_import_orchestrator`) after every committed manual write that can affect snapshots:
  - Transactions: `POST /api/portfolio/transactions`, `PUT /api/portfolio/transactions/{transaction_id}`, `DELETE /api/portfolio/transactions/{transaction_id}`.
  - Dividends: `POST /api/portfolio/dividends`, `PUT /api/portfolio/dividends/{dividend_id}`, `DELETE /api/portfolio/dividends/{dividend_id}`, `POST /api/portfolio/dividends/{dividend_id}/confirm-receipt`, `PATCH /api/portfolio/dividends/{dividend_id}/deductions`.
  - Broker cash rows: `POST /api/portfolio/broker-cash-flows`.
- Reuse the single orchestration path via a shared helper in `post_import_orchestrator` (`request_chain` / `schedule_write_recalc`) rather than introducing a second chain, lock, or status endpoint.
- Coalesce requests arriving while a chain is running into a single thread-safe pending slot (earliest `recalc_from`, latest `recalc_to`, union of `touched_symbols`) and run at most one follow-up chain after the active run finishes, instead of queuing one full replay per write behind `_RECALC_LOCK`.
- Skip scheduling on no-op writes that change nothing snapshots read (for example: updating only a transaction's `name`, updating only non-snapshot fields of a dividend, idempotent receipt re-confirmation, editing deductions on a `pending` TW dividend or with unchanged values, or a duplicate broker cash flow fingerprint).
- Never fail a committed write if scheduling raises; log the error and report `X-Recalc-Scheduled: false`.
- Keep every route's response body schema unchanged and report scheduling via response headers:
  - `X-Recalc-Scheduled`: `true` | `false` | `pending`
  - `X-Recalc-From`: `YYYY-MM-DD` (present only when scheduled or pending)
- Leave quotes-only refresh (`run_chain_quotes_only`, `POST /api/portfolio/imports/refresh-quotes`), scheduler jobs, CSV/broker imports, and `POST /api/portfolio/imports/recalc` behavior unchanged.

## Impact

- Spec: `stock-portfolio-import-orchestration` (modify concurrent chain serialization requirement; add manual ledger write scheduling requirement).
- Code: `services/stock-portfolio-service/app/services/post_import_orchestrator.py`, `services/stock-portfolio-service/app/routers/imports.py`, `services/stock-portfolio-service/app/routers/portfolio.py`, `services/stock-portfolio-service/app/routers/cash_flows.py`, `services/stock-portfolio-service/README.md`, and unit/integration tests.
- Frontend / DB / migrations / stored data: none.
