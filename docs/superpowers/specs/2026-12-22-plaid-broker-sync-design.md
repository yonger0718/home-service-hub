# Broker sync through Plaid — design

Date: 2026-12-23 (rev 8). Status: draft for owner review. Service: `stock-portfolio-service`.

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
- No change to `dividends` rows. Per-broker dividend records are a separate design (see "Dividend rows").

## Anti-goals

- Double booking against rows already in the ledger, whatever wrote them.
- Treating a first fetch as the whole history.
- A posting date or an order time silently stored as a trade date.
- A rounding difference absorbed without a trace, or a dust position left behind after a full sale.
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

Each transaction and holding also carries the source's own type of its security (`security_type`), taken from
the security the row names in the same response. It is None when the row names no security, when the response
does not describe that security, or when the source gives no type.

### Cash among the securities

The source lists cash as a security too, and its type `cash` also covers money market funds. One function
(`securities.cash_currency`) decides, and both the position comparison and the row kinds call it:

- A security is plain cash only when its type is exactly `cash` **and** its ticker has the form `CUR:XXX`
  (three capital letters, nothing before or after). `XXX` is the currency.
- Type `cash` with any other ticker is a money market fund and is a position like any other. So is an ETF, and
  so is anything with a `CUR:` ticker whose type is not `cash`.
- No type is "not known". It is never read as cash and never as "not cash"; see the position comparison under
  "Validation".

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
  encrypted item id, institution id, `status` (`pending` / `choice_pending` / `unverified` / `active` /
  `login_required` / `disabled`), `automatic` flag, `history_status` (`partial` / `complete`),
  `history_ready_at`, `earliest_trade_date`, `total_transactions`, `history_confirmed_at`, last sync time, last
  error code, the consent end date with the time it was last read, the reminder already sent and the date it
  was sent for, when the one "needs a login" warning was logged, when the accounts were first listed and when
  account selection was last opened, and, for a link session that returned several Items, its link group and
  how many of its Items are not stored yet.
  A partial unique index allows one `automatic` connection per ledger broker.
  The row also carries its `environment` (`sandbox` / `production`); see "Sandbox and production".
- `broker_connection_account` — the source's accounts under a connection (source account id, mask, name, type,
  subtype) and an `enabled` flag. Only accounts of type `investment` are enabled by default; depository, credit
  and loan accounts on the same login are stored disabled and nothing is fetched or staged for them unless the
  owner enables one. That default applies to the first listing only: an account that appears later is stored
  disabled whatever its type, and an account the source stops listing is disabled and marked `unshared_at`
  (see "Accounts of a connection").
- `broker_sync_run` — one per fetch: kind, window, start / end time, result, error code, row counts (seen, new,
  changed, error), earliest date seen, whether every page was read (`complete_fetch`), the source account ids
  the run asked for, and the gap dates when part of the wanted range could no longer be fetched.
- `broker_sync_raw` — the response bodies of a run, stored as text exactly as received, with a SHA-256.
- `broker_source_transaction` — one per source transaction, unique on (connection, source transaction id).
  Numeric columns are `Numeric(38, 18)`. Carries the source account id, `posting_date`, `transaction_datetime`
  (nullable), `security_type` (nullable, added by migration `k6sectype`), the `trade_date` (set when the row is
  posted) with `trade_date_source`, first / last seen run, a `state`
  (`staged` / `matched_existing` / `posted` / `ignored` / `review` / `error`), a reason, nullable links to
  the ledger row it became or matched, and (both nullable, added by migration `l7postbatch`) `posting_batch_id`,
  the batch that posted it, and `posted_digest`, a SHA-256 over the columns of the ledger row as it was written. Amount, currency and posting date may be NULL only in state `error`
  (CHECK); such a row keeps the source's own row in `raw_json`.
- `broker_posting_batch` (migration `l7postbatch`) — one per confirmed write to the ledger: connection, the
  transactions fetch and the holdings fetch it was planned from, the confirmation value, the number of rows
  posted, when it was written and, once undone, when that was. See "Posting".
- `broker_declared_holding` (migration `m8declhold`) — the owner's statement of a holding at a broker without a
  connection, with the adjustment row written on it: broker, symbol, market, the declared quantity, the day the
  statement is about, the reason, who stated it, the ledger position before, the digest of the ledger it was
  planned on, the confirmation value, the id of the adjustment row (no foreign key) and when it was recorded.
  Add-only. See "Declaring a holding without a connection".
- `broker_source_holding` — holdings per run (quantity, cost basis, institution price and its date, and the
  nullable `security_type`), with the same `state` / `reason` / `raw_json` error-row rule as transactions
  (quantity and currency may be NULL only in state `error`).

**`security_type` on rows stored before the column existed.** The migration adds the column empty and rewrites
no row. The next sync fills it: holdings are stored anew by every fetch, and a transaction that is seen again
gets the type the source sends now.

- Filling an empty type is not a source change. The row is not counted as changed, and a row that was posted,
  matched, ignored or sent to review is not marked `source changed` for it. Its type is filled, nothing else.
- A type that was stored and now differs (or is gone) is a source change like any other field.
- The internal kind is left out of the change check: it follows from the compared fields. For a row still
  `staged` it is set again from what is known now (a transfer stored without a type becomes a deposit once
  the type arrives, see below); in any other state it stays what it was when the row was dealt with.

Raw bodies and staged rows hold real account data. They live in the database only.

### Sandbox and production

Sandbox and production connections share the tables, so the row itself says which one it is and the rules
hang on that.

- `environment` is written when the connection row is created, which is before a link token exists (the
  `pending` row of the preflight). It is never changed afterwards: the model refuses an update and a database
  trigger rejects one that bypasses the model.
- `automatic` can be true only on a `production` connection. A database CHECK constraint enforces it; the code
  does not rely on its own checks alone. A Sandbox connection therefore never takes a broker's automatic slot,
  and the daily job, which runs automatic connections only, never fetches Sandbox data. A Sandbox connection is
  synced by hand.
- Every call to Plaid for an existing connection first compares the connection's environment with the one the
  client was built for and stops before the request when they differ. A token is never sent to the other host.
- **Only a `production` connection may post.** Posting, the rounding adjustment and every other write to a
  ledger table refuse a connection whose environment is not `production`, before any ledger row is touched.
  Sandbox rows may be staged, matched and reported; they can never become ledger rows.
- Sandbox verification of a release runs against a copy of the database, not the production database, so
  invented rows do not sit in the production staging tables.

### Token encryption

- Fernet from `cryptography` (new pinned dependency of the service).
- The key is a file outside the repository and outside the database, mode 600, named by
  `BROKER_TOKEN_KEY_FILE`. Database dumps therefore contain ciphertext only.
- The key needs its own backup. Losing it loses the token, and re-linking would then need a new Item.
- Tokens are never passed to the logger; the HTTP helper logs endpoint, status, `request_id` and error code only.

### Linking (ops command line)

`python -m app.cli.broker_sync link|complete|choose|verify|relink|status|accounts|sync|runs|positions|`
`confirm-history|confirm-residue|remove-residue-adjustment|declare-holding|post|undo-post`.

- **Preflight, before any link token is created**: the key file is readable with the right mode; a value
  encrypts and decrypts back to itself; every access token already stored decrypts with the key in use; the
  database accepts a write (the `pending` connection row that will carry this link session is inserted and
  committed). Any failure stops the command before Plaid is called.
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
  session is opened. (Checked in Sandbox on 2026-12-22: exchanging one public token twice returned the same Item
  and the same access token both times.)
- `complete` never replaces a stored access token: asked again for a connection that already holds one, it
  refuses before any call.
- The public token expires 30 minutes after the login, and the Item exists (and counts) from the login on. The
  `link` output says to run `complete` right away. A refused exchange is reported with its code and the
  command says not to start another link.
- **Several Items from one link session.** The person is told to log in once. If the session still returns more
  than one public token, every one is exchanged and stored encrypted, one commit per Item, and none is used: the
  rows wait in `choice_pending` (the first row plus one new row per extra Item, same broker and environment).
  `complete` may be run again and stores only what is missing (an Item is recognised by its item id). The
  command lists each candidate by row number, institution and account masks. `choose --connection N` makes that
  one `unverified` and runs `verify`; the others become `disabled` with their tokens kept, since each Item
  counts against the allowance whether it is used or not. While a token of the session could not be exchanged,
  `choose` is refused: choosing ends the session, and that Item could then never be stored. `complete` is run
  again first (at once: the tokens stop working 30 minutes after the login). Only when that can no longer
  succeed does the owner pass `--abandon-unexchanged`; the Item that was not stored still counts. The session
  is marked unresolved in the same commit that makes it `choice_pending`, before the first exchange, and the
  mark is lowered only at the end of a whole round; a command that stops midway therefore leaves a session
  that cannot be chosen from. No number on record counts as unresolved.
- One command at a time per link session: `complete` and `choose` take the connection's lock, read the row
  again under it and refuse (`LinkBusy`) when another command holds it.
