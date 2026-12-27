# stock-portfolio-broker-firstrade-import Specification

## Purpose
TBD - created by archiving change add-foreign-broker-csv-import. Update Purpose after archive.

## Requirements

### Requirement: Firstrade CSV importer parses equity and cash rows

The service SHALL accept Firstrade-format CSV uploads at `POST /api/portfolio/imports/csv` and parse the Chinese-headed columns `日期, 交易類別, 數量, 說明, 代號, 賬戶類別, 價格, 金額` into equity transactions and cash flows. Rows with `交易類別 in {買進, 賣出}` SHALL be written as `transactions` rows with `broker='FIRSTRADE'`, `market='US'`, `currency='USD'`. Rows with `交易類別='存款'` SHALL be written as `broker_cash_flows` rows with `type='deposit'`. Rows with `交易類別='利息收入'` SHALL be written as `broker_cash_flows` rows with `type='interest'`. The `賬戶類別` field SHALL be dropped from the parsed output.

#### Scenario: Buy row imports as transaction with FIRSTRADE broker
- **WHEN** the uploaded CSV contains `"2026/7/23","買進","10","Energy Fuels Inc","UUUU","融資","14.20","-142.00"`
- **THEN** the importer SHALL create one `transactions` row with `broker='FIRSTRADE'`, `market='US'`, `currency='USD'`, `symbol='UUUU'`, `quantity=10`, `price=14.20`, `type='BUY'`, `trade_date=2026-07-23`, and `fee=0`

#### Scenario: Sell row imports as SELL transaction
- **WHEN** the uploaded CSV contains `"2026/7/21","賣出","-23","...","UUUU","融資","16.95","389.83"`
- **THEN** the importer SHALL create one `transactions` row with `broker='FIRSTRADE'`, `type='SELL'`, `quantity=23`, `price=16.95`

#### Scenario: Deposit row imports as cash flow
- **WHEN** the uploaded CSV contains `"2026/7/23","存款","0","Wire Funds Received ...","","融資","0.00","1,800.00"`
- **THEN** the importer SHALL create one `broker_cash_flows` row with `broker='FIRSTRADE'`, `type='deposit'`, `amount=1800.00`, `currency='USD'`, `date=2026-07-23`

#### Scenario: Interest income imports as cash flow
- **WHEN** the uploaded CSV contains `"2026/5/22","利息收入","0","INTEREST ON CREDIT BALANCE AT 0.100% 04/21 THRU 05/20","","融資","0.00","0.03"`
- **THEN** the importer SHALL create one `broker_cash_flows` row with `broker='FIRSTRADE'`, `type='interest'`, `amount=0.03`, `currency='USD'`

#### Scenario: Margin marker is dropped
- **WHEN** any FT row carries `賬戶類別='融資'`
- **THEN** the parsed output SHALL NOT include any `margin` or `account_class` field on the resulting transaction or cash-flow row

### Requirement: Firstrade importer resolves FX rate from fx_rates table

For every transaction parsed from Firstrade CSV, the importer SHALL look up `fx_rates.rate_to_twd` for `currency='USD'` at `trade_date` and store the result in `transactions.fx_rate_to_twd`. If no `fx_rates` row exists for that date the importer SHALL reject the row with an explicit error containing the row index and the missing-FX reason.

#### Scenario: FX rate populated from fx_rates table
- **GIVEN** an `fx_rates` row `(currency='USD', date=2026-07-23, rate_to_twd=31.42)`
- **WHEN** a Firstrade BUY row dated `2026-07-23` is imported
- **THEN** the resulting `transactions` row SHALL have `fx_rate_to_twd=31.42`

#### Scenario: Missing FX rate rejects row with index
- **GIVEN** no `fx_rates` row exists for `(currency='USD', date=2026-07-23)`
- **WHEN** a Firstrade BUY row dated `2026-07-23` is imported
- **THEN** the importer SHALL return a row-indexed error `{"row_index": N, "reason": "missing FX rate for 2026-07-23 USD"}` and SHALL NOT write that row
- **AND** other valid rows in the same upload SHALL still be written

