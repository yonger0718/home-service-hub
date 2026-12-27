## 1. Rulings

- [x] Owner rulings on the six decisions and six additions, 2026-12-27; recorded in `design.md`

## 2. Accounting service

- [x] Alembic revision `a1c5e9d3b7f4` after `f7b3d1a9c2e5` (single head): `account.is_pinned` and `category.is_pinned`, BOOLEAN NOT NULL DEFAULT false; downgrade drops both
- [x] `Account` / `Category` models, `AccountOut` / `CategoryOut`, `PinIn`
- [x] `PUT /accounts/{id}/pin` (accounts router, `write`) and `PUT /categories/{id}/pin` (settings `write` router); 404 for an unknown or deleted id; `read` refused
- [x] The account pin leaves `settings_locally_edited` and `updated_at` alone (whole-row comparison in the tests); account and category writes ignore `is_pinned`
- [x] MOZE backup re-import neither sets nor clears a pin (both values of `settings_locally_edited`)
- [x] Integration tests: round trip, kinds kept apart, archive / hide / rename / reorder keep the flag, body validation, scopes, migration round trip and single head
- [x] README API section

## 3. Frontend

- [x] `LedgerAccount.is_pinned?`, `CategoryNode.is_pinned?`; `setAccountPinned` (account lists reload) and `setCategoryPinned`
- [x] Account picker: 釘選 section, no duplicate rows, search, keyboard order, archived and excluded accounts; 最近使用 skips pinned accounts
- [x] Category picker: main-page order, 「主分類 › 子分類」 tiles with one-tap pick, pinned sub-categories first inside a main category, hidden rows, one tree per record type
- [x] 帳戶設定: 釘選 switch saved at once, outside the dirty form; hidden for a new account and for an API without the field
- [x] 設定 › 類別: 釘選 button on every row (`aria-pressed`, keyboard reachable), saved at once; the row takes the write's answer before the re-read, a failed re-read says so
- [x] Pin writes are owned by the data service: not cancelled when the page is left, list refresh and failure message still happen
- [x] One pin write per category row at a time (`aria-disabled`, presses ignored, focus kept); released on success and on failure
- [x] Unit tests for every row of the case table in the design; entry-form tests for the one-tap pick and for expense pins not showing under 收入
- [x] Rendered check at 390 and 1440, light and dark, with invented data: no pins, a few pins, many pins; the two settings controls

## 4. Close

- [x] Accounting test suite, frontend test suite, type check, production build
- [ ] Migration checked on a copy of production
- [ ] Review
- [ ] Deploy: API first (alembic `a1c5e9d3b7f4`), then the SPA
- [ ] Archive this change