- A request id or error code from an answer goes into log lines and exception text only if it is a short
  identifier (an error type or code: upper-case words joined by underscores), is not shaped like one of the
  API's tokens, and does not echo anything that was sent in the request. The comparison ignores case and works
  in both directions. A secret (the credentials, and the token fields of the body) is matched by any 6
  characters of its secret part, so a piece, a piece inside something longer and a re-cased copy are all
  caught; every other string of the body is matched whole. Otherwise the value is dropped. Fewer than 6
  characters of a secret cannot be ruled out and are of no use to anyone.
- The login address is shown on a terminal only. `link` and `relink` check that their output is a terminal
  before anything is created and refuse otherwise, so the address cannot end up in a file or a log by
  redirection.
- What is left open: if writing the exchanged token fails (the database goes away between the exchange and the
  commit), the token exists nowhere. The row is still `pending` with its link token, so `complete` run again
  within the 30 minutes exchanges the same public token again, which returns the same Item and token.
- `verify` checks, in this order: the Item reports no error (a login-type error sets `login_required`); the
  Item's institution is the one on record for the ledger broker (SCHWAB `ins_11`, FIRSTRADE `ins_120188`; a
  different one, none, or a broker without an entry leaves the connection `unverified` and not automatic, with
  expected and actual printed); the Item has `investments` among its products and no product outside the
  purpose was billed. Whatever the outcome, the stored token is never cleared.
- `relink` creates an update-mode link token from the stored access token. It never creates an Item, nothing is
  exchanged afterwards and the access token stays the same; the next step is `verify`, and `complete` refuses.
- A Link failure is reported with Plaid's error code and the command exits. Nothing retries on its own, and no
  other product set is tried in its place.

### Accounts of a connection

- Every fetch names the enabled accounts in the request (`options.account_ids`); a request without the list
  cannot be built. Nothing is asked for an account that is not enabled.
- `relink --select-accounts` opens update mode with `update.account_selection_enabled = true` and no
  `products`, for sharing one more account of the same login. The command reminds the person to keep every
  account that is already shared ticked: an account left unticked stops being shared.
- `verify` then lists the accounts again. An account that was not there before is stored **disabled**,
  investment account or not; the owner enables it with `accounts --enable`. An account that is no longer
  listed is disabled and marked `unshared_at`; its row, its staged transactions and its holdings stay, and it
  cannot be enabled again until the source lists it again.
- "First listing" is a recorded fact (`accounts_listed_at`), not "there are no rows yet". The default that
  enables investment accounts applies only to a first listing with no account selection opened before it. An
  empty first answer, or `relink --select-accounts` before the first listing, leaves every later account
  disabled.
- An answer without an account list is an unreadable answer (`verify` says to try later and changes nothing);
  it is never read as "no accounts".
- A run records which accounts it asked for. A run says nothing about an account it did not ask for.

### Authorization and token lifecycle

**Consent end date.**
- `/item/get` carries `consent_expiration_time`. `verify` and the daily job read it and store it on the
  connection together with the time of the check.
- `status` shows the date. No date from the source is shown as "not provided"; it is never treated or shown as
  "does not expire". A connection whose Item has never been read shows "not checked yet".
- Reminders: 30, 7 and 1 days before the date the daily job logs one warning line
  (`broker_sync.consent_expiring`: connection, broker, days left, date) for the existing alert path. One per
  threshold per date: the connection remembers the smallest threshold already sent and the date it was for. If
  the job missed days, the threshold now reached is sent once and the larger ones are not sent late. A
  different date starts over; a date that goes missing for a day and comes back the same does not.
- A reminder is claimed in the database first, in one conditional update, and logged only after that claim is
  committed. Two jobs at once send one. If the process dies between the commit and the log line that one
  threshold is lost; it is never sent twice. The claim holds only while the stored date is still the one the
  job read, so a job overtaken by another that stored a newer date cannot put the old one back.
  Every `active` connection is covered, also one that is not the automatic source.
- The three warning lines of this feature (`broker_sync.consent_expiring`, `broker_sync.login_required`,
  `broker_sync.history_gap`) reach the owner only through alert rules that match them, and the first one is
  written only by the daily job. Adding the three rules and turning the job on are deploy steps; until both
  are done nothing is sent.

**A connection that needs a login.**
- Going to `login_required` logs the one warning line for the alert path, and marks the connection
  (`login_alerted_at`). While the mark is set no further warning is logged, also when the connection comes
  back through `verify` and is refused again at the fetch the same day. A complete sync clears the mark. The
  mark is set with one conditional update and the line is logged only by the job that set it.
- Each day, before anything else, the job looks at every `login_required` connection again: one `/item/get`.
  If the Item still reports an error nothing more happens: no fetch, no second warning. If the error is gone,
  `verify` runs in full, and only a `verify` that passes makes the connection `active`; it is then synced in the
  same run.
- For an `active` connection the daily `/item/get` comes before the fetch; a login error there, reported in
  the Item or as the answer itself, sends the connection to `login_required` and nothing is fetched. Any other
  failure of that call lets the sync run and report its own result.

**Catching up after a repair.**
- Order after `relink`: `verify`, then `sync`.
- The fetch window starts 14 days before the last successful sync when that is further back than the normal
  window (90 days once the history is confirmed, 24 months before), and ends today. Rows are upserted by source
  transaction id, so the overlap adds nothing twice.
- The source keeps about 24 months, counted as 730 days. If the last successful sync is older than that, the
  days from that day to the day before the window cannot be fetched: every run records them as a gap and
  `sync` prints it. The gap is never silently skipped.
- The connection changes only when a fetch with a gap **succeeds**: then `history_status` goes back to
  `partial` and one warning line is logged (`broker_sync.history_gap`). A failed fetch changes nothing; the
  next run finds the same gap, because the last successful sync has not moved. Only the owner sets the history
  back to `complete`, after filling the gap from statements.
- "Today" and "the day of the last successful sync" are days of Asia/Taipei, for the scheduled job and for the
  command alike.

**A leaked access token** (designed, not built).
- `/item/access_token/invalidate` returns a new access token for the same Item and makes the old one useless at
  once. It is not on the allow-list of the normal client.
- A separate `rotate-token --connection N` command builds its own client whose allow-list holds that one path
  and nothing else; no other code path can reach it.
- Order: preflight (key file, round trip, the stored token decrypts) → take the connection's sync lock → call
  invalidate → encrypt the new token, write it, commit, read it back and decrypt it → `verify`.
- The dangerous moment is between the answer and the commit: the old token is already dead and the new one
  exists only in memory. So the new token is first written to a second column (`pending_token_enc`) and
  committed, then moved over the old one in a second commit; a crash in between leaves the new token readable
  and the command, run again, finishes the move instead of calling Plaid again. Nothing is retried blindly: a
  timeout on the invalidate call itself is reported as "state unknown", and the next step is `verify` with the
  stored token to find out which token is live.
- The item id does not change. No Item is created or removed.

**Changing the encryption key** (designed, not built).
- The cipher accepts a list of keys (`MultiFernet`): it encrypts with the first and decrypts with any.
  `BROKER_TOKEN_KEY_FILE` names the new key and `BROKER_TOKEN_OLD_KEY_FILES` the old ones, each with the same
  file checks as today.
- `rekey` re-encrypts every stored value (access tokens, item ids, link tokens, a pending token) with the new
  key, one connection per commit, then reads every value back and decrypts it with the NEW KEY ALONE. Only when
  all of them pass does it print that the old key file may be removed. It never deletes a key file itself.
