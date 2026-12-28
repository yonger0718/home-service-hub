## 1. Parser

- [x] 1.1 A lending rebate (interest category, description starts with `FULLYPAID LENDING REBATE`) is booked as interest with the fingerprint it always had, never `tax_refund`
- [x] 1.2 Its tax is read from the one form `NON-RES TAX WITHHELD DUE mm/dd/yyyy <rate> $x` at the end of the description; a `fee` row on the rebate's day, marked `withholding`, own fingerprint, no symbol
- [x] 1.3 Anything else about tax or a dollar sign, or a tax that does not fit, is `tax_unreadable`; a line repeated in a file brings one tax row
- [x] 1.4 A stated tax of nothing as stored: interest only, and `import_check.warnings` names the line (`tax_rounds_to_zero`); not in the confirmation value
- [x] 1.5 Review round 1: tax is read from the whole description in the exact form only; correction or given-back wording keeps the earlier refusal (`tax_refund`); the rebate is checked (above zero as stored) before a tax of zero is accepted
- [x] 1.6 Re-check: every slot of the form has its own spelling (month name with a year, a day of the calendar, rate, amount, ASCII only), spaces and tabs only between the parts, given-back wording is found glued to anything; a changed description books tax only when a matcher written apart in the tests calls it the form

## 2. Verification

- [x] 2.1 Unit tests of the parser with invented rows; other interest and tax-refund rows unchanged
- [x] 2.2 Through the import routes: a stored rebate without tax plus the file gives duplicate 1, new 1; the import writes the tax row and the snapshots' cash follows
- [ ] 2.3 Deploy with the US dividend release (owner's go); the owner imports the old file again
