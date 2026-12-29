## MODIFIED Requirements

### Requirement: Portfolio-level windowed annualized return
The system SHALL compute portfolio-level annualized return (XIRR) for four fixed windows in addition to the existing lifetime XIRR: trailing 1 month (`portfolio_xirr_1m`), trailing 3 months (`portfolio_xirr_3m`), trailing 1 year (`portfolio_xirr_1y`), and year-to-date from January 1 of the current calendar year (`portfolio_xirr_ytd`). Each value SHALL be exposed as an optional `Decimal` on the `PortfolioSummary` response of `GET /api/portfolio/summary` and SHALL represent the annualized internal rate of return over the chosen window.

A window opens with its opening row: the most recent `portfolio_snapshot` with `date <= window_start` and `date >= window_start - 7 days`. The row is an end-of-day figure, so every trade and dividend of the row's own day is in it or behind it. For every window, the cashflow series passed to XIRR SHALL consist of:
1. An opening outflow dated the opening row's `date`, equal to the negation of that row's portfolio total market value.
2. Every BUY/SELL transaction whose `trade_date` is after the opening row's `date` and on or before today, recorded with the same sign convention as the lifetime XIRR (BUY → outflow, SELL → inflow, net of fee and tax).
3. Every dividend the lifetime XIRR counts whose date, as the lifetime XIRR dates it, is after the opening row's `date` and on or before today, recorded as an inflow.
4. A terminal inflow at today equal to the current portfolio total market value.

Every trade and dividend SHALL thereby be counted exactly once: in the opening row's value when it is dated on or before the row's day, as a cashflow when it is dated after it.

`window_start` for each window SHALL be derived from today (TW calendar) as:
- `1m`: today minus 1 month (calendar-month arithmetic; fall back to last day of the prior month when the target day does not exist).
- `3m`: today minus 3 months.
- `1y`: today minus 1 year.
- `ytd`: January 1 of the current calendar year.

#### Scenario: All four windows return a value when snapshots exist
- **WHEN** the caller invokes `GET /api/portfolio/summary` and an opening row exists for every one of `1m`, `3m`, `1y`, `ytd`
- **THEN** `portfolio_xirr_1m`, `portfolio_xirr_3m`, `portfolio_xirr_1y`, and `portfolio_xirr_ytd` SHALL each be populated with a non-null `Decimal` annualized return
- **AND** the existing `portfolio_xirr` field SHALL remain unchanged in value and meaning

#### Scenario: Windowed XIRR returns null when no snapshot at or before window_start
- **WHEN** no opening row exists for a given window
- **THEN** the corresponding `portfolio_xirr_*` field SHALL be `null`
- **AND** no error SHALL be raised; other windows that do have snapshots SHALL still be returned

#### Scenario: A trade on the opening row's day is not added again
- **WHEN** the opening row is of `window_start` and a BUY, SELL or dividend is dated `window_start`
- **THEN** that event SHALL NOT be in the windowed cashflow series
- **AND** the opening outflow SHALL be the row's market value, dated `window_start`

#### Scenario: A trade between an older opening row and the window start is counted
- **WHEN** the opening row is of a day before `window_start` and a BUY, SELL or dividend is dated after that day and on or before `window_start`
- **THEN** that event SHALL be in the windowed cashflow series
- **AND** the opening outflow SHALL be dated the row's day

#### Scenario: Cashflow inclusion is inclusive on the window edges
- **WHEN** a BUY, SELL, or dividend event has its date equal to the day after the opening row's day or equal to today
- **THEN** that event SHALL be included in the windowed cashflow series
- **AND** the edges of the cashflow series are those two days: the opening row's own day is not one of them

#### Scenario: A window with no event near its start is unchanged
- **WHEN** the opening row is of `window_start` and no event is dated `window_start`
- **THEN** the series SHALL be the opening outflow at `window_start`, the events after it up to today and the terminal inflow
