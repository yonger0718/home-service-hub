## 1. Server

- [x] 1.1 `rows[].child` (`fee` / `discount` / null) in the `matches_unconfirmed` detail and the release preview's `matches`
- [x] 1.2 Tests: no child, a fee, a discount, both; a fee record without a parent is a record; the code and the count do not change
- [x] 1.3 Recorded answers under `contracts/merge-release` written again; the codes in them are the same

## 2. App

- [x] 2.1 `matchItem` reads `child` strictly and counts records, fees and discounts
- [x] 2.2 One sentence builder (`matchedRowsText`) for the confirm dialog's rows of merge and release
- [x] 2.3 Tests: 0 / 1 / several of each kind, the refused shapes, the recorded answers

## 3. After the release

- [ ] 3.1 Archive this change once the API and the SPA that carry it are live
