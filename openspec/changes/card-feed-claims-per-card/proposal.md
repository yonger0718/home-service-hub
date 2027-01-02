## Why

When a card's bank connection is replaced by a new Plaid Item, Plaid issues new provider transaction IDs for historical and recent rows. Today, ledger-entry claims are scoped per connection (`connection_id`), so a new connection mapped to the same card can double-claim entries already linked by the old connection, and resent rows from the old connection can flood the review queue or be accepted as duplicate entries (#650).

## What Changes

- **Claims per card**: compute `claimed_ledger_entry_ids` per ledger card account (`ledger_account_id`) directly from the claimed ledger entries' own `account_id` (and their split-group siblings) so existing claims stay visible regardless of mapping history, refuse moving a provider account to a different ledger account while any of its rows holds an active claim (`matched` or `created`), serialize claim reads and writes across connections with a shared per-card transaction advisory lock (plus savepoint isolation on auto-match claim races), and replace the per-connection unique claim index with a per-entry partial unique index (`ux_feed_transaction_ledger_entry`) after a migration precheck that stops on any existing cross-connection duplicate active claims. Manual `link` rejects cross-connection double claims, provider-pending rows, and rows whose known date precedes `statement_live_from` or `handover_date` with HTTP 409.
- **Handover date on re-mapping**: add nullable `feed_connection_account.handover_date` (Alembic migration `d4f9b2e6a1c8`, with downgrade). Re-mapping a card to a different connection requires the previous mapping to be disabled and records a handover date (defaulting to the direct predecessor connection's last successful sync date in `Asia/Taipei` minus 7 days, where the direct predecessor is the card's most recently created disabled mapping; refused without `--handover-date` if ambiguous or never synced). Rows of the new connection dated before `handover_date` are automatically marked `out_of_scope` via the same mechanism as `statement_live_from`. CLI `accounts --map` accepts `--handover-date YYYY-MM-DD` and prints the default when used.
- **Overlap resent by the old connection**: widen `feed_transaction.state` to `VARCHAR(32)` and add state `resent_from_previous`. Within `[handover_date, last_old_row_date]`, a new-connection row matching a genuine (non-`resent_from_previous`, non-`out_of_scope`), non-pending (`provider_pending = false`), non-removed old-connection row on the same card with the same date, amount, and currency (1-to-1, de-duplicated across generations) is marked `resent_from_previous`, never `review`, and counted (when non-removed) under `resent_from_previous` in `CardFeedStateCountsOut`. Provider corrections changing any matching key re-evaluate cutoff and resent eligibility. Genuinely new rows in the overlap continue through normal matching and review.
- **Same-connection relink unchanged**: update-mode `relink` on an existing connection introduces no handover date and no new behaviour.

## Non-goals

- Frontend UI changes, Plaid API request changes, sync schedule changes, or token scope changes.

## Impact

- **Database**: `alembic/versions/d4f9b2e6a1c8_card_feed_claims_and_handover.py`, `app/models/card_feed.py`.
- **Services & CLI**: `app/services/card_feed/locks.py`, `app/services/card_feed/connections.py`, `app/services/card_feed/sync.py`, `app/services/card_feed/matcher.py`, `app/services/card_feed/actions.py`, `app/services/card_feed/review.py`, `app/schemas/card_feed.py`, `app/cli/card_feed.py`.
- **Tests**: `tests/integration/test_card_feed_claims_per_card_650.py`, `tests/integration/test_migration.py`, `tests/integration/test_card_feed_match.py`.
- **Specs**: `accounting-card-feed`.
