## 1. Schema

- [x] 1.1 Migration `n9cashsym`: nullable `broker_cash_flows.symbol`, downgrade drops it, one head
- [x] 1.2 Model column and `CashFlowRow.symbol`; `cash_flow_symbol` stores a plain symbol or nothing

## 2. Import

- [x] 2.1 Firstrade parser: dividend and its tax row carry the file's 代號; fingerprints unchanged (pinned)
- [x] 2.2 Check: a file row names the stored row under its fingerprint with its five fields, or none; `import_check.symbol_fill` (`fill`, `differ`, `not_identified`); the value names the fills
- [x] 2.3 Import: fill in the transaction of the new rows, under the ledger lock; refuse when a row is not as checked
- [x] 2.6 Review: rows named by their real five fields, like lines not told apart by order; the value and the statement carry the stored row as read, values untouched
- [x] 2.7 After two reviews: naming a row by its fields alone is dropped; a row not under the line's fingerprint is left for a fill by hand
- [x] 2.9 Third review: a stored row is filled only when exactly one line of the file has its fingerprint; several lines for one row fill nothing and count in `not_identified`
- [x] 2.4 IB Flex cash rows stored with the statement's symbol
- [x] 2.5 Manual entry accepts an optional symbol for a foreign broker
- [x] 2.8 The rows list (`GET /broker-cash-flows/rows`) returns `symbol`

## 3. Verification

- [x] 3.1 Unit and integration tests with invented rows, including PostgreSQL for the fill
- [x] 3.2 Migration up and down on a PostgreSQL copy; the release before on the new schema
- [ ] 3.3 Deploy with the release that carries the matching (owner's go)
