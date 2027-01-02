## ADDED Requirements

### Requirement: Batch-loaded review candidates

Review items in `GET /card-feed/review` SHALL include `candidates` (empty for other states): up to 5 unclaimed entries on the card, best first, loaded in a fixed number of queries. Each candidate SHALL expose `entry_id`, `entry_date`, `posted_date`, `name`, `merchant`, `amount`, `currency`, `original_amount`, `original_currency`, `kind`, `refundable_amount`, signed `day_diff`, and `amount_diff`.

#### Scenario: Candidates ordered best first and batch-loaded
- **GIVEN** multiple review rows on a card with exact and near unclaimed entries
- **WHEN** `GET /card-feed/review` is requested
- **THEN** each review item returns up to 5 candidates ordered best first with signed `day_diff`, `amount_diff`, and `refundable_amount`
- **AND** the SQL query count stays fixed regardless of the number of items on the page

### Requirement: Reason groups and cross-page group counts

Each review item SHALL include `group`: `date_close` (near, equal amount, different date), `amount_close` (near, differing amount within near tolerance), `ambiguous`, `unrecorded`, or `other` (all other review reasons), derived from `review_reason` and the best candidate without changing matcher rules. `GET /card-feed/review` SHALL accept `group` as a filter and return `group_counts` across all review rows matching the other filters, not only the current page.

#### Scenario: Group filter and cross-page counts
- **GIVEN** review items spanning `date_close`, `amount_close`, `ambiguous`, `unrecorded`, and `other` across multiple pages
- **WHEN** `GET /card-feed/review?limit=2&group=amount_close` is requested
- **THEN** only `amount_close` items are returned
- **AND** `group_counts` reflects every group across all matching review rows

### Requirement: Matched tab includes auto and manual links

`GET /card-feed/review?state=matched` SHALL return both automatically and manually matched rows. Each matched item SHALL include `linked_entry` in candidate shape and `match_source` (`auto` or `manual`), derived from existing decision metadata (`decided_at`/`decided_by`). The route SHALL accept `match_source=auto` or `match_source=manual` to filter matched rows.

#### Scenario: Filter matched rows by match source
- **GIVEN** one auto-matched row and one manually linked row
- **WHEN** `GET /card-feed/review?state=matched` is called without and with `match_source`
- **THEN** unfiltered returns both rows with `linked_entry` and `match_source`, while `match_source=auto` and `match_source=manual` each return their respective row

### Requirement: Card-scoped ledger search for manual linking

`GET /card-feed/review/{row_id}/search` (read scope) SHALL return up to 50 card-scoped top-level candidates filtered by `q` (name/merchant substring), `date_from`, `date_to`, `amount_min`, `amount_max`, `kind`, and `limit`. Default dates SHALL span ±14 days around the bank date, or 90 days before it for `kind=expense`. Linking searches SHALL exclude entries claimed by feed rows.

#### Scenario: Search by name, amount, date and expense lookback
- **GIVEN** claimed and unclaimed entries on the row's card and entries on another card
- **WHEN** `GET /card-feed/review/{row_id}/search` is called with `q`, amount bounds, or `kind=expense`
- **THEN** only matching entries on the row's card are returned in candidate shape
- **AND** claimed entries are excluded from linking searches while `kind=expense` uses the 90-day lookback window

### Requirement: All-or-nothing bulk link and identical row key

`POST /card-feed/review/bulk-link` (write scope) SHALL accept 2 to 50 `{row_id, entry_id}` pairs with no duplicate row or entry, validate every pair under the single-link rules and locks in one transaction, and commit all or none; any failure SHALL link nothing and name the failing pair. Each review item SHALL carry `identical_key` shared by review rows on the same card with the same bank date, amount, and merchant text, or null when the row has no twin.

#### Scenario: Bulk link fails atomically when one pair is invalid
- **GIVEN** three identical review rows sharing one `identical_key` and one single review row with null `identical_key`
- **WHEN** `POST /card-feed/review/bulk-link` is called with one valid pair and one invalid pair
- **THEN** the request fails naming the failing pair and neither row is linked

### Requirement: Currency follows the card account

