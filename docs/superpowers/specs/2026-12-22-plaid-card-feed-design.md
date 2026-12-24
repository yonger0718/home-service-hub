# Card transaction feed through Plaid — design

Date: 2026-12-22 (rev 2). Status: draft for owner review. Service: `accounting-service`.

Companion to the broker sync design (`2026-12-22-plaid-broker-sync-design.md`, `stock-portfolio-service`).
Token encryption and connection handling are shared with it. Everything that decides what becomes a ledger
row is separate and described here.

## Intent

A credit card reaches the ledger today in two ways: entries someone records (by hand or through an agent), and
the monthly statement, whose lines are matched to those entries by the reconciliation pipeline. Between
statements nothing checks whether a charge was recorded. A daily transaction feed fills that gap: it shows
charges as they post and lets the next statement confirm them.

The first institution is American Express (a card whose ledger account is in USD).

## Goals

- Pull card transactions with `/transactions/sync`, keep every provider row with its id and state, and survive
  pending rows turning into posted rows.
- Never book the same charge twice: not against owner entries, not against statement-created entries, not
  against a statement that arrives later.
- Card payments are transfers, never income or expense.
- The statement stays the authority. The feed is early information; a statement line still claims the entry.

## Non-goals

- No change to the statement pipeline's matching rules.
- No SPA screen in the first version; review items are listed by an endpoint.
- No bank (depository) accounts. A payment is matched from the card side only.
- No reuse of the portfolio service's staging, matching or posting code.

## Anti-goals

- A pending row in the ledger.
- A ledger row deleted or rewritten because the provider changed its mind.
- A card payment booked as a one-legged transfer, or as income.
- History older than the card's statement coverage turning into ledger rows or review work.
- Sync churn waking the reconciliation engine for rows that did not change.

## Facts

Checked on 2026-12-22 against production `/institutions/search` (no Item created) and Plaid's documentation:

- American Express supports `transactions` and is an OAuth institution. Its login health was reported as
  degraded at the time of the check.
- `/transactions/sync` returns `added`, `modified`, `removed`, a `next_cursor`, `has_more`, and
  `transactions_update_status` (`NOT_READY`, `INITIAL_UPDATE_COMPLETE`, `HISTORICAL_UPDATE_COMPLETE`).
- When a pending transaction posts, the pending id appears in `removed` and a new posted transaction appears in
  `added` with `pending_transaction_id` pointing back. The two may arrive on different pages. Some institutions
  give no pending rows, and the link can be missing.
- `TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION` means the data changed while paging; the run restarts from the
  cursor it started with.
- History depth is fixed at Link by `transactions.days_requested`; the maximum is 730.
- Requesting `transactions` widens consent well beyond what is used (twelve consented products in the Sandbox
  comparison recorded in the broker sync design). That cannot be narrowed from our side; the code limits itself
  with an endpoint allow-list.

From the code (`services/accounting-service`):

- `ledger_entry` has no provider id, no fingerprint and no pending state. `source` is an enum
  (`moze_import`, `moze_backup`, `manual`, `hermes`, `rule`, `schedule`, `statement`); entries written through
  the API by a person or an agent are both `manual`.
- A transfer is two rows (`transfer_out`, `transfer_in`) sharing `transfer_group_id`. There is no transfer table.
- Statement matching claims an entry only on an exact amount within ±3 days (the smaller of posted-to-posted
  and transaction-to-entry distance). Merchant text only ranks candidates. Near amounts and drifting dates open
  a case; they never claim.
- A statement `payment` line claims only a `transfer_in` whose other leg is known not to be a card. Payment
  lines are never backfilled.
- Auto-pay books a transfer for a live card statement and detects an existing twin by exact amount inside a date
  range.
- Statement stand-ins are created under a policy with a grace period, and are refused when an owner entry may
  already record the line.
- Rows written through `insert_prepared` run the reward hook; rows built by the statement path do not.
- Triggers on `ledger_entry` mark statements dirty for re-reconciliation.
- A card account takes part in statement matching from `statement_live_from` on.
- The shared database helper loads the repository `.env` with `override=True`, so process environment variables
  cannot redirect the service or alembic to another database.

## Approaches

1. **Feed rows become ledger entries directly.** Simple, but the ledger cannot hold a provider id or a pending
   state, a pending-to-posted change would delete and recreate entries (dropping statement coverage links and
   owner edits), and every sync would fire the dirty triggers.
2. **Feed rows become synthetic statement lines.** Reuses the matcher, but a statement is a period with a
   printed total and a file; inventing one per day bends the statement model and its uniqueness rules.
3. **Feed rows live in their own staging table and are linked to ledger entries** (chosen). The ledger is
   touched only when a posted row needs an entry that nobody has recorded, and never for pending rows. The
   statement pipeline is unchanged and keeps claiming entries as before.

## Design

### Connection

- Purpose `credit_card`: `products=["transactions"]`, `transactions.days_requested=730`, Hosted Link. No
  optional or additional products.
