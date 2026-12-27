## Why

A Firstrade export is imported through the existing import page or by the assistant, with `POST /api/portfolio/imports/csv`. Today a real import writes row by row, so a failure in the middle leaves half a file in the ledger; nothing ties a real import to the dry run the owner looked at; and a file downloaded today can hold fills of the last two market days that the broker still reshapes.

## What Changes

For files recognised as Firstrade by their content, on the existing routes:

- a dry run writes nothing (the exchange-rate table included), sorts every row into one of six outcomes, reports coverage days, held rows and a gap warning, and returns a confirmation value bound to the file and that result;
- a real import must carry that value, is refused when the ledger or the file no longer gives the same result, and writes all new rows in one transaction or none;
- rows of the two most recent market days are held: reported and not written;
- the import page shows the new result and sends the value; the assistant's instructions follow the same two steps;
- the tax withheld from a dividend, which the file states in the description only, is booked as a cash row of its own, and importing an old file again adds the tax its dividends lack.

No new table, route, job or page. Imports of other brokers and formats do not change.

## Impact

- Portfolio service: `import_service`, `routers/imports`, a small module for the Firstrade check.
- Frontend: the existing import page (broker files).
- A client that posts a Firstrade file with `dry_run=false` and no confirmation value is refused. The assistant's instructions are changed at deploy.
