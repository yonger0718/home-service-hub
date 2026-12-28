## 1. Schema

- [x] 1.1 Migration `n9cashsym`: nullable `broker_cash_flows.symbol`, downgrade drops it, one head
- [x] 1.2 Model column and `CashFlowRow.symbol`; `cash_flow_symbol` stores a plain symbol or nothing

## 2. Import

- [x] 2.1 Firstrade parser: dividend and its tax row carry the file's 代號; fingerprints unchanged (pinned)
- [x] 2.2 Check: a file row names one stored row (fingerprint, or its five fields when unique) or none; `import_check.symbol_fill` (`fill`, `differ`, `not_identified`); the value names the fills
- [x] 2.3 Import: fill in the transaction of the new rows, under the ledger lock; refuse when a row is not as checked
- [x] 2.6 Review: rows named by their real five fields, like lines not told apart by order, stored rows alike counted before any is left out; the value and the statement carry the stored row as read
- [x] 2.7 Second review: a stored row under the fingerprint of any line of the file is never named by another line; stored values are carried as read in the value and the statement
- [x] 2.4 IB Flex cash rows stored with the statement's symbol
- [x] 2.5 Manual entry accepts an optional symbol for a foreign broker

## 3. Verification

- [x] 3.1 Unit and integration tests with invented rows, including PostgreSQL for the fill
- [x] 3.2 Migration up and down on a PostgreSQL copy; the release before on the new schema
- [ ] 3.3 Deploy with the release that carries the matching (owner's go)
