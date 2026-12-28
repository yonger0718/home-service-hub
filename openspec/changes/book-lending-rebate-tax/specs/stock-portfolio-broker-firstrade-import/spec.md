## ADDED Requirements

### Requirement: A lending rebate is booked as interest before tax

A row in the interest category whose description starts with `FULLYPAID LENDING REBATE`, in any case, and holds no correction wording (see the next requirement) is a lending rebate. It SHALL NOT be `tax_refund`. Unless its line is flagged for tax that cannot be used, it SHALL be booked as `interest` with the file's amount and description and the fingerprint interest rows always had, whether or not its description states withheld tax.

#### Scenario: A rebate the ledger has
- **GIVEN** the ledger holds a lending rebate that an earlier import booked as interest
- **WHEN** a file with that rebate is posted
- **THEN** the interest row SHALL be `duplicate`

#### Scenario: Nothing withheld
- **WHEN** a lending rebate's description states no tax and holds no dollar sign
- **THEN** the line SHALL give the interest row only and no warning

#### Scenario: Not at the start, or another category
- **WHEN** the words stand elsewhere in the description, or the row is in another category, and the description speaks of tax
- **THEN** the row SHALL be `unsupported` with code `tax_refund` as before

### Requirement: Correction wording on a lending line keeps the earlier refusal

A row in the interest category that starts with that name and holds, besides the name and one more `REBATE` standing by itself, the letters `REFUND`, `REVERS`, `RECLAIM`, `ADJ`, `CORRECT`, `REBATE`, `RETURN` or `REIMBURS` anywhere, by themselves or glued to other characters, is no lending rebate. It SHALL get what it got before lending rebates were read: `unsupported` with code `tax_refund` when its description speaks of tax, its category otherwise. No tax row and no warning SHALL come of it.

#### Scenario: Correction before a statement in the right form
- **GIVEN** an interest row of 0.20 described as `FULLYPAID LENDING REBATE CORRECTION NON-RES TAX WITHHELD DUE 12/31/2040 0.000 $0.06`
- **WHEN** its file is imported
- **THEN** the row SHALL be `unsupported` with code `tax_refund` and the ledger SHALL hold neither 0.20 nor −0.06 of it

#### Scenario: Refund after the month, or after the amount
- **WHEN** `REFUND` stands between the month's `REBATE` and the statement, or `CORRECTED` after the amount
- **THEN** the row SHALL be `unsupported` with code `tax_refund`

#### Scenario: Glued wording
- **WHEN** the month slot of the form holds `Feb_REFUND` or `REFUND2026`, or `REFUNDED`, `XREFUNDX` or `CORRECTION2026` stands between two parts, or such letters are glued to a part
- **THEN** the row SHALL be `unsupported` with code `tax_refund` and nothing of it SHALL be booked

#### Scenario: Correction without a word of tax
- **WHEN** such a row holds `CORRECTION` and no word by which a description is taken to speak of tax
- **THEN** it SHALL be booked as interest by its category, as before, with no tax row

### Requirement: Lending tax is read from one form only

The tax of a lending rebate SHALL be read only from a description that is, from its first character to its last, the name, a month, `REBATE NON-RES TAX WITHHELD DUE`, a date `mm/dd/yyyy`, a rate and `$x`. Between these parts SHALL stand spaces and tabs only, one or more; `$` and x MAY be parted by them. Letters and digits SHALL be the ASCII ones, and case SHALL NOT matter. Blanks of any kind around the description are trimmed first, as for every row.

#### Scenario: More blanks, tabs, another case
- **WHEN** the parts are written in mixed case with two spaces or a tab between some of them
- **THEN** the tax SHALL be read as from the form in upper case, and the rows SHALL carry the description as the file has it

#### Scenario: Another character between two parts
- **WHEN** a line break, a no-break space or any character but a space or a tab stands between two parts of the form
- **THEN** the line SHALL NOT be booked: it SHALL be `flagged` with code `tax_unreadable`, or refused as before when the name or a `REBATE` is no longer a word by itself

#### Scenario: A description without the form
- **WHEN** a lending rebate's description is not that form and holds neither a dollar sign nor a word that speaks of tax
- **THEN** the line SHALL give the interest row only, as before

### Requirement: Every part of the lending form has its own spelling

The month SHALL be an English month name, its first three letters or `Sept`, followed by four digits. The date SHALL be a day of the calendar. The rate SHALL be digits with at most one point among them. x SHALL be one plain number: digits, with or without groups of three parted by commas, and at most one point followed by digits. A lending rebate whose description speaks of tax or holds a dollar sign and is not this form SHALL be `flagged` with code `tax_unreadable`.

