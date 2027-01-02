## 1. Schema and Migration

- [x] Add `change_before` (nullable JSONB), `book_credit_token` (nullable String(64) with partial unique index), and `reward` kind to `FeedTransaction` and one Alembic migration on top of `c3e8a5f1d2b7` with downgrade
- [x] Record pre-change bank values in `change_before` when `sync._update_row` transitions a linked row to `changed_after_link`
- [x] Keep `classify_row_kind` unchanged (never auto-classify `reward`) and expose a shared batch claim helper in `matcher.py`

## 2. Review List, Grouping, Search and Bulk Actions

- [x] Extend `CardFeedReviewItemOut`, `CardFeedReviewPage`, and `GET /card-feed/review` with batch-loaded `candidates`, `group`, `group_counts`, `group` filter, `linked_entry`, `match_source`, `match_source` filter, `identical_key`, `currency_mismatch`, `change_before`, `change_before_text`, and `add_actions`
- [x] Add `GET /card-feed/review/{row_id}/search` with `q`, `date_from`, `date_to`, `all_dates`, `amount_min`, `amount_max`, `kind`, and `limit` (max 50)
- [x] Add atomic `POST /card-feed/review/bulk-link` (2–50 pairs, write scope)
- [x] Support linking positive non-payment rows to `reward` entries and add admin-scoped idempotent `POST /card-feed/review/{row_id}/book-credit`

## 3. Tests and Validation

- [x] Add `tests/integration/test_card_feed_review_api.py` covering all decisions, batching, scopes, reward engine isolation, and statement reconciliation pairing
- [x] Update `test_card_feed_actions.py` for `state=matched` returning both auto and manual matches and update `test_migration.py` for the new head
- [x] Validate the OpenSpec change with `openspec validate card-feed-review-api --strict`
