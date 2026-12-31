## ADDED Requirements

### Requirement: Un-annualised period return for short windows
For short windows (`1m`, `3m`, `ytd`), the system SHALL expose the un-annualised period return `(1 + xirr) ** (days / 365) - 1` (6 decimal places), where `days` spans from the first cash flow in the window's XIRR series to today. `PortfolioSummary` SHALL add `portfolio_period_return_1m/_3m/_ytd` and `portfolio_period_return_start_1m/_3m/_ytd`; `StockHolding` SHALL add `period_return_1m/_3m/_ytd`. Existing XIRR fields SHALL stay unchanged.

#### Scenario: 3m portfolio window opens two days before the nominal start
- **WHEN** `GET /api/portfolio/summary` computes the `3m` portfolio window and the latest opening snapshot row is dated two days before the nominal `3m` start
- **THEN** `portfolio_period_return_start_3m` SHALL equal that opening row's date
- **AND** `portfolio_period_return_3m` SHALL equal `(1 + portfolio_xirr_3m) ** (days / 365) - 1` with `days` counted from that opening row's date to today
- **AND** `portfolio_xirr_3m` SHALL remain unchanged

#### Scenario: Holding bought mid-window counts days from its first buy
- **WHEN** a holding was not held before the `3m` window start and its first buy occurred inside the `3m` window
- **THEN** `period_return_3m` SHALL compute `days` from that first buy date to today rather than from the nominal `3m` window start

#### Scenario: Holding held before window start counts days from window start
- **WHEN** a holding was already held before the `3m` window start so its XIRR series starts with an opening value at `window_start`
- **THEN** `period_return_3m` SHALL compute `days` from `window_start` to today

#### Scenario: YTD on 1 January returns null
- **WHEN** today is January 1 so the `ytd` span has `days == 0`
- **THEN** `portfolio_period_return_ytd`, `portfolio_period_return_start_ytd`, and per-holding `period_return_ytd` SHALL be `null`
- **AND** the dashboard SHALL render `—`

#### Scenario: Incomplete window withholds period return
- **WHEN** a short window is listed in `portfolio_xirr_incomplete` because its opening snapshot row left a held symbol unpriced
- **THEN** the window's `portfolio_period_return_*` and `portfolio_period_return_start_*` SHALL be `null`
- **AND** the dashboard SHALL render `—` with the `資料不完整` control rather than a period return

#### Scenario: Missing XIRR yields null period return
- **WHEN** a short window's XIRR is `null`
- **THEN** its period return (and start date on `PortfolioSummary`) SHALL be `null`

#### Scenario: 1y and lifetime remain annualised XIRR
- **WHEN** the user selects `1Y` or `5Y` (lifetime)
- **THEN** the summary and holding cards SHALL continue to display the annualised `portfolio_xirr_1y` / `portfolio_xirr` and `xirr_1y` / `xirr` values unchanged

## MODIFIED Requirements

### Requirement: XIRR window selection in dashboard UI
The dashboard SHALL provide a range selector (`1M`, `3M`, `YTD`, `1Y`, `5Y`) with `1Y` as the default. For `1M`, `3M`, and `YTD`, the summary card SHALL show label `期間報酬`, `portfolio_period_return_*`, and `自 YYYY-MM-DD` in its meta line when `portfolio_period_return_start_*` is non-null, and expanded holding cards SHALL show label `期間報酬` and `period_return_*`. For `1Y` and `5Y`, summary and holding cards SHALL show `年化報酬率 XIRR` / `XIRR` with annualised XIRR. Incomplete or null short windows SHALL show `—`.

#### Scenario: Switching the chip updates the rendered field
- **WHEN** the user selects a different chip
- **THEN** for `1M`, `3M`, and `YTD`, the headline card SHALL show label `期間報酬`, `portfolio_period_return_*`, and `自 YYYY-MM-DD` when `portfolio_period_return_start_*` is present, and every expanded holding row SHALL show label `期間報酬` and `period_return_*`
- **AND** for `1Y` and `5Y`, the headline card SHALL show label `年化報酬率 XIRR` and `portfolio_xirr_1y` / `portfolio_xirr`, and every expanded holding row SHALL show label `XIRR` and `xirr_1y` / `xirr`
- **AND** when a short window is null without being incomplete, its placeholder `—` SHALL reference `期間報酬` in its accessible label
- **AND** no additional API call SHALL be made (all values come from the single summary response)

#### Scenario: Default window on first load
- **WHEN** the dashboard is loaded for the first time in a session and the user has not yet chosen a chip
- **THEN** the `1Y` chip SHALL be selected
- **AND** `portfolio_xirr_1y` SHALL drive the headline card labelled `年化報酬率 XIRR`
