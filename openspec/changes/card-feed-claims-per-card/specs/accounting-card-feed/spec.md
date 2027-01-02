## ADDED Requirements

### Requirement: Claims are scoped per ledger card account

The claimed set for a `ledger_account_id` SHALL be derived from active linked (`matched` or `created`) rows whose claimed `ledger_entry` is on `ledger_account_id`, or belongs to an entry group with a top-level member (or child of a member) on `ledger_account_id`, expanding to every member and child of that group, independent of current feed-account mappings. Sync re-validation of active `matched` rows (with `matched_at` set) SHALL apply the same card-membership rule, preserving links whose stored entry or any member (or child of a member) of its entry group is on the mapped card account while dropping links whose entire group is on unrelated accounts. An already-claimed entry SHALL NOT be auto-matched or manually linked by another connection; manual link SHALL return HTTP 409 with the double-claim error.

#### Scenario: New connection cannot auto-match an entry claimed by the old connection
- **GIVEN** card A was mapped to connection 1 and row 1 matched ledger entry 10 of -120.00 on 2031-03-10
- **AND** connection 1 is disabled and connection 2 is mapped to card A with handover date 2031-03-08
- **WHEN** connection 2 syncs a genuinely new row of -120.00 on 2031-03-11 (within 3 days of entry 10)
- **THEN** entry 10 SHALL NOT be claimed by connection 2's row

#### Scenario: Manual link refuses a ledger entry claimed by the old connection
- **GIVEN** ledger entry 10 on card A is claimed by a matched row on connection 1
- **WHEN** a review row on connection 2 calls `POST /card-feed/review/{row_id}/link` for entry 10
- **THEN** the response SHALL be HTTP 409 with message `entry already claimed by another feed row`

#### Scenario: Split-group claim remains visible even if the old provider account's mapping history changed
- **GIVEN** split group G on card A has members A1 (-30.00) and A2 (-20.00)
- **AND** connection 1 holds a `matched` row claiming member A1, and its provider account mapping is later moved to card B or cleared
- **WHEN** connection 2 (mapped to card A) syncs a row matching group G (-50.00) or calls `POST /card-feed/review/{row_id}/link` for member A2
- **THEN** automatic matching SHALL NOT claim group G
- **AND** manual link for member A2 SHALL return HTTP 409 with message `entry already claimed by another feed row`

#### Scenario: Timestamped cross-account split-group claim survives sync re-validation and keeps blocking card members
- **GIVEN** split group G has member A (-30.00) on wallet W and member B (-20.00) on card A (or top-level members on wallet W with a child fee on card A)
- **AND** a `matched` feed row on card A with `matched_at` set stores `ledger_entry_id = A`
- **WHEN** the connection syncs a second posted row on card A matching member B (-20.00) or the group total (-50.00)
- **THEN** sync re-validation SHALL keep the original row `matched` to member A with `links_dropped = 0`
- **AND** the second row SHALL NOT match or hint member B
- **AND** manual `POST /card-feed/review/{row_id}/link` for member B SHALL return HTTP 409 with message `entry already claimed by another feed row`

#### Scenario: Timestamped matched row on an unrelated entry group is dropped by sync re-validation
- **GIVEN** split group U has all members and children on wallet W with none on card A
- **AND** a `matched` feed row on card A with `matched_at` set stores a member of group U
- **WHEN** the connection syncs
- **THEN** sync re-validation SHALL drop the link (`links_dropped = 1`), clear `ledger_entry_id` and `matched_at`, and route the row to `review` with `review_reason = changed_after_link`

### Requirement: Provider account cannot be re-mapped to a different card while holding active claims

`map_account` SHALL refuse to move a provider account to a different ledger account while any of its `feed_transaction` rows holds an active claim (`state` in `matched` or `created` with `ledger_entry_id IS NOT NULL`), returning a clear error telling the owner to reopen or ignore those rows first.

