## Why

Opening `/portfolio` (投資概覽) previously posted `POST /api/portfolio/imports/refresh-quotes` on every mount even though `GET /api/portfolio/summary` already fetches live Taiwan quotes on read. That write replayed today's `portfolio_snapshot` row via `networth_backfill_service.replay_snapshots_range`, which always wrote `portfolio_xirr = NULL`. As a result, merely opening the dashboard wiped the `portfolio_xirr` column written by the daily snapshot job, and every historical snapshot replay left `portfolio_xirr` empty across the replayed range (#615).

## What Changes

- **Dashboard read-only on open**: `PortfolioDashboardComponent.ngOnInit` no longer calls `POST /api/portfolio/imports/refresh-quotes`. Opening `/portfolio` only performs read requests (`getSummary`, ex-dividends, pending dividends, networth history) and leaves today's `portfolio_snapshot` row untouched.
- **Explicit refresh preserved**: clicking 刷新行情, the 重試 link of the quote-failure notice, or the phone ⋯ menu item still posts `POST /api/portfolio/imports/refresh-quotes`, polls `recalc/status`, and reloads the summary.
- **Quote time line from summary read**: the header's `行情更新於` line now shows the timestamp of the latest successful summary read (from `DASHBOARD_CLOCK`) rather than `quote_refresh.finished_at` from `GET /api/portfolio/imports/recalc/status`. A failed summary read leaves the previous timestamp in place.
- **Shared long trade-flow builder**: `portfolio_service.long_trade_flows` extracts the long-side XIRR trade-flow rule from `get_portfolio_summary` so the summary and the snapshot replay compute trade flows identically.
- **Snapshot replay computes `portfolio_xirr`**: `networth_backfill_service.replay_snapshots_range` computes `portfolio_xirr` for each trading-day and forward-filled row from the counted trade and dividend flows dated on or before the row's day closed with the row's own market value. Rows with market value `<= 0`, rows missing a close or FX rate for a held symbol, forward-fill rows after an incomplete day or after an intervening trade flow, stockless rows, and carried gap rows keep `portfolio_xirr = NULL`.
- **Route documentation**: `POST /api/portfolio/imports/refresh-quotes` documents in its OpenAPI docstring what it writes (today's Taiwan closes in `price_history` when missing, and today's `portfolio_snapshot` row with `portfolio_xirr`) and that the dashboard sends it only on an explicit click.

## Non-goals

- Changing how the live summary deducts estimated Taiwan selling costs from market value while the replay values holdings at quantity times close.
- Changing any column of `portfolio_snapshot` other than `portfolio_xirr`, or changing which dates receive or delete rows.
- Modifying `post_import_orchestrator.py` or `portfolio_snapshot_service.py`.
- Adding database migrations or new dependencies.

## Impact

- **Backend**: `services/stock-portfolio-service/app/services/portfolio_service.py`, `services/stock-portfolio-service/app/services/networth_backfill_service.py`, `services/stock-portfolio-service/app/routers/imports.py`, unit tests.
- **Frontend**: `frontend/src/app/components/portfolio/dashboard/dashboard.ts`, `frontend/src/app/components/portfolio/dashboard/dashboard.spec.ts`.
- **Archive order**: `value-missing-closes-at-last-close` MUST be archived before `keep-snapshot-xirr` because this change's `stock-portfolio-networth-backfill` delta builds on the carried-close wording introduced there.
- **Data / Migration**: none.
