# Design

## Owner rulings (2026-12-25)

- Files are handed over in a Drive folder. A file is recognised by its content, never by its name.
- The host job only ever previews. Only the owner confirms.
- A confirmation is bound to the batch's file hash and to its preview, not to a count.
- The original file is kept for the confirmation and deleted 30 days after the batch is confirmed or rejected.
- Rows of the two most recent market days are held back, and the number of held rows is shown.
- A confirmation writes all new rows or none. Flagged rows do not block the others.
- An undo command exists from the first version.
- A dry run writes nothing: not the ledger, not the exchange-rate table.
- After an import the service names the closing prices to fill and the day to recalculate from. It runs neither.
- A file that does not connect to the previous coverage gets a gap warning.
- Notifications and log lines carry counts only.

## D1. A batch is one file and one preview

`broker_import_batch` holds the file (bytes, SHA-256, size, the name it was posted with), the preview (counts, a per-row list, a digest), the held-rows cutoff day, the coverage (first and last row day), warnings, and the state: `waiting`, `confirmed`, `rejected`, `undone`.

The preview digest is the SHA-256 of a canonical text of: the file hash, the cutoff day, and for every parsed row in file order its row number, outcome, kind, ledger fingerprint and code. Two previews are the same preview exactly when their digests are equal. The digest binds which rows are written and what they are in the file (the fingerprint covers symbol, day, quantity, price and amount). It does not bind two things the server adds when it writes: the exchange rate of the row's day, which may be fetched between preview and confirmation, and the stored display name of a symbol.

Posting a file whose hash already has a `waiting` batch refreshes that batch's preview and returns it. A hash with a `confirmed` batch returns that batch unchanged. A `rejected` or `undone` hash starts a new batch.

## D2. Row outcomes

| Outcome | Meaning | Written at confirmation |
|---|---|---|
| `new` | not in the ledger | yes |
| `duplicate` | matches a ledger row (fingerprint or counted content) | no |
| `held` | dated on one of the two most recent market days | no |
| `flagged` | a known doubt: `reshaped_fill`, `unsupported_row` | no |
| `error` | could not be read: `parse_error` | no |

A `new` row whose exchange rate is not stored yet stays `new` and carries `fx_pending`. The preview does not fetch it.

## D3. Held rows

The cutoff is fixed when the batch is first previewed: with `m` the latest US market day not after the current day in New York, rows dated on or after the market day before `m` are `held`. The cutoff is stored with the batch and reused on every later preview of that batch, so the preview does not change just because days pass. Held rows arrive with a later file. A day outside the market calendar's covered years refuses the preview.

## D4. Confirmation

`POST /imports/batches/{id}/confirm` carries `file_sha256` and `preview_digest`. The server parses the stored bytes again with the stored cutoff against the ledger as it is now:

- hash differs from the batch → `409 file_mismatch`;
- digest differs → the batch's preview is replaced, the state stays `waiting`, answer `409 preview_changed` with the new preview;
- an exchange rate for a `new` row cannot be found after fetching → `409 fx_missing`, nothing written;
- otherwise every `new` row is written in one database transaction under the ledger write lock, each written row is recorded in `broker_import_batch_item` with a digest of the row, and the state becomes `confirmed`.

Fetching exchange rates happens before the transaction and may store rates (market data). The post-import chain is not started. The answer carries `follow_up`: `recalc_from` (the earliest day of a written row, cash rows included, because a cash row changes the cash of every later day; null when nothing was written) and `closes_missing` (for the written symbols, the market days on which the ledger holds the symbol, from its first written trade day to the last finished session, that have no stored close).

Confirming needs the new token scope `confirm`. Creating and rejecting need `write`. With token auth off (development, tests) no scope is checked, as today.

## D5. Undo

Command line only, run by the owner: `python -m app.cli.import_batches undo <id>` prints what would be removed and a confirmation value; with `--confirm <value>` it removes the batch's rows in one transaction and sets the state to `undone`. It refuses when any row of the batch is missing or no longer equals its recorded digest, and when the ledger write guard refuses the ledger that would remain.

