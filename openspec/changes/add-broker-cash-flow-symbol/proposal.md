## Why

A broker's dividend is a cash row without a symbol: the Firstrade description holds the security's name, share count and dates only. The estimate rows of the dividend page are per symbol. To tell which estimate a broker's dividend belongs to (issue #537; the matching itself is the next change), the cash row has to say which security it is about. The Firstrade export states it in its 代號 column, which the importer read for trades only.

The owner's rulings (2026-12-26): broker rows get a symbol column and nothing more, no link table; importing a file again may fill a symbol that is empty and SHALL NOT change anything else.

## What Changes

- **Column**: `broker_cash_flows.symbol`, nullable, no default, no backfill. It is no part of any fingerprint.
- **Firstrade import**: a dividend row and the withheld-tax row made from it are stored with the file's 代號 when that is one plain symbol. No other cash row gets one. The description is not read for a symbol.
- **Rows list**: an item of `GET /broker-cash-flows/rows` carries `symbol`, null when the row has none.
- **Importing a file again**: a cash row the ledger already has without a symbol gets the file's symbol, when the file's row names that stored row: the one under the file row's fingerprint, and only if it has the same day, type, amount, currency and description. A stored row under another fingerprint or under none is never filled by an import. Equal lines of a file that state different symbols name nothing, and neither do several lines that have one fingerprint (amounts that differ only past the fourth decimal): a stored row is filled by one line at most. A row that has a symbol keeps it. The dry run counts the cases and writes nothing; the confirmation value names every fill together with the stored row as it was read; the import fills in the same transaction as its new rows and only a row that is still as read, or refuses and writes nothing.
- **IB Flex import**: a cash row is stored with the symbol the statement gives for it.
- **Manual entry**: `POST /api/portfolio/broker-cash-flows` accepts an optional `symbol` for a foreign broker's row.

## Non-goals

- Matching estimates with broker rows, and any change to the dividend page, the summary, XIRR or the snapshots (the next changes).
- A symbol for a duplicate that names no stored row (a row stored under another fingerprint or under none, such as a dividend entered by hand; equal lines for different securities; a stored row edited since its import): it is counted as not identified and left alone. Such rows are filled by hand.
- A symbol for IB rows already stored (the Flex import does not fill on a repeat), for the IB CSV import and for Schwab rows.
- Showing the fill count on the import page: the answer carries it, the page does not read it yet.

## Impact

- **API**: `app/models/portfolio.py`, `app/services/cash_flow_service.py`, `app/services/import_service.py`, `app/services/broker_firstrade_service.py`, `app/services/firstrade_import_check.py`, `app/schemas/portfolio.py`, `app/routers/cash_flows.py`, tests.
- **Migration**: `n9cashsym` after `m8declhold`, one head. Additive: the release before it runs unchanged on the new schema. The downgrade drops the column and with it the stored symbols.
- **Answer of a Firstrade import**: `import_check.symbol_fill` is new; a file with nothing to fill keeps the confirmation value it had.
- **Specs**: `stock-portfolio-broker-cash-flows`, `stock-portfolio-broker-firstrade-import`.
- **Deploy order**: migration, then the API. No frontend change.
