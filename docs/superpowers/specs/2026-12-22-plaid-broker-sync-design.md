# Broker sync through Plaid — design

Date: 2026-12-22. Status: draft for owner review. Service: `stock-portfolio-service`.

## Intent

US broker trades reach the portfolio ledger today only through CSV / Flex files that someone downloads and
uploads. This change adds an automatic source: holdings and investment transactions pulled from Plaid, checked
against the ledger, and written only after the check passes.

## Goals

- One adapter interface per source. Plaid is the first; SnapTrade, the Schwab Trader API and CSV can sit behind
  the same interface later. Switching source must not change ledger code.
- Access tokens and item ids are stored encrypted; the key is not in the database.
- A fetch is repeatable: the same source transaction never produces a second row.
- Nothing reaches the ledger without a validation report the owner has seen.

## Non-goals

- No SPA screens. Linking and review run from an ops command line in this version.
- No public webhook endpoint.
- No SnapTrade / Schwab API adapter code yet, only the interface they will implement.
- The Plaid `transactions` product is required at Link (see below) but its data is neither fetched nor stored.

## Anti-goals

- Double booking against rows already imported from CSV.
- Treating a partial first fetch as the whole history.
- A token, public token or raw response in a log line, a commit or a test fixture.
- Two automatic sources feeding the same broker.
- Creating a production Item as a side effect. The plan allows a small fixed number of production Items and a
  removed Item does not return its slot.

## Facts checked on 2026-12-22

Production `/institutions/search` (no Item created) and Sandbox runs:

- Both target institutions support `investments`. One is OAuth, one uses a credential form.
- `/institutions/search` rejects `options.include_status`; status comes from `/institutions/get_by_id`.
- Hosted Link works without a frontend: `/link/token/create` with `hosted_link` returns a URL, and
  `/link/token/get` returns the public token after the session ends.
- Link with `products=["transactions"]`, `optional_products=["investments"]` completed for a login with bank and
  investment accounts, and for a login whose only account is a brokerage account (credential-form institution).
  Both Items had `investments` enabled afterwards.
- 1,169 Sandbox transactions came back over three pages (`count=500`), ids unique.
- `PRODUCT_NOT_READY` was never observed in Sandbox, even six seconds after Link. The wait path is therefore
  covered by unit tests only until a production Item exists.
- Numbers: whole quantities arrive as JSON integers; fractional ones carry up to 16 digits; Plaid's own `amount`
  can carry binary float noise (`49.999999544999994` for 1.23456789 × 40.5).
- Sandbox data has no withholding-tax rows and no split fills. How a real broker reports those is unknown until
  production data exists.

## Approaches

1. **Public webhook** for `HISTORICAL_UPDATE`. The documented signal, but it adds an internet-facing endpoint.
   Rejected by the owner.
2. **Add `investments` after Link** by calling the endpoint on an Item linked for another product. Rejected by the
   owner: the product should be requested at Link.
3. **`transactions` required, `investments` optional, then poll** (chosen). For teams created after Plaid's async
   cut-over the endpoint answers `PRODUCT_NOT_READY` until the background pull is done, which gives a clear
   ready signal without a webhook.
4. **Fallback: `investments` required.** Used only when Link refuses approach 3 for an investment-only login. The
   first answer may hold only about 30 days, so the connection is marked `partial` and is completed by the rule
   in "History readiness".

## Design

### Source interface

`app/services/broker_sync/source.py` defines what the rest of the service may know about a source:

```python
class BrokerSource(Protocol):
    name: str                                   # "plaid"
    def create_link(self, *, mode: LinkMode, connection: Connection | None) -> LinkSession: ...
    def complete_link(self, session: LinkSession) -> LinkedItem: ...
    def fetch_transactions(self, connection, start: date, end: date) -> TransactionsPage | NotReady: ...
    def fetch_holdings(self, connection) -> HoldingsSnapshot: ...
```

Returned rows are plain dataclasses with `Decimal` fields, the source's own transaction id, the source's
account id and a pointer to the stored raw page. Source-specific vocabulary (Plaid `type` / `subtype`) is mapped
to a small internal set inside the adapter; an unmapped value becomes `unknown` and is never guessed.

### Tables (one migration)

- `broker_connection` — one per linked Item: ledger broker value, source name, encrypted access token, encrypted
  item id, institution id, `status` (`active` / `login_required` / `disabled`), `automatic` flag,
  `history_status` (`pending` / `partial` / `complete`), `history_ready_at`, `earliest_trade_date`,
  `total_transactions`, `history_confirmed_at`, last sync time, last error code.
  A partial unique index allows one `automatic` connection per ledger broker.
- `broker_connection_account` — the source's accounts under a connection (source account id, mask, name, type,
  subtype) and an `enabled` flag, so a retirement or bank account on the same login can be left out.
- `broker_sync_run` — one per fetch: kind, window, start / end time, result, error code, row counts, earliest
  date seen.
- `broker_sync_raw` — the response bodies of a run, stored as text exactly as received, with a SHA-256.
- `broker_source_transaction` — one per source transaction, unique on (connection, source transaction id).
  Numeric columns are `Numeric(28, 10)`. Carries first / last seen run, a `state`
  (`staged` / `matched_existing` / `posted` / `ignored` / `error`), a reason, and nullable links to the ledger
  row it became or matched.
- `broker_source_holding` — holdings per run (quantity, cost basis, institution price and its date).

Raw bodies and staged rows hold real account data. They live in the database only.

### Token encryption

- Fernet from `cryptography` (new pinned dependency of the service).
- The key is a file outside the repository and outside the database, mode 600, named by
  `BROKER_TOKEN_KEY_FILE`. Database dumps therefore contain ciphertext only.
