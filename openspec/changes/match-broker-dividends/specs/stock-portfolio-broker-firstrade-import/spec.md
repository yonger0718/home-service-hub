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

### Requirement: An import moves the dividend total of the stored snapshots

A real import that writes any row or fills a symbol SHALL read the counted dividends before its first write and after its last, under the ledger lock, and move `total_dividends` of the stored snapshot rows from the first day whose figure differs, in its transaction. A trade counts too: it changes who held a symbol. No row SHALL be added or removed and no other column changed; a row with every stock column 0 keeps its 0. `import_check.snapshot_dividends_from` SHALL name the first changed day.

#### Scenario: The paid row of an estimate
- **GIVEN** an estimate worth 300 TWD on its ex-date, stored snapshot rows around it, and a file with its dividend of 10.00 less 3.00 tax at a rate of 30 on the next day
- **WHEN** the file is imported
- **THEN** the row of the ex-date SHALL be 300 lower, the rows from the next day on SHALL be 90 lower, the row before the ex-date SHALL be unchanged, and `snapshot_dividends_from` SHALL be the ex-date

#### Scenario: A symbol filled
- **GIVEN** the same estimate and a stored dividend row of 10.00 at a rate of 31 on the next day, without a symbol and without tax
- **WHEN** a file that states the row's symbol is imported
- **THEN** the row of the ex-date SHALL be 300 lower, the rows from the next day on SHALL be 10 higher, and `symbol_fill.filled` SHALL be 1

#### Scenario: Trades alone
- **GIVEN** an estimate of 10.00 the ledger places wholly at IB, a stored Firstrade dividend row of 5.00 less 1.50 tax, and stored snapshot rows that hold a replay's figures
- **WHEN** a file with nothing but a Firstrade purchase dated before the ex-date is imported
- **THEN** the rows from the ex-date on SHALL be 150 TWD lower, each SHALL be the figure a replay writes, and `snapshot_dividends_from` SHALL be the ex-date

#### Scenario: Nothing counted changes
- **WHEN** an import writes rows that change no counted dividend
- **THEN** no `total_dividends` SHALL change and `snapshot_dividends_from` SHALL be null

#### Scenario: Failure after the totals moved
- **WHEN** the import fails after the stored totals were moved in its transaction
- **THEN** no snapshot row and no ledger row SHALL have changed

#### Scenario: Two imports at the same moment
- **GIVEN** two files, each with the broker's row of another estimated dividend, imported at the same moment on Postgres
- **WHEN** the second has waited for the first
- **THEN** both SHALL be written and every stored total SHALL be the figure a replay writes; with one file imported twice, the second SHALL be refused and the totals SHALL have moved once

### Requirement: A moved total stays the figure a replay writes

The move SHALL be made at the four decimals of the column, where the daily snapshot and the replay round. From the first day the change reaches, a stored row holding the figure of before SHALL hold the figure of after, the one a replay of that day writes; so SHALL a row holding the figure of before in cents, as the daily snapshot stored it until this change, also on a day whose own figure does not change. Any other row SHALL move by the difference of the two figures, keeping what else it held.

#### Scenario: A payment moved a day later
- **GIVEN** a dividend of 1.00 at a rate of 30.1234, one stored row holding 30.1234 and one holding 30.12
- **WHEN** the dividend moves to a later day than both rows
- **THEN** both rows SHALL hold 0, not a fraction of a cent

#### Scenario: Many rows, many changes
- **GIVEN** 150 stored rows, a third holding a replay's figure, a third that figure in cents and a third off by 5, and flows at rates with four decimals
- **WHEN** 25 changes of the flows are applied one after another
- **THEN** after each, every row of the first kind SHALL be the replay's figure, every row of the third kind SHALL be off by 5, and every row of the second kind dated on or after the first day a change has reached SHALL be the replay's figure

#### Scenario: A row in cents on a day the change leaves alone
- **GIVEN** two dividends counted on one day, worth 30.1234 and 63.1356 TWD, and the stored rows of that day and of the next both holding 93.26
- **WHEN** the second dividend moves to the next day
- **THEN** the first row SHALL hold 30.1234 and the next row 93.2590, though the figure of its day did not change

### Requirement: The move tells a stored row by its number alone

Whether a stored row holds the figure of before SHALL be told from its number: a total that is off for another reason and happens to equal that figure, or its cents, SHALL be set to the figure a replay writes for the day. A row dated before the first day the change reaches SHALL NOT be read. `scripts/refresh_snapshot_dividends.py` SHALL be what sets right a row that is off and a row left in cents.

#### Scenario: A number that happens to match
- **GIVEN** a stored row holding 30.12 for a reason of its own on a day whose figure is 30.1234
- **WHEN** an import changes that day's figure to 40.1234
- **THEN** the row SHALL hold 40.1234, the figure a replay writes

#### Scenario: A row before the change
- **WHEN** a stored row in cents is dated before the first day the change reaches
- **THEN** it SHALL keep its cents until the script or a replay sets it
