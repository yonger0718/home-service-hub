## ADDED Requirements

### Requirement: Foreign dividends are counted through one match computed on read

The service SHALL decide which foreign dividend money counts with one function, `dividend_match_service.match`, that reads only stored rows (foreign `dividends` rows that are not pending or unresolved, foreign trades, `broker_cash_flows` rows of type `dividend_cash` and `fee`) and stores nothing. The same rows SHALL give the same lines in the same order, whatever order they are read in and whatever their ids are. No table SHALL link an estimate to a broker row.

#### Scenario: Shuffled rows
- **WHEN** the same estimates, trades and cash rows are given in fifty different orders
- **THEN** every call SHALL return the same lines in the same order

#### Scenario: Other ids
- **WHEN** the same rows are given with other ids that keep their order
- **THEN** the lines SHALL be the same but for the ids they carry

### Requirement: An estimate is cut into one share per holding broker

Each foreign `dividends` row SHALL be cut into one share per broker whose trades of that symbol and market dated before the ex-date add up to more than zero, in proportion to those quantities. The last broker in name order SHALL take what rounding leaves, so the shares add up to the row. A row no broker held SHALL be one share of no broker.

#### Scenario: Two brokers
- **GIVEN** an estimate of 30.00 for a symbol of which one broker held 2 shares and another 1 before the ex-date
- **WHEN** the lines are computed
- **THEN** there SHALL be a share of 20.00 for the first broker and one of 10.00 for the second

#### Scenario: Bought on the ex-date
- **WHEN** a broker's only purchase is dated on the ex-date
- **THEN** that broker SHALL have no share

### Requirement: A broker row belongs to the latest ex-date before it

A `dividend_cash` row with a symbol SHALL be set against the shares of its broker and symbol whose ex-date is the latest on or before the row's day, when that ex-date is at most 60 days before it. A row with no such ex-date SHALL stand against no share. Symbols SHALL be compared trimmed and in upper case.

#### Scenario: Monthly payer
- **GIVEN** estimates with ex-dates in January and February and a broker row dated three days after the February ex-date
- **WHEN** the lines are computed
- **THEN** the row SHALL stand against the February share and the January share SHALL have no row

#### Scenario: Sixty-one days
- **WHEN** a broker row is dated 61 days after the only ex-date of its symbol
- **THEN** it SHALL stand against no share

### Requirement: One row within the tolerance is the match

A row is within the tolerance of a share when its currency is the share's (pence compared in pounds) and its amount differs from the share's amount before tax by at most 0.02 or by at most 2 % of it. Under one ex-date with one share, exactly one such row SHALL make one `matched` line of the two; any other row under that ex-date SHALL be `received_no_estimate`. Tax SHALL play no part in the comparison.

#### Scenario: A cent apart
- **GIVEN** a share of 10.00 and one broker row of 10.01 on which 3.00 was withheld
- **WHEN** the lines are computed
- **THEN** there SHALL be one `matched` line with `estimate` 10.00, `gross` 10.01, `tax` 3.00 and `net` 7.01

#### Scenario: A special dividend beside the regular one
- **GIVEN** a share of 10.00 and broker rows of 10.00 and 2.50 under its ex-date
- **WHEN** the lines are computed
- **THEN** the 10.00 row SHALL be `matched` and the 2.50 row `received_no_estimate`

### Requirement: Nothing is chosen when the rows do not single one out

When rows stand against a share and none is within the tolerance, or several are, or two shares of one broker and symbol have the same ex-date, the share SHALL be `ambiguous` and not counted, and those rows SHALL be `ambiguous` and counted. `reason` SHALL be `amount_mismatch`, `currency_mismatch` or `several_candidates`. The estimate SHALL NOT be counted in their place.

#### Scenario: Outside the tolerance
- **GIVEN** a share of 100.00 and one broker row of 102.01
- **WHEN** the lines are computed
- **THEN** the share SHALL be `ambiguous` with reason `amount_mismatch` and not counted, and the row SHALL be `ambiguous` with the same reason, counted, and carry the estimate's `dividend_id`

#### Scenario: Two candidates
- **GIVEN** a share of 10.00 and broker rows of 10.00 and 10.01 under its ex-date
- **WHEN** the lines are computed
- **THEN** the share and both rows SHALL be `ambiguous` with reason `several_candidates`, the rows counted and the share not

### Requirement: A row without a symbol is never paired

A `dividend_cash` row whose symbol is empty SHALL be `no_symbol`: it SHALL stand against no share, whatever its amount and day, and SHALL NOT be counted. The estimate it may belong to SHALL stay as it would be without the row.

