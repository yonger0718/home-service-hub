## Why

`portfolio_snapshot` rows previously mixed two different market-value definitions (#628):

- The daily 15:30 job and manual snapshot trigger (`portfolio_snapshot_service`) copied `get_portfolio_summary`'s `total_market_value`, which values Taiwan holdings net of per-holding estimated selling costs (`gross - _estimate_sell_costs(gross)`) and foreign holdings gross (`market_value_twd`, no selling-cost deduction).
- Historical and refresh replays (`networth_backfill_service.replay_snapshots_range`) summed gross `qty * close * fx` for every holding without deducting estimated Taiwan selling costs.

As a result, a replayed row and a job-written row for the exact same holdings and closes disagreed across `total_market_value`, `total_unrealized_pnl`, and `portfolio_xirr`.

## What Changes

- **Shared per-holding valuation helper**: extract `holding_market_value(market, qty, close, fx) -> (gross, sell_costs, net)` in `portfolio_service.py` using the summary's exact quantize steps and `PORTFOLIO_SELL_*` environment overrides (Taiwan deducts `_estimate_sell_costs(gross)` per holding; foreign returns gross with `0` sell costs).
- **Dashboard summary refactored onto the helper**: `get_portfolio_summary` (TW loop) and `_revalue_foreign_holding` (foreign loop) call `holding_market_value` without changing any summary output.
- **Replay adopts the summary's net definition**: `replay_snapshots_range` sums `holding_market_value(...)[2]` per holding into `mv` instead of `qty * close * fx` (normalizing LSE `GBp` closes into GBP before the FX lookup, matching `_revalue_foreign_holding`). `total_unrealized_pnl = mv - total_cost` and `row_xirr` closes with that `mv`.
- **Carry rows unchanged**: forward-fill and gap carry rows continue copying stored `total_market_value` without deducting a second time; they inherit the net definition after replay.

## Non-goals

- Deducting broker selling costs for foreign markets (foreign holdings stay gross, matching the dashboard screen).
- Database migrations, data backfills inside code, or frontend changes.

## Impact

- **Backend**: `services/stock-portfolio-service/app/services/portfolio_service.py`, `services/stock-portfolio-service/app/services/networth_backfill_service.py`, and portfolio service tests.
- **Archive order**: archive `value-missing-closes-at-last-close` and `keep-snapshot-xirr` before `unify-snapshot-market-value` because this change's `stock-portfolio-networth-backfill` delta builds on both.
- **Rollout**: after deploy, run one full-period snapshot replay to bring existing replayed rows onto the net definition.
- **Data / Migration**: none.
