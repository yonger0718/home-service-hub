## ADDED Requirements

### Requirement: Snapshot dividend totals count foreign dividends through the match

`total_dividends` of a day is the TW dividends dated on or before it plus the counted lines of `dividend_match_service` dated on or before it, in TWD at each line's rate, added up unrounded and rounded once to the four decimals of the column. The daily snapshot and a replayed day SHALL both store that figure, from the same flows rounded the same way, so they are equal for the same ledger. The summary SHALL show the same sum rounded to cents.

#### Scenario: A rate with four decimals
- **GIVEN** a foreign dividend of 1.00 paid at a rate of 30.1234
- **WHEN** the daily snapshot is written and the day is replayed
- **THEN** both SHALL store 30.1234 and the summary SHALL show 30.12

#### Scenario: Every day of generated histories
- **GIVEN** twelve invented histories with several symbols, brokers, ex-dates, taxes and sales
- **WHEN** the summary is read and the daily snapshot written on each day a dividend counts and the day before, and the days are replayed
- **THEN** on each day the daily snapshot and the replayed row SHALL be the same figure and the summary SHALL be its unrounded sum in cents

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
