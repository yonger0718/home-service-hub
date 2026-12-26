## 1. Portfolio service

- [x] 1.1 Firstrade check: outcomes, hold day, coverage, gap warning, confirmation value
- [x] 1.2 Dry run answer carries `import_check`; held rows are not reported as errors
- [x] 1.3 Real import: value required and compared under the ledger lock; one transaction; refusals
- [x] 1.4 Tests, including two imports at once and a failure in the middle of a file
- [x] 1.5 A trade the ledger's checks refuse (zero quantity, negative price, blank symbol) is an `error` in the check, not `new`

## 2. Frontend

- [x] 2.1 Import page shows the check and sends the value
- [x] 2.2 Refusals; back to "preview again"
- [x] 2.3 Rendered check with invented data

## 3. Close

- [x] 3.1 PostgreSQL copy check of the real import (two at once, failure in the middle)
- [x] 3.2 The assistant's instructions (at deploy, with the owner)

## 4. Withheld tax

- [x] 4.1 Parser: tax row of a dividend, place among like dividends, `tax_unreadable`, `tax_refund`
- [x] 4.2 Check: `withholding`, `valid_until`; real import sets the snapshot cash from the earliest tax day
- [x] 4.3 Import page: tax line, 預扣稅, deadline
- [x] 4.4 Tests: overlapping files, two like dividends, refused import
- [x] 4.5 Rehearsal on a copy of the production database
- [ ] 4.6 The assistant's instructions (at deploy, with the owner)
