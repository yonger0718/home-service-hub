## MODIFIED Requirements

### Requirement: broker_cash_flows table records per-broker cash events

The service SHALL persist every broker cash event in a dedicated `broker_cash_flows` table with columns `id, broker, date, type, amount, currency, fx_rate_to_twd, note, symbol, import_fingerprint, created_at`. The `type` column SHALL accept the values `deposit, withdrawal, interest, dividend_cash, fee`. The `import_fingerprint` column SHALL be `UNIQUE` to enforce idempotency. The `symbol` column SHALL be nullable and SHALL NOT be part of any fingerprint.

#### Scenario: Cash flow row persists with all required columns
- **WHEN** an importer emits a cash flow `(broker='IB', date=2026-06-03, type='deposit', amount=3350.0, currency='USD')`
- **THEN** the database SHALL contain a `broker_cash_flows` row with those exact values plus a non-null `import_fingerprint` and `created_at`

#### Scenario: Duplicate fingerprint upload skips silently
- **GIVEN** the same broker CSV is uploaded twice
- **WHEN** the second upload runs
- **THEN** the second upload SHALL create zero new `broker_cash_flows` rows and the import response SHALL report the duplicate count

#### Scenario: A row written before the column
- **GIVEN** a row stored without a symbol
- **WHEN** the file it came from is parsed again
- **THEN** the parsed row SHALL have the fingerprint of the stored row

## ADDED Requirements

### Requirement: A symbol is stored as stated or not at all

A cash row's symbol SHALL be stored trimmed and in upper case when it is one plain symbol of at most 32 characters: letters, digits, `.`, `-` and a space inside. Any other value SHALL be stored as no symbol. A symbol SHALL NOT be cut, corrected or derived from a description.

#### Scenario: Plain symbol
- **WHEN** a row states the symbol ` zzzt `
- **THEN** `ZZZT` SHALL be stored

#### Scenario: Not a plain symbol
- **WHEN** a row states `ZZ$T`, a blank, or 33 characters
- **THEN** the row SHALL be stored without a symbol

### Requirement: The IB Flex import stores the symbol of a cash row

A cash row written by the IB Flex import SHALL carry the symbol the statement gives for that cash transaction, or none when the statement gives none. A row already stored SHALL NOT be changed by a later statement.

#### Scenario: Dividend with a symbol
- **WHEN** a Flex statement with a dividend for symbol `AVGS` and a deposit without symbol is imported
- **THEN** the dividend row SHALL be stored with `AVGS` and the deposit row without a symbol

### Requirement: A manual cash row may name its symbol

`POST /api/portfolio/broker-cash-flows` SHALL accept an optional `symbol`. For a foreign broker it SHALL be stored. The request SHALL be refused with `422` and write nothing when the symbol is not a plain symbol, or when the broker's cash is kept in the legacy cash ledger.

#### Scenario: Stored
- **WHEN** a Firstrade dividend is posted with symbol `zzzt`
- **THEN** the row SHALL be stored with `ZZZT`

#### Scenario: Refused
- **WHEN** a row is posted with symbol `ZZ$T`
- **THEN** the answer SHALL be `422` and no row SHALL be written

### Requirement: The rows list carries the symbol

An item of `GET /api/portfolio/broker-cash-flows/rows` SHALL also carry `symbol`: the stored symbol of the row, or null for a row without one. Nothing else of the route SHALL change.

#### Scenario: With and without a symbol
- **GIVEN** a stored tax row with the symbol `ZZZT` and a stored deposit without a symbol
- **WHEN** the rows are listed
- **THEN** the tax row's item SHALL have `symbol` `ZZZT` and the deposit's item SHALL have `symbol` null