- While a value under the old key remains, the preflight of `link` still passes (both keys are loaded); once
  the old key is taken out of the configuration, the existing preflight check ("every stored token decrypts
  with the key in use") is what catches a re-encryption that was not finished.

### History status

- After `verify`, poll `/investments/transactions/get` with growing gaps and a total time limit.
  `PRODUCT_NOT_READY` is the only wait state; any other error stops the run and is stored with its code.
- The first successful fetch reads every page and writes `history_ready_at`, `earliest_trade_date` and
  `total_transactions`. `history_status` is **always `partial`** at this point.
- While `partial`, the full 24-month window is fetched again every day and upserted by source transaction id.
  Each run records count and earliest date.
- `confirm-history` prints, for the last runs, the earliest date, the total count and the holdings differences
  (see "Validation"). Only the owner's confirmation on that output sets `complete`.
- **`earliest_trade_date` and `total_transactions` are written only by a complete fetch of the whole 24
  months.** Once the history is `complete` the daily fetch reads a recent window; what those days hold says
  nothing about how far the history goes or how much there is, so it leaves both fields (and
  `history_ready_at`) alone. Each run still records its own count and earliest date. The two fields are the
  evidence the owner confirmed against; taking them from a full fetch keeps them exactly that. (Counting the
  staging table instead was considered and not chosen: it would also count rows of accounts that were since
  disabled, error rows, and rows older than the window, none of which the source would return today.)
- **A confirmed history holds for the accounts it was confirmed with.** An account's history counts as
  complete only when a complete fetch of the whole 24 months asked for it and every complete fetch since then
  asked for it too. An account enabled later was never in a full fetch; one that was disabled for a while was
  left out of fetches, and a recent-window fetch does not fill those days.
  - Enabling an account whose history is not complete in this sense sets the connection back to `partial` at
    once, and the command says so. The next sync reads the whole window for every enabled account. Only the
    owner's confirmation sets `complete` again.
  - Disabling an account changes nothing. Switching one off and on again with no fetch in between changes
    nothing either.
  - Enabling and disabling take the same lock as the sync and read the rows again under it. While a sync of
    the connection is running the command is refused and nothing changes: a sync that started without the
    account must not finish as a complete run beside an account that was enabled in the meantime.
  - The same rule is applied by the sync itself for an account that became enabled any other way: it reads
    the whole window, and sets the connection back to `partial` when that fetch succeeded (a failed fetch
    changes nothing).
  - `confirm-history` (posting change) must refuse while an enabled account has no complete history; it is
    listed under "Tests" as required for that change.

### Numbers

- Responses are parsed with `json.loads(..., parse_float=Decimal)`; integers are converted with `Decimal(int)`.
  No value passes through `float`.
- Staging keeps full precision (`Numeric(38, 18)`, wide enough for every digit a JSON float can carry in a
  money or share value); raw text keeps the original digits. A value that still does not fit is never rounded:
  the row is staged in state `error` with the source's own row kept beside it, and the rest of the batch goes on.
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

Plaid's `date` is the posting date. `transaction_datetime` is documented as the time the order was placed.
What the two really carry differs per broker, so the trade day is read by a **rule checked for one broker at a
time** (`trade_dates.TRADE_DAY_RULES`). A broker without a rule gets no trade day: its trades go to `review`.

- Staging stores `posting_date` and `transaction_datetime` in separate columns and never copies one into the
  other.
- A US market calendar is a table in the repository (`us_market_calendar`): weekends, the regular exchange
  holidays with their observed days, Good Friday as a list of dates, and unscheduled closures as a list. It
  covers a fixed range of years; a day outside raises instead of being guessed. It is used only to check a
  date, never to produce one.
- **Schwab** (the only rule so far): the trade day is the date part of `transaction_datetime`, exactly as
  written, with no time-zone conversion. It must equal the market day before `date`, by the calendar. A row
  where it does not, or a row without a datetime, goes to `review`; nothing is estimated. The value has to be
  a date with a time of day and nothing else (an optional zone); a date alone, or a date followed by anything
  that is not a time, is not what was checked and gives no trade day. Both the posting day and the day before
  it must be in the years the calendar covers.
  - Checked by the owner against the broker's own trade confirmations: the date part is the trade date.
  - **Not checked, inferred:** that `date` is the settlement day. That follows from the one-market-day
    settlement cycle and from the source's documentation; the broker's site does not show it. The rule only
    relies on the two dates being one market day apart, which every row seen so far satisfies.
  - The rule applies to Schwab only. Another broker needs its own comparison before it gets a rule.
- The owner confirms trade days in bulk: the posting report lists every row with its trade day, posting day and
  the basis, and the batch's confirmation value covers all of them (see "Posting"). A posted row records
  `trade_date` and `trade_date_source = owner_confirmed`.
- The ledger stores the trade day as midnight UTC of that day, as the file imports do.

The earlier plan of proposed dates (`datetime_suggested`, `cycle_estimated`) and a separate
`confirm-trade-dates` command is dropped: a date that the rule does not explain is not proposed at all.

### Where each kind of row goes

| Source row | Ledger target | Notes |
|---|---|---|
| buy / sell | `transactions` | fees from the source `fees`; trade date per "Dates" |
| dividend | `broker_cash_flows` type `dividend_cash` | `dividends` is compared and reported, never written; see below |
| withholding / non-resident tax | `broker_cash_flows` type `fee` (negative) | same booking the IB Flex import uses for withholding tax |
| interest | `broker_cash_flows` type `interest` | |
| account or other fee | `broker_cash_flows` type `fee` (negative) | |
| cash deposit / withdrawal | `broker_cash_flows` type `deposit` / `withdrawal` | |
| `transfer` / `transfer` of cash coming in | `broker_cash_flows` type `deposit`, stored positive | only under the rule below; every other transfer goes to `review` |
| internal sweep between sub-accounts | none (`ignored` with reason) | same rule the Firstrade CSV import applies |
| transfer of securities, corporate action | none (`review`) | no automatic booking; the IB Flex import refuses these too |
| anything unmapped | none (`error`) | |

**Posted in the first posting version: buy, sell and cash deposit only.** Every other kind goes to `review`
with its reason and is not booked; the table above is the plan for later versions. Rows in state `error` stop
the whole batch (they may be trades that could not be read).

Posting writes the ledger rows itself, inside one transaction (see "Posting"). It does not go through the file
importers' commit functions: those commit per file and start a recalculation. Cash legs do not apply (they
exist for TWD rows only). The exchange rate of a row is the stored rate of its day or of up to seven days
earlier, as the file imports read it; a day without one stops the batch instead of being back-filled.
Recalculation of snapshots is a separate step after a write (`POST /api/portfolio/imports/recalc`).

**A transfer that is a deposit.** A broker may report money paid into the account as type `transfer`, subtype
`transfer`, with the cash security attached. Such a row gets the kind `deposit` when all of
these hold; the adapter decides while it parses the row, where it can still see whether the row names a security:

- type and subtype are `transfer` / `transfer`;
- the row's currency is USD;
- the quantity is exactly 0;
- the amount is negative (the source's sign for money received); the cash flow stores it as a positive amount;
- the row names no security, or names plain cash (see "Cash among the securities") whose currency is the row's
  own.

Everything else keeps the kind `unknown` and goes to `review` when posting exists: a positive amount (no real
withdrawal has been seen in this form, so it is not assumed to be one), any quantity other than 0, any security
that is not plain cash, cash in another currency than the row's, a security whose type is not known, and a
security id the response does not describe.

A deposit is booked as a `broker_cash_flows` row of type `deposit` on the posting date, amount positive. The
accounting service is not written to: the transfer that funded the account lives there already, entered by
hand, and stays as it is. The posting report only looks it up (see "Posting", accounting cross-check).

**Cash flows already in the ledger.** In the first posting version a cash flow of any broker with the same
type, currency and amount within three days of the deposit sends the deposit to `review` (see "Look-alikes in
the ledger"). Automatic matching (`matched_existing`), and the net-versus-gross case of dividends, come with
the kinds that need them.

**Dividend rows.** `dividends` has no broker column. Its US rows come from `foreign_dividend_service` (source
`yfinance`), which computes one row per symbol and ex-dividend date from the shares held across **all**
brokers, or from a hand edit. One broker's dividend is therefore only a part of such a row, and writing a
broker's amount or tax into it would be wrong whenever a second broker holds the same symbol.

In this version the source never inserts, updates or re-labels a `dividends` row:

- the dividend and its tax are booked as cash flows only (table above);
- for information, each source dividend is paired with the `dividends` row of the same symbol whose ex-dividend
  date is the latest one before the posting date inside a bounded window, and the report shows both: the
  broker's gross, tax and net next to the row's amount, with a note when other brokers also held the symbol at
  that ex-date (so the two numbers are not expected to be equal);
- no pairable row is reported too. Nothing is created: a `dividends` row needs an ex-dividend date and Plaid does
  not supply one.

Per-broker dividend records (and with them the broker-confirmed stage of the two-stage dividend plan) are a
separate design. That design also has to show that no report adds `broker_cash_flows` dividend rows and
`dividends` rows together; today the first feeds broker cash balances and the second feeds dividend income.

### Look-alikes in the ledger

The first posting version never decides on its own that a staged row *is* an existing ledger row. It only
decides that it *might be*, and then does not post it.

A ledger row **looks like** a staged trade when it has the same symbol, the same side, the same quantity at
four decimals (half up, the scale of file-imported rows) and a trade day within three calendar days. A cash
flow looks like a staged deposit when type, currency and amount (four decimals) are the same and the dates are
within three days. Adjustment rows (`adjustment_kind`) never look like anything.

The candidates are the ledger rows of **every broker**, not only the connection's: a trade entered under the
wrong broker, or by hand without one, is a duplicate too. What a look-alike means depends on what wrote it:

| The look-alike ledger row | Meaning | Result |
|---|---|---|
| was written by broker sync for another source row of this connection, **and one complete fetch returned that source row and the waiting row together** | two ids in one answer are two trades (a buy of the same size two days running) | not a look-alike; the row is posted |
| was written by broker sync for a source row of this connection that no complete fetch returned together with the waiting row | the source may have handed out a new id for the same trade | `review`; cannot be accepted |
| was written by broker sync for a row of another connection | the account was linked again | `review`; cannot be accepted |
| any other row: file import, hand entry, any broker | may be the same trade entered another way, or a coincidence | `review`; the owner may accept the staged row as a trade of its own (`post --accept ROW`) |

"Returned together" is read from the two fetches known to have returned each row, its first and its last
(`first_seen_run_id`, `last_seen_run_id`): the rows share one, and that fetch is a complete transactions fetch
of the connection. That the posted row was *not proven gone* is deliberately not enough. Nothing is ever proven
about a row an incomplete fetch returned last, or about a date outside the later windows; a round trip that
came back under new ids would then be posted a second time, and since its shares and cash can add up to
nothing, no later check would see it. The price is a delay in one case: a second trade alike that the latest
complete fetch did not return together with the first waits in review until a complete fetch returns both.

A staged row whose fingerprint is already in the ledger is the same source id written before: `review`, not
acceptable. The ledger's unique constraint on the fingerprint is the last guard behind all of this.

A row sent to review for a look-alike among **this broker's** rows is taken to be in the ledger already, as
that row: its shares and cash are not expected to be missing when the batch is checked. A look-alike at another
broker leaves the row counted as missing from this broker's ledger.

Accepting is part of the batch: the accepted ids enter the confirmation value, so a report made without them
cannot be used to write with them.

Source transaction ids are a second guard, not the first: posted rows carry
`import_fingerprint = sha256("plaid" | broker | source transaction id)` (cash flows:
`sha256("plaid" | "cash" | broker | source transaction id)`), but a new Item issues new ids for the same
trades, so the content check above always runs before an insert.

Later versions: linking a staged row to the one ledger row it equals (`matched_existing`) and the finer rules
for near misses. Neither is built.

#### File uploads for a synced broker

The file importers do not know the source's fingerprints: a file with trades that broker sync has posted, or
will post, would add them a second time. So a broker has one way in. The upload routes for trade files
(`POST /api/portfolio/imports/csv`, `/imports/transactions`, `/imports/ib-flex`) answer 409 and read nothing
into the ledger when the file's broker

- has an automatic connection, whatever the connection's status (an expired login is repaired with `relink`,
  not bridged with a file), or
- has rows that broker sync fetched through a production connection, in whatever state (waiting, posted, set
  aside), also when that connection is no longer the automatic one. This is the rule that holds while things
  change: a posting under way, or a connection that loses `automatic` in the middle of one, leaves the
  fetched rows where they are.

The broker is the one the file format books under (a Cathay export: `TW_CATHAY`; a file of no known broker:
`TW_MANUAL`) and, after parsing, every broker a row is stamped with. A dry run is refused like a real upload:
its counts would promise an import. Each refusal is one warning log line (route, broker, connection id, cause;
nothing from the file).

The check and the switch to broker sync cannot overlap. An import takes its broker's way-in lock (shared, a
PostgreSQL advisory lock on a connection of its own) before the check and keeps it until its last commit;
`verify` makes a connection automatic only while it holds that lock exclusively, and otherwise leaves it
manual with the reason "a file of broker X is being imported right now; run verify again when it is done".
So by the time a connection is automatic, every file that passed the check is in the ledger, where the
look-alike check of the posting sees its rows. A file that arrives during the switch gets 409 "is being
switched to broker sync right now". Neither side waits.

