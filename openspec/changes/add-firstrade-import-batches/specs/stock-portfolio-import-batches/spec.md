## ADDED Requirements

### Requirement: A posted Firstrade file becomes a batch with a preview

`POST /api/portfolio/imports/batches` (multipart `file`, write scope) SHALL store the file and a dry-run preview as a batch in state `waiting` and write nothing else. A file that is not a Firstrade export SHALL be refused with `422 not_firstrade`. A broker with an automatic connection SHALL be refused as file imports are today.

#### Scenario: A new file
- **WHEN** a Firstrade export with three rows that are not in the ledger is posted
- **THEN** the answer SHALL be a batch in state `waiting` with `rows_new` 3 and a `preview_digest`
- **AND** the ledger tables and the exchange-rate table SHALL hold the same rows as before

#### Scenario: The same file again
- **GIVEN** a `waiting` batch for a file
- **WHEN** the same bytes are posted again
- **THEN** the answer SHALL be that batch with its preview computed again, and no second batch SHALL exist

#### Scenario: A file that was already confirmed
- **GIVEN** a `confirmed` batch for a file
- **WHEN** the same bytes are posted again
- **THEN** the answer SHALL be the confirmed batch, unchanged

#### Scenario: Another format
- **WHEN** a CSV of another broker is posted
- **THEN** the answer SHALL be `422` with detail `not_firstrade` and no batch SHALL be stored

### Requirement: Preview rows have one outcome each

Every parsed row SHALL have exactly one outcome: `new`, `duplicate`, `held`, `flagged` or `error`. A `flagged` or `error` row SHALL carry a `code` (`reshaped_fill`, `unsupported_row`, `parse_error`). The batch SHALL carry one count per outcome. A `new` row without a stored exchange rate SHALL stay `new` and be marked `fx_pending`.

#### Scenario: Mixed file
- **GIVEN** a file with two unknown trades, one trade already in the ledger and one row of an unsupported category
- **WHEN** it is previewed
- **THEN** the counts SHALL be `rows_new` 2, `rows_duplicate` 1, `rows_flagged` 1
- **AND** the unsupported row SHALL carry code `unsupported_row`

### Requirement: Rows of the two most recent market days are held

With `m` the latest US market day not after the current New York day, the preview SHALL give outcome `held` to every row dated on or after the market day before `m`, and SHALL report `rows_held` and the cutoff day. The cutoff SHALL be fixed at the batch's first preview and reused afterwards.

#### Scenario: A recent row
- **GIVEN** the current New York day is Wednesday 2026-03-11, a market day
- **WHEN** a file with rows dated 2026-03-09, 2026-03-10 and 2026-03-11 is previewed
- **THEN** the rows of 2026-03-10 and 2026-03-11 SHALL be `held` and the row of 2026-03-09 SHALL not be
- **AND** `rows_held` SHALL be 2

#### Scenario: The cutoff does not move
- **GIVEN** a batch first previewed on 2026-03-11
- **WHEN** the same file is posted again on 2026-03-13
- **THEN** the same rows SHALL be `held` and the preview digest SHALL be the same as long as the ledger has not changed

### Requirement: Coverage gap warning

A preview SHALL carry the warning `coverage_gap`, with the previous coverage end and the batch's first day, when the batch's first day is after the previous coverage end and the batch has no `duplicate` row. The previous coverage end SHALL be the latest coverage end of the broker's confirmed batches, or without one the latest ledger day of the broker. The warning SHALL NOT block a confirmation.

#### Scenario: A gap
- **GIVEN** the latest Firstrade ledger day is 2026-02-10 and no batch is confirmed
- **WHEN** a file whose earliest row is dated 2026-02-20 and that has no duplicate row is previewed
- **THEN** the preview SHALL carry `coverage_gap` naming 2026-02-10 and 2026-02-20

#### Scenario: An overlap
- **WHEN** the file has at least one `duplicate` row
- **THEN** the preview SHALL carry no `coverage_gap`

### Requirement: Confirmation is bound to the file and the preview

`POST /api/portfolio/imports/batches/{id}/confirm` SHALL require `file_sha256` and `preview_digest` and the token scope `confirm`. The server SHALL preview the stored file again. A different hash SHALL answer `409 file_mismatch`. A different digest SHALL store the new preview, keep the state `waiting` and answer `409 preview_changed`. Only a `waiting` batch can be confirmed.

#### Scenario: The ledger changed in between
- **GIVEN** a `waiting` batch with `rows_new` 2
- **AND** one of those trades has since been added to the ledger another way
- **WHEN** the batch is confirmed with the old digest
- **THEN** the answer SHALL be `409 preview_changed` with a preview whose `rows_new` is 1
- **AND** nothing SHALL be written

#### Scenario: A count is not enough
- **WHEN** a confirmation carries the right `rows_new` but a wrong `preview_digest`
- **THEN** it SHALL be refused

#### Scenario: Without the scope
- **GIVEN** token auth is on and the caller's label has `read,write`
- **WHEN** it confirms a batch
- **THEN** the answer SHALL be `403`