#### Scenario: Something else for the month
- **WHEN** the month slot holds `---`, `0.15`, `Void2026`, `TAX2026`, `Feb26` or `Feb-2026`
- **THEN** the line SHALL be `flagged` with code `tax_unreadable`

#### Scenario: A date, a rate or an amount spelled otherwise
- **WHEN** the date is `13/45/2040` or `02/30/2040`, the rate is `1e3` or `.5`, the amount is `$.06`, `$0.06.` or `$-0.06`, or a digit is not an ASCII digit
- **THEN** the line SHALL be `flagged` with code `tax_unreadable`

#### Scenario: Every month name
- **WHEN** the month is `Feb2026`, `SEPT2026` or `december2026`
- **THEN** the tax SHALL be read

### Requirement: The tax withheld from a lending rebate is a row of its own

When a lending rebate's description is that form, the rebate is above zero as stored and x is above zero as stored and below it, the line SHALL also give a cash row of type `fee` with the amount −x, the rebate's day, and the note `TAX WITHHELD ON: ` followed by that description. The tax row SHALL have its own fingerprint and outcome and SHALL be marked `withholding`. Neither row SHALL get a symbol, whatever the line's 代號 holds.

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

### Requirement: A lending tax of nothing as stored is warned

When a lending rebate that is not held and is above zero as stored states, in that form, a tax that is zero at four decimals, the line SHALL give the interest row only, and `import_check.warnings` SHALL hold an entry with code `tax_rounds_to_zero`, `row_index`, `date`, `stated_tax` (the amount as the file states it) and a `message` that says no tax row is written. The entry SHALL be in the answer of a dry run and of an import, SHALL stop neither, and SHALL NOT be part of the confirmation value.

#### Scenario: A tax below what is stored
- **GIVEN** a file whose line 2, dated 2026-03-03, is a lending rebate of 0.20 that states a tax of 0.00001
- **WHEN** it is posted with `dry_run=true`
- **THEN** `warnings` SHALL hold one entry with code `tax_rounds_to_zero`, row_index 2, date `2026-03-03` and stated_tax `0.00001`
- **AND** an import with that value SHALL write the interest row of 0.20 and no `fee` row, and its answer SHALL hold the same entry

#### Scenario: The file again
- **GIVEN** that import was made
- **WHEN** the same file is posted again
- **THEN** the line SHALL be `duplicate`, the entry SHALL be there again, and an import SHALL write nothing

#### Scenario: Files without such a line
- **WHEN** no lending rebate of a file states a tax of nothing as stored
- **THEN** no entry with that code SHALL be there, and the file's confirmation value SHALL be the one it had without this rule

#### Scenario: A held line
- **WHEN** such a rebate is dated on a held day
- **THEN** it SHALL be `held` and SHALL NOT be warned about

### Requirement: Lending tax that cannot be used flags the line

A lending rebate SHALL be `flagged` with code `tax_unreadable`, and neither the interest nor a tax row SHALL be written, when its description is not wholly that form and holds a dollar sign or a word that speaks of tax or of an amount taken, when the month is such a word or holds a dollar sign, when x is not one plain number, or when, in that form, the rebate is not above zero as stored, whatever tax is stated, or x is not below it. The error message SHALL hold nothing of the row.

#### Scenario: The dividend's form
- **WHEN** a lending rebate's description ends with `NON-RES TAX WITHHELD $0.06000`, without the due date and the rate
- **THEN** the line SHALL be `flagged` with code `tax_unreadable`

#### Scenario: Words after the amount
- **WHEN** something follows the amount of the statement
- **THEN** the line SHALL be `flagged` with code `tax_unreadable`

#### Scenario: Words between the parts
- **WHEN** a word stands between the month's `REBATE` and the statement, inside the statement, or between the rate and the amount, or the rate or the month is missing
- **THEN** the line SHALL be `flagged` with code `tax_unreadable`

#### Scenario: As much as the rebate
- **WHEN** the stated tax is, at four decimals, the rebate's amount or more
- **THEN** the line SHALL be `flagged` with code `tax_unreadable`

#### Scenario: A rebate not above zero
- **WHEN** a rebate of −0.20 or of 0 states, in that form, a tax of 0.06, of 0 or of 0.00001
- **THEN** the line SHALL be `flagged` with code `tax_unreadable`, with no interest row and no warning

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