`BROKER_FILE_UPLOAD_ALLOWED` (comma-separated ledger broker names, unset by default) lifts the refusal for the
brokers it names. It is read from the service's environment; no request parameter and no API token can lift
it. With it set, the look-alike check above is the only guard left: rows from the file put the source's
matching rows into `review`.

Not covered: the dividend file route (dividend rows carry no broker), the statement importers for the Taiwan
brokers (automatic sources of their own, no connection), and a trade entered by hand through the API.

### Posting

`post --connection N` reports; `post --connection N --confirm VALUE` writes. Both run the same code: the batch
is written inside the session's transaction, the ledger is measured, and then the transaction is rolled back
(report) or checked and committed (write). The "after" figures of a report are therefore what the write
produces. A report leaves no row behind; it does use up values of the id sequences, so ledger ids show gaps.

**Who may post.** A connection that is `production`, `active`, the broker's `automatic` source, with
`history_status = complete`, of a broker that has a ledger mapping (`BROKER_LEDGER`: market and currency; only
Schwab → US, USD). Its latest transactions fetch and its latest holdings fetch must both be complete and must
have asked for exactly the enabled accounts. Further blockers: a staged row in state `error`; a posted row
whose ledger row no longer exists; a row an undo left with values the source has since replaced (see "Undo");
a day without a stored exchange rate; an accepted id that names no waiting
row or a row without an acceptable look-alike. `BROKER_SYNC_ENABLED` plays no part: it only switches the
scheduled job.

**Which rows.** The connection's rows in state `staged` or `review`, of enabled accounts. Rows in `review` are
judged again every time, so a row whose doubt is gone (a type learnt by a later sync, an accepted look-alike)
is posted by the next batch. A sync that finds a changed source row puts a `review` row back to `staged` with
the new values, and lets the kind of a `review` row follow a type learnt later.

**A row is posted only when nothing about it is in doubt.** Otherwise it goes to `review` with every reason:

- kind other than buy, sell, deposit;
- a later complete fetch no longer returned it (`runs_proving_absence`);
- an undo put it back while the source had changed it (see "Undo");
- a trade: no symbol; a ticker with a dot (the ledger's readers group rows by the ticker up to its first dot,
  so such a ticker is neither posted nor ever written cut short); security type missing or not `equity` /
  `etf`; currency not the broker's; quantity, price or amount missing or with the wrong sign; no trade day by
  the broker's rule; a look-alike;
- a number with more digits than the ledger column keeps, after the point (quantity 8, price 4, fees 2,
  deposit amount 4) or before it: nothing is rounded on the way in, and a value the column would refuse does
  not fail the whole batch at the write;
- price × quantity ± fees differing from the amount by more than half a cent (`AMOUNT_HALF_CENT`);
- a deposit: amount not negative, a quantity, currency not the broker's, a look-alike.

**What is written.** A buy or sell: one `transactions` row, LONG, with the source's quantity, price and fees,
tax 0, the broker's market and currency, the trade day, the stored exchange rate and the fingerprint. A
deposit: one `broker_cash_flows` row. The staged row becomes `posted`, linked to its ledger row, with the batch
id. One `broker_posting_batch` row records the connection, both fetches, the confirmation value and the count.
Rows that go to review get state `review` and their reason in the same transaction. Day-trade flags of the
touched symbols and days are recomputed as every other write does.

**The report** shows, on the terminal only: every row to write with every column the ledger row gets, by
name (symbol, market, name, side, quantity, price, currency, exchange rate, trade day, fees, tax, broker,
fingerprint), followed by the source's posting date, the basis of the trade day and the source's amount; every
row to review with its reason; per symbol the ledger position before and after against the source; the broker's cash before and
after against the source's cash; realized P&L before and after, for the broker and for all brokers, and every
realized event that appears or gets another figure. Realized cost is pooled per symbol across brokers, so a
buy posted here can change the figure of a sale at another broker; those events are listed with their broker.

**Checks on the ledger the batch leaves** (a report shows a failed one as a blocker and prints no confirmation
value; a write is rolled back):

- every position line of the connection is `equal`, except symbols that a row left in review moves shares of.
  The comparison has to be with the holdings fetch the batch was planned from;
- cash: `source cash − (ledger cash + source rounding + cash of rows left in review)` is zero. Ledger cash is
  the broker's `broker_cash_flows` plus price × quantity ∓ fees of its trades, the figure the cash account
  shows. The source rounds each trade's amount to the cent and the ledger does not; **source rounding** is that
  difference, summed row by row over the posted rows (the source's amount minus what the ledger makes of the
  row). With it taken out the two sides are the same number, and the allowed difference (`CASH_EQUAL`, a
  hundredth of a cent) does not grow with the number of trades: one cent of real difference stops the batch
  whatever the history. A posted row whose ledger row gives an amount more than half a cent from the source's
  (it was edited) stops the batch by itself;
- which rows count as "left in review" for those two checks: rows the source still returns and the ledger
  lacks. A row that a later complete fetch no longer returned is not in the source's figures and excuses
  nothing. A row in another currency moved another balance and is not added to this one. A row taken to be in
  the ledger already (a look-alike among this broker's rows) is not added either; each such row allows half a
  cent more, because the ledger row it stands for was not written from the source's figures;
- for each symbol of the batch, this broker's own rows never sell more than they hold (split-adjusted);
- the positions fetch is usable: no holding without a type, none that could not be read.

**The confirmation value** is twelve hex digits of a SHA-256 over everything the plan and its checks read:

- the connection, both fetch ids, the accepted ids;
- every row to write: every ledger column, the posting date, the basis of the trade day, the source's amount;
- every row to review: its kind, its reasons, whether it counts as in the ledger, whether it is gone;
- the ledger, **every stored column** of: every trade of the broker; every trade and corporate action of the
  batch's symbols at every broker (look-alikes are sought among them and realized P&L pools them — side,
  currency, exchange rate and fingerprint included); every cash flow in the broker's currency;
