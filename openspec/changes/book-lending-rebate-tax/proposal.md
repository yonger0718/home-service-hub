## Why

Firstrade pays a rebate for shares lent out (fully-paid lending) as a row in the interest category. Like a dividend, its amount is the amount before tax, and what was withheld is stated in the description only; the file has no row for it. Before withheld tax was read at all, the importer booked such a row as interest and nothing for the tax, so the ledger's cash was too high by the tax. Since the tax rule (`tax_refund`), a rebate that states tax is not booked at all: its description speaks of tax and it is not a dividend, so it is turned away as tax given back, which it is not.

The owner's ruling (2026-12-28): a lending rebate is booked like a dividend, the interest before tax plus a row for the withheld tax, each with its own fingerprint, so that importing an old file again brings the missing tax; the tax row is dated on the rebate's day.

## What Changes

- **Recognised**: a row in the interest category (利息收入) whose description starts with `FULLYPAID LENDING REBATE`, in any case, and holds no correction wording. Such a row is never `tax_refund`.
- **Correction wording keeps the earlier refusal**: a line that holds, besides the name and one more `REBATE`, a word of something given back or corrected (`REFUND…`, `REVERS…`, `RECLAIM…`, `ADJ…`, `CORRECT…`, `REBATE…`, `RETURN…`, `REIMBURS…`) is not read by this rule at all, whether the letters stand by themselves or glued to other characters (`Feb_REFUND`, `CORRECTION2026`). It gets what it got before: `tax_refund` when it speaks of tax, its category otherwise. Handling refunds is not built.
- **Interest row**: as before the tax rule: type `interest`, the file's amount, the description unchanged, the fingerprint interest rows always had. A rebate the ledger already has is a duplicate.
- **Tax row**: only when the whole description, from its first character to its last, is the name, a month (an English month name, its first three letters or `Sept`, then four digits) and `REBATE NON-RES TAX WITHHELD DUE mm/dd/yyyy <rate> $x`, the date a day of the calendar, the rate digits with at most one point, x one plain number, all in ASCII, with spaces and tabs only between these parts, a second row: type `fee`, amount −x, the rebate's day, the note `TAX WITHHELD ON: ` followed by the description, marked `withholding`, with a fingerprint of its own. Neither row gets a symbol: the export has no 代號 on such a line, and whatever stands there is not taken.
- **Tax of nothing as stored**: a stated tax that is zero at four decimals gives the interest row only (owner's ruling 2026-12-28), and the check says so: `import_check.warnings` gets an entry `tax_rounds_to_zero` with the line's number, day and stated tax. It stops nothing and is no part of the confirmation value.
- **Never guessed**: any other description that speaks of tax or carries a dollar sign, an x that is no plain number, a rebate that is not above zero as stored (whatever tax it states, zero included), or a tax that is not below the rebate at four decimals, flags the line (`tax_unreadable`) and nothing of it is written.
- Everything that holds for a dividend's tax row holds for this one: it is counted in `import_check.withholding`, held with its rebate on a recent day, and an import that writes it sets the cash of the stored snapshots again from its day.

## Non-goals

- Other interest rows, and tax rows in other categories: unchanged (a non-lending interest row that speaks of tax is still `tax_refund`).
- Booking tax that is given back or corrected: still by hand.
- Rewriting stored rows: the interest row the ledger has is not touched; only the missing tax row is added, by importing a file that holds the rebate.

## Impact

- **API**: `app/services/broker_firstrade_service.py`, `app/services/firstrade_import_check.py`, tests. No migration. The answer's shape is unchanged; `import_check.warnings` can hold a new kind of entry.
- **Readers of the answer**: the import page reads `coverage_gap` only and shows nothing for the new entry yet; a caller that relays every entry of `warnings` relays it.
- **Specs**: `stock-portfolio-broker-firstrade-import`.
- **After deploy**: importing a file that holds an already stored rebate with tax writes one `fee` row per such rebate and lowers the ledger's cash by it.