- Token encryption, the HTTP helper, preflight, the store-then-verify order after the token exchange, update
  mode and the production-Item guard are the shared pieces defined in the broker sync design. This service keeps
  its own connection table in its own database.
- Endpoint allow-list for this purpose: the link and item endpoints, `/accounts/get`, `/transactions/sync`.
  Nothing else, in particular no identity, auth, asset, income or investment endpoint, and no `/item/remove`.
- Accounts: only `credit` accounts are enabled by default. Each enabled provider account is mapped by the owner
  to one ledger card account at link time; an unmapped account is not synced. A supplementary card that the
  provider reports separately maps to its own ledger account (the combined child), never to the master.
- At the login page the operator selects the card account(s) only and leaves optional information boxes
  unchecked.

### Tables

- `feed_connection`, `feed_connection_account` — as in the broker design, plus the ledger account mapping and
  the sync cursor.
- `feed_sync_run` — start cursor, end cursor, pages, counts of added / modified / removed, the reported
  `transactions_update_status`, result, error code.
- `feed_sync_raw` — response bodies as received, with a SHA-256.
- `feed_transaction` — one per provider transaction id, unique on (connection, provider transaction id):
  provider account id, `pending` flag, `pending_transaction_id`, `authorized_date`, `posted_date`, amount as
  `Numeric(20, 4)` in ledger sign, currency, merchant and description text, provider category, first / last seen
  run, `removed_at`, `superseded_by` (pending row → its posted row), `state`
  (`pending` / `staged` / `matched` / `created` / `review` / `ignored` / `out_of_scope`), reason, and a nullable
  link to the ledger entry (or transfer leg) it matched or created.

Staging rows hold real card data and live in the database only.

### Sync

- One run pages from the stored cursor until `has_more` is false. All pages of a run are applied and the new
  cursor is stored in a single database transaction; a failed run leaves the old cursor and no partial state.
- `TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION` restarts the run once from its start cursor. Any other error
  ends the run and is stored with its code. The next scheduled run is the retry.
- `NOT_READY` is a wait state. `INITIAL_UPDATE_COMPLETE` and `HISTORICAL_UPDATE_COMPLETE` are recorded per run;
  the connection's history is `partial` until the owner confirms it, shown the earliest date and the row count.
- Numbers are parsed straight to `Decimal`. Plaid's amount is positive for money leaving the account; it is
  negated once, at the adapter, so a purchase is negative like every ledger expense.
- The job runs from a systemd timer as the user that runs the accounting API, from the API's own directory and
  virtual environment (a user unit of that user). It does not go through the statement worker: the worker's user
  has neither the database nor the token key file, and the job needs both. It is off until enabled: the units are
  not installed by a deploy, and the job does nothing unless `CARD_FEED_SYNC_ENABLED` is on.
- Not-enabled accounts. The provider's feed covers every account of the Item, and the cursor moves past all of
  them. A row of an account that is not enabled is not stored when it is first seen (the run counts it as
  skipped). A row that is already stored keeps following the provider's updates and removals even after its
  account is disabled, so staging never shows a stale copy. Enabling an account later therefore resets the
  connection's cursor and reads the feed again from the beginning; rows already stored are updated in place by
  their provider id (the enabling command belongs to the second half of delivery step 1). `feed_sync_raw` holds
  each answer as the provider sent it, the rows of not-enabled accounts included; how long raw answers are kept
  is to be decided before a production connection exists.

### Pending and posted

- A pending row is stored with state `pending` and never produces or links a ledger entry.
- A posted row with `pending_transaction_id` marks that pending row `superseded_by` it.
- A pending row in `removed` with no posted successor is marked removed. Nothing else happens; it never had a
  ledger effect.
- A posted row in `removed`, or a posted row in `modified` whose amount, date or account changed after it was
  linked to a ledger entry, goes to `review`. The ledger entry is not deleted or changed automatically.

### Scope in time

Only posted rows dated on or after the card account's `statement_live_from` are matched or reviewed. Older rows
stay in staging as `out_of_scope`: no ledger rows, no review items, no questions. The 730-day history is
requested because the depth cannot be raised later, not because it will be booked.

### Matching against the ledger

Candidates are every ledger entry on the mapped card account, whatever wrote it (manual, agent, statement
stand-in, an earlier feed connection). The rule is the statement matcher's, restated here and implemented in
this module:

1. Exact amount, same currency, and a date inside ±3 days, taking the smaller of posted-to-posted and
   authorized-to-entry distance.
2. Kind gate: a purchase matches `expense` (or `receivable`), a refund matches `refund`, a payment matches
   `transfer_in`.
3. Exactly one unclaimed candidate → `matched`, linked, nothing written to the ledger.
4. More than one candidate, or none exact but a similar entry nearby → `review`. It is not a new charge and
   nothing is claimed; the review item names the similar entry as a hint. "Similar" means the same kind inside
   the window and any of:
   - the amounts differ by no more than `max(1.00, 2%)` in the card's currency (1.00 USD for the first card);
   - the same merchant and amounts within 25% of each other, which covers a tip added after authorisation;
   - the same amount just outside the window.
   The statement matcher's floor of 10 currency units is too loose for a USD card and is not reused.
