## ADDED Requirements

### Requirement: Snapshot writers share one summary-net market-value definition
Every `portfolio_snapshot` writer (daily job, manual trigger, and historical replay) SHALL value each held symbol with the summary's net definition (Taiwan after per-holding estimated selling costs, foreign gross). For the same holdings, closes, and FX, writers SHALL produce identical `total_market_value` and `portfolio_xirr` closing value. `total_unrealized_pnl` may still differ due to per-holding cent rounding and missing-FX handling.

#### Scenario: Daily snapshot and replay agree on a Taiwan holding
- **WHEN** invented Taiwan holding `ZZA` has live quote equal to its same-date `price_history` close on date `D`
- **THEN** the row written by `write_today_snapshot` and the row written by `replay_snapshots_range` for date `D` have identical `total_market_value` (net of per-holding estimated selling costs) and `portfolio_xirr`

#### Scenario: Daily snapshot and replay agree on a foreign holding
- **WHEN** invented US holding `ZZB` has a stored close and FX rate on date `D`
- **THEN** the row written by `write_today_snapshot` and the row written by `replay_snapshots_range` for date `D` have identical gross `total_market_value` (no selling-cost deduction) and `portfolio_xirr`

#### Scenario: Unrealised P&L may differ on sub-cent cost rounding or missing FX
- **WHEN** invented US holding `ZZC` has a sub-cent TWD cost, or on date `D` one held foreign symbol lacks an FX rate while the other holdings still have a positive market value and both writers write a row for `D`
- **THEN** both rows have identical `total_market_value` (and identical `portfolio_xirr` closing value when complete), while `total_unrealized_pnl` may differ because the daily path rounds each holding's cost to the cent and omits holdings without FX from P&L whereas replay subtracts the unrounded total cost
- **AND** days on which no holding can be valued keep the existing gap and carry behaviour of each writer

#### Scenario: Selling-cost environment overrides apply to both writers
- **WHEN** `PORTFOLIO_SELL_FEE_RATE_BASE`, `PORTFOLIO_SELL_FEE_DISCOUNT`, `PORTFOLIO_SELL_TAX_RATE`, or `PORTFOLIO_SELL_MIN_FEE` is set
- **THEN** both `write_today_snapshot` and `replay_snapshots_range` apply the overridden rates to every Taiwan holding and leave foreign holdings unchanged
