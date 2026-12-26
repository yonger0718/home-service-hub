## ADDED Requirements

### Requirement: A dry run writes nothing

`POST /api/portfolio/imports/csv` with `dry_run=true` SHALL NOT insert, update or delete a row in any table, the exchange-rate table included, and SHALL NOT call an exchange-rate source. A row whose rate is not stored SHALL be reported as it would be imported, marked `fx_pending`.

#### Scenario: Missing rate in a dry run
- **GIVEN** no exchange rate is stored for a row's day or the seven days before it
- **WHEN** the file is posted with `dry_run=true`
- **THEN** the exchange-rate table SHALL hold the same rows as before and no rate source SHALL have been called
- **AND** the row SHALL be reported with status `new` and `fx_pending` true

### Requirement: Row errors carry a code

Every entry of `errors` in the answer for a Firstrade file SHALL carry a `code`: `reshaped_fill`, `unsupported_row`, `fx_missing` or `parse_error`. The message text SHALL stay.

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

A trade row of a Firstrade file that the ledger's own checks refuse (a quantity that is zero as stored, a negative price, a blank symbol) SHALL have the outcome `error`, not `new`. Its entry in `errors` SHALL carry the code `parse_error` and a reason that names nothing of the row. Like every `error` row it SHALL NOT be written and SHALL NOT stop the new rows.

#### Scenario: Zero quantity
- **GIVEN** a file with 3 rows the ledger lacks and 1 trade row whose quantity is zero, none of them recent
- **WHEN** it is posted with `dry_run=true`
- **THEN** `counts` SHALL be new 3 and error 1, and `errors` SHALL name that row with code `parse_error`
- **AND** an import with the value of that dry run SHALL write the 3 rows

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
