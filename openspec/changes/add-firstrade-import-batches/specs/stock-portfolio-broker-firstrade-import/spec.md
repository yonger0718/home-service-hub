## ADDED Requirements

### Requirement: A dry run writes nothing

`POST /api/portfolio/imports/csv` with `dry_run=true` SHALL NOT insert, update or delete a row in any table, the exchange-rate table included, and SHALL NOT call an exchange-rate source. A row whose rate is not stored SHALL be reported as it would be imported, marked `fx_pending`.

#### Scenario: Missing rate in a dry run
- **GIVEN** no exchange rate is stored for a row's day or the seven days before it
- **WHEN** the file is posted with `dry_run=true`
- **THEN** the exchange-rate table SHALL hold the same rows as before and no rate source SHALL have been called
- **AND** the row SHALL be reported with status `new` and `fx_pending` true

### Requirement: Row errors carry a code

Every entry of `errors` in the answer of `POST /api/portfolio/imports/csv` for a Firstrade file SHALL carry a `code`: `reshaped_fill`, `unsupported_row`, `fx_missing` or `parse_error`. The message text SHALL stay.

#### Scenario: Reshaped fill
- **WHEN** a file holds a fill the ledger has in another shape
- **THEN** its error entry SHALL carry code `reshaped_fill`

#### Scenario: Unsupported category
- **WHEN** a file holds a row of a category the importer does not handle
- **THEN** its error entry SHALL carry code `unsupported_row`
