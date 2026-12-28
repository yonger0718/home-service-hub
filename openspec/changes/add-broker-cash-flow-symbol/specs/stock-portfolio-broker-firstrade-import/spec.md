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

A duplicate cash row of the file SHALL name the stored row that carries its fingerprint, and only when that row has the file row's day, type, amount, currency and description as the file states it. Otherwise it SHALL name none: a stored row under another fingerprint or under none SHALL NOT be named, whatever its fields are. A stored fingerprint SHALL NOT be changed.

#### Scenario: Stored under another fingerprint or under none
- **GIVEN** one stored dividend whose five fields are the file row's, under another fingerprint or without one
- **WHEN** the file is checked or imported
- **THEN** the file row SHALL be a duplicate, SHALL name no stored row, and the stored row SHALL keep its empty symbol

#### Scenario: Entered by hand under other words
- **GIVEN** a stored dividend of the same day and amount with another description and no fingerprint
- **WHEN** the file is checked
- **THEN** the file row SHALL be a duplicate and SHALL name no stored row

#### Scenario: The fingerprint is carried by a row with other fields
- **GIVEN** a stored row described `X #2` under the fingerprint the second of two file lines `X` gets, or a stored row whose description, amount or day was changed after its import
- **WHEN** the file is checked
- **THEN** the file row with that fingerprint SHALL name no stored row

#### Scenario: A row moved onto another line's fields
- **GIVEN** file lines of one amount and description dated the 3rd stating `AAAT` and the 4th stating `BBBT`, neither held, and one stored row under the fingerprint of the line of the 3rd whose day was changed to the 4th
- **WHEN** the file is checked or imported, with the lines in either order
- **THEN** `symbol_fill` SHALL be fill 0, not_identified 2, and no table SHALL change

### Requirement: Rows alike are not told apart by their order

The order of equal lines in an export SHALL NOT decide which stored row gets which symbol. When two or more rows of the file that are not held share the five fields and do not all state the same symbol, a missing symbol included, none of them SHALL name a stored row.

#### Scenario: Two like lines for two securities
- **GIVEN** two stored dividends of one day and amount under the fingerprints of two equal file lines, which state `AAAT` and `BBBT`
- **WHEN** the file is checked
- **THEN** `symbol_fill` SHALL be fill 0, not_identified 2

#### Scenario: Two like lines of one security
- **GIVEN** those stored rows, and both file lines stating `ZZZT`
- **WHEN** the file is imported
- **THEN** both stored rows SHALL have `ZZZT`

### Requirement: A stored row is named by one line of the file at most

A stored row SHALL be filled at most once, and only when exactly one cash row of the file that is not held has its fingerprint. When several have it, because their amounts differ only past the four decimals the ledger keeps, none of them SHALL name the row, whether or not they state one symbol; each that states a symbol SHALL count in `not_identified`. This rule and the rule for rows alike SHALL use the values the ledger would store, not the file's text. No fingerprint SHALL change.

#### Scenario: Two lines for one stored row
- **GIVEN** one stored dividend of 10.0000 without a symbol, and a file with two dividend lines of that day and description, 10.00001 and 10.00002, both stating `AAAT`
- **WHEN** the file is posted with `dry_run=true`, and then imported with that value
- **THEN** `symbol_fill` SHALL be fill 0, not_identified 2, the import SHALL succeed with `filled` 0, and the stored row SHALL keep its empty symbol

#### Scenario: Three lines, or two symbols
- **GIVEN** that stored row, and three such lines, or two such lines stating `AAAT` and `BBBT`
- **WHEN** the file is checked
- **THEN** `fill` SHALL be 0 and every such line SHALL count in `not_identified`

#### Scenario: A row of its own beside a shared one
- **GIVEN** two stored dividends of one day, amount and description, and a file with two lines of exactly that amount and a third that differs past the fourth decimal
- **WHEN** the file is imported
- **THEN** the row of the second line SHALL get the symbol, and the row the first and third lines share SHALL NOT

### Requirement: The check counts the symbols an import would fill