### Requirement: A dry run writes nothing

`POST /api/portfolio/imports/csv` with `dry_run=true` SHALL NOT insert, update or delete a row in any table, the exchange-rate table included, and SHALL NOT call an exchange-rate source. A row whose rate is not stored SHALL be reported as it would be imported, marked `fx_pending`.

#### Scenario: Missing rate in a dry run
- **GIVEN** no exchange rate is stored for a row's day or the seven days before it
- **WHEN** the file is posted with `dry_run=true`
- **THEN** the exchange-rate table SHALL hold the same rows as before and no rate source SHALL have been called
- **AND** the row SHALL be reported with status `new` and `fx_pending` true

### Requirement: Row errors carry a code

Every entry of `errors` in the answer for a Firstrade file SHALL carry a `code`: `reshaped_fill`, `tax_unreadable`, `tax_conflict`, `unsupported_row`, `tax_refund`, `fx_missing` or `parse_error`. The message text SHALL stay.

#### Scenario: Unsupported category
- **WHEN** a file holds a row of a category the importer does not handle
- **THEN** its error entry SHALL carry code `unsupported_row`

### Requirement: Every row of a Firstrade file has one outcome

The answer for a Firstrade file SHALL carry `import_check` with `counts` for the outcomes `new`, `duplicate`, `held`, `flagged`, `unsupported` and `error`, whose sum is the number of rows the importer reads (transfers between the cash and margin side of the account, which net to zero, are left out as before), and with `coverage_start` and `coverage_end`, the first and last day among the rows that are not held. Rows in `rows` SHALL carry their outcome as `status`.

#### Scenario: Mixed file
- **GIVEN** a file with 3 rows the ledger lacks, 2 it has, 1 reshaped fill and 1 row of an unknown category, none of them recent
- **WHEN** it is posted with `dry_run=true`
- **THEN** `counts` SHALL be new 3, duplicate 2, held 0, flagged 1, unsupported 1, error 0

### Requirement: A trade the ledger cannot hold is an error

A trade row of a Firstrade file, dated before the hold day, that the ledger's own checks refuse (a quantity that is zero as stored, a price that is negative as stored, a blank symbol) SHALL have the outcome `error`, not `new`. Its entry in `errors` SHALL carry the code `parse_error` and a reason that names nothing of the row. Like every `error` row it SHALL NOT be written and SHALL NOT stop the new rows.

#### Scenario: Zero quantity
- **GIVEN** a file with 3 rows the ledger lacks and 1 trade row whose quantity is zero, none of them recent
- **WHEN** it is posted with `dry_run=true`
- **THEN** `counts` SHALL be new 3 and error 1, and `errors` SHALL name that row with code `parse_error`
- **AND** an import with the value of that dry run SHALL write the 3 rows

### Requirement: The tax withheld from a dividend is a row of its own

When the description of a dividend row states `NON-RES TAX WITHHELD $x` with x above zero and below the dividend, the file line SHALL give two rows: the dividend as before, with the fingerprint it always had, and a cash row of type `fee` with the amount −x, the same day, currency and rate, and the note `TAX WITHHELD ON: ` followed by that description. The tax row SHALL have its own fingerprint and outcome, SHALL be counted in `counts`, and SHALL be marked `withholding` in `rows`.

#### Scenario: New dividend
- **GIVEN** a file with one dividend of 10.00 whose description states 3.00 withheld, not recent and not in the ledger
- **WHEN** it is imported
- **THEN** the ledger SHALL hold a `dividend_cash` row of 10.00 and a `fee` row of −3.00 of the same day

#### Scenario: The ledger has the dividend and not its tax
- **GIVEN** the ledger holds that dividend from an earlier import and no tax row
- **WHEN** the same file is posted with `dry_run=true`
- **THEN** `counts` SHALL be new 1 and duplicate 1
- **AND** an import with that value SHALL write the tax row only

