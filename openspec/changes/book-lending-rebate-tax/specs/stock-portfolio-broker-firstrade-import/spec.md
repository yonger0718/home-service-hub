## ADDED Requirements

### Requirement: A lending rebate is booked as interest before tax

A row in the interest category whose description starts with `FULLYPAID LENDING REBATE`, in any case, is a lending rebate. It SHALL NOT be `tax_refund`. Unless its line is flagged for tax that cannot be used, it SHALL be booked as `interest` with the file's amount and description and the fingerprint interest rows always had, whether or not its description states withheld tax.

#### Scenario: A rebate the ledger has
- **GIVEN** the ledger holds a lending rebate that an earlier import booked as interest
- **WHEN** a file with that rebate is posted
- **THEN** the interest row SHALL be `duplicate`

#### Scenario: Nothing withheld
- **WHEN** a lending rebate's description states no tax and holds no dollar sign, or states an amount that is nothing as stored
- **THEN** the line SHALL give the interest row only

#### Scenario: Not at the start, or another category
- **WHEN** the words stand elsewhere in the description, or the row is in another category, and the description speaks of tax
- **THEN** the row SHALL be `unsupported` with code `tax_refund` as before

### Requirement: The tax withheld from a lending rebate is a row of its own

When the description of a lending rebate ends with `NON-RES TAX WITHHELD DUE mm/dd/yyyy r $x`, with x above zero as stored and below the rebate, the line SHALL also give a cash row of type `fee` with the amount −x, the rebate's day, and the note `TAX WITHHELD ON: ` followed by that description. The tax row SHALL have its own fingerprint and outcome, SHALL be marked `withholding`, and neither row SHALL get a symbol.

#### Scenario: New rebate with tax
- **GIVEN** a file with one lending rebate of 0.20 whose description states 0.06 withheld, not recent and not in the ledger
- **WHEN** it is imported
- **THEN** the ledger SHALL hold an `interest` row of 0.20 and a `fee` row of −0.06 of the same day

#### Scenario: The ledger has the rebate and not its tax
- **GIVEN** the ledger holds that rebate as interest from an earlier import and no tax row
- **WHEN** the same file is posted with `dry_run=true`
- **THEN** `counts` SHALL be new 1 and duplicate 1 and `withholding` SHALL be rows 1, new 1, new_amount `0.06`
- **AND** an import with that value SHALL write the tax row only, and the ledger's cash SHALL be lower by 0.06

#### Scenario: The same line twice
- **WHEN** a file holds two lending rebate lines of one day alike in amount and description
- **THEN** the second SHALL be the duplicate of the first, as two interest lines alike always were, and SHALL bring no second tax row

### Requirement: Lending tax that cannot be used flags the line

A lending rebate SHALL have the outcome `flagged` with code `tax_unreadable`, and neither the interest nor a tax row SHALL be written, when its description, outside the one statement at its end, holds a dollar sign or a word by which a description is taken to speak of tax or of an amount taken, or when x, the whole of what follows the dollar sign, is not a plain number or is not below a rebate above zero. The error message SHALL hold nothing of the row.

#### Scenario: The dividend's form
- **WHEN** a lending rebate's description ends with `NON-RES TAX WITHHELD $0.06000`, without the due date and the rate
- **THEN** the line SHALL be `flagged` with code `tax_unreadable`

#### Scenario: Words after the amount
- **WHEN** something follows the amount of the statement
- **THEN** the line SHALL be `flagged` with code `tax_unreadable`

#### Scenario: As much as the rebate
- **WHEN** the stated tax is the rebate's amount or more, or the rebate is not above zero
- **THEN** the line SHALL be `flagged` with code `tax_unreadable`

## MODIFIED Requirements

### Requirement: Tax given back is not booked

A cash row, other than a lending rebate, whose description holds one of `TAX`, `TAXES`, `WITHHELD`, `WITHHOLD`, `W/H`, `NON-RES`, `NRA`, `IRS`, `1042`, `FATCA` SHALL have the outcome `unsupported` with code `tax_refund` and SHALL NOT be written when it is not in the dividend category, when it holds a word beginning with `REFUND`, `REVERS`, `RECLAIM`, `ADJ`, `CORRECT`, `REBATE`, `RETURN` or `REIMBURS`, or when it does not hold `DIV`, `DIVIDEND` or `DIVIDENDS`.

#### Scenario: Refund
- **WHEN** a file holds a cash row described as a refund of non-resident tax
- **THEN** its error entry SHALL carry code `tax_refund` and the ledger SHALL hold nothing of it after an import

#### Scenario: Correction in the deposit category
- **WHEN** a file holds a deposit row described as `NON-RES TAX WITHHELD CORRECTION` or `FED W/H REFUND`
- **THEN** it SHALL be `unsupported` with code `tax_refund`, not booked as a deposit

#### Scenario: A fund named for tax
- **WHEN** a dividend's description holds `TAX EXEMPT` in the fund's name, `CASH DIV`, and no statement of withheld tax
- **THEN** the line SHALL give the dividend row only

#### Scenario: Other interest that speaks of tax
- **WHEN** a row in the interest category that is no lending rebate is described as `TAX ADJUSTMENT ON INTEREST`
- **THEN** it SHALL be `unsupported` with code `tax_refund`, not booked as interest
