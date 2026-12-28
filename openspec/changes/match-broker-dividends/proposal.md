## Why

A foreign dividend is in the ledger twice: as an estimated row of `dividends` (per symbol and ex-date, before tax, from the quote source) and as what the broker paid (`broker_cash_flows`: the dividend row and the tax withheld on it). Every total counts the estimate only, so it counts money before tax, on the ex-date, at the ex-date's rate, and never what arrived (issue #537). The broker rows carry their symbol since `add-broker-cash-flow-symbol`.

The owner's rulings (2026-12-26): no link table and no linking by hand; the pairing is computed by one shared function every time it is read, and the result has to be fixed for the same rows; gross is compared with gross; a row that cannot be placed has to be visible on the dividend page, not silently replaced by the estimate.

## What Changes

- **One match** (`dividend_match_service.match`): from the stored rows alone it gives one line per share of an estimate and per broker dividend row, with a state: `matched`, `estimated`, `overdue`, `received_no_estimate`, `ambiguous` (with a reason), `no_symbol`, `tax_without_dividend`. It stores nothing. Money is counted from one side only: a broker row with a symbol always counts, and a share counts as its estimate only when no broker row could be its payment. Ids decide nothing, and a line without an exchange rate is listed and counted by no reader.
- **Summary**: `total_dividends`, each holding's dividends and the native totals count the lines: the broker's amount after tax where a row pairs with the estimate, the estimate elsewhere. Dividends of a foreign position that is sold count in the total, as TW dividends do and as a replayed day always counted them.
- **XIRR**: a foreign dividend inflow is the line's amount on the line's day (the broker's day for a paired row).
- **Snapshots**: the daily snapshot and a replayed day store the same figure, from the same flows, rounded once to the four decimals of the column; the summary shows it in cents. A Firstrade import that writes anything, trades included, or fills a symbol, moves `total_dividends` of the stored rows by what that changed, in its own transaction; a row that held a replay's figure holds it afterwards. A script sets the stored totals by hand after rows were changed outside an import.
- **Dividends list**: `GET /dividends` items carry `match_lines`, the answer carries `broker_only_lines`. Additive.

## Non-goals

- The dividend page itself (the next change): this one only returns what it needs.
- A link table, linking by hand, or a pairing kept anywhere.
- Pairing a row without a symbol by its amount and day: such a row is listed and counted nowhere until it has a symbol.
- Moving the stored snapshot totals after an IB Flex import or a cash row entered by hand: the summary, the daily snapshot and a replay count the new rows at once; the stored days in between are set by the script.
- Schwab dividends, which are not booked as cash rows yet (issue #573).
- The assumed tax of an estimate: an estimate counts before tax and says so by its state.

## Impact

- **API**: `app/services/dividend_match_service.py` (new), `portfolio_service.py`, `networth_backfill_service.py`, `portfolio_snapshot_service.py`, `firstrade_import_check.py`, `app/routers/portfolio.py`, `app/schemas/portfolio.py`, `scripts/refresh_snapshot_dividends.py` (new), tests.
- **No migration.**
- **Figures that change**: the dividend total, 含息損益, XIRR and the dividend column of the history, for every foreign dividend a broker row pairs with (before tax becomes after tax) and for foreign positions that are sold (now counted in the summary).
- **Answer of a Firstrade import**: `import_check.snapshot_dividends_from` is new.
- **Specs**: `stock-portfolio-dividend-broker-match` (new), `stock-portfolio-broker-firstrade-import`, `stock-portfolio-snapshot`.
- **Deploy order**: after migration `n9cashsym`. The figures move when the broker rows get their symbols: on the first Firstrade import after the deploy.