5. No candidate and nothing similar → an unrecorded charge (next section).

An entry already claimed by a statement line is still a valid candidate: the feed row links to it and that is
the whole effect. A new Item issues new provider ids for the same charges, so matching by content always runs
before anything is created.

### Unrecorded charges

The first version creates no ledger entry from the feed. A posted purchase or refund with no candidate and
nothing similar becomes a `review` item once a grace period of 7 days after its posted date has passed (so an
owner or agent entry has had time to arrive) and matching, run again at that moment, still finds nothing. The
owner resolves it: create the entry, link it to one, or ignore it with a reason.

Automatic creation is reconsidered only after the feed has run through at least two statement periods, with
the match and review counts from those periods in hand. If it is switched on later, the rules are fixed here so
they are not improvised then:

- the same 7-day grace period and the same second matching pass;
- never inside a statement period that has already been reconciled; there the statement is the authority and
  a feed-only row stays a `review` item;
- the entry is written through the same write path as an API entry, so the reward hook runs, with a new
  `source` value `feed` (enum migration), `entry_date` = authorized date when present, otherwise the posted
  date, and `posted_date` = posted date;
- the next statement line claims that entry through the existing matcher. No statement code changes.

### Payments

A feed row that is a payment to the card is never an expense, an income entry or a one-legged transfer.

- It is matched to an existing `transfer_in` leg on the card: exact amount, date window, and the other leg not a
  card. This is the leg auto-pay or a hand-recorded transfer created.
- No match → `review`, with the action "pair transfer" for the owner, who names the paying account. Nothing is
  created automatically: a lone leg would neither satisfy the statement's payment line nor be recognised by
  auto-pay's twin test.
- Auto-pay keeps working as today. Because the feed never creates payment legs, the two cannot double book.

How a payment row is recognised (provider category, sign, description) is fixed from Sandbox and then real
rows; until a row is positively recognised it is treated as unknown and reviewed.

### Review

There is no notification table and the reconciliation inbox needs a statement, so review items are read from
`feed_transaction` by a new endpoint (`read` scope to list, `write` to resolve, `admin` for connection changes).
Resolutions: link to an entry, create the entry, pair as transfer, ignore with a reason. An SPA source for the
notification center is a follow-up.

### Two automatic sources on one card

The statement pipeline already feeds this card. The rule "one automatic source per account" holds: the
statement is the only automatic source that writes to this account's ledger. In the first version the feed
writes nothing to the ledger; it links, and it asks.

### Side effects

- Staging writes do not touch `ledger_entry`, so sync churn does not fire the dirty triggers. Only a created
  entry does, once.
- Ad-hoc scripts and migrations print the resolved database name before doing anything, because of the
  `override=True` dotenv behaviour.

## Delivery

Depends on the shared pieces from the broker sync design (its second pull request).

1. **Connection and sync** — tables, adapter for `/transactions/sync`, cursor handling, pending / posted
   bookkeeping, timer (disabled). No ledger effect. Verified in Sandbox.
2. **Matching and review** — matching, scope in time, review endpoint. No entry creation.
3. **Payments and review actions** — transfer pairing and the resolve actions (create, link, ignore).

Automatic creation is not part of this delivery.

A production Item for the card needs the owner's explicit go, like any other.

## Tests

All data invented.

- Sync: paging, cursor stored only when the whole run applied, mutation-during-pagination restart, another
  error leaves the cursor alone, `NOT_READY` waits.
- Pending: pending then posted with a link; posted without a link; pending removed; successor on a later page.
  None of them writes a ledger row for the pending state.
- Matching: exact one-to-one for each kind; entry written by each existing source is a candidate; an entry
  already covered by a statement is linked and nothing is written; two candidates → review; near amount →
  review; a new connection with all-new provider ids creates nothing.
- Scope: rows before `statement_live_from` are `out_of_scope` and produce no review item.
- Similar entries: a difference of 0.99 on a 20.00 charge and of 2% on a 400.00 charge are similar; just above
  either is not; same merchant with a 20% higher amount (a tip) is similar and is not claimed; a different
  merchant with a 20% difference is not.
- Unrecorded charges: no ledger row is written by the feed in any path; the review item appears only after 7
  days; an owner entry arriving on day 5 is matched and no review item appears.
- Payments: matched to an auto-pay transfer; matched to a hand-recorded transfer; unmatched → review; never a
  lone leg; auto-pay run after a matched feed payment creates no second transfer.
- Changes after linking: a posted row removed or modified goes to review and the ledger row is unchanged.
- Allow-list: any path outside the list raises before a request is made.
- Dirty triggers: a sync that changes only staging marks no statement dirty.

## Open points

- Automatic creation: revisit after two statement periods.
- How the institution reports supplementary cards (one provider account or several), foreign-currency purchases
  (original amount present or not) and payments. Known only from real rows.
- The institution is OAuth; whether it accepts the link on the current plan is seen at the first production
  attempt. A refusal is reported with its error code and nothing else is tried.