#### Scenario: Nothing withheld
- **WHEN** a dividend's description states no withheld tax, or states an amount of zero
- **THEN** the line SHALL give the dividend row only

### Requirement: No file imported again withholds twice

Importing a Firstrade file, or any file whose days overlap it, any number of times SHALL leave one tax row per dividend. Two dividends of one day with the same amount and description SHALL be two payments: each SHALL be written, each with its tax row.

#### Scenario: Overlapping files
- **GIVEN** file A with dividends of day 1 and day 2 and file B with dividends of day 2 and day 3, each with withheld tax
- **WHEN** A, B, A and B are imported
- **THEN** the ledger SHALL hold three dividend rows and three tax rows

#### Scenario: Two like dividends
- **GIVEN** a file with two dividend lines of one day, alike in amount and description
- **WHEN** it is imported twice
- **THEN** the ledger SHALL hold two dividend rows and two tax rows

#### Scenario: Different dividends, the same tax
- **GIVEN** a file with two dividend lines of one day of 10.00 and 11.00 whose descriptions are alike and state 1.00 withheld
- **WHEN** it is imported twice
- **THEN** the ledger SHALL hold two dividend rows and two tax rows

#### Scenario: A description that ends like a place
- **GIVEN** a file with three dividend lines of one day stating 1.00 withheld, two with the same description and one whose description is that text followed by ` #2`
- **WHEN** it is imported, and imported again with the lines in another order
- **THEN** the ledger SHALL hold three dividend rows and three tax rows

### Requirement: A stored fee no import wrote as the tax is asked about

When the ledger holds a Firstrade fee of the day and amount of a tax row, whose note does not begin with `TAX WITHHELD ON: `, and the tax row is not in the ledger by its fingerprint, the tax row SHALL have the outcome `flagged` with code `tax_conflict` and SHALL NOT be written. Its dividend SHALL keep its own outcome. A stored fee whose note begins with `TAX WITHHELD ON: ` SHALL count as that tax.

#### Scenario: A fee entered by hand
- **GIVEN** the ledger holds a Firstrade fee of −3.00 on a day, entered by hand
- **WHEN** a file with a dividend of that day stating 3.00 withheld, which the ledger lacks, is imported
- **THEN** the dividend SHALL be written, the tax row SHALL be `flagged` with code `tax_conflict`, and the ledger SHALL hold one fee of that day

### Requirement: Withheld tax that cannot be used flags the line

A dividend line SHALL have the outcome `flagged` with code `tax_unreadable`, and neither the dividend nor a tax row SHALL be written, when its description holds a dollar sign or one of `WITHHELD`, `WITHHOLD`, `W/H`, `NON-RES`, `NRA`, `DEDUCT` outside the one statement `NON-RES TAX WITHHELD $x`, or when x, the whole of what follows the dollar sign up to the next blank, is not a plain number, is above zero and nothing as stored, or is not below the dividend.

#### Scenario: No amount
- **WHEN** a dividend's description ends with `NON-RES TAX WITHHELD` and no amount
- **THEN** `counts.flagged` SHALL count the line once and the ledger SHALL hold nothing of it after an import

#### Scenario: An amount that is no plain number
- **WHEN** a dividend's description states `NON-RES TAX WITHHELD $1,2`
- **THEN** the line SHALL be `flagged` with code `tax_unreadable`, not read as 12

#### Scenario: Another wording
- **WHEN** a dividend's description states `TAX DEDUCTED $3.00` or `FED W/H $3.00`
- **THEN** the line SHALL be `flagged` with code `tax_unreadable`

### Requirement: Tax given back is not booked

