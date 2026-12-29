## MODIFIED Requirements

### Requirement: Concurrent chains are serialized

The orchestrator SHALL hold a process-wide thread lock (`_RECALC_LOCK`) so that at most one chain runs at a time, and SHALL keep a thread-safe pending map keyed by `recalc_to` for full-chain requests that arrive while a chain is running. A request arriving during an active chain SHALL NOT start a second concurrent chain and SHALL merge only with pending requests that end on the same `recalc_to` day (earliest `recalc_from` for snapshot replay, and per-symbol earliest `recalc_from` among the requests that named each symbol). Requests with different `recalc_to` end days SHALL run sequentially after the active chain finishes, earliest end day first, so a follow-up chain never covers a day outside the requests it was merged from. Each symbol SHALL be reconciled for Taiwan dividends starting from the earliest day of the requests that named it. `POST /api/portfolio/imports/recalc` SHALL include `"pending": true` when a chain is already running as the request is accepted and `"pending": false` when idle.

#### Scenario: Second chain waits for first
- **WHEN** chain A is running for `recalc_from = 2031-05-10`, `recalc_to = 2031-05-20` with `touched_symbols = {"2330"}` and a second full-chain request arrives for `recalc_from = 2031-05-05`, `recalc_to = 2031-05-20` with `touched_symbols = {"0050"}`
- **THEN** no second chain SHALL run concurrently with chain A
- **AND** once chain A completes, the orchestrator SHALL run one follow-up chain with `recalc_from = 2031-05-05`, `recalc_to = 2031-05-20`, and the union of the pending requests' symbols (`touched_symbols = {"0050"}`)

#### Scenario: Several requests arriving during a running chain coalesce into one follow-up run
- **WHEN** chain A is running and three requests ending on the same `recalc_to` day arrive in succession with `recalc_from` dates `2031-05-09`, `2031-05-03`, and `2031-05-07` and symbols `{"2330"}`, `{"0050"}`, and `{"2317"}`
- **THEN** the orchestrator SHALL execute at most one follow-up chain for that end day after chain A completes
- **AND** that follow-up chain SHALL use `recalc_from = 2031-05-03` for snapshot replay and the union of the pending requests' symbols (`touched_symbols = {"0050", "2317", "2330"}`)
- **AND** each symbol SHALL be reconciled from the earliest day of the requests that named it (`2031-05-03` for `0050`, `2031-05-07` for `2317`, `2031-05-09` for `2330`)

#### Scenario: A request with an explicit end is not widened by a later open-ended request
- **WHEN** chain A is running and `POST /api/portfolio/imports/recalc` with `start_date = 2031-01-05` and `end_date = 2031-01-31` arrives followed by a trade write for `0050` dated `2031-03-10` (ending today)
- **THEN** `POST /api/portfolio/imports/recalc` SHALL return `"pending": true`
- **AND** after chain A completes, the orchestrator SHALL run two follow-up chains in order: `(2031-01-05, 2031-01-31)` with all traded symbols first, then `(2031-03-10, today)` with `{"0050"}`, covering no day between `2031-02-01` and `2031-03-09`

#### Scenario: A dividend delete and a later-dated trade of the same symbol waiting together do not reconcile the symbol from the dividend's day
- **WHEN** chain A is running and `DELETE /api/portfolio/dividends/{id}` deletes a pending Taiwan dividend for `9802` with `ex_dividend_date = 2031-09-10` (scheduling `recalc_from = 2031-09-10` with `touched_symbols = set()`) followed by `POST /api/portfolio/transactions` for `9802` dated `2031-09-11`
- **THEN** the follow-up chain SHALL reconcile Taiwan dividends for `9802` starting on `2031-09-11` so the deleted `2031-09-10` dividend is not re-inserted
- **AND** the follow-up chain SHALL still replay snapshots starting on `2031-09-10`

## ADDED Requirements

### Requirement: Manual ledger writes schedule the post-import recalc chain

After a committed manual write to transactions, dividends, or broker cash flows, the service SHALL schedule the post-import recalc chain from the earliest affected date through today (`Asia/Taipei`). Transaction writes SHALL pass their touched symbols; dividend and broker cash flow writes SHALL pass `touched_symbols = set()` so `_step_dividends` is skipped. Writes that change no snapshot-read field, or run with `POST_IMPORT_RECALC_ENABLED` disabled, SHALL schedule nothing.

#### Scenario: Creating a transaction schedules recalculation from its trade date
- **WHEN** `POST /api/portfolio/transactions` commits a BUY for `0050` dated `2031-05-05` while no chain is running and auto-recalc is enabled
- **THEN** the orchestrator SHALL be scheduled with `recalc_from = 2031-05-05` and `touched_symbols = {"0050"}`

