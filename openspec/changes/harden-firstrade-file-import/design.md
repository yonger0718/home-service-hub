## Scope

Only files `detect_csv_format` recognises as `FIRSTRADE`, on `POST /api/portfolio/imports/csv` and its twin `/imports/transactions`. Every other format takes the code path it takes today.

## D1. Outcomes

Each row of the file gets one outcome:

| outcome | meaning | written by a real import |
|---|---|---|
| `new` | not in the ledger | yes |
| `duplicate` | already in the ledger, or earlier in the same file | no |
| `held` | dated on or after the hold day (D2), whatever else is true of it | no |
| `flagged` | the ledger may hold the same fill in another split (`reshaped_fill`), a dividend's withheld tax cannot be used (`tax_unreadable`), or the ledger holds a fee that may be this tax (`tax_conflict`) | no |
| `unsupported` | a category the importer does not book (`unsupported_row`), or tax given back (`tax_refund`) | no |
| `error` | unreadable, or no exchange rate (`parse_error`, `fx_missing`) | no |

Rows in `rows` carry `status` with these six values. Rows the parser could not read are only in `errors`, with their code and, when known, their day; they count as `unsupported` or `error`, or as `held` when their day is held. Flagged, unsupported and error rows do not stop the new rows of the same file: they are part of the result the owner confirms.

## D2. Held rows

The hold day is the market day before the latest market day not after today, by the New York calendar: the two most recent market days are held. A held row is not looked at further. It arrives with a later file.

## D3. The check block and the confirmation value

The answer of a Firstrade file gains `import_check`:

```
file_sha256, held_from, coverage_start, coverage_end,
counts {new, duplicate, held, flagged, unsupported, error},
warnings [{code: "coverage_gap", previous_end, first_day}],
confirmation
```

Coverage is the first and last day among the rows that are not held. `confirmation` is the SHA-256 of the file hash, the hold day and, for every row in file order, its row number, outcome, kind, fingerprint and error code. It does not depend on an exchange rate or a display name. Nothing is stored: the same file against the same ledger on the same hold day gives the same value.

The gap warning: the file's first day that is not held lies after the broker's latest day in the ledger (trade or cash row). No row of the file overlaps the ledger then, so nothing shows that the export reaches back to what was imported before. An export that starts on the very next market day is warned too: only an overlap proves there is no gap.

## D4. A real import

1. No `confirmation` form field: refused `409 confirmation_required`.
2. Missing exchange rates of the file's days are fetched first, outside the ledger transaction (rates are reference data; this is what the import does today).
3. The ledger write lock is taken, the clock is read again for the hold day, the check is computed again and its value compared with the one sent. Different: `409 preview_changed`. The answer carries no usable value: the client runs a dry run again and the owner looks again.
4. A new row still without a rate: `409 fx_missing`, nothing written.
5. All new rows are written in one transaction. A row the database refuses: everything is rolled back, `409 write_failed` names the row number and nothing else of the row.
6. The answer has the same shape as today plus `import_check`; the recalculation is scheduled as today when rows were written.

A refusal body is `{code, message, detail}` with `detail` the machine code. No refusal writes a ledger row.

## D5. The import page

For a Firstrade dry run the page shows the count of new rows and of every other outcome that has rows, coverage, the held rows with their reason, the gap warning, and keeps the value together with the file it belongs to. 匯入 sends it. A changed file selection drops it. `confirmation_required` and `preview_changed` are shown as "the ledger or the file changed since the preview; nothing was written; preview again", and the page goes back to the state before the preview. Other refusals are shown as a message. Nothing is sent a second time by itself.

## D6. The assistant

The assistant uses the same route. Its instructions (outside this repository) are changed at deploy: dry run, show the counts, coverage, held rows, gap and flagged rows to the owner, import only after the owner's explicit yes with the value of that dry run, and on a refusal start again with a dry run. The value proves that a dry run with this result happened; it cannot prove the owner's yes. That stays a rule of the instructions.

## D7. Withheld tax

A dividend row carries the amount before tax; what was withheld is in its description only (`... NON-RES TAX WITHHELD $x`) and the file has no row for it. Until this section the dividend was booked as it stands and the tax was lost, so the broker's cash was overstated by the tax of every dividend.

