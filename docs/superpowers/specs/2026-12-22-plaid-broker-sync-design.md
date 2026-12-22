# Broker sync through Plaid — design

Date: 2026-12-22 (rev 3). Status: draft for owner review. Service: `stock-portfolio-service`.

## Intent

US broker trades reach the portfolio ledger today only through CSV / Flex files that someone downloads and
uploads. This change adds an automatic source: holdings and investment transactions pulled from Plaid, checked
against the ledger, and written only after the check passes.

## Goals

- One adapter interface per source. Plaid is the first; SnapTrade, the Schwab Trader API and CSV can sit behind
  the same interface later. Switching source must not change ledger code.
- Access tokens and item ids are stored encrypted; the key is not in the database.
- A fetch is repeatable, and so is a re-link: neither the same source transaction nor the same real-world
  trade under a new source id produces a second ledger row.
- Nothing reaches the ledger without a validation report the owner has seen.

## Non-goals

- No SPA screens. Linking and review run from an ops command line in this version.
- No public webhook endpoint.
- No SnapTrade / Schwab API adapter code yet, only the interface they will implement.
- No credit-card connection. That belongs to `accounting-service` and has its own design document; this one
  only keeps the extension point (see "Connection purpose").
- No call to any Plaid product other than Investments. See "Endpoints the adapter may call".

## Anti-goals

- Double booking against rows already in the ledger, whatever wrote them.
- Treating a first fetch as the whole history.
- A posting date silently stored as a trade date.
- A token, public token or raw response in a log line, a commit or a test fixture.
- Two automatic sources feeding the same broker.
- Creating a production Item as a side effect, or losing the token of one that was created. The plan allows a
  small fixed number of production Items and a removed Item does not return its slot.

## Facts checked on 2026-12-22

Production `/institutions/search` (no Item created) and Sandbox runs:

- Both target institutions support `investments`. One is OAuth, one uses a credential form.
- `/institutions/search` rejects `options.include_status`; status comes from `/institutions/get_by_id`.
- Hosted Link works without a frontend: `/link/token/create` with `hosted_link` returns a URL, and
  `/link/token/get` returns the public token after the session ends.
- Link with `products=["transactions"]`, `optional_products=["investments"]` completed for a login with bank and
  investment accounts, and for a login whose only account is a brokerage account (credential-form institution).
  Both Items had `investments` enabled afterwards.
- Consent is granted per data scope, not per product. The Items above came back with twelve consented products
  (assets, income verification, cash-flow reports and more), `transactions` was fetched and billed, and every
  account of the login was on the Item.
- Link with `products=["investments"]` alone (Sandbox, OAuth-style institution, only the investment accounts
  selected, both "additional information" boxes left unchecked) gave three consented products: `investments`,
  `identity`, `identity_match`. Only `investments` was fetched and billed, and only the selected accounts were on
  the Item. `identity` stays in the consented list even with the boxes unchecked; it cannot be removed from our
  side.
- 1,169 Sandbox transactions came back over three pages (`count=500`), ids unique.
- `PRODUCT_NOT_READY` was never observed in Sandbox, even six seconds after Link. The wait path is therefore
  covered by unit tests only until a production Item exists.
- Numbers: whole quantities arrive as JSON integers; fractional ones carry up to 16 digits; Plaid's own `amount`
  can carry binary float noise (`49.999999544999994` for 1.23456789 × 40.5).
- Sandbox data has no withholding-tax rows and no split fills. How a real broker reports those is unknown until
  production data exists.
- The trial plan does not bill. After an upgrade the charge is a monthly fee per Item.

## Approaches

1. **Public webhook** for `HISTORICAL_UPDATE`. The documented signal, but it adds an internet-facing endpoint.
   Rejected by the owner.
2. **Add `investments` after Link** by calling the endpoint on an Item linked for another product. Rejected by the
   owner: the product should be requested at Link.
3. **`transactions` required, `investments` optional, then poll.** Gives a `PRODUCT_NOT_READY` wait signal
   without a webhook. Rejected after the consent check above: it widens what the user consents to, makes Plaid
   pull bank transactions nobody uses, and the signal stopped mattering once history completeness became the
   owner's call.
4. **`investments` only** (chosen). The narrowest consent that still delivers holdings and investment
   transactions. The first answer may hold only a recent slice; "History status" deals with that.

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

### Connection purpose

The products requested at Link follow from what the connection is for; they are not written into the link code.

| Purpose | Products | Status |
|---|---|---|
| `brokerage` | `["investments"]` | this design |
| `credit_card` | `["transactions"]` | extension point only; asking for it is refused as not implemented |

No purpose requests optional or additional products.

### What is shared with other services

