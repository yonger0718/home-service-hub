## Archive order

- Archive `value-missing-closes-at-last-close`, then `keep-snapshot-xirr`, before archiving `unify-snapshot-market-value`.

## 1. Shared per-holding valuation helper

- [x] Extract `holding_market_value(market, qty, close, fx) -> (gross, sell_costs, net)` in `services/stock-portfolio-service/app/services/portfolio_service.py` with the summary's exact quantize steps and `PORTFOLIO_SELL_*` env overrides
- [x] Call `holding_market_value` from both the TW branch of `get_portfolio_summary` and `_revalue_foreign_holding` without changing summary outputs

## 2. Snapshot replay uses summary-net valuation

- [x] Update `replay_snapshots_range` in `services/stock-portfolio-service/app/services/networth_backfill_service.py` to sum `holding_market_value(...)[2]` per holding (including `GBp` -> `GBP` conversion matching `_revalue_foreign_holding`) so `total_market_value` and `portfolio_xirr`'s closing value match the summary and daily snapshot
- [x] Keep carry rows (`last_trading_mv`, `carried_row`, prior snapshot seed) copying stored values without re-deducting

## 3. Tests and OpenSpec

- [x] Add parity and helper tests in `services/stock-portfolio-service/tests/unit/test_snapshot_market_value_parity.py` covering TW-only, foreign-only, mixed, summary refactor pin, per-holding vs total, minimum fee, `PORTFOLIO_SELL_*` overrides, carried closes / weekend forward-fills, and the documented sub-cent P&L rounding difference
- [x] Update existing replay tests whose expected values assumed gross Taiwan market values
- [x] Add `openspec/changes/unify-snapshot-market-value` proposal, tasks, and delta specs for `stock-portfolio-networth-backfill` and `stock-portfolio-snapshot`, and validate with `openspec validate unify-snapshot-market-value --strict`