### Requirement: Confirmation writes all new rows or none

A confirmation SHALL write every `new` row in one database transaction under the ledger write lock, record each written row in `broker_import_batch_item`, and set the state `confirmed`. When any row cannot be written, or an exchange rate is still missing after fetching (`409 fx_missing`), nothing SHALL be written and the state SHALL stay `waiting`. `held`, `flagged`, `error` and `duplicate` rows SHALL NOT be written and SHALL NOT block.

#### Scenario: Flagged rows do not block
- **GIVEN** a batch with 2 `new` rows and 1 `flagged` row
- **WHEN** it is confirmed
- **THEN** 2 ledger rows SHALL be written and the flagged row SHALL still be listed on the batch

#### Scenario: One row fails
- **GIVEN** a batch with 3 `new` rows of which the third cannot be written
- **WHEN** it is confirmed
- **THEN** the ledger SHALL hold none of the three

### Requirement: Follow-up hints instead of an automatic recalculation

A confirmation SHALL NOT start the post-import chain, a price fetch or a snapshot run. Its answer SHALL carry `follow_up.recalc_from`, the earliest day of a written row (trade or cash row) or null when nothing was written, and `follow_up.closes_missing`, the symbol and day pairs without a stored close among the market days on which the ledger holds a written symbol, from its first written trade day to the last finished session.

#### Scenario: Trades written
- **WHEN** a batch whose earliest written row is dated 2026-03-02 is confirmed
- **THEN** `follow_up.recalc_from` SHALL be `2026-03-02`
- **AND** the chain status endpoint SHALL show no new run

#### Scenario: A position sold inside the batch
- **GIVEN** a batch that buys a symbol on 2026-03-03 and sells all of it on 2026-03-05
- **WHEN** it is confirmed and no close is stored
- **THEN** `follow_up.closes_missing` SHALL name that symbol for 2026-03-03 and 2026-03-04 only

### Requirement: Reject and read

`POST /api/portfolio/imports/batches/{id}/reject` (write scope) SHALL set a `waiting` batch to `rejected`. `GET /api/portfolio/imports/batches` SHALL list batches, filterable by state, without file bytes. `GET /api/portfolio/imports/batches/{id}` SHALL return the preview rows. `GET /api/portfolio/imports/batches/summary` SHALL return the number of waiting batches and the sums of their `rows_new`, `rows_flagged`, `rows_error` and `rows_held`.

#### Scenario: Summary
- **GIVEN** two waiting batches with `rows_new` 2 and 3
- **WHEN** the summary is read
- **THEN** it SHALL report 2 waiting batches and `rows_new` 5

### Requirement: Undo by command

`python -m app.cli.import_batches undo <id>` SHALL print the number of rows it would remove and a confirmation value, and with `--confirm <value>` SHALL remove the rows of a `confirmed` batch in one transaction and set the state `undone`. No HTTP route SHALL undo a batch.

#### Scenario: Untouched batch
- **GIVEN** a confirmed batch that wrote 2 rows
- **WHEN** undo runs with the printed confirmation value
- **THEN** both rows SHALL be gone and the state SHALL be `undone`

#### Scenario: A wrong value
- **WHEN** undo runs with a value other than the printed one
- **THEN** it SHALL refuse and remove nothing

### Requirement: Undo is refused when the batch's rows are not as written

An undo SHALL refuse and remove nothing when a row of the batch is missing or differs from its recorded digest, when the recorded items are not exactly the rows the confirmed preview lists as `new`, or when the remaining ledger would be refused by the ledger write guard.

#### Scenario: A row was edited
- **GIVEN** one of the batch's rows was changed after the confirmation
- **WHEN** undo runs
- **THEN** it SHALL refuse and remove nothing

#### Scenario: The record lost an item
- **GIVEN** a confirmed batch that wrote 2 rows and whose record holds only 1 item
- **WHEN** undo runs
- **THEN** it SHALL refuse and remove nothing

### Requirement: The file is removed after the retention period

A daily job SHALL clear the stored file bytes of every batch confirmed, rejected or undone more than `IMPORT_BATCH_FILE_RETENTION_DAYS` days ago (default 30). The batch row, its counts and its items SHALL stay. A `waiting` batch SHALL keep its file.

#### Scenario: After 30 days
- **GIVEN** a batch confirmed 31 days ago
- **WHEN** the job runs
- **THEN** the batch SHALL have no file bytes and SHALL still be listed as `confirmed`

### Requirement: Log lines carry counts only

Creating, confirming, rejecting and undoing a batch SHALL each write one log line with the batch id, the state and counts. No log line SHALL carry a symbol, an amount, a quantity or a file name. A database error SHALL be logged by its kind, never by its text, on the rate fetch of a confirmation too.

#### Scenario: Confirmation line
- **WHEN** a batch is confirmed
- **THEN** the log line SHALL name the batch id and the number of written rows and nothing about their content
