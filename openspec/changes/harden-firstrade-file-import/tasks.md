## 1. Portfolio service

- [ ] 1.1 Firstrade check: outcomes, hold day, coverage, gap warning, confirmation value
- [ ] 1.2 Dry run answer carries `import_check`; held rows are not reported as errors
- [ ] 1.3 Real import: value required and compared under the ledger lock; one transaction; refusals
- [ ] 1.4 Tests, including two imports at once and a failure in the middle of a file

## 2. Frontend

- [ ] 2.1 Import page shows the check and sends the value
- [ ] 2.2 Refusals; back to "preview again"
- [ ] 2.3 Rendered check with invented data

## 3. Close

- [ ] 3.1 PostgreSQL copy check of the real import (two at once, failure in the middle)
- [ ] 3.2 The assistant's instructions (at deploy, with the owner)