- the source: every column of every staged row of the connection (so a changed amount, quantity or symbol of
  a row that stays in review counts), the posted rows of other connections, the connection's transactions
  fetches, and every holding of the fetch the positions and the cash are compared with.

A new fetch, a changed source row, a changed holding under the same fetch id, or a ledger change in any of
that makes the value stale; the write then refuses and the report has to be read again.

**All or nothing.** The write takes the connection's sync lock, rolls back whatever the session held, reads the
connection again, locks `transactions` and `broker_cash_flows` against other writers, plans again, compares the
value, writes, checks, commits. Any failure — a refused row, a failed check, an error — rolls the whole
transaction back: no ledger row, no state change, no batch row.

**Never twice.** Running again finds no waiting row. A fetch that returns the same trades under new ids —
whether or not the old ids were proven gone — and a second connection of the same broker end in `review` by
the look-alike rules above, and the ledger does not change. The fingerprint's unique constraint stops whatever would get past them.

**Undo.** `undo-post --connection N` reports what undoing the connection's newest batch removes;
`--batch B --confirm VALUE` does it: the batch's ledger rows are deleted, its staged rows go back to `staged`
(ledger link, trade day and batch id cleared) and the batch gets `undone_at`. A row the source changed while it
was posted goes to `review` instead: staging still holds the values that were posted, and the row is not
offered again until a sync has returned it: that sync takes the source's values, or finds them the same as
staging again, and the row waits. Until then **no batch is planned for the connection at all** (a blocker):
the row's out-of-date symbol and amount must not be taken to explain a difference in a position or in cash.
Only the newest batch that is
not undone can be undone. It is refused when a ledger row of the batch is missing or is no longer what was
written, when a rounding adjustment rests on a symbol of the batch, and when other rows of the broker would
then sell more than they hold. "What was written" is `posted_digest`, taken over the row as the database
returned it at the write: symbol, market, name, type, side, quantity, price, currency, exchange rate, the
full trade timestamp, fees, tax, broker, fingerprint and the adjustment marks of a trade; broker, date, type,
amount, currency, exchange rate, note and fingerprint of a cash flow. An edit of any of them stops the undo
(the day-trade flag is left out: other rows of the day set it). The undo's confirmation value covers the
batch, those digests and the same ledger rows a posting value covers, so a report made before a ledger change
cannot be used after it. An undo report shows the broker's cash before and after and compares it with
nothing: once the rows wait again the source counts what the ledger no longer holds. Same lock, same single
transaction. An undone batch stays in the table as a record; its rows can be posted again as a new batch.
Migration `l7postbatch` (the batch table, `posting_batch_id` and `posted_digest`) refuses to downgrade once a
batch exists.

**Closes after a write.** The scheduled price refresh stores the latest close of the symbols held today, so a
batch that puts trades on past days leaves days without a close, and a snapshot replay values a held symbol at
zero on a day its market was open and no close is stored. After the write has committed and its locks are
released, `post` therefore fills `price_history` for the batch's traded symbols and nothing else: from the
batch's earliest trade day to the last finished session of the symbol's market, the days on which the ledger
held the symbol at the close (every broker together, counted as the replay counts) that the market traded
(`us_market_calendar` for US; for another market the days the history source returns) and that have no row.
The closes come from the service's yfinance history path, asked with no transaction open. It is add-only
(`INSERT ... ON CONFLICT DO NOTHING`): a stored close is never changed, whatever its source, so it can run
beside the price refresh or a replay. A day the source gives no close for is counted as missing and stays
empty. A day is filled only once its session has surely finished, late rather than wrong: a US session counts
as finished at the regular closing time, so the day of a shortened session is filled by a run after that time;
for a market without a calendar a bar dated on the current day or later (read in UTC and where the market is,
whichever is earlier) is never taken, because nothing says that session has ended and an intraday value would
stay as a close for good. Those days are filled by running the command again later. For such a market the
missing days cannot be counted, and the output says for how many symbols that is so instead of saying zero.
It takes neither the sync lock nor the ledger locks. A failure never undoes or fails the post: `post`
prints one warning and the command to run again. `fill-closes --connection N --batch B [--dry-run]` runs the
same step for one batch; nothing runs for an older batch unless that command is called. `post` and
`fill-closes` print counts only (symbols, days filled, days still without a close) and the day from which
snapshots are stale — the batch's earliest ledger day, trade or deposit — with the replay request
(`POST /api/portfolio/history/backfill-networth`, phase `snapshots`). **The replay is never started from
here**; the owner runs it. `undo-post` leaves the closes: they are market data, not part of the batch. One
log line, `broker_sync.closes_filled`, carries the counts: no symbol, no price. The history source is asked
in a quiet mode of its own (`fetch_history(..., quiet=True)`): what it skips is logged as a count and the kinds
of error, without the symbol or the source's message, and the yfinance library's own logger is muted for the
call; every other caller of the history source logs as before. Nothing printed after the write reads a row of
the session again (the connection id is read before it), so a database that goes away during or after the fill
still leaves `post` a success with the command to run again. No alert rule reads the log line.

**Accounting cross-check, read only.** For each deposit in a report the accounting service is asked for
transfers into the account that stands for the broker (`GET /entries?account_id=…&kind=transfer_in` within
five days). The report says: a transfer of the same amount, one of another amount (with the difference), none,
not configured, or not reachable. It decides nothing: amounts are not expected to be equal (the money was
converted from another currency and may have paid fees on the way), and the confirmation value does not
depend on the answer. The write does not call it. A token file that is missing, empty or not text is reported
the same way and never ends the report. It is off unless `BROKER_ACCOUNTING_URL`,
`BROKER_ACCOUNTING_TOKEN_FILE` (a token with read scope) and `BROKER_ACCOUNTING_ACCOUNTS` (`BROKER:account id`
pairs) are all set. Only `GET` is ever sent; an error is reported by its class name.

### Rounding residue

A matched row keeps its four-decimal quantity, while a later trade from this source is posted at eight. A
position bought as 0.4745 (really 0.47445) and sold as 0.47445 leaves +0.00005 in the ledger; the opposite
order leaves a small negative. Neither may be swallowed, and neither may stay.

- **Bound.** Each four-decimal ledger row is within 0.00005 of the fill it records, in the share units of its
  own trade day. A later split multiplies that error: the row's term is 0.00005 × the product of the split
  ratios dated after the row (the same factors the ledger applies when it loads transactions). The bound for a
  broker and symbol is the sum of these terms over the four-decimal rows of that position's history. Adjustment
  rows are not counted.
- **When it is a residue.** The source holding for the symbol is zero (or the symbol is absent from a complete
  holdings fetch), the broker's ledger position is not zero, and its absolute value is within the bound.
  Anything larger is an ordinary position difference and stays in the validation report as such.
- **What happens.** The residue is listed in the validation report with the ledger position, the source holding,
  the bound and the rows involved. Nothing is adjusted on its own. After the owner confirms
  (`confirm-residue`, below), one adjustment row closes the position to exactly zero.
- **Until then.** The difference is repeated in every report and the connection's history cannot be confirmed
  `complete` while a residue is open, so a dust position cannot be forgotten. The one exception is a residue
  that one row cannot close and that the owner has acknowledged (below).
- A position the source still holds is only reported: a difference inside the bound is labelled as rounding,
  with no adjustment offered, because nothing proves which side is exact.

**Where the adjustment row goes.** The two ledger readers treat a short sale of shares differently:
`portfolio_service` lets the running position go below zero, while `realized_pnl_service` sells only
`min(quantity, current_qty)`. A buy added after an oversold sell would therefore repair the holding but leave
the residue in the realized-P&L pool. So the position of the row is part of the rule:

- **Positive residue** (ledger holds a little more than was sold): a zero-price **sell** of the residue,
  ordered directly after the closing sell.
- **Negative residue** (a sell took more than the ledger held): a zero-price **buy** of the residue, ordered
  **before** the first sell at which the broker's running position would go below zero. That sell is found by
  walking the broker's rows for the symbol in ledger order. The buy carries that sell's timestamp; the ledger
  loads rows by trade time, then buys before sells, then id, so the buy is read first in both services.
- The quantity is expressed in the share units of the row's own day, so that after split factors the position
  is exactly zero. When an odd split ratio leaves a residue finer than the eight stored decimals, the quantity
  is rounded so that what is left is below zero and under one storage step; neither reader reports that as held.
- With the adjustment in place, the realized-P&L pool must end at exactly zero. The planner walks the broker's
  rows, stops at zero wherever a sell takes more than is there, as the pool does, and has no plan when anything
  is left. A dip below zero that a later buy makes good is therefore refused however small it is: the pool would
  keep the shortfall for ever. Only the last left-over of an odd split ratio may be below zero.
