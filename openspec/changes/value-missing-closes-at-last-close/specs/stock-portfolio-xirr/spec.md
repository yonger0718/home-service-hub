## ADDED Requirements

### Requirement: Windowed portfolio XIRR is withheld when its opening row left a holding out

The system SHALL NOT compute a portfolio-level windowed XIRR from an opening `portfolio_snapshot` row of a day on which a held symbol had no price: no `price_history` close on or before that day, or a close in a currency with no FX rate on or before that day. Such a row counts the holding as 0, so the figure would come out too high. The window's field SHALL be `null` and the window SHALL be listed in `portfolio_xirr_incomplete` on the `PortfolioSummary` response.

#### Scenario: Opening day with an unpriced holding
- **WHEN** the snapshot row used as the opening row of the `3m` window is of a day on which a held symbol has no close on or before that day
- **THEN** `portfolio_xirr_3m` SHALL be `null`
- **AND** `portfolio_xirr_incomplete["3m"]` SHALL hold `opening_date`, the date of that row, and `unpriced`, a list of `{symbol, market, reason}` with `reason` `no_close_yet` or `no_fx_rate`

#### Scenario: The row actually used decides
- **WHEN** the opening row is of a day before the window start and the unpriced symbol was bought after that day
- **THEN** the window is computed and not listed

#### Scenario: Other figures are unaffected
- **WHEN** one window is listed as incomplete
- **THEN** the other windows, the lifetime `portfolio_xirr` and the per-holding windowed XIRR SHALL be computed as without the listing

#### Scenario: A window with no opening row is not listed
- **WHEN** no `portfolio_snapshot` row exists for a window's opening
- **THEN** its field SHALL be `null` and `portfolio_xirr_incomplete` SHALL NOT name it

#### Scenario: Nothing withheld
- **WHEN** every opening row is of a day on which all held symbols had a price
- **THEN** `portfolio_xirr_incomplete` SHALL be an empty object
