## ADDED Requirements

### Requirement: A dividend and its tax are stored with the symbol of the file

A dividend row SHALL be stored with the symbol in the file's 代號 column, and the withheld-tax row made from the same line with the same symbol. No other cash row of a Firstrade file SHALL get a symbol. The description SHALL NOT be read for a symbol. The fingerprint of every row SHALL be the one it had before symbols were stored.

#### Scenario: New dividend with tax
- **GIVEN** a file with a dividend line for `ZZZT` that states withheld tax, not in the ledger
- **WHEN** it is imported
- **THEN** the `dividend_cash` row and the `fee` row SHALL both be stored with `ZZZT`

#### Scenario: No usable symbol
- **WHEN** a dividend line has a blank 代號, or one that is not a plain symbol
- **THEN** its rows SHALL be written without a symbol and without an error

#### Scenario: Another kind of row
- **WHEN** a deposit line carries a value in 代號
- **THEN** the deposit SHALL be stored without a symbol

### Requirement: A file row names one stored row or none

A cash row of the file that is a duplicate SHALL name a stored row when that row carries its fingerprint. When no stored row does, it SHALL name the stored row whose day, type, amount, currency and description are its own, provided exactly one such row exists and no other line of the file owns it by its stored fingerprint. In every other case it SHALL name none. A stored fingerprint SHALL NOT be changed.

#### Scenario: Stored under an older fingerprint
- **GIVEN** one stored dividend whose five fields are the file row's and whose fingerprint is another
- **WHEN** the file is checked
- **THEN** the file row SHALL name that stored row

#### Scenario: Entered by hand under other words
- **GIVEN** a stored dividend of the same day and amount with another description and no fingerprint
- **WHEN** the file is checked
- **THEN** the file row SHALL be a duplicate and SHALL name no stored row

#### Scenario: Two stored rows alike
- **GIVEN** two stored dividends with the file row's five fields, each under another fingerprint
- **WHEN** the file is checked
- **THEN** the file row SHALL name no stored row

### Requirement: The check counts the symbols an import would fill

`import_check.symbol_fill` SHALL carry three counts of duplicate cash rows for which the file states a symbol, none of them held: `fill`, the named stored row has no symbol; `differ`, the named stored row has another symbol; `not_identified`, no stored row is named. The six outcome counts SHALL stay as they are. A dry run SHALL write nothing.

#### Scenario: Old rows without a symbol
- **GIVEN** the ledger holds a dividend and its tax row from an earlier import, both without a symbol
- **WHEN** the file is posted with `dry_run=true`
- **THEN** `counts.duplicate` SHALL be 2, `symbol_fill` SHALL be fill 2, differ 0, not_identified 0, and no table SHALL have changed

#### Scenario: A duplicate that names no row
- **GIVEN** the ledger holds that dividend entered by hand under other words
- **WHEN** the file is posted with `dry_run=true`
- **THEN** `symbol_fill.not_identified` SHALL count it and `fill` SHALL NOT

### Requirement: An import fills an empty symbol and nothing else

A real import SHALL set the symbol of every row counted in `fill`, in the transaction of its new rows and under the ledger write lock, and SHALL change no other column of those rows. A row that has a symbol SHALL keep it whatever the file states. After the import `import_check.symbol_fill.filled` SHALL say how many symbols were set.

#### Scenario: Fill
- **GIVEN** a stored dividend and tax row without a symbol, and a file that states `ZZZT` for them
- **WHEN** the file is imported with the value of its dry run
- **THEN** both rows SHALL have `ZZZT`, every other column of every cash row SHALL be as before, and `filled` SHALL be 2

#### Scenario: The row has another symbol
- **GIVEN** the stored rows have the symbol `YYYT`
- **WHEN** the file stating `ZZZT` is imported
- **THEN** no table SHALL change and `symbol_fill` SHALL be fill 0, differ 2

#### Scenario: Imported once more
- **WHEN** the same file is imported again
- **THEN** `symbol_fill.fill` SHALL be 0 and no table SHALL change

### Requirement: The confirmation value names the symbols to fill

When a check finds symbols to fill, `import_check.confirmation` SHALL also be bound to each fill's stored row, fingerprint and symbol. When it finds none, the value SHALL be the one the file had before symbols were stored. An import whose fills are not the ones of its dry run SHALL be refused with `409 preview_changed`.

#### Scenario: A row got its symbol in between
- **GIVEN** a value from a dry run that counted one fill, and afterwards a symbol entered on that row
- **WHEN** the file is posted with `dry_run=false` and that value
- **THEN** the answer SHALL be `409` with detail `preview_changed` and neither a new row nor a symbol SHALL have been written

### Requirement: A fill that cannot be made writes nothing

When a row to fill is no longer stored under the fingerprint it had, without a symbol, at the moment of writing, or anything fails after the fill, the import SHALL write none of its new rows and none of its fills.

#### Scenario: Failure after the fill
- **GIVEN** a file with one new trade and one symbol to fill
- **WHEN** the import fails after the fill and before the commit
- **THEN** the ledger SHALL hold neither the trade nor the symbol