- Both readers pool a symbol across brokers. The rule is evaluated on the broker's own rows; the effect is
  checked on the pooled result.
- Its cost effect (a zero-cost buy lowers the average cost by a hair; a zero-price sell realises the residue's
  cost as a loss) appears in realized P&L like any other row and is traceable to the adjustment.

**How the adjustment row is marked.** `transactions` gets a nullable column `adjustment_kind`; the only value in
this version is `rounding_residue`. The row also carries a fingerprint derived from broker, market, symbol and
the id of the sell it is anchored to, so the unique index refuses a second adjustment for the same anchor.

- A marked row is never a matching candidate: not for source rows, not for the content matching of a file
  upload, not for the Flex legacy pairing, not for the fingerprint rehash of a Cathay CSV, not for the Firstrade
  sell-fee backfill, and not for the comparison of a Cathay statement with the stored trades of its date. It is
  also left out of the bound. The holdings comparison of a Cathay statement does count it, because the shares it
  moves are part of the position.
- Fetching again, a new connection for the same broker, or uploading a file again cannot produce a second one:
  the position is already zero, so no residue is found, and the anchor fingerprint refuses a duplicate even if
  one were attempted. None of the three can pair a real trade with it, because it is not a candidate.
- If the position is opened and closed again later, a new residue has a different anchor and is confirmed
  separately.
- The builder checks that every validation on the write path accepts a zero-price row; an adjustment is written
  by the service, never through the public create endpoint.
- The public API refuses to change or delete a marked row (HTTP 400), and a request cannot set `adjustment_kind`.
  The symbol-name backfill leaves every row of a symbol that has a marked row alone and lists the symbol as
  unresolved: renaming the trades without their adjustment would open the position again.
- A marked row is deleted by `remove-residue-adjustment` only (below).

**The write guard.** The check that refuses a sell without holdings walks LONG rows in the order the readers
load them: trade time, then buys before sells, then id. Before, it read rows of one timestamp by id and would
have refused the zero-price buy, which is stored after the sell it repairs. SHORT rows are still read by trade
time, then id.

**Confirming a residue.** `confirm-residue --connection N` prints a report and writes nothing. For each residue
it shows the ledger and source quantity, the bound, and the planned row (type, quantity, day) with a
confirmation value of 12 characters, or why one row cannot close it.
`confirm-residue --connection N --symbol SYMBOL --confirm VALUE` writes that row.

- One symbol per call. There is no "all" and no wildcard.
- The value is derived from every column of the row that will be written, also those copied from the anchor
  (name, currency, exchange rate), and from a digest of the ledger it was planned on: the broker's stored rows of
  the symbol (id, type, quantity, time, marker) and the symbol's corporate actions (type, ratio, effective date).
  Any change to one of these since the report makes the value outdated and the write is refused, also when the
  same quantity is planned against the same sell.
- The connection must be `production` and `active`. A Sandbox connection gets the report only.
- Nothing is written while a source holding of the latest fetch could not be read (no symbol, or stored as an
  error row): "the source holds none" is what makes a left-over a residue, and the unread row may be that symbol.
  The same holds while a source holding has no security type yet: a sync comes first.
- The command takes the connection's sync lock. That does not stop an API edit or a file import, so the write
  also locks the `transactions` and `corporate_actions` tables in the same transaction before it reads anything
  (PostgreSQL: `SHARE ROW EXCLUSIVE`; readers go on, other writers wait). A split stored in between would change
  the plan as a trade would. It waits five seconds at most; if the lock cannot be
  had (or the database reports a deadlock), nothing is written and the command says that something else is writing. The commit or rollback releases it.
- Under both locks the row is planned again. Then, in the same transaction: the row is added; the ledger of that
  symbol at the connection's broker is validated, both sides, in split-adjusted shares; the position is compared
  again and must be closed. Any failure rolls everything back.
- The validation walks that broker alone. Pooled, another broker's shares could hide an oversell here, and
  another broker's oversold rows would keep a valid adjustment out. The general write guard still pools brokers.
- A row that must be written together with its adjustment (a sell that takes more than the ledger holds) goes
  into the same transaction. It is stored first, the adjustment is planned from the stored rows, and both are
  kept or neither. The new row carries the source's own quantity, so it adds nothing to the bound.
- The command changes neither `history_status` nor any other field of the connection.

**Removing an adjustment.** `remove-residue-adjustment --connection N --id ROW_ID` prints the row (symbol, type,
quantity, day) with a confirmation value of 12 characters and writes nothing. With `--confirm VALUE` it deletes
that one row.

- The value is derived from the row's id, fingerprint, type, quantity and time.
- Only a marked row of the connection's broker, and only through a `production` and `active` connection. Anything
  else is refused, the report included.
- It takes the sync lock and the table lock described above and deletes in one transaction.
- The ledger is not validated afterwards. It returns to what it was before the adjustment: the residue is open
  again, and a sell the adjustment had covered is oversold again.
- A history that was confirmed `complete` rested on that residue being closed. In the same transaction it becomes
  `partial` again and the command says so; only the owner confirms it again. Nothing else of the connection
  changes.

**A residue one row cannot close.** Two closings with opposite residues are an example: no single row brings
both readers to zero. The same holds when the residue is less than one storage step in the share units of the
anchor's day, because there is no quantity that could be stored, and when the stored quantity would not close it:
for an anchor before a split the quantity is rounded in that day's shares, and the split multiplies what the
rounding leaves. The report therefore applies the comparison's own rule for an equal position to the result of
the planned row, and shows no plan when it fails. Such a residue is refused by `confirm-residue`.
The owner acknowledges it with `confirm-history --connection N --accept-residue SYMBOL --reason TEXT`.

- One symbol per call; there is no way to skip all of them. The reason is required and stored.
- The ledger does not change. The acknowledgement only stops the residue from blocking `complete`.
- It covers the residue only while the symbol's ledger is the one that was acknowledged. The acknowledgement
  stores the digest described above; the quantity is stored for display only. After any change to a row or a
  corporate action of the symbol the residue blocks again and needs a new acknowledgement.
- Only the newest acknowledgement of a connection and symbol counts. If the ledger goes back to a state that was
  acknowledged earlier, with another acknowledgement in between, it has to be acknowledged again.
- A residue that one row can close cannot be acknowledged.
- The digest names each row and each corporate action with the (symbol, market) key the readers pair them by: a
  split moved to another market applies to other rows although its date, type and ratio stay.
- The position line and the digest come from separate queries. The acknowledgement and `confirm-history` therefore
  take the table lock described under "Confirming a residue" before they read, so both describe one state of the
  ledger; a busy ledger means nothing is recorded, and a refusal ends the transaction.

**Declaring a holding without a connection.** A broker whose trades come in as files has no holdings fetch, so
nothing can say "the source holds none" and `confirm-residue` has nothing to compare with. For such a broker the
owner states the holding: `declare-holding --broker B --symbol SYMBOL --confirmed-on YYYY-MM-DD --reason TEXT`
prints a report and writes nothing; the same command with `--confirm VALUE` writes.

- Only a holding of 0 can be declared. The declared quantity is stored, so another value needs no new table,
  but it would need its own planner and is refused for now.
- The statement's day must not be earlier than the symbol's last row at that broker (either side of the
  position) and not later than today: a statement cannot be about shares traded after it.
- A broker that broker sync feeds is refused, by the rule that refuses its file uploads (an automatic connection,
  or rows fetched through a production connection) and without that rule's allow-list: there the source's
  holdings decide, through `confirm-residue`.
- The ledger position must differ from the declared quantity by no more than the bound of "Rounding residue",
  with every row of the position counted at four decimals. A larger difference is a missing or wrong trade and
  is refused. A position that already equals the declared quantity needs nothing and records nothing.
- The row is the one `confirm-residue` would plan (same planner, same marker, same fingerprint, so a closing can
  have one adjustment only, whichever command wrote it). A residue one row cannot close is refused; there is no
  acknowledgement for a broker without a connection.
- The report shows the ledger position before, the bound, the planned row, the position after, and realized P&L
  before and after with each event that differs. As for posting, report and write are one code path: the report
  writes inside a transaction, measures with the real readers and rolls back.
- The confirmation value covers the statement (broker, symbol, market, quantity, day, reason, by whom), every
  column of the row, the digest of the ledger it was planned on, and every stored column of every row of that
  broker and symbol the report read, long and short, the derived day-trade flag included; only the two timestamps
  (`created_at`, `updated_at`) are left out. So a price, fee, rate or flag changed after the report asks for the
  report again, and a value set back gives the earlier confirmation value again. Another reason or another day is
  another value.
- The write holds the broker's way-in lock exclusively (see "File uploads for a synced broker"), without waiting:
  no file of that broker is on its way into the ledger and no connection of it becomes automatic meanwhile. Under
  it the ledger tables are locked as for `confirm-residue`, everything is read and planned again, the adjustment
  row and the record are added, the broker's ledger of that symbol is validated and the position compared again.
  Any failure rolls everything back.
