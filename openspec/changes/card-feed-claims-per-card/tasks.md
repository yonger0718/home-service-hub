## 1. Schema and Migration

- [ ] Add nullable `handover_date` column to `feed_connection_account` in model and Alembic migration `d4f9b2e6a1c8`
- [ ] Widen `feed_transaction.state` to `VARCHAR(32)`, add `resent_from_previous` to `ck_feed_transaction_state`, and replace `ux_feed_transaction_connection_ledger_entry` with `ux_feed_transaction_ledger_entry` (with full downgrade)

## 2. Per-Card Claims, Handover Date, and Overlap Detection

- [ ] Compute `claimed_ledger_entry_ids` per `ledger_account_id` across all connections mapped to the card and update matcher, reopen, and manual link actions
- [ ] Update `map_account` and CLI `accounts --map` to allow re-mapping a disabled card to a new connection with explicit `--handover-date` or default `last_successful_sync_date - 7 days` (Taipei date), printing the default used
- [ ] Apply `handover_date` as an automatic `out_of_scope` cutoff in sync, matcher, review listing, and manual link alongside `statement_live_from`
- [ ] Mark overlap rows (`handover_date <= posted_date <= old_last_synced_row_date`) matching an old-connection posted row's date and amount as `resent_from_previous` instead of matching or reviewing, and expose `resent_from_previous` in `CardFeedStateCountsOut` and match summaries
- [ ] Keep update-mode `relink` on the same connection unchanged

## 3. Verification and Tests

- [ ] Add integration tests in `tests/integration/test_card_feed_claims_per_card_650.py` covering per-card claims, handover date (default and explicit), overlap resent rows (matched, ignored, unmatched) vs genuinely new rows, same-connection relink, and migration upgrade/downgrade
- [ ] Update `tests/integration/test_migration.py` and `tests/integration/test_card_feed_match.py` for the new migration head and per-card claim invariant
- [ ] Validate OpenSpec change strictly (`openspec validate card-feed-claims-per-card --strict`)
- [ ] Operator: run pytest integration tests against PostgreSQL