A cash row whose description holds one of `TAX`, `TAXES`, `WITHHELD`, `WITHHOLD`, `W/H`, `NON-RES`, `NRA`, `IRS`, `1042`, `FATCA` SHALL have the outcome `unsupported` with code `tax_refund` and SHALL NOT be written when it is not in the dividend category, when it holds a word beginning with `REFUND`, `REVERS`, `RECLAIM`, `ADJ`, `CORRECT`, `REBATE`, `RETURN` or `REIMBURS`, or when it does not hold `DIV`, `DIVIDEND` or `DIVIDENDS`.

#### Scenario: Refund
- **WHEN** a file holds a cash row described as a refund of non-resident tax
- **THEN** its error entry SHALL carry code `tax_refund` and the ledger SHALL hold nothing of it after an import

#### Scenario: Correction in the deposit category
- **WHEN** a file holds a deposit row described as `NON-RES TAX WITHHELD CORRECTION` or `FED W/H REFUND`
- **THEN** it SHALL be `unsupported` with code `tax_refund`, not booked as a deposit

#### Scenario: A fund named for tax
- **WHEN** a dividend's description holds `TAX EXEMPT` in the fund's name, `CASH DIV`, and no statement of withheld tax
- **THEN** the line SHALL give the dividend row only

### Requirement: The check says how many rows are withheld tax

`import_check.withholding` SHALL carry `rows`, the number of tax rows of the file in any outcome, `new`, the number an import would write, `new_amount`, their total as a positive amount with two decimals, and `currency`.

#### Scenario: One line, two rows
- **GIVEN** a file of 4 lines the ledger lacks, 2 of them dividends with 3.00 and 6.00 withheld, none recent
- **WHEN** it is posted with `dry_run=true`
- **THEN** `counts.new` SHALL be 6 and `withholding` SHALL be rows 2, new 2, new_amount `9.00`

### Requirement: A dry run says until when its value holds

The `import_check` of a dry run SHALL carry `valid_until`: the start, in New York, of the next market day, as a UTC time, or null when that day is outside the market calendar. The answer of a real import SHALL NOT carry it.

#### Scenario: Friday
- **WHEN** a dry run is made on a Friday that is a market day
- **THEN** `valid_until` SHALL be 00:00 New York time of the Monday after it, when that Monday is a market day

### Requirement: Written tax sets the cash of the stored snapshots again

A real import that writes tax rows SHALL, in the same transaction, set `total_cash_twd` of every stored snapshot row dated on or after the earliest written tax row to the cash of that day as the ledger then has it. It SHALL NOT add or remove a snapshot row and SHALL NOT change another column. `import_check.snapshot_cash_from` SHALL name that day, and be null when no tax row was written.

#### Scenario: Old dividend
- **GIVEN** snapshot rows of four days and a file that brings the tax of a dividend of the second day
- **WHEN** it is imported
- **THEN** the cash of the second, third and fourth row SHALL be the ledger's cash of those days, the first row SHALL be unchanged, and every other column of every row SHALL be unchanged

#### Scenario: Refused import
- **WHEN** an import with tax rows is refused or fails
- **THEN** no snapshot row SHALL have changed

#### Scenario: No tax row
- **WHEN** an import writes no tax row
- **THEN** no snapshot row SHALL be changed by this requirement

#### Scenario: A day without a rate
- **GIVEN** a snapshot row of a day for which a currency of the cash has no stored rate
- **WHEN** an import writes a tax row of that day
- **THEN** that snapshot row SHALL keep its cash

### Requirement: Rows of the two most recent market days are held

A row dated on or after the market day before the latest market day not after today (New York calendar) SHALL have the outcome `held`, SHALL NOT be written by a real import, and SHALL NOT appear in `errors`. `import_check.held_from` SHALL name that day.

#### Scenario: Recent fill
- **GIVEN** today is a market day and a file holds a fill of the market day before it
- **WHEN** the file is imported
- **THEN** that row SHALL be counted as `held` and the ledger SHALL NOT hold it