#### Scenario: Re-mapping a provider account with active claims to another card is refused
- **GIVEN** provider account `0000-src-old` on connection 1 is mapped to card A and has a `matched` or `created` row
- **WHEN** `map_account` attempts to map `0000-src-old` to card B
- **THEN** the operation SHALL be refused with an error telling the owner to reopen or ignore those rows first
- **AND** `0000-src-old` SHALL remain mapped to card A

### Requirement: Claim writes are serialised per ledger card account

Automatic matching and manual `link` SHALL take one shared per-card transaction lock (after the per-connection lock, in ascending `ledger_account_id` order) before reading claims and hold it until commit. If an automatic match still loses a unique-index race on `ux_feed_transaction_ledger_entry`, it SHALL skip only that row (leaving it `staged`) and continue the batch.

#### Scenario: Concurrent manual link and automatic match cannot claim two members of one split group
- **GIVEN** split group G on card A has members A1 (-30.00) and A2 (-20.00)
- **AND** connection 1 (disabled) has a review row and connection 2 (enabled) has a staged row matching whole group G (-50.00)
- **WHEN** session 1 manually links connection 1's row to member A2 concurrently with session 2 running automatic matching on connection 2
- **THEN** the shared per-card lock SHALL serialise claim reads and writes so at most one row claims group G

#### Scenario: Losing an automatic claim race leaves the rest of the sync batch matched
- **GIVEN** connection 2 has two staged rows matching ledger entries 10 and 11
- **WHEN** entry 10 is claimed concurrently before connection 2's automatic match claims it
- **THEN** the row for entry 10 SHALL stay unlinked (`staged` or `review`) for the next run or review
- **AND** the row for entry 11 SHALL still be matched and committed

### Requirement: Migration checks for duplicate active claims before tightening the index

Before creating `ux_feed_transaction_ledger_entry`, the Alembic migration SHALL check for duplicate rows matching `ledger_entry_id IS NOT NULL AND state IN ('matched', 'created')`. If any exist, the upgrade SHALL stop with a `RuntimeError` listing each conflicting `ledger_entry_id` and its row ids, and instructing the operator to unlink or ignore all but one row and rerun.

#### Scenario: Upgrade stops with conflict details when duplicate active claims exist
- **GIVEN** the database is at revision `c3e8a5f1d2b7` and two connections hold active claims (`matched` or `created`) on the same `ledger_entry_id`
- **WHEN** `alembic upgrade head` runs
- **THEN** the upgrade SHALL fail with a `RuntimeError` listing that `ledger_entry_id` and both `feed_transaction` row ids
- **AND** the schema SHALL remain at revision `c3e8a5f1d2b7`

#### Scenario: Upgrade succeeds after duplicate active claims are resolved
- **GIVEN** the conflicting duplicate row has been unlinked or ignored so at most one active row claims the `ledger_entry_id`
- **WHEN** `alembic upgrade head` runs again
- **THEN** the upgrade SHALL succeed and create `ux_feed_transaction_ledger_entry`

### Requirement: Re-mapping to a new connection requires a handover date

Re-mapping a card to another connection SHALL require prior mappings to be disabled and store a `handover_date`. When omitted, it SHALL default to the direct predecessor's (highest disabled `feed_connection_account.id` for that card, excluding the account being mapped) last successful `Asia/Taipei` sync date minus 7 days; if ambiguous or never synced, `--handover-date` SHALL be required. CLI `accounts --map` SHALL accept `--handover-date` and print the default used.

#### Scenario: Default handover date uses last successful sync minus seven days
- **GIVEN** connection 1 last synced successfully on 2031-03-20 (Taipei date) and its mapping for card A is disabled
- **WHEN** CLI `accounts --connection 2 --map 0000-src-new=A` runs without `--handover-date`
- **THEN** the new mapping SHALL store `handover_date = 2031-03-13`
- **AND** the CLI output SHALL print the default handover date `2031-03-13`