The same module offers `list`, `show`, `preview <file>`, `confirm` and `reject`, so the first production use does not depend on the frontend.

## D6. Coverage and the gap warning

A batch's coverage is the first and last day among its rows that are not `held`. The previous coverage end is the latest coverage end among `confirmed` batches of the broker, or, with none, the latest ledger day of the broker. A batch is connected when its first day is not after that end, or when it has at least one `duplicate` row. Otherwise the preview carries the warning `coverage_gap` with both days. A warning never blocks.

## D7. Retention

A daily job clears `file_bytes` of batches confirmed, rejected or undone more than `IMPORT_BATCH_FILE_RETENTION_DAYS` (default 30) days ago. The per-row preview stays with the batch: it is the record of what the batch did with each row. A confirmed batch whose bytes are gone can still be undone (undo needs the item rows, not the file). A `waiting` batch keeps its file.

## D8. What stays as it is

- `POST /imports/csv` and the import page keep working. Two changes: a dry run stores no exchange rate, and each row error carries a `code` (`reshaped_fill`, `unsupported_row`, `fx_missing`, `parse_error`).
- The upload guard (a broker with an automatic connection refuses file imports) applies to batches too.
- Only Firstrade files are accepted as batches. Another format is refused with `not_firstrade`.

## D9. The folder job (PR 2)

`python -m worker firstrade-batches`, in the accounting service's worker package next to the other statement jobs, run by a timer. It lists one Drive folder (`FIRSTRADE_DRIVE_FOLDER`), and for every file it has not handled posts the bytes to `POST /imports/batches`. That is all it can do: the module holds no call to the confirmation route, and its token label has no `confirm` scope.

- The server recognises the file. `422 not_firstrade` (or an unreadable file) is counted as "skipped, not a Firstrade export"; the job does not look at the name.
- A file is handled once: the state file keeps its Drive id and SHA-256. A file whose bytes changed under the same id is handled again.
- The job never deletes or moves a file in the folder. It removes its own temporary copy.
- One run at a time (file lock). A failed intake on three days in a row latches the job off until the latch file is removed. Days are counted, not runs: the job runs many times a day and an outage of a few hours must not switch it off. A problem with the mail days alone never latches.
- At the end the job reports the run to the service: `POST /imports/batches/folder-runs` with counts only (files seen, posted, already known, skipped, failed) and the result. The service keeps the runs so that the notifier and the import page can show the last one.

## D10. Trade mail days and the reminder (PR 2)

A script in the owner's Google account looks for the broker's trade confirmation mails and writes the **days** of those mails (New York calendar day) to one small JSON file in Drive. Nothing else leaves the mailbox: no sender, subject, symbol, amount or text. The sender and subject it searches for are script properties the owner sets; they are not in this repository.

The folder job reads that file and sends the days to the service (`PUT /imports/batches/mail-days`). The service stores each day once.

A mail day `d` is **covered** when a waiting or confirmed batch has `coverage_start <= d <= coverage_end`, or the broker's latest ledger trade day is on or after `d`. A reminder exists when at least one mail day is not covered and three US market days have ended after it. All such days make one reminder: their number, the first and the last. A day drops out as soon as it is covered or is older than 60 days.

The reminder is part of `GET /imports/batches/summary` (`mail_reminder`), next to the last folder run. The notifier sends it once per changed state, counts and days only.

## D11. Notifier (PR 2)

One block in the daily message, built from the summary only: waiting batches (number, new, flagged, held rows), files skipped by the last run, a coverage gap among the waiting batches, the mail reminder, and a folder run that failed or is missing for more than two days. No symbol, amount or file name. A state that did not change since the last message is not sent again, except a waiting batch, which is repeated every third day.

## Known limits

- A row the database refuses (a quantity of zero, say) previews as `new`; the confirmation then answers `409 write_failed` naming the row number, and the batch can only be rejected.
- Internal transfers between the cash and margin sub-accounts are skipped by the parser as today and do not appear in a preview.

## Not in this change

- Automatic download from the broker.
- Batches for other brokers.
- A change to how duplicates are recognised.
