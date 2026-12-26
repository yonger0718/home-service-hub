## Scope

Only files `detect_csv_format` recognises as `FIRSTRADE`, on `POST /api/portfolio/imports/csv` and its twin `/imports/transactions`. Every other format takes the code path it takes today.

## D1. Outcomes

Each row of the file gets one outcome:

| outcome | meaning | written by a real import |
|---|---|---|
| `new` | not in the ledger | yes |
| `duplicate` | already in the ledger, or earlier in the same file | no |
| `held` | dated on or after the hold day (D2), whatever else is true of it | no |
| `flagged` | the ledger may hold the same fill in another split (`reshaped_fill`) | no |
| `unsupported` | a category the importer does not book (`unsupported_row`) | no |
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

## Known limits

- Transfers between the cash and margin side of the account are dropped by the parser as before and are in no count.
- A trade the ledger's own checks refuse is turned away by the parser and counted as `error`, with a reason that names nothing of the row: a quantity that is zero as stored (four decimals), a negative price, a blank symbol. Like every `error` row it is not written and does not stop the new rows. A price of zero and a cash amount of zero are accepted by the ledger and stay `new`. Any other row the database refuses is still `new` in the dry run and stops the whole file with `write_failed` naming its row.
- The hold day needs the market calendar, which covers 2022 to 2030. Outside it a Firstrade file is answered `400`.
- Two more refusals exist: `409 ledger_busy` (the ledger lock was not free within five seconds) and `500 database_error`. Neither writes a ledger row.

## Not in this change

Batches, stored files, a folder job, an undo command, a reminder. Other brokers' files.