#### Scenario: Default handover date uses the direct predecessor across three generations
- **GIVEN** card A moved from connection A to connection B and both mappings are disabled, with connection B's mapping created after connection A's
- **AND** connection B last synced successfully on 2031-07-10 (Taipei date) while connection A kept syncing other cards until 2031-07-30
- **WHEN** CLI `accounts --connection C --map 0000-src-c=A` runs without `--handover-date`
- **THEN** the new mapping SHALL store `handover_date = 2031-07-03` (from connection B, not connection A)
- **AND** a charge dated 2031-07-11 on connection C SHALL remain in scope

#### Scenario: Re-mapping without an explicit handover date is refused when the direct predecessor never synced
- **GIVEN** card A's direct predecessor mapping is on connection B, which has never completed a successful sync (even if an earlier connection A synced)
- **WHEN** connection C is mapped to card A without `--handover-date`
- **THEN** the mapping SHALL be refused and SHALL require `--handover-date`
- **AND** mapping connection C with an explicit `--handover-date` SHALL succeed

#### Scenario: Explicit handover date overrides the default
- **GIVEN** connection 1 is disabled for card A
- **WHEN** CLI `accounts --connection 2 --map 0000-src-new=A --handover-date 2031-03-05` runs
- **THEN** the new mapping SHALL store `handover_date = 2031-03-05`

### Requirement: Rows dated before the handover date are out of scope

Rows of a new connection dated strictly before its mapping's `handover_date` SHALL be automatically marked `out_of_scope` using the same mechanism as `statement_live_from`. They SHALL NOT enter `review`, SHALL NOT be listed by `GET /card-feed/review`, and SHALL NOT be linked.

#### Scenario: Pre-handover row becomes out of scope on sync
- **GIVEN** connection 2 is mapped to card A with `handover_date = 2031-03-13`
- **WHEN** connection 2 syncs a posted row of -88.50 dated 2031-03-12
- **THEN** the row SHALL be stored in state `out_of_scope`
- **AND** it SHALL NOT appear in `GET /card-feed/review`

### Requirement: Manual link refuses provider-pending and pre-cutoff rows

Manual `link` SHALL refuse with HTTP 409 both provider-pending rows (`provider_pending = true`) and rows whose known date (`provider_date`, else `authorized_date`) is strictly before `statement_live_from` or `handover_date`, even when `posted_date` is empty.

#### Scenario: Manual link refuses a provider-pending review row
- **GIVEN** a decided row on connection 2 went back to pending so it is in state `review` with `provider_pending = true` and empty `posted_date`
- **WHEN** `POST /card-feed/review/{row_id}/link` is called
- **THEN** the response SHALL be HTTP 409 and the row SHALL remain unlinked

#### Scenario: Manual link refuses a review row whose known date is before handover_date or statement_live_from
- **GIVEN** a review row on connection 2 has `posted_date` empty and known date (`provider_date`, else `authorized_date`) before `handover_date` or `statement_live_from`
- **WHEN** `POST /card-feed/review/{row_id}/link` is called
- **THEN** the response SHALL be HTTP 409 and the row SHALL remain unlinked

### Requirement: Overlap rows resent by the old connection are separated from review

Within `[handover_date, last_old_row_date]`, a new-connection row matching an old-connection genuine row's date, amount, AND currency (1-to-1) SHALL be marked `resent_from_previous`, never `review` or `matched`. Previous rows that are `resent_from_previous`, `out_of_scope`, or `provider_pending = true` SHALL be excluded from the pool and from `last_old_row_date`. Genuinely new rows SHALL match or enter review normally.

#### Scenario: Resent overlap rows matching matched, ignored, and unmatched old rows stay out of review
- **GIVEN** connection 1 synced posted USD rows on 2031-03-14 (matched), 2031-03-15 (ignored), and 2031-03-16 (review)
- **AND** connection 2 is mapped with `handover_date = 2031-03-13`
- **WHEN** connection 2 syncs USD rows with those same dates and amounts
- **THEN** all three new rows SHALL be marked `resent_from_previous` and SHALL NOT enter `review`
- **AND** `CardFeedStateCountsOut.resent_from_previous` SHALL equal 3