#### Scenario: A recent row that would be an error
- **GIVEN** a row of an unknown category dated today
- **WHEN** the file is posted with `dry_run=true`
- **THEN** the row SHALL be counted as `held` and `errors` SHALL NOT name it

### Requirement: A gap to what was imported before is warned

When the first day of a Firstrade file that is not held lies after the broker's latest day in the ledger (so no row of the file overlaps what the ledger has), `import_check.warnings` SHALL hold an entry with code `coverage_gap`, `previous_end` and `first_day`.

#### Scenario: Export that starts too late
- **GIVEN** the ledger's latest Firstrade day is 2026-03-06 and a file's first row is dated 2026-03-16
- **WHEN** it is posted with `dry_run=true`
- **THEN** the warning SHALL name 2026-03-06 and 2026-03-16

#### Scenario: Overlapping export
- **GIVEN** a file whose first rows are already in the ledger
- **THEN** `warnings` SHALL be empty

### Requirement: A dry run returns a confirmation value

`import_check.confirmation` SHALL be a value bound to the file's SHA-256, the hold day and every row's number, outcome, kind, fingerprint and error code. The same file against an unchanged ledger on the same hold day SHALL give the same value; a different file, or a ledger change that alters any row's outcome, SHALL give another.

#### Scenario: Ledger changed
- **GIVEN** a dry run returned a value
- **WHEN** one of the file's new rows is entered in the ledger and the dry run is repeated
- **THEN** the value SHALL differ

### Requirement: A real import of a Firstrade file needs the value of its dry run

`POST /api/portfolio/imports/csv` with `dry_run=false` for a Firstrade file SHALL be refused with `409 confirmation_required` without the form field `confirmation`, and with `409 preview_changed` when the value computed under the ledger write lock differs from it. A refusal SHALL write no ledger row and SHALL NOT return a usable value.

#### Scenario: No value
- **WHEN** a Firstrade file is posted with `dry_run=false` and no `confirmation`
- **THEN** the answer SHALL be `409` with detail `confirmation_required` and the ledger SHALL be unchanged

#### Scenario: Ledger changed after the dry run
- **GIVEN** a value from a dry run, and afterwards one of the file's new rows entered in the ledger
- **WHEN** the file is posted with `dry_run=false` and that value
- **THEN** the answer SHALL be `409` with detail `preview_changed` and no row of the file SHALL have been written

#### Scenario: Another file
- **WHEN** a file is posted with the value of a different file's dry run
- **THEN** the answer SHALL be `409` with detail `preview_changed`

### Requirement: A real import of a Firstrade file writes all new rows or none

The new rows SHALL be written in one database transaction. When a row cannot be written, or a new row has no exchange rate after the fetch, nothing of the file SHALL be written and the answer SHALL be `409` with detail `write_failed` or `fx_missing`. The `write_failed` message SHALL name the row number and no other content of the row. Flagged, unsupported, error and held rows SHALL NOT stop the new rows.

#### Scenario: Failure in the middle
- **GIVEN** a file with 5 new rows whose third row the database refuses
- **WHEN** it is posted with `dry_run=false` and the right value
- **THEN** the answer SHALL be `409` with detail `write_failed` naming row 3 and the ledger SHALL hold none of the 5 rows

#### Scenario: Two imports of the same file at once
- **WHEN** the same file is posted twice at the same moment with the right value
- **THEN** its new rows SHALL be in the ledger once and the second answer SHALL be `409` with detail `preview_changed`

#### Scenario: Flagged rows do not stop the others
- **GIVEN** a file with 2 new rows and 1 flagged row
- **WHEN** it is imported with the right value
- **THEN** the 2 new rows SHALL be written and the flagged row SHALL NOT

### Requirement: Files of other formats are imported as before

A file that is not recognised as Firstrade SHALL be imported as before this change: no `import_check`, no confirmation value asked, no held rows.

#### Scenario: Another broker's file
- **WHEN** a file of another broker is posted with `dry_run=false` and no `confirmation`
- **THEN** it SHALL be imported as before
