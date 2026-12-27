## Why

The entry form's account picker lists every account by group, and its category picker every main category in the order set in 設定 › 類別. The handful the owner uses every day sit wherever that order puts them, and a sub-category always costs two taps. The picker's 最近使用 row helps for accounts only, holds four, and lives in one browser.

The owner asked for pins on 2026-12-27: stored on the server so every device agrees, pinned items first, everything else in its usual order. The six decisions and six additions recorded in `design.md` are the owner's.

## What Changes

- **One flag per row**: `account.is_pinned` and `category.is_pinned` (boolean, default false), returned by the account and category reads the SPA already makes.
- **Two toggle routes**: `PUT /accounts/{id}/pin` and `PUT /categories/{id}/pin`, body `{"pinned": true|false}`, `write` scope. They write the flag and nothing else: the account one does not set `settings_locally_edited` and does not move the row's `updated_at`.
- **Account picker**: a 釘選 section first, holding the pinned accounts that can be offered, in list order; they leave their groups. 最近使用 skips pinned accounts.
- **Category picker**: on the main page the pinned main categories come first, then the pinned sub-categories labelled 「主分類 › 子分類」 (one tap selects), then the rest. Inside a main category its pinned sub-categories come first.
- **Where to pin**: a 釘選 switch on the account settings page and a 釘選 button on every row of 設定 › 類別, both saved at once.

## Non-goals

- A pin button inside the pickers (their rows are options and tiles; a second control in a row means new keyboard and touch behaviour). Can follow in its own change.
- Ordering pinned items by hand, or by how often they are used.
- Different pins per form (expense, transfer, schedule) for accounts: one set is shared.
- A cap on the number of pins.
- Pins on projects or counterparties; any change to the order of the accounts page, timeline filters, report filters or reward rule lists.
- Moving 最近使用 to the server.

## Impact

- **API**: `app/models/ledger.py` (`Account`, `Category`), one alembic revision, `app/schemas/ledger.py` (`AccountOut`, `CategoryOut`), `app/schemas/writes.py` (`PinIn`), `app/routers/accounts.py`, `app/routers/settings.py` (the category route on the `write` router), `app/services/settings_service.py`, `app/services/ledger_service.py`, integration tests, `README.md`.
- **Frontend**: `models/accounting.model.ts`, `services/accounting.service.ts`, `components/accounting/account-picker/*`, `components/accounting/category-picker/*`, `components/accounting/account-settings/*`, `components/accounting/accounting-settings/*`, `components/accounting/testing/fixtures.ts`.
- **Specs**: `accounting-ledger`, `frontend-accounting-ledger`.
- **Data / Migration**: two NOT NULL boolean columns with a `false` default, no backfill. The revision `a1c5e9d3b7f4` follows `f7b3d1a9c2e5`; the service keeps a single head. Later migrations (the card-feed second half) go after it.
- **Deploy order**: API first, then the SPA. A SPA facing an API without the field shows no pins and no pin controls.
- **Other readers**: the read-only MCP builds its account rows from named fields and reads the category tree only to turn names into ids, so the new field does not reach its output. The assistant's skill needs no change.
