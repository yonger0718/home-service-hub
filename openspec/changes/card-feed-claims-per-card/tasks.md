## 1. Schema and Migration

- [x] Add nullable `handover_date` column to `feed_connection_account` in model and Alembic migration `d4f9b2e6a1c8`
- [x] Widen `feed_transaction.state` to `VARCHAR(32)`, add `resent_from_previous` to `ck_feed_transaction_state`, precheck for duplicate active claims across connections before tightening the index, and replace `ux_feed_transaction_connection_ledger_entry` with `ux_feed_transaction_ledger_entry` (with full downgrade)

## 2. Per-Card Claims, Handover Date, and Overlap Detection

- [x] Compute `claimed_ledger_entry_ids` per `ledger_account_id` from the claimed ledger entries' own `account_id` (and their split-group siblings) so claims survive any mapping history, refuse moving a provider account with active claims to a different ledger account, serialize auto-match and manual `link` with a shared per-card transaction advisory lock (`acquire_card_claim_lock`), isolate losing auto-match claim races in a savepoint, and update matcher, reopen, and manual link actions
- [x] Update `map_account` and CLI `accounts --map` to allow re-mapping a disabled card to a new connection with explicit `--handover-date` or default `direct_predecessor_last_successful_sync_date - 7 days` (Taipei date, refusing without `--handover-date` if the direct predecessor is ambiguous or never synced), printing the default used
- [x] Apply `handover_date` as an automatic `out_of_scope` cutoff in sync, matcher, review listing, and manual link (refusing provider-pending rows and pre-cutoff known dates with HTTP 409) alongside `statement_live_from`
- [x] Mark overlap rows (`handover_date <= known_date <= old_last_synced_row_date`) matching a genuine, non-provider-pending old-connection row's date, amount, and currency (de-duplicated across generations) as `resent_from_previous` instead of matching or reviewing, re-evaluate resent rows on matching-key corrections, exclude removed resent rows from `CardFeedStateCountsOut`, and expose `resent_from_previous` in match summaries
- [x] Keep update-mode `relink` on the same connection unchanged

## 3. Verification and Tests

- [x] Add integration tests in `tests/integration/test_card_feed_claims_per_card_650.py` covering per-card claims, concurrent same-entry / split-group / auto-vs-manual races, handover date (default and explicit), multi-generation overlap resends and currency/provider-pending rules, correction/removal/idempotent re-sync of resent rows, manual link 409 guards, same-connection relink, and migration upgrade/downgrade
- [x] Update `tests/integration/test_migration.py` (including duplicate-claim precheck failure and recovery) and `tests/integration/test_card_feed_match.py` for the new migration head and per-card claim invariant
- [x] Validate OpenSpec change strictly (`openspec validate card-feed-claims-per-card --strict`)
- [ ] Operator: run pytest integration tests against PostgreSQL
