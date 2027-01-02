## ADDED Requirements

### Requirement: Claims are scoped per ledger card account

The claimed set of ledger entries SHALL be computed per `ledger_account_id` across every active linked (`matched` or `created`) feed row of any connection mapped to that card, expanding split-group claims. A ledger entry already claimed by an old connection SHALL NOT be auto-matched or manually linked by a new connection; manual link SHALL fail with HTTP 409 and the same double-claim error.

#### Scenario: New connection cannot auto-match an entry claimed by the old connection
- **GIVEN** card A was mapped to connection 1 and row 1 matched ledger entry 10 of -120.00 on 2031-03-10
- **AND** connection 1 is disabled and connection 2 is mapped to card A with handover date 2031-03-08
- **WHEN** connection 2 syncs a genuinely new row of -120.00 on 2031-03-11 (within 3 days of entry 10)
- **THEN** entry 10 SHALL NOT be claimed by connection 2's row

#### Scenario: Manual link refuses a ledger entry claimed by the old connection
- **GIVEN** ledger entry 10 on card A is claimed by a matched row on connection 1
- **WHEN** a review row on connection 2 calls `POST /card-feed/review/{row_id}/link` for entry 10
- **THEN** the response SHALL be HTTP 409 with message `entry already claimed by another feed row`

### Requirement: Re-mapping to a new connection requires a handover date

Re-mapping a card to a different connection SHALL require the previous mapping to be disabled and SHALL store a `handover_date` on the new `feed_connection_account`. When omitted, `handover_date` SHALL default to the previous connection's last successful sync date (in `Asia/Taipei`) minus 7 days. CLI `accounts --map` SHALL accept `--handover-date YYYY-MM-DD` and SHALL print the default it used.

#### Scenario: Default handover date uses last successful sync minus seven days
- **GIVEN** connection 1 last synced successfully on 2031-03-20 (Taipei date) and its mapping for card A is disabled
- **WHEN** CLI `accounts --connection 2 --map 0000-src-new=A` runs without `--handover-date`
- **THEN** the new mapping SHALL store `handover_date = 2031-03-13`
- **AND** the CLI output SHALL print the default handover date `2031-03-13`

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

### Requirement: Overlap rows resent by the old connection are separated from review

Within the closed overlap window from `handover_date` through the old connection's latest posted non-removed row date on the card, a new-connection row matching an old-connection posted row's date and amount (1-to-1) SHALL be marked state `resent_from_previous`, never `review` or `matched`. `CardFeedStateCountsOut` SHALL report these rows under `resent_from_previous`. Genuinely new rows in the overlap SHALL still match or enter review normally.

#### Scenario: Resent overlap rows matching matched, ignored, and unmatched old rows stay out of review
- **GIVEN** connection 1 synced posted rows on 2031-03-14 (matched), 2031-03-15 (ignored), and 2031-03-16 (review)
- **AND** connection 2 is mapped with `handover_date = 2031-03-13`
- **WHEN** connection 2 syncs rows with those same dates and amounts
- **THEN** all three new rows SHALL be marked `resent_from_previous` and SHALL NOT enter `review`
- **AND** `CardFeedStateCountsOut.resent_from_previous` SHALL equal 3

#### Scenario: Genuinely new row inside the overlap reaches matching or review
- **GIVEN** connection 1's overlap rows end on 2031-03-16 and include no -45.00 row on 2031-03-15
- **WHEN** connection 2 syncs a posted row of -45.00 on 2031-03-15
- **THEN** the row SHALL be matched against an unclaimed ledger entry or routed to `review` after the grace period

### Requirement: Same-connection update-mode relink is unchanged

Update-mode `relink` on an existing connection SHALL NOT create a new connection, SHALL NOT set or require a `handover_date`, and SHALL keep existing sync and matching behaviour unchanged.

#### Scenario: Relinking the same connection leaves handover date unset
- **GIVEN** connection 1 is mapped to card A with `handover_date` null
- **WHEN** `relink` runs in update mode on connection 1 and the connection syncs new rows
- **THEN** `handover_date` SHALL remain null
- **AND** rows SHALL be synced and matched with no handover or resent-row behaviour
