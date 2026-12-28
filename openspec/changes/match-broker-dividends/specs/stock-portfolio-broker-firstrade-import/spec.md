## MODIFIED Requirements

### Requirement: Written tax sets the cash of the stored snapshots again

A real import that writes tax rows SHALL, in the same transaction, set `total_cash_twd` of every stored snapshot row dated on or after the earliest written tax row to the cash of that day as the ledger then has it. It SHALL NOT add or remove a snapshot row and SHALL NOT change another column, `total_dividends` excepted, which the dividend requirement moves. `import_check.snapshot_cash_from` SHALL name that day, and be null when no tax row was written.

#### Scenario: Old dividend
- **GIVEN** snapshot rows of four days and a file that brings the tax of a dividend of the second day
- **WHEN** it is imported
- **THEN** the cash of the second, third and fourth row SHALL be the ledger's cash of those days, the first row SHALL be unchanged, and every column but the cash and the dividend total SHALL be unchanged in every row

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

## ADDED Requirements

### Requirement: Dividend rows move the dividend total of the stored snapshots

A real import that writes a dividend or tax row, or fills a symbol, SHALL read the counted dividends before and after its writes, in its transaction, and add the difference of their running totals to `total_dividends` of every stored snapshot row from the first day that differs. It SHALL NOT add or remove a row or change another column; a row whose stock columns are all 0 keeps its 0. `import_check.snapshot_dividends_from` SHALL name the first changed row's day, or be null.

#### Scenario: The paid row of an estimate
- **GIVEN** an estimate worth 300 TWD on its ex-date, stored snapshot rows around it, and a file with its dividend of 10.00 less 3.00 tax at a rate of 30 on the next day
- **WHEN** the file is imported
- **THEN** the row of the ex-date SHALL be 300 lower, the rows from the next day on SHALL be 90 lower, the row before the ex-date SHALL be unchanged, and `snapshot_dividends_from` SHALL be the ex-date

#### Scenario: A symbol filled
- **GIVEN** the same estimate and a stored dividend row of 10.00 at a rate of 31 on the next day, without a symbol and without tax
- **WHEN** a file that states the row's symbol is imported
- **THEN** the row of the ex-date SHALL be 300 lower, the rows from the next day on SHALL be 10 higher, and `symbol_fill.filled` SHALL be 1

#### Scenario: No dividend row
- **WHEN** an import writes trades and deposits only
- **THEN** no snapshot row SHALL change and `snapshot_dividends_from` SHALL be null

#### Scenario: Refused import
- **WHEN** the import fails after its rows were written
- **THEN** no snapshot row and no ledger row SHALL have changed