#### Scenario: Updating a transaction date or symbol covers the earlier date and both symbols
- **WHEN** `PUT /api/portfolio/transactions/{id}` moves a `2330` transaction from `2031-05-10` to `2031-05-04` and changes its symbol to `0050`
- **THEN** the orchestrator SHALL be scheduled with `recalc_from = 2031-05-04` and `touched_symbols = {"0050", "2330"}`

#### Scenario: Updating a transaction date later still starts from the old earlier date
- **WHEN** `PUT /api/portfolio/transactions/{id}` moves a `2330` transaction from `2031-05-04` to `2031-05-10`
- **THEN** the orchestrator SHALL be scheduled with `recalc_from = 2031-05-04`

#### Scenario: Deleting a transaction schedules recalculation from the deleted row's date
- **WHEN** `DELETE /api/portfolio/transactions/{id}` deletes a `2330` transaction dated `2031-05-06`
- **THEN** the orchestrator SHALL be scheduled with `recalc_from = 2031-05-06` and `touched_symbols = {"2330"}`

#### Scenario: No-op update schedules nothing
- **WHEN** `PUT /api/portfolio/transactions/{id}` changes only `name` while leaving every field read by snapshots unchanged
- **THEN** the update SHALL succeed with header `X-Recalc-Scheduled: false` and no `X-Recalc-From` header
- **AND** the orchestrator SHALL NOT be scheduled

#### Scenario: Manual broker cash row schedules recalculation without touching symbols
- **WHEN** `POST /api/portfolio/broker-cash-flows` commits a `FIRSTRADE` deposit dated `2031-05-08` with `symbol = null` (or a foreign `dividend_cash` row with a symbol)
- **THEN** the orchestrator SHALL be scheduled with `touched_symbols = set()` so `_step_dividends` is skipped and the chain only replays snapshots

#### Scenario: Foreign broker dividend cash matching an earlier estimate schedules from the ex-date
- **WHEN** a foreign holding has a dividend estimate with `ex_dividend_date = 2031-03-02` and `POST /api/portfolio/broker-cash-flows` commits a matching broker `dividend_cash` row with that symbol dated `2031-03-13`
- **THEN** the orchestrator SHALL be scheduled with `recalc_from = 2031-03-02` and `touched_symbols = set()`
- **AND** the response SHALL emit headers `X-Recalc-Scheduled: true` and `X-Recalc-From: 2031-03-02`

#### Scenario: Manual dividend write schedules recalculation without running Taiwan dividend reconciliation
- **WHEN** `POST /api/portfolio/dividends` commits a dividend for `2330` with `ex_dividend_date = 2031-05-05` (or `DELETE /api/portfolio/dividends/{id}` deletes a pending Taiwan dividend)
- **THEN** the orchestrator SHALL be scheduled with `recalc_from = 2031-05-05` and `touched_symbols = set()`
- **AND** `_step_dividends` SHALL be skipped so exchange reconciliation does not re-insert a deleted pending Taiwan dividend or mark a manual Taiwan dividend `unresolved`

### Requirement: Manual write responses report recalculation headers without failing the write

Every manual write route SHALL keep its existing response body schema and SHALL emit response headers `X-Recalc-Scheduled` (`true`, `false`, or `pending`) and `X-Recalc-From` (`YYYY-MM-DD`, omitted when `X-Recalc-Scheduled` is `false`). The ledger write SHALL commit before scheduling; a scheduling exception SHALL be logged and SHALL NOT fail or roll back the committed write.

#### Scenario: Scheduled write emits true and recalc start date headers
- **WHEN** `POST /api/portfolio/transactions` commits a trade dated `2031-05-05` while no chain is running
- **THEN** the response SHALL keep the `Transaction` body schema with headers `X-Recalc-Scheduled: true` and `X-Recalc-From: 2031-05-05`

#### Scenario: Write arriving during a running chain reports pending
- **WHEN** a recalculation chain is already running and `POST /api/portfolio/transactions` commits a trade dated `2031-05-03`
- **THEN** the response SHALL succeed with headers `X-Recalc-Scheduled: pending` and `X-Recalc-From: 2031-05-03`
- **AND** no second concurrent chain SHALL be started; the pending request SHALL run once after the active chain finishes

#### Scenario: Scheduling failure never fails the committed write
- **WHEN** `POST /api/portfolio/transactions` commits a trade and scheduling the recalculation raises an exception
- **THEN** the transaction SHALL remain committed and the response SHALL succeed with header `X-Recalc-Scheduled: false` and no `X-Recalc-From` header
