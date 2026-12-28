## ADDED Requirements

### Requirement: Snapshot dividend totals count foreign dividends through the match

The daily snapshot SHALL store the summary's `total_dividends`. A replayed day SHALL store the TW dividends dated on or before it plus the counted lines of `dividend_match_service` dated on or before it, in TWD at each line's rate. Both SHALL give the same figure for the same ledger.

#### Scenario: Replayed days around a paid dividend
- **GIVEN** a foreign estimate worth 300.00 TWD with its ex-date on a Monday and its broker row worth 217.31 TWD after tax on the Tuesday
- **WHEN** the days around them are replayed
- **THEN** `total_dividends` SHALL be 0 on the Monday and 217.31 from the Tuesday on

#### Scenario: No broker row yet
- **WHEN** the same days are replayed without the broker row
- **THEN** `total_dividends` SHALL be 300.00 from the Monday on

#### Scenario: Sold position
- **WHEN** the symbol was sold after the dividend was paid
- **THEN** the last replayed day and the summary SHALL both hold 217.31
