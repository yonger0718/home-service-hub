# Firstrade import batches: preview on the server, confirm by the owner

## Why

Firstrade has no API. The owner downloads a CSV and imports it by hand: a dry run in the browser, then the same file posted again. The server remembers nothing between the two steps, rows that were flagged are stored nowhere, a dry run can still write exchange rates, and a real import writes row by row, so a failure in the middle leaves half a file in the ledger.

The owner wants the hand work reduced to dropping the file into a folder: everything up to the confirmation runs by itself, and nothing reaches the ledger without the owner's confirmation.

## What Changes

Three pull requests, in this order. This change document covers all three; only the first is built now.

1. **Backend (this PR).** An import batch: a file is posted once, the server keeps it with a dry-run preview, and the owner confirms that exact file and that exact preview. Confirmation writes all new rows or none. Rows of the two most recent market days are held back. Flagged rows are not written and stay visible. A batch can be undone while its rows are untouched. A dry run writes nothing. After a confirmation the service says which closing prices are missing and from which day a recalculation should start, and runs neither.
2. **Host job and reminder.** A scheduled job reads a Drive folder, posts each new Firstrade file as a batch (never confirms), and skips other files with a hint. A reminder when a trade confirmation mail is three market days old and no file covers its day; the mail script passes dates only.
3. **Frontend.** A status card on the import page, a notification source, and the confirmation screen.

## Impact

- New tables `broker_import_batch`, `broker_import_batch_item` (portfolio service).
- New endpoints under `/api/portfolio/imports/batches`; a new token scope `confirm` in the shared token auth module.
- `POST /api/portfolio/imports/csv` keeps its behaviour, except that a dry run no longer writes exchange rates and row errors carry a `code`.
- No change to broker sync, to the Schwab connection, or to the accounting service.