- The record is add-only: nothing updates or deletes a statement, and migration `m8declhold` refuses to go back
  while one exists. The ordinary API changes and deletes the adjustment row as little as any other adjustment
  row. There is no removal command for a broker without a connection.
- Cash, the accounting service and the stored net-worth snapshots are not touched. Realized P&L of the anchor's
  day changes by the residue's worth (the report shows it), so snapshots from that day on differ from a replay
  by that amount until one is run.

### Rows that disappear

Plaid removes a cancelled transaction from later answers; `cancel_transaction_id` cannot be relied on (it is
stored when present, nothing depends on it).

A staged row is taken to be gone from the source only when all of these hold: it was returned by one complete
fetch; a later complete fetch of the same connection and the same source account does not return it; and its
posting date lies inside the date windows of both fetches. An incomplete run, another account, or a date outside
the overlap proves nothing. Posting sends such a waiting row to `review`. A posted row that disappeared keeps its
ledger row: nothing is deleted automatically; the posting report counts such rows in a note, and their ledger
rows count as written under an id that is gone (see "Look-alikes in the ledger").

A fetch is complete only when every page reported the same total, the number of rows read equals that total and
no transaction id came twice. A total that moves while paging, too few or too many rows, a repeated id or a row
without an id ends the run as `pagination_inconsistent` (not complete); its rows stay staged, but it changes no
history field and is never a basis for "missing". The same holds for a run whose answer contains a row with no
account, or a row of an account that was not asked for: such an answer is not what was requested (the row
without an account is kept as an error row; nothing is staged for the other account). A complete run is a basis
only for the accounts it asked for: when an account is disabled or no longer shared, later runs do not ask for
it and say nothing about its transactions.

`runs_proving_absence(row)` is the one place that decides this, and the only thing the posting change may use.
It returns the runs that are later than the run the row was last seen in, complete, asked for the row's
account, and whose window holds the row's posting date; and nothing at all unless the row itself was last seen
in a complete fetch whose window held that date, has a posting date, and is not an error row.

### Validation

Runs as a dry run and prints a report; posting is a second, explicit step (see "Posting" for what the first
posting version checks; the dividend pairing below belongs to a later version).

- Per row: sign and presence of quantity and price, price × quantity ± fees against amount within tolerance,
  fees, currency.
- Dividends and withholding: pair a tax row with its dividend by security and date window; a dividend without
  a resolvable tax row is reported, not assumed tax-free.
- Positions: ledger position before the window plus trades inside the window, against the source holding, per
  security. Every difference is listed with both numbers. Cost basis is compared and reported, never copied.
  - Plain cash among the holdings (see "Cash among the securities") is listed on a line of its own as not
    compared. The ledger keeps cash in the cash accounts, so it is no position line, no difference, and it is not
    counted as a holding that could not be read.
  - A holding without a security type is counted as "type not known, sync first". It is not taken for cash and
    is not a difference, and the symbol it names gets no line at all, on either side: "the source holds none"
    would be a guess. While there is one, `confirm-history` is blocked and no adjustment row is written.

Reports built from real data stay on the host (mode 600). They are not pasted into a pull request, an issue,
a review brief or a fixture; those get counts and invented examples only.

### Daily job and failures

- A scheduler job (off unless `BROKER_SYNC_ENABLED=true`) runs once a day, for connections of its own
  environment only: first the look at `login_required` connections; then the consent date of every `active`
  connection, automatic or not; then the fetch of transactions and holdings, for `automatic` connections only
  (see "Authorization and token lifecycle" for the window).
- `ITEM_LOGIN_REQUIRED` and similar set `status = login_required`, log one warning line for the existing alert
  path, and stop. Repair is `relink` (update mode).