- **Two rows of one line.** The dividend stays as it was: amount, note and fingerprint. The same line gives a second cash row: type `fee` (as the Interactive Brokers import books withholding), amount −x, same day, currency and rate. No column is added: the tax row's note is `TAX WITHHELD ON: ` and the dividend's description, which ties the two.
- **Old data is repaired by importing old files again.** The dividend is a duplicate; the tax row has its own fingerprint, is not in the ledger and is written. Importing any file again writes nothing more: the tax row is matched by its fingerprint, or by day and amount among the stored fees whose note begins with `TAX WITHHELD ON: `, which only an import writes.
- **A fee the import did not write is asked about.** When the ledger holds a Firstrade fee of the tax row's day and amount with another note, it may be the tax entered by hand or a fee of another kind. Neither is assumed: the tax row is `flagged` (`tax_conflict`) and not written, and its dividend keeps its own outcome. The owner removes the stored fee, or gives it the note of a tax row, and imports again.
- **Two like dividends of one day** are two payments. From the second on, a dividend's fingerprint carries its place among its likes of that day, as identical fills do; the first keeps the fingerprint it always had. A tax row's place is counted among the tax rows alike, not taken from its dividend: two dividends of different amounts can state the same tax. No two rows of a file get the same fingerprint: a description that itself ends like a place moves on to the next free one. A day is in a file whole or not at all, so the place is the same in every file; where the order of such lines differs between files, the rows are still matched by day and amount.
- **Not guessed.** The one statement read is `NON-RES TAX WITHHELD $x` with x a plain number, once. A dollar sign or a word of withholding or deduction anywhere else in a dividend's description, an x that is not wholly a number, is nothing as stored, or is not below the dividend: the line is `flagged` (`tax_unreadable`) and nothing of it is written. The word TAX alone, as in a fund's name beside `CASH DIV`, is not such wording. A cash row that speaks of tax and is no dividend, speaks of tax given back or corrected, or does not speak of a dividend: `unsupported` (`tax_refund`), to be entered by hand. Trades are not looked at for this.
- **The words are lists.** What counts as speaking of tax, of an amount taken and of something given back is a fixed list of words each (the spec names them; `broker_firstrade_service` holds them). The broker's wording for a refund is not known yet. A row whose wording is outside the lists is booked by its category as it was before this change; the lists are extended when such a row is seen.
- **The counts.** A tax row is a row: it has its own outcome and is in the counts and in the confirmation value. `import_check.withholding` says how many of the rows are tax rows and what an import adds, so that a sum above the number of file lines can be read.
- **Snapshots.** Tax of a past day lowers the cash of every day since. A real import that writes tax rows sets `total_cash_twd` of the stored snapshot rows from the earliest written tax day, in the transaction of the import, to the ledger's cash of each day. No row is added or removed and no other column is touched; total assets are derived from the cash on read. A day without a stored rate for a currency of the cash keeps the cash it has. Setting the cash again also takes in whatever else the ledger's cash of those days has gained since the row was stored (a cash row imported later for an earlier day).
- **Other figures.** Return (XIRR) and the estimated profit with dividends read the `dividends` table, not the broker's cash rows, and realized profit reads trades: none of them changes. Matching the estimated dividends with the broker's rows is not in this change.

`import_check.valid_until` (dry run only) is the start, in New York, of the next market day: from then the held days are others and the value is refused. It is null on the last day the market calendar covers. The ledger changing ends it earlier. The import page shows it in Taipei time.

## Known limits

- A real import that writes the tax of an old dividend holds the ledger lock while it sets the cash of every snapshot row since that day (about seven seconds for two years of rows on the production host). Other writers of the ledger wait that long.

- Transfers between the cash and margin side of the account are dropped by the parser as before and are in no count.
- A trade the ledger's own checks refuse is turned away by the parser and, outside the hold days, counted as `error`, with a reason that names nothing of the row: a quantity that is zero as stored (four decimals), a price that is negative as stored (four decimals), a blank symbol. Like every `error` row it is not written and does not stop the new rows. A price of zero and a cash amount of zero are accepted by the parser as by the ledger, and such a row gets the outcome it would get otherwise. Any other row the database refuses is still `new` in the dry run and stops the whole file with `write_failed` naming its row.
- The hold day needs the market calendar, which covers 2022 to 2030. Outside it a Firstrade file is answered `400`.
- Two more refusals exist: `409 ledger_busy` (the ledger lock was not free within five seconds) and `500 database_error`. Neither writes a ledger row.

## Not in this change

Batches, stored files, a folder job, an undo command, a reminder. Other brokers' files.