#### Scenario: Genuinely new row inside the overlap reaches matching or review
- **GIVEN** connection 1's overlap rows end on 2031-03-16 and include no -45.00 USD row on 2031-03-15
- **WHEN** connection 2 syncs a posted row of -45.00 USD on 2031-03-15
- **THEN** the row SHALL be matched against an unclaimed ledger entry or routed to `review` after the grace period

#### Scenario: Different currency inside the overlap window is not marked resent
- **GIVEN** connection 1 synced a posted row of -88.50 USD on 2031-07-10
- **WHEN** connection 2 syncs a posted row of -88.50 EUR on 2031-07-10 inside the overlap window
- **THEN** the EUR row SHALL NOT be marked `resent_from_previous` and SHALL proceed to normal matching or review

#### Scenario: Repeated connection changes count each real charge once
- **GIVEN** connection A synced one posted charge of -88.50 USD on 2031-07-10
- **AND** connection B received that resend and marked it `resent_from_previous`
- **WHEN** connection C is mapped to the same card and syncs two posted rows of -88.50 USD on 2031-07-10 (one resend and one genuine twin)
- **THEN** exactly one row on connection C SHALL be marked `resent_from_previous`
- **AND** the genuine twin SHALL reach normal matching or review

#### Scenario: Provider-pending row on an old connection is excluded from the overlap pool and upper bound
- **GIVEN** connection 1 has a posted row on 2031-07-10 and a linked row on 2031-07-18 that reverted to `provider_pending = true` with `posted_date = 2031-07-18`
- **WHEN** connection 2 syncs a posted row matching that 2031-07-18 charge
- **THEN** `last_old_row_date` SHALL NOT be extended to 2031-07-18 and the new row SHALL NOT be marked `resent_from_previous`

### Requirement: Resent overlap rows are re-evaluated on correction and excluded when removed

When a provider correction changes a `resent_from_previous` row's pending flag, readability, date, amount, currency, or account (or re-adds a removed row), sync SHALL re-evaluate cutoff and resent eligibility so non-qualifying rows become visible without creating ledger entries; unchanged re-syncs SHALL stay idempotent. Removing a resent row SHALL keep `removed_at` and exclude it from `CardFeedStateCountsOut.resent_from_previous`.

#### Scenario: Provider correction breaking a resent match makes the row visible
- **GIVEN** a row on connection 2 is marked `resent_from_previous`
- **WHEN** a subsequent sync receives a correction changing its amount, date, currency, or account so it no longer matches an unused old row
- **THEN** the row SHALL be re-evaluated and become visible via normal matching or `review` without creating any ledger entry

#### Scenario: Provider correction moving a resent row before handover_date marks it out of scope
- **GIVEN** a row on connection 2 is marked `resent_from_previous`
- **WHEN** a subsequent sync receives a correction moving its date before `handover_date`
- **THEN** the row SHALL move to state `out_of_scope`

#### Scenario: Removing a resent row excludes it from resent counts and re-syncing without key changes is idempotent
- **GIVEN** two rows on connection 2 are marked `resent_from_previous`
- **WHEN** a subsequent sync removes one row and re-sends the other with no change to date, amount, currency, or account
- **THEN** the removed row SHALL keep `removed_at`, create no ledger entry, and NOT be counted in `CardFeedStateCountsOut.resent_from_previous`
- **AND** the unchanged row SHALL remain `resent_from_previous` and counted once

### Requirement: Same-connection update-mode relink is unchanged

Update-mode `relink` on an existing connection SHALL NOT create a new connection, SHALL NOT set or require a `handover_date`, and SHALL keep existing sync and matching behaviour unchanged.

#### Scenario: Relinking the same connection leaves handover date unset
- **GIVEN** connection 1 is mapped to card A with `handover_date` null
- **WHEN** `relink` runs in update mode on connection 1 and the connection syncs new rows
- **THEN** `handover_date` SHALL remain null
- **AND** rows SHALL be synced and matched with no handover or resent-row behaviour