- One attempt per run; the next scheduled run is the retry.
- The job stages and reports; it never posts, and it never loads the posting module (a test holds that).
- What the job says about its own run is in the text of its log lines (`event key=value ...`; the log format
  does not print `extra`), for alert rules that read the service log:
  - `broker_sync.sync_failed connection_id= broker= state= error_code=`: one warning line per automatic
    connection whose sync did not end with a complete transactions fetch and a holdings fetch (`state`: the
    run's result, `incomplete`, or `holdings_<result>`). A sync that found another one running is not a failure;
  - `broker_sync.rows_waiting connection_id= broker= waiting= other= error= posted_changed= new=`: one line per
    automatic connection of the job's environment with a count above zero, every day while there is one.
    `waiting`: staged trades and deposits; `other`: staged rows of other kinds and rows a posting left in
    `review`; `error`: rows staging could not read; `posted_changed`: posted rows the source changed
    afterwards; `new`: rows this run saw for the first time;
  - `broker_sync.failed error=`: the job did not finish its sync or its report (the exception's class name
    only). What the sync committed before stays; the per-connection lines of that run are not written;
  - `broker_sync.finished total= ok= failed= waiting_lines=`: every run that got to its end. `ok` counts
    connections whose sync did its whole job, `failed` the failure lines; a sync that found another one
    running is in neither. A rule that sees no such line for 26 hours reports a job that did not run or that
    failed every time.
  These lines carry ids, the ledger broker name, codes and counts: no symbol, quantity, amount, account id or
  token.
- A failed or incomplete run never moves `last_sync_at`, `history_ready_at`, `earliest_trade_date` or
  `total_transactions`.
- One sync per connection at a time: a PostgreSQL advisory lock taken on its own database connection and held
  until the sync ends, so commits on the working session do not release it and a dead process does. The second
  caller (manual against scheduled) exits at once with `already_running`. The connection's status is read again
  once the lock is held.
- Row problems stay row problems: a row with no currency, a number that does not fit the column, a field that is
  not a number, or a row the database refuses for its data (a data or integrity error) is staged in state
  `error` with its original kept, in its own savepoint, and the batch goes on. Nothing is rounded: digits are
  counted as received, never through a rounding step. Holdings follow the same rule (`state`, `reason`,
  `raw_json` on the holdings row). Any other database error is not a row problem and fails the batch.
- The scheduled sync reads `automatic` again once it holds the lock, together with the status.
- A database error is recorded and logged by its class name (and SQLSTATE) only: the message carries the
  statement's parameters, which are real trades.

## Delivery

1. **Precision** — the quantity widening and the code listed under "Numbers". No Plaid code.
2. **Connections and staging** — interface, Plaid adapter, tables, encryption, command line with preflight,
   polling, daily job (disabled). Writes staging tables only. Verified against Sandbox from the deployed
   release. No production Item exists before this is merged and deployed.
3. **Validation and posting** — in steps:
   - rounding residue (with the `adjustment_kind` column), history confirmation, security types: done;
   - posting of buys, sells and cash deposits with the report, the confirmation value, the look-alike rule and
     the undo: this change. Verified on a database clone with the first production fetch before any
     production write;
   - later: dividends, interest, tax and fees; linking to existing ledger rows.

The first production connection is decided by the owner and needs an explicit go each time.

## Tests

- Unit tests use invented responses only: pagination, a `PRODUCT_NOT_READY` sequence, a non-wait error, integer
  and 16-digit quantities, a noisy amount, an unknown subtype.
- Precision: a CSV imported while quantity had four decimals, re-uploaded after the widening, creates zero rows.
- Re-link: the same trades under a new connection with entirely new source ids create zero ledger rows.
- Environments (required for the posting change): posting from a Sandbox connection is refused and the ledger
  tables are unchanged, with every other condition for posting met; the same staged rows under a production
  connection post; the rounding adjustment is refused for a Sandbox connection too; changing `environment` on an
  existing row fails in the model and in the database; `automatic` on a Sandbox row violates the constraint.
- History per account (required for the posting change): `confirm-history` is refused while an enabled account
  has no complete 24-month fetch behind it; "missing from the source" is decided only through
  `runs_proving_absence`.
- Market calendar: the weekday closures of four years equal the published lists; the day before across a
  weekend, an observed holiday and the turn of the year; a year outside the table raises, also for the day
  asked about (the first day after the table, the first date of all).
- Trade dates: the date part is taken as written whatever time and zone follow it; a missing or unreadable
  datetime, a date alone, a date followed by something that is no time, a date that is not the market day
  before the posting date (a weekend, a holiday, the same day) and a broker without a rule each give no trade
  day.
- Posting, the report: writes nothing; lists every row with its values; positions, cash and realized P&L before
  and after; the write then produces exactly that. Realized events of another broker that get another figure
  are listed.
- Posting, who may: Sandbox, inactive, not automatic, history not complete and a broker without a mapping are
  each refused with every other condition met and the ledger unchanged; an incomplete or failed latest fetch,
  a fetch of other accounts, an unreadable row and a day without an exchange rate stop the batch.
- Posting, review: every other kind; each doubt about a trade and about a deposit; a row the source no longer
  returns; a row in review is posted once its doubt is gone; rows of a disabled account are left alone.
- Posting, the value: a wrong value, a value from before a ledger change and one from before a new fetch each
  write nothing; a value made without `--accept` does not write with it. The value changes with the side,
  currency, exchange rate, fingerprint or market of another broker's row in a symbol of the batch; with the
  amount, currency, symbol or quantity of a row that stays in review; with the source's amount of a row to
  post; and with a holding's quantity or type under the same fetch id.
- Posting, checks: a position or cash that would not equal the source's, and a sell of more than this broker's
  rows hold, stop the batch; the source's cent rounding is taken out row by row, and one cent of real
  difference stops a batch with ten rounded trades behind it; a posted row whose ledger row no longer gives
  the source's amount stops the batch; a symbol with a row in review is not required to be equal and that
  row's cash is counted; a row the source no longer returns excuses no position and no cash; a row in another
  currency explains no difference in this one.
- Look-alikes: a row of another broker sends the trade to review until accepted; four days away, another
  quantity, the other side, another symbol and an adjustment row do not; a look-alike among this broker's rows
  counts as in the ledger; a cash flow of the same amount nearby sends the deposit to review; two source rows
  alike are two trades once one complete fetch returned both, and not before; rows last seen in an incomplete
  fetch do not hide the same trades under new ids.
- Never twice: a second run posts nothing; the same rows under new ids, the same id under a second connection
  and new ids under a second connection are not posted and cannot be accepted, and the ledger is unchanged;
  a fingerprint that is already in the ledger refuses the whole batch.
- All or nothing: a failure after every row was flushed leaves no ledger row, no state change and no batch;
  the write waits for a running sync; the connection is read again under the lock.
- Undo: the report changes nothing; the newest batch only; refused with a wrong value, when a ledger row was
  edited or deleted, under a rounding adjustment, and when later rows sold the shares; afterwards the rows can
  be posted again.
- Accounting cross-check: off without its settings; same amount, other amount, none; a failed request and an
  unreadable answer are reported and never raised; only `GET` is sent; the answer changes neither the rows nor
  the confirmation value; the write does not call it.
- Sync and review rows: a changed source row puts a review row back to `staged`; an unchanged one stays in
  review; a posted row is only marked.
- Migration `l7postbatch`: creates what the models describe, leaves rows alone, goes back while no batch
  exists and refuses once one does, an undone one included.
- Later versions (not built): linking to existing ledger rows at one-to-one, the matching scale, cash flows
  matched and not duplicated, the net-versus-gross case.
- Dividends with two brokers holding the same symbol: the source dividend of one broker writes a cash flow for
  that broker only, the cross-broker `dividends` row is byte-for-byte unchanged, and the report shows both
  numbers with the other-holder note.
- Rounding residue: four-decimal buys followed by an eight-decimal full sale are reported and not adjusted; a
  residue beyond the bound is not offered as rounding; an open residue blocks `complete`.
- After confirmation, for a positive and for a negative residue, **both** readers end at zero: holdings quantity
  and cost in `portfolio_service`, pool quantity and cost in `realized_pnl_service`. The negative case fails if
  the buy is ordered after the oversold sell.
- Ordering with several trades on one day: buys and sells sharing a timestamp, the oversold sell not being the
  last row of the day, and a later buy on the same day; the adjustment is read before the oversold sell in each.
- Splits: a four-decimal row before a 10-for-1 split contributes ten times the term to the bound; a residue
  inside the scaled bound is offered, one inside the unscaled sum only is too; an adjustment made after a
  reverse split leaves exactly zero.
- Marker: a marked row is skipped by source matching, by file content matching and by Flex legacy pairing;
  fetching again, a second connection with all-new ids, and uploading the same CSV again each leave exactly one
  adjustment row and match nothing to it; confirming twice inserts once. The Cathay CSV rehash, the Firstrade
  sell-fee backfill and the Cathay statement comparison skip it too; the statement's holdings comparison counts it.
- Pool: a dip under one storage step that a later buy makes good is not planned; it can be acknowledged.
- Write guard: a LONG buy stored after a sell of the same time is read before it; SHORT rows of one time are
  still read by id; a sell before its buy is still refused.
- Security types: the type is stored with transactions and holdings; cash needs the type and the `CUR:XXX`
  ticker; a money market fund, an ETF and a `CUR:` ticker of another type are compared as positions; a holding
  without a type is neither cash nor a difference and its symbol has no line; filling an empty type changes no
  counter and marks no posted row; a type that turns into another is a source change; the transfer rule's
  deposit and each case that stays `unknown`.
- `confirm-residue`: the report writes nothing; the write is refused for a Sandbox or inactive connection,
  without a usable holdings fetch, while a source holding could not be read or has no security type, for a
  symbol with no residue, for a
  residue one row cannot close, and for a wrong or outdated confirmation value; a failed
  validation, a fingerprint that is already taken and a failed commit each leave the ledger as it was; nothing
  is written while the sync lock is held; rows of other brokers and the connection row do not change.
- `declare-holding`: the report writes nothing and shows before, the planned row, after and the realized events
  that differ; the write stores the row and the record together and both readers end at zero; refused for a
  quantity other than 0, a blank reason or name, an unknown broker, a symbol without rows, a statement day
  before the last row or in the future, a difference beyond the bound, a residue one row cannot close, a broker
  with an automatic connection or with production-fetched rows (the upload allow-list does not open it), and a
  wrong or outdated value (also one for another reason, day or name); a second run writes nothing; a taken
  fingerprint, a failed validation, a position that is not reached, a busy ledger and a failed commit each
  leave the ledger and the record table as they were; while a file of the broker holds the way-in lock nothing
  is written, and during the write neither a file nor the switch to broker sync gets in; a change committed
  before the table lock is seen; the ordinary API neither changes nor deletes the row.
- Migration `m8declhold`: creates what the model describes, with no foreign key; refuses a missing value and a
  blank reason or name; goes back only while the table is empty.
- The confirmation value changes with every column of the row, with the anchor's currency, exchange rate and name,
  with the quantity, type or time of any row of the symbol, with an added row and with an added split; the value
  from before such a change writes nothing.
- Table lock: the statements on PostgreSQL and none elsewhere; a lock timeout rolls back and is reported without
  SQL; a change committed before the lock was granted is seen, also when the row had been loaded earlier. On
  PostgreSQL: a second session that is writing makes the command stop after five seconds.
- Validation after the write: another broker's oversold rows do not keep the adjustment out, and another broker's
  shares or open short do not hide what this broker sells or covers too much.
- API: changing and deleting a marked row are refused and it stays as it was; ordinary rows still can be changed
  and deleted; a request cannot set the marker; the symbol-name backfill leaves a symbol with a marked row alone.
- `remove-residue-adjustment`: the report writes nothing; a wrong value, an unmarked row, a row of another broker,
  a Sandbox or inactive connection and a held lock are refused; the right value deletes exactly that row; a
  `complete` history becomes `partial` in the same transaction, a `partial` one stays, and a refused removal
  changes neither.
- An oversold sell and its zero-price buy: both are stored or neither; the new sell does not widen the bound.
- Acknowledgement and history confirmation lock the ledger before the position and the digest are read; a busy
  ledger records nothing; a split or a row moved to another market ends an acknowledgement.
- Acknowledgement: refused without a reason, for more than one symbol, and for a residue one row can close; it
  stops covering when a row's quantity, type or time changes, when a row is added or removed and when a split is
  added, and keeps covering when other symbols, other brokers or the holdings fetch change; two ledgers whose
  quantities store alike are told apart; going back to an earlier ledger needs a new acknowledgement. A residue
  under one storage step, and one whose rounded row would not close it, can be acknowledged.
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
  real rows; until mapped they are reported and not booked. One form is settled: a cash transfer coming in (see
  "A transfer that is a deposit"). Money going out in the same form waits for a real row.
- The source documents a security's type as optional. A holding whose security never gets one stays "type not
  known" after every sync and keeps `confirm-history` and the adjustment write blocked; what to do then is
  decided when it happens.
- The size of the pairing window between a dividend's ex-dividend date and its posting date (used for the
  report only) is set when real rows are available.
- Rows left in `review` have no command that settles them yet (book as, ignore, link to a ledger row). They
  are listed by every posting report and counted in the cash check until a later version adds one.
- A file upload for a synced broker is refused as a whole (see "File uploads for a synced broker"); the rows
  of a file are not compared with posted rows one by one. A trade entered by hand for such a broker is not
  refused.
- The cash check takes the source's cent rounding out row by row for rows that broker sync posted. Trades of
  the broker that came into the ledger another way (a file import) have no source amount to compare with; a
  broker that has both would need those rows' rounding settled first. Schwab has none.
- The trade-day rule rests on one inference (the posting date is the settlement day, see "Dates").
- The accounting cross-check needs a read-scope token of the accounting service on the host; without it the
  report says "not looked up". Showing a broker's market value in the accounting service is a separate
  subject, for all brokers together.
- Per-broker dividend records: separate design, not started.
