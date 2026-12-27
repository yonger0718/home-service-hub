## 1. Accounting service

- [x] `available_credit` null for a combined family not wholly in one shared-limit group; root of the chain, guarded against cycles
- [x] Integration tests: no group, partly grouped, two groups, archived child, whole family with and without an unrelated member, nested chain, cycle, no limit, single card
- [x] README

## 2. Frontend

- [x] Accounts list: 「可用額度 —」 and the 「先設定共用額度」 hint for a card with a limit; nothing for a card without one
- [x] Account picker: 「可用額度 —」 for a card with a limit; a card without one keeps its own balance
- [x] Balance alert source follows the null
- [x] Account settings row mirrors the family rule on the unsaved form
- [x] Specs for each, including partly grouped families and families across two groups

## 3. Close

- [x] `pytest`, `ng test`, `ng build`, `openspec validate --strict`
- [ ] Deploy the API, then the SPA
