## Why

The card-feed review UI needs a single backend API surface to list review items with ranked candidates, reason groups and cross-page counts, matched rows with source attribution, card-scoped ledger search, atomic bulk linking for identical rows, structured before-values for changed links, and owner-approved statement credit booking.

## What Changes

- Extend `GET /card-feed/review` with batch-loaded `candidates` (up to 5 per review row), `group` and cross-page `group_counts`, `group` filter, `identical_key`, `currency_mismatch`, `change_before`, `change_before_text`, `add_actions`, and `linked_entry` + `match_source` + `match_source` filter for `state=matched` (returning both auto and manual matches).
- Add `GET /card-feed/review/{row_id}/search` (read scope) for card-scoped ledger search with `q`, date window (default ±14 days, 90-day lookback for `kind=expense`, or `all_dates=true`), `amount_min`/`amount_max`, `kind`, and `limit` (max 50).
- Add `POST /card-feed/review/bulk-link` (write scope) for all-or-nothing linking of 2–50 `(row_id, entry_id)` pairs under the existing connection and row locks.
- Add `reward` to `feed_transaction.kind`, allow positive non-payment rows to link to `reward` entries, and add admin-scoped idempotent `POST /card-feed/review/{row_id}/book-credit` using `client_token` and `existing_credit` conflict detection.
- Add one Alembic migration on top of `c3e8a5f1d2b7` adding `change_before` (JSONB), `book_credit_token` (unique where not null), and extending `ck_feed_transaction_kind` with `reward`; capture `change_before` in sync when a linked row becomes `changed_after_link`.

## Capabilities

### New Capabilities

- `accounting-card-feed`: Card-feed review listing, search, bulk link, link-change history, and statement credit booking API.

### Modified Capabilities

None.

## Impact

- **Backend**: `app/models/card_feed.py`, `alembic/versions/d4f9b2e6a8c1_card_feed_review_api_columns.py`, `app/schemas/card_feed.py`, `app/services/card_feed/{sync,matcher,review,actions}.py`, `app/routers/card_feed.py`.
- **Tests**: `tests/integration/test_card_feed_review_api.py`, `tests/integration/test_card_feed_actions.py`, `tests/integration/test_migration.py`.
- **Non-goals**: Frontend UI, notification center (assembled in frontend only), matcher auto-matching rules, Plaid calls, and PR #657 per-card claim changes.
