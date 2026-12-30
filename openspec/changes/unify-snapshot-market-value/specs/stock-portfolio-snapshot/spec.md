## ADDED Requirements

### Requirement: Snapshot writers share one summary-net market-value definition
Every `portfolio_snapshot` writer (daily job, manual trigger, and historical replay) SHALL value each held symbol with the dashboard summary's net definition: Taiwan holdings after per-holding estimated selling costs and foreign holdings gross. `total_unrealized_pnl` SHALL equal that market value minus cost, and `portfolio_xirr` SHALL close with that market value.

#### Scenario: Daily snapshot and replay agree on a Taiwan holding
- **WHEN** invented Taiwan holding `ZZA` has live quote equal to its same-date `price_history` close on date `D`
- **THEN** the row written by `write_today_snapshot` and the row written by `replay_snapshots_range` for date `D` have identical `total_market_value` (net of per-holding estimated selling costs), `total_unrealized_pnl`, and `portfolio_xirr`

#### Scenario: Daily snapshot and replay agree on a foreign holding
- **WHEN** invented US holding `ZZB` has a stored close and FX rate on date `D`
- **THEN** the row written by `write_today_snapshot` and the row written by `replay_snapshots_range` for date `D` have identical gross `total_market_value` (no selling-cost deduction), `total_unrealized_pnl`, and `portfolio_xirr`

#### Scenario: Selling-cost environment overrides apply to both writers
- **WHEN** `PORTFOLIO_SELL_FEE_RATE_BASE`, `PORTFOLIO_SELL_FEE_DISCOUNT`, `PORTFOLIO_SELL_TAX_RATE`, or `PORTFOLIO_SELL_MIN_FEE` is set
- **THEN** both `write_today_snapshot` and `replay_snapshots_range` apply the overridden rates to every Taiwan holding and leave foreign holdings unchanged