`import_check.symbol_fill` SHALL carry three counts of duplicate cash rows for which the file states a symbol, none of them held: `fill`, the named stored row has no symbol; `differ`, the named stored row has another symbol; `not_identified`, no stored row is named and the row is left as it is. The six outcome counts SHALL stay as they are. A dry run SHALL write nothing.

#### Scenario: Old rows without a symbol
- **GIVEN** the ledger holds a dividend and its tax row from an earlier import, both without a symbol
- **WHEN** the file is posted with `dry_run=true`
- **THEN** `counts.duplicate` SHALL be 2, `symbol_fill` SHALL be fill 2, differ 0, not_identified 0, and no table SHALL have changed

#### Scenario: A duplicate that names no row
- **GIVEN** the ledger holds that dividend entered by hand under other words
- **WHEN** the file is posted with `dry_run=true`
- **THEN** `symbol_fill.not_identified` SHALL count it and `fill` SHALL NOT

### Requirement: An import fills an empty symbol and nothing else

A real import SHALL set the symbol of every row counted in `fill`, each a different stored row, in the transaction of its new rows and under the ledger write lock, and SHALL change no other column of those rows. A row that has a symbol SHALL keep it whatever the file states. After the import `import_check.symbol_fill.filled` SHALL say how many symbols were set.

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

When a check finds symbols to fill, `import_check.confirmation` SHALL also be bound, for each fill, to the stored row as it was read (id, fingerprint, day, type, amount, currency, description, symbol), to the file row's fingerprint and to the symbol. When it finds none, the value SHALL be the one the file had before symbols were stored. An import whose fills are not the ones of its dry run SHALL be refused with `409 preview_changed`.

#### Scenario: A row got its symbol in between
- **GIVEN** a value from a dry run that counted one fill, and afterwards a symbol entered on that row
- **WHEN** the file is posted with `dry_run=false` and that value
- **THEN** the answer SHALL be `409` with detail `preview_changed` and neither a new row nor a symbol SHALL have been written

#### Scenario: The stored row was changed in between
- **GIVEN** a value from a dry run of a file with one new row and one fill, and afterwards the stored row's fingerprint changed with its fields kept, or its description, amount or day changed with its fingerprint kept
- **WHEN** the file is posted with `dry_run=false` and that value
- **THEN** the answer SHALL be `409` with detail `preview_changed` and neither the new row nor a symbol SHALL have been written

### Requirement: Stored values are bound as read

The values of a stored row that the confirmation value and the fill statement carry SHALL be the values the database gave, unchanged: letter case SHALL count, nothing SHALL be trimmed, and an absent value SHALL differ from an empty one and SHALL compare equal to an absent one. Upper-casing a currency and taking an empty description for none SHALL serve only to decide whether a stored row has a line's five fields.

#### Scenario: The currency changed case in between
- **GIVEN** a value from a dry run of a file with one new row and one fill, and afterwards the stored row's currency changed from `USD` to `usd`
- **WHEN** the file is posted with `dry_run=false` and that value
- **THEN** the answer SHALL be `409` with detail `preview_changed` and neither the new row nor a symbol SHALL have been written

#### Scenario: Nothing became an empty text, or the reverse
- **GIVEN** such a value, and afterwards the stored row's description or symbol changed between absent and empty
- **WHEN** the file is posted with `dry_run=false` and that value
- **THEN** the answer SHALL be `409` with detail `preview_changed` and nothing SHALL have been written

### Requirement: A fill that cannot be made writes nothing

The statement that sets a symbol SHALL change a row only when it still has the id, fingerprint, day, type, amount, currency, description and symbol value the check read, each as read. When it changes no row, or anything fails after the fill, the import SHALL be refused or fail and SHALL write none of its new rows and none of its fills.

#### Scenario: The row is not as the check read it
- **GIVEN** a file with one new trade and one symbol to fill
- **WHEN** the stored row's description differs from what the check read at the moment of writing
- **THEN** the answer SHALL be `409` with detail `preview_changed` and the ledger SHALL hold neither the trade nor the symbol

#### Scenario: Failure after the fill
- **GIVEN** a file with one new trade and one symbol to fill
- **WHEN** the import fails after the fill and before the commit
- **THEN** the ledger SHALL hold neither the trade nor the symbol