Token encryption, the Plaid HTTP helper, the link / preflight / verify steps and the connection bookkeeping are
written so that `accounting-service` can reuse them (they live in the shared Python library; each service keeps
its connection table in its own database). Everything that decides what becomes a ledger row — staging shape,
matching, mapping, posting — is specific to this service and is not shared.

### Endpoints the adapter may call

The HTTP helper carries an allow-list and refuses any other path before a request is made:
`/link/token/create`, `/link/token/get`, `/item/public_token/exchange`, `/item/get`, `/accounts/get`,
`/investments/holdings/get`, `/investments/transactions/get`, `/institutions/get_by_id`.

`identity` is in the consented list of every Item (see the facts above), so the consent alone would allow a call.
The code must never make one: no `/identity/*`, no `/auth/*`, no `/transactions/*`, no asset or income
endpoint. `/item/remove` is not on the list either, because a removed production Item does not give its slot
back.

### Tables (one migration)

- `broker_connection` — one per linked Item: purpose, ledger broker value, source name, encrypted access token,
  encrypted item id, institution id, `status` (`pending` / `unverified` / `active` / `login_required` / `disabled`),
  `automatic` flag, `history_status` (`partial` / `complete`), `history_ready_at`, `earliest_trade_date`,
  `total_transactions`, `history_confirmed_at`, last sync time, last error code.
  A partial unique index allows one `automatic` connection per ledger broker.
- `broker_connection_account` — the source's accounts under a connection (source account id, mask, name, type,
  subtype) and an `enabled` flag. Only accounts of type `investment` are enabled by default; depository, credit
  and loan accounts on the same login are stored disabled and nothing is fetched or staged for them unless the
  owner enables one.
- `broker_sync_run` — one per fetch: kind, window, start / end time, result, error code, row counts, earliest
  date seen, and whether every page was read (`complete_fetch`).
- `broker_sync_raw` — the response bodies of a run, stored as text exactly as received, with a SHA-256.
- `broker_source_transaction` — one per source transaction, unique on (connection, source transaction id).
  Numeric columns are `Numeric(28, 10)`. Carries the source account id, `posting_date`, `transaction_datetime`
  (nullable), the resolved `trade_date` with `trade_date_source`, first / last seen run, a `state`
  (`staged` / `matched_existing` / `posted` / `ignored` / `review` / `error`), a reason, and nullable links to
  the ledger row it became or matched.
- `broker_source_holding` — holdings per run (quantity, cost basis, institution price and its date).

Raw bodies and staged rows hold real account data. They live in the database only.

### Token encryption

- Fernet from `cryptography` (new pinned dependency of the service).
- The key is a file outside the repository and outside the database, mode 600, named by
  `BROKER_TOKEN_KEY_FILE`. Database dumps therefore contain ciphertext only.
- The key needs its own backup. Losing it loses the token, and re-linking would then need a new Item.
- Tokens are never passed to the logger; the HTTP helper logs endpoint, status, `request_id` and error code only.

### Linking (ops command line)

`python -m app.cli.broker_sync link|complete|verify|relink|status|accounts|confirm-history`.

- **Preflight, before any link token is created**: the key file is readable with the right mode; a value
  encrypts and decrypts back to itself; the database accepts a write (the `pending` connection row that will
  carry this link session is inserted and committed). Any failure stops the command before Plaid is called.
- Link config: the products of the connection's purpose (`["investments"]` for a brokerage), Hosted Link. The
  command prints the URL; a person opens it and logs in.
- At the login page the operator selects the brokerage account(s) only and leaves every "additional
  information" box (account holder name and role, account and routing number) unchecked. The command prints
  this reminder next to the URL.
- Environment comes from `PLAID_ENV` (`sandbox` by default). A production link additionally needs an explicit
  `--new-production-item` flag, and the command prints how many connections already exist before it proceeds.
- `complete` reads the public token from `/link/token/get` and exchanges it. The order after the exchange is
  fixed:
  1. encrypt the access token and item id, write them to the connection row, commit, read the row back and
     decrypt it; status becomes `unverified`;
  2. only then call `/item/get`.
  A network error, a timeout, a 5xx or a rate limit at step 2 leaves the stored token in place with status
  `unverified`; `verify` repeats step 2 later. A token is never dropped because a later call failed.
  If the exchange call itself times out, the same public token is exchanged again while it is valid; no new Link
  session is opened. (Whether a repeated exchange returns the same Item is to be checked in Sandbox.)
- `verify` also checks that the Item really has `investments` among its products and that no product outside
  the purpose was billed. Otherwise the connection stays `unverified` and the command reports what it found.
- `relink` creates an update-mode link token from the stored access token. It never creates an Item.
- A Link failure is reported with Plaid's error code and the command exits. Nothing retries on its own, and no
  other product set is tried in its place.