Item and candidate `amount` and `currency` values SHALL use the card account's currency. If a stored feed row carries a currency different from its mapped card account's currency, the item SHALL retain the row's stored currency and set `currency_mismatch` to `true`; otherwise `currency_mismatch` SHALL be `false`.

#### Scenario: Mismatched feed row currency is flagged
- **GIVEN** a USD card account with a feed row stored in EUR
- **WHEN** the review list is fetched
- **THEN** the item keeps `currency` as `EUR` and sets `currency_mismatch` to `true`

### Requirement: Unchanged refund and entry creation flows

Refund linking and adding a missing ledger entry before linking SHALL continue to use existing `kind` values, `POST /entries`, and `POST /card-feed/review/{row_id}/link` without introducing a dedicated endpoint.

#### Scenario: Existing link route links a newly created refund entry
- **GIVEN** a review refund row and a newly created ledger refund entry on the card
- **WHEN** `POST /card-feed/review/{row_id}/link` is called
- **THEN** the row becomes matched to the refund entry

### Requirement: Notification center stays frontend-assembled

Because HomeHub's notification center assembles all task counts in the frontend from domain read endpoints rather than a backend summary service, this backend change SHALL NOT add a notification summary endpoint.

#### Scenario: Review count is readable from the existing list route
- **GIVEN** review items exist for a card
- **WHEN** a caller queries `GET /card-feed/review?limit=1`
- **THEN** `total` and `counts.review` report the pending review count

### Requirement: Search over all dates

`GET /card-feed/review/{row_id}/search` SHALL accept `all_dates=true` to omit any date window while keeping card scoping, claimed-entry exclusion for linking searches, at most 50 results, and newest-first ordering.

#### Scenario: All-dates search returns entries outside the default window
- **GIVEN** an unclaimed card entry dated 120 days before the bank date
- **WHEN** `GET /card-feed/review/{row_id}/search?all_dates=true` is called
- **THEN** that entry is returned in newest-first order

### Requirement: Structured change history after link

When sync transitions a linked row to `review` with `changed_after_link`, it SHALL store the pre-change `amount`, `currency`, `posted_date`, and `authorized_date` in `feed_transaction.change_before`. Items SHALL expose `change_before`, and `changed_after_link` or `removed_after_link` items SHALL expose `linked_entry` in candidate shape. Legacy rows without `change_before` SHALL parse the stored `(was ...)` reason text when parseable.

#### Scenario: Stored and legacy change_before values are exposed
- **GIVEN** one row changed after migration with `change_before` populated and one legacy row with only a parseable `(was ...)` reason
- **WHEN** `GET /card-feed/review` is requested
- **THEN** both items expose structured `change_before` and `linked_entry`

### Requirement: Statement credits booking and reward row kind

Feed rows SHALL support `kind="reward"` (never auto-classified) and positive non-payment rows MAY link to `reward` entries. `POST /card-feed/review/{row_id}/book-credit` (admin only) SHALL return 409 `existing_credit` if an unclaimed matching `reward` entry exists within ±7 days, else atomically create and link one idempotently via `client_token`. Reopen SHALL keep the entry. Items SHALL expose `add_actions`.

#### Scenario: Admin books credit idempotently and statement reconciles it
- **GIVEN** an unlinked positive non-payment review row
- **WHEN** an admin calls `POST /card-feed/review/{row_id}/book-credit` twice with the same `client_token`
- **THEN** exactly one `reward` entry is created and linked with `kind="reward"` and `match_source="manual"`
- **AND** a write-only token receives 403 `scope`, unlinking keeps the entry so a later book-credit answers 409 `existing_credit`, reward accruals are untouched, and a matching statement `reward` line pairs with it without creating a new entry or open case

### Requirement: Unparseable legacy change_before fallback

When a `changed_after_link` row has `change_before` null and its legacy reason text cannot be parsed into structured fields, the item SHALL set `change_before` to null and populate `change_before_text` with the original `was ...` text so the UI never displays a blank prior-value block.

#### Scenario: Unparseable legacy reason populates change_before_text
- **GIVEN** a legacy `changed_after_link` row whose reason contains an unparseable `(was ...)` note and null `change_before`
- **WHEN** `GET /card-feed/review` is requested
- **THEN** the item returns `change_before` as null and `change_before_text` with the original `was ...` text