#### Scenario: Same amount and day as an estimate
- **GIVEN** a share of 10.00 and a broker row of 10.00 the day after the ex-date, without a symbol
- **WHEN** the lines are computed
- **THEN** the share SHALL be `estimated` and counted, and the row SHALL be `no_symbol` and not counted

### Requirement: Withheld tax lowers the dividend row it was withheld on

A `fee` row with a symbol whose description contains the word TAX is a tax row. It SHALL belong to the dividend row of its broker, symbol, day and currency; when there are several, to the one whose description follows `TAX WITHHELD ON: ` in the tax row, if exactly one. A line with a broker row SHALL carry `gross`, `tax` and `net`. A tax row that belongs to no single dividend row SHALL be `tax_without_dividend` and not counted.

#### Scenario: Two dividends of one day
- **GIVEN** two dividend rows of one symbol and day with different descriptions and a tax row that repeats each description
- **WHEN** the lines are computed
- **THEN** each dividend row's `tax` SHALL be the tax row that names it

#### Scenario: Another fee of the security
- **WHEN** a fee row with a symbol does not say TAX in its description
- **THEN** it SHALL lower no dividend row and be on no line

### Requirement: What a line counts

A `matched` line and a counted broker row SHALL count the broker's `net` on the broker row's day at the broker row's rate. A share no row stands against SHALL count the estimate before tax on its ex-date at the estimate's rate, as `estimated`, or as `overdue` when its broker is Firstrade or IB and today is past the stored payment date or, without one, past 60 days after the ex-date. Each share and each `dividend_cash` row SHALL be on exactly one line.

#### Scenario: Paid row
- **GIVEN** an estimate of 10.00 at a rate of 30 and its broker row of 10.01 less 3.00 tax at a rate of 31, four days later
- **WHEN** the lines are computed
- **THEN** the line SHALL count 7.01, worth 217.31 TWD, on the broker row's day

#### Scenario: Late row
- **WHEN** a Firstrade share has no broker row and today is 61 days after its ex-date
- **THEN** it SHALL be `overdue` and still count the estimate

#### Scenario: Broker that books no dividends
- **WHEN** a Schwab share has no broker row, however old it is
- **THEN** it SHALL be `estimated`

### Requirement: The summary and its XIRR count the lines

`GET /summary` SHALL take foreign dividends from the counted lines: `total_dividends`, each holding's `total_dividends` and native total, and the dividend inflows of every XIRR (the line's day and its TWD amount). Lines of a symbol that is no longer held SHALL count in `total_dividends` and in the portfolio XIRR. The per-market totals SHALL stay those of the holdings. TW dividends SHALL be counted as before.

#### Scenario: Paid row
- **GIVEN** a held symbol with an estimate worth 300.00 TWD and its broker row worth 217.31 TWD after tax
- **WHEN** the summary is read
- **THEN** the holding's and the portfolio's `total_dividends` SHALL be 217.31, and the XIRR SHALL have that inflow on the broker row's day and none on the ex-date

#### Scenario: Sold position
- **WHEN** the symbol of that dividend has been sold
- **THEN** `total_dividends` SHALL still hold the 217.31 and no holding SHALL carry it

### Requirement: The dividends list carries the lines

Each item of `GET /dividends` SHALL carry `match_lines`: the lines of that row's shares, empty for a TW row. The answer SHALL carry `broker_only_lines`: every line that has no share on it, whatever the filters and the page. A line SHALL have `state`, `reason`, `counted`, `broker`, `symbol`, `market`, `currency`, `day`, `amount`, `dividend_id`, `ex_date`, `estimate`, `cash_flow_id`, `paid_date`, `gross`, `tax`, `net` and `tax_row_ids`.

#### Scenario: Paid and waiting rows
- **GIVEN** one foreign row with a paired broker row, one without, and one TW row
- **WHEN** the list is read
- **THEN** the first SHALL carry one `matched` line, the second one `estimated` line, the third none, and `broker_only_lines` SHALL be empty

#### Scenario: Rows on no item
- **GIVEN** a broker row with no estimate, one outside the tolerance of an estimate and one without a symbol
- **WHEN** a page of the list that holds no item is read
- **THEN** `broker_only_lines` SHALL list all three with their states

### Requirement: Stored dividend totals can be set again by hand

`scripts/refresh_snapshot_dividends.py <day>` SHALL set `total_dividends` of every stored snapshot row from that day on to the figure a replay of that day writes, and SHALL write only with `--apply`. It SHALL NOT add or remove a row or change another column, SHALL leave a row whose stock columns are all 0 at 0, and SHALL change nothing when run a second time.

#### Scenario: Second run
- **WHEN** the stored totals were set and the function behind the script is called again for the same day
- **THEN** it SHALL report no changed row