### History status

- After `verify`, poll `/investments/transactions/get` with growing gaps and a total time limit.
  `PRODUCT_NOT_READY` is the only wait state; any other error stops the run and is stored with its code.
- The first successful fetch reads every page and writes `history_ready_at`, `earliest_trade_date` and
  `total_transactions`. `history_status` is **always `partial`** at this point.
- While `partial`, the full 24-month window is fetched again every day and upserted by source transaction id.
  Each run records count and earliest date.
- `confirm-history` prints, for the last runs, the earliest date, the total count and the holdings differences
  (see "Validation"). Only the owner's confirmation on that output sets `complete`.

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
  orphan every stored fingerprint and let a re-upload double book. Re-uploading a CSV whose rows were stored
  before the widening must create zero rows.
- Comparisons use named tolerances kept in one module (quantity, price × quantity against amount, money totals).
  Equality on Plaid amounts is wrong because of the float noise noted above.

### Dates

Plaid's `date` is the posting date, for a trade normally the settlement day. It is not a trade date.

- Staging stores `posting_date` and `transaction_datetime` in separate columns and never copies one into the
  other.
- `trade_date` on a staged row is resolved, with its origin in `trade_date_source`:
  - `matched_ledger` — the row matched an existing ledger row; the ledger's trade day is kept.
  - `source_datetime` — `transaction_datetime` is present; the trade day is its US market-local date.
  - `owner_confirmed` — neither applies. The row goes to `review` with a proposed day (posting date minus the
    settlement cycle on the market calendar) and is posted only after the owner accepts or corrects it.
  A row is never posted with the posting date standing in as trade date without that confirmation.
- A US market calendar (weekends plus exchange holidays, a table in the repository) is added for the
  settlement arithmetic. Candidate trade days for a posting date are the market days from the posting date back
  to two market days before it.

### Where each kind of row goes

| Source row | Ledger target | Notes |
|---|---|---|
| buy / sell | `transactions` | fees from the source `fees`; trade date per "Dates" |
| dividend | `broker_cash_flows` type `dividend_cash`, and the matching `dividends` row | see below |
| withholding / non-resident tax | `broker_cash_flows` type `fee` (negative), and `dividends.tax` of the paired dividend | same booking the IB Flex import uses for withholding tax |
| interest | `broker_cash_flows` type `interest` | |
| account or other fee | `broker_cash_flows` type `fee` (negative) | |
| cash deposit / withdrawal | `broker_cash_flows` type `deposit` / `withdrawal` | |
| internal sweep between sub-accounts | none (`ignored` with reason) | same rule the Firstrade CSV import applies |
| transfer of securities, corporate action | none (`review`) | no automatic booking; the IB Flex import refuses these too |
| anything unmapped | none (`error`) | |

Posting uses the same commit functions as the file imports, so cash legs, FX back-fill and recalculation behave
the same way.

**Cash flows already in the ledger.** Every existing `broker_cash_flows` row of that broker is a match
candidate, whatever wrote it. Match key: type, currency, amount at the stored scale, and a date inside the
market-day window around the posting date. One-to-one → `matched_existing`, nothing inserted. A candidate in
the window with the same type but a different amount (for example a dividend stored net where the source
reports gross plus a tax row) → `error` for the owner, not a new row.

**Dividend rows.** `dividends` rows for US symbols come from `foreign_dividend_service` (source `yfinance`, an
estimate by ex-dividend date, gross, tax 0) or from a hand edit (`manual`). A source dividend never inserts a
second `dividends` row for the same payment:

- it is paired with the `dividends` row of the same symbol whose ex-dividend date is the latest one before the
  posting date and inside a bounded window;
- a `yfinance` row is then confirmed in place: amount and tax as the broker reports them, receipt date = posting
  date, source changed so the daily job stops rewriting it (the job only touches rows whose source is
  `yfinance`);
- a `manual` row is left as it is and the difference, if any, is reported;
- no pairable row → `review`. A `dividends` row needs an ex-dividend date and Plaid does not supply one, so none
  is invented.

### Matching against the existing ledger

The candidates are **all ledger rows of that broker**: CSV imports, Flex imports, hand-entered rows and rows
posted from an earlier connection.

