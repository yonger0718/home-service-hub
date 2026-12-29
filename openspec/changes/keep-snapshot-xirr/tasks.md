## Archive order

- Archive `value-missing-closes-at-last-close` before archiving `keep-snapshot-xirr`: the modified `Snapshot replay from historical prices` requirement here builds on the carried-close wording from `value-missing-closes-at-last-close`.

## 1. Shared long trade-flow builder

- [x] Add `long_trade_flows(adjusted_transactions)` in `services/stock-portfolio-service/app/services/portfolio_service.py` matching the summary's BUY/SELL/SHORT trade-flow rules
- [x] Fill `cashflows_map` in `get_portfolio_summary` from `long_trade_flows` and remove the inline trade-flow appends
- [x] Unit tests for every `long_trade_flows` rule in `tests/unit/test_replay_snapshot_xirr.py`

## 2. Snapshot replay stores `portfolio_xirr` and route docstring

- [x] Compute `portfolio_xirr` in `networth_backfill_service.replay_snapshots_range` for trading-day and forward-filled rows via `_calculate_xirr`, keeping `NULL` for market value <= 0, incomplete valuations, intervening trades on forward-fills, stockless rows, and carried gap rows
- [x] Derive prior-snapshot completeness via `unpriced_holdings.unpriced_on` when a range starts on a forward-filled day
- [x] Document the XIRR rule in `replay_snapshots_range` docstring and document `POST /api/portfolio/imports/refresh-quotes` in `app/routers/imports.py`
- [x] Unit tests in `tests/unit/test_replay_snapshot_xirr.py` and updated Saturday forward-fill assertion in `tests/unit/test_networth_backfill_service.py`

## 3. Frontend dashboard read-only on open and quote line from summary read

- [x] Remove `startQuoteRefresh(false)` from `PortfolioDashboardComponent.ngOnInit` and drop the `interactive` flag on `startQuoteRefresh`
- [x] Drive the `行情更新於` quote time line from the timestamp of the latest successful `reloadSummary()` read via `DASHBOARD_CLOCK` and remove `loadQuoteLine()`
- [x] Update and add dashboard unit tests in `frontend/src/app/components/portfolio/dashboard/dashboard.spec.ts`

## 4. OpenSpec

- [x] Add `openspec/changes/keep-snapshot-xirr` proposal, tasks, and spec deltas (`stock-portfolio-networth-backfill`, `frontend-portfolio-dashboard`)
- [x] Validate with `openspec validate keep-snapshot-xirr --strict`