- The key needs its own backup. Losing it loses the token, and re-linking would then need a new Item.
- A store is accepted only after a read-back: decrypt, compare, and one `/item/get` with the decrypted token.
  The linking command stops if that fails.
- Tokens are never passed to the logger; the HTTP helper logs endpoint, status, `request_id` and error code only.

### Linking (ops command line)

`python -m app.cli.broker_sync link|complete|relink|status`.

- Link config: `products=["transactions"]`, `optional_products=["investments"]`, Hosted Link. The command prints
  the URL; a person opens it and logs in.
- `complete` reads the public token from `/link/token/get`, exchanges it, stores the connection, runs the
  read-back check.
- Environment comes from `PLAID_ENV` (`sandbox` by default). A production link additionally needs an explicit
  `--new-production-item` flag, and the command prints how many connections already exist before it proceeds.
- `relink` creates an update-mode link token from the stored access token. It never creates an Item.
- A Link failure is reported with Plaid's error code and the command exits. Nothing retries on its own.
- Fallback: `--investments-required` switches to approach 4 and stores `history_status = partial`.

### History readiness

- After `complete`, poll `/investments/transactions/get` with growing gaps and a total time limit.
  `PRODUCT_NOT_READY` is the only wait state; any other error stops the run and is stored with its code.
- On success every page is fetched, then `history_ready_at`, `earliest_trade_date` and `total_transactions` are
  written and `history_status` becomes `complete`.
- A `partial` connection re-fetches the full 24-month window every day and upserts by source transaction id.
  Each run records count and earliest date. The owner marks it complete, by command, once both have stopped
  changing and holdings reconcile; the command shows the last runs so the decision is made on data.

### Numbers

- Responses are parsed with `json.loads(..., parse_float=Decimal)`; integers are converted with `Decimal(int)`.
  No value passes through `float`.
- Staging keeps full precision (`Numeric(28, 10)`); raw text keeps the original digits.
- The ledger stores share quantity at four decimals today. A separate change widens
  `transactions.quantity` and `dividends.quantity_at_record_date` to `Numeric(24, 8)`. Code that assumes four
  decimals and must be revisited there: `TransactionCreate.quantity`, `import_service._as_stored` and the content
  keys built on it, the IB Flex legacy keys, the Firstrade parser, `foreign_dividend_service._QUANTUM`, and the
  realized-P&L quantity format in the SPA.
- The broker CSV fingerprint formats quantity with four decimals. That format stays as it is: changing it would
  orphan every stored fingerprint and let a re-upload double book.
- Comparisons use named tolerances kept in one module (quantity, price × quantity against amount, money totals).
  Equality on Plaid amounts is wrong because of the float noise noted above.

### Validation and posting

Runs as a dry run first and prints a report; posting is a second, explicit step.

- Per row: sign and presence of quantity and price, price × quantity ± fees against amount within tolerance,
  fees, currency.
- Dividends and withholding: pair a tax row with its dividend by security and date window; a dividend without
  a resolvable tax row is reported, not assumed tax-free.
- Positions: ledger position before the window plus trades inside the window, against the source holding, per
  security. Every difference is listed with both numbers. Cost basis is compared and reported, never copied.
- Rows already in the ledger from CSV: matched on broker, symbol, side, trade day, quantity and price at the
  ledger's stored scale. A one-to-one match links the staged row as `matched_existing` and inserts nothing.
  Anything else (split or merged fills, two candidates) is an error row for the owner; fills are never merged
  automatically.
- A row with a `cancel_transaction_id`, or one that disappears from a later fetch, is flagged for review. Posted
  ledger rows are not deleted automatically.
- Posted rows carry `import_fingerprint = sha256("plaid" | broker | source transaction id)`, so the existing
  unique constraints also block a repeat.
- While a broker has an automatic connection, a CSV upload for that broker is answered with a warning that
  names the connection, and its rows are checked against staged rows before anything is written.

### Daily job and failures

- A scheduler job (off unless `BROKER_SYNC_ENABLED=true`) fetches holdings and the recent window once a day.
- `ITEM_LOGIN_REQUIRED` and similar set `status = login_required`, log one warning line for the existing alert
  path, and stop. Repair is `relink` (update mode).
- One attempt per run; the next scheduled run is the retry.

## Delivery

1. **Precision** — the quantity widening and the code listed under "Numbers". No Plaid code.
2. **Connections and staging** — interface, Plaid adapter, tables, encryption, command line, readiness polling,
   daily job (disabled). Writes staging tables only. Verified against Sandbox from the deployed release.
   No production Item exists before this is merged and deployed.
3. **Validation and posting** — the report, the CSV overlap matching, posting. Verified on a database clone
   with the first production fetch before any production write.

The first production connection is decided by the owner and needs an explicit go each time.

## Tests

- Unit tests use invented responses only: pagination, a `PRODUCT_NOT_READY` sequence, a non-wait error, integer
  and 16-digit quantities, a noisy amount, an unknown subtype, a cancelled row.
- Encryption: round trip, wrong key, missing key file, read-back failure stops the link.
- The one-automatic-connection rule and the production-Item flag are tested as refusals.
- Sandbox runs are manual and reported with counts; they are not part of CI.

## Open points

- Whether the plan bills the extra `transactions` product on an Item is not checked.
- Whether an OAuth institution accepts an investment-only login under approach 3 can only be seen in production;
  approach 4 is the answer if it does not.
- Two Items at the same broker are not supported in this version (one automatic connection per ledger broker).
- Mapping of withholding tax, corporate actions and transfers waits for real rows; until mapped they stay
  `unknown` and are reported.