1. Key first on broker, symbol, side, quantity and price (quantity and price at the ledger's stored scale).
2. Then the date: the ledger row's trade day must be one of the candidate trade days of the posting date.
3. Exactly one candidate, not already claimed by another staged row → `matched_existing`, linked, nothing
   inserted.
4. No exact candidate, but a similar row nearby (same broker, symbol and side inside the window with a different
   quantity or price, or several rows that could be the same order split or merged) → `error` for the owner. It
   is not treated as a new trade, and fills are never merged automatically.
5. No candidate and nothing similar nearby → a new trade, subject to the trade-date rule above.

Source transaction ids are a second guard, not the first: posted rows carry
`import_fingerprint = sha256("plaid" | broker | source transaction id)`, but a new Item issues new ids for the
same trades, so content matching always runs before an insert.

While a broker has an automatic connection, a CSV upload for that broker is answered with a warning that names
the connection, and its rows are checked against staged rows before anything is written.

### Rows that disappear

Plaid removes a cancelled transaction from later answers; `cancel_transaction_id` cannot be relied on (it is
stored when present, nothing depends on it).

A staged row is flagged `missing_from_source` only when all of these hold: it was returned by one complete
fetch; a later complete fetch of the same connection and the same source account does not return it; and its
posting date lies inside the date windows of both fetches. An incomplete run, another account, or a date outside
the overlap proves nothing. The flag puts the row in `review`; posted ledger rows are not deleted automatically.

### Validation

Runs as a dry run and prints a report; posting is a second, explicit step.

- Per row: sign and presence of quantity and price, price × quantity ± fees against amount within tolerance,
  fees, currency.
- Dividends and withholding: pair a tax row with its dividend by security and date window; a dividend without
  a resolvable tax row is reported, not assumed tax-free.
- Positions: ledger position before the window plus trades inside the window, against the source holding, per
  security. Every difference is listed with both numbers. Cost basis is compared and reported, never copied.

Reports built from real data stay on the host (mode 600). They are not pasted into a pull request, an issue,
a review brief or a fixture; those get counts and invented examples only.

### Daily job and failures

- A scheduler job (off unless `BROKER_SYNC_ENABLED=true`) fetches holdings and transactions once a day: the full
  window while the history is `partial`, a recent window afterwards.
- `ITEM_LOGIN_REQUIRED` and similar set `status = login_required`, log one warning line for the existing alert
  path, and stop. Repair is `relink` (update mode).
- One attempt per run; the next scheduled run is the retry.

## Delivery

1. **Precision** — the quantity widening and the code listed under "Numbers". No Plaid code.
2. **Connections and staging** — interface, Plaid adapter, tables, encryption, command line with preflight,
   polling, daily job (disabled). Writes staging tables only. Verified against Sandbox from the deployed
   release. No production Item exists before this is merged and deployed.
3. **Validation and posting** — dates, the mapping table, matching, the report, posting. Verified on a database
   clone with the first production fetch before any production write.

The first production connection is decided by the owner and needs an explicit go each time.

## Tests

- Unit tests use invented responses only: pagination, a `PRODUCT_NOT_READY` sequence, a non-wait error, integer
  and 16-digit quantities, a noisy amount, an unknown subtype.
- Precision: a CSV imported while quantity had four decimals, re-uploaded after the widening, creates zero rows.
- Re-link: the same trades under a new connection with entirely new source ids create zero ledger rows.
- Matching: exact one-to-one; posting date one and two market days after the trade day, across a weekend and a
  holiday; a near miss becomes an error and not a new trade; a row with no `transaction_datetime` and no match
  waits in `review`; every ledger origin (CSV, Flex, manual, earlier connection) is a candidate.
- Cash rows: an existing cash flow is matched and not duplicated; a `yfinance` dividend row is confirmed in
  place and not duplicated; a net-versus-gross difference becomes an error.
- Disappearing rows: flagged only inside the overlap of two complete fetches of the same account; not flagged
  for an incomplete run, another account, or a date outside the overlap.
- Linking: each preflight failure stops before Plaid is called; a transient `/item/get` failure keeps the stored
  token; an Item without `investments` stays `unverified`; bank accounts are stored disabled.
- Purpose: a brokerage link token asks for `["investments"]` and nothing optional; a `credit_card` purpose is
  refused as not implemented.
- Endpoint allow-list: a call to an identity, auth, transactions, asset or income path, or to `/item/remove`,
  raises before any request leaves the process; the test also asserts that no such path appears in the adapter.
- Encryption: round trip, wrong key, missing key file.
- The one-automatic-connection rule and the production-Item flag are tested as refusals.
- Sandbox runs are manual and reported with counts; they are not part of CI.

## Open points

- A real OAuth institution with `investments` as the only product is unverified (Sandbox simulates the consent
  page). If production Link is refused, the command stops and reports the error code; the next step is the
  owner's decision.
- Two Items at the same broker are not supported in this version (one automatic connection per ledger broker).
- How a real broker reports withholding tax (separate row or netted), corporate actions and transfers waits for
  real rows; until mapped they are reported and not booked.
- The size of the pairing window between a dividend's ex-dividend date and its posting date is set when real
  rows are available.
