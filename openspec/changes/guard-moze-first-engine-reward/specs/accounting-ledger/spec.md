## ADDED Requirements

### Requirement: Non-reward edits skip accrual recomputation

An entry's reward-relevant key SHALL comprise its account-currency `amount`, `entry_date`, `account_id`, `kind`, `refunds_entry_id`, and linked rule ids. On an update whose key is unchanged, `after_write` SHALL skip `sync_entry` and SHALL NOT raise `first_reward_unconfirmed`. It SHALL still run review-flag restoration and `move_reward_projects`.

#### Scenario: Cosmetic edit on a MOZE-era purchase
- **GIVEN** a MOZE-era purchase linked to a second rule with no accrual
- **WHEN** an update changes only its name, merchant, description, or tags
- **THEN** the update SHALL succeed with HTTP 200
- **AND** no accrual or reward row SHALL be created

#### Scenario: Project change moves engine reward rows
- **GIVEN** a purchase with a posted engine reward row under project A
- **WHEN** an update changes only `project_id` to project B
- **THEN** the update SHALL succeed without recomputing accruals
- **AND** the engine reward row's `project_id` SHALL move to project B

### Requirement: First engine accrual on a MOZE-era purchase

A MOZE-era purchase has at least one no-accrual reward row under some rule. When a reward-relevant edit (or refund) would create a first accrual for a linked rule, the engine SHALL collect all candidates across the request and evaluate them in ONE trial savepoint in real shared-cap allocation order (`total_rounding` and `total_cap` included). Zero-effect windows SHALL be skipped.

#### Scenario: Zero money effect creates no accrual
- **GIVEN** a MOZE-era purchase linked to a 0.3% rule with `total_rounding` set to `round`
- **WHEN** its amount is updated to 156 (raw 0.468, rounded window total 0)
- **THEN** the update SHALL succeed with HTTP 200
- **AND** no accrual SHALL be created for that rule

#### Scenario: Shared cap single trial omits zero-share rules
- **GIVEN** an empty window with shared cap 10 (`total_rounding` set to `keep`) across two new rules each estimating 10
- **WHEN** a MOZE-era purchase links both rules
- **THEN** the 409 preview SHALL list only the first rule (+10) with `total 10`
- **AND** confirming SHALL post only that rule (+10) and SHALL NOT create any 0-amount accrual row

#### Scenario: Per-rule rounding across a shared-cap group matches preview and posted
- **GIVEN** two rules sharing a cap group with `total_rounding` set to `round`, each estimating 1.6 in an empty window
- **WHEN** a MOZE-era purchase links both rules
- **THEN** the 409 preview SHALL report 1.6 and 1.4 with `total 3`
- **AND** confirming SHALL post accruals of 1.6 and 1.4 (total 3)

#### Scenario: Purchase without MOZE reward rows
- **GIVEN** a purchase with no MOZE-era reward rows
- **WHEN** a reward-relevant edit attaches a rule for the first time
- **THEN** the update SHALL succeed without confirmation and create the accrual

### Requirement: Zero-allocation source rows are pruned

The first-reward trial SHALL prune each MOZE candidate source row (purchase or refund) whose own allocation is 0 and rerun without it until stable. Each round SHALL exit or strictly shrink the active candidate set. No zero-allocation MOZE candidate accrual SHALL be previewed or created; ordinary non-candidate rows MAY still appear at "0".

#### Scenario: A zero-allocation refund is pruned independently of its purchase
- **GIVEN** a MOZE-era purchase of 1000 with a refund of 1 and a newly attached 1% rule with `txn_rounding` set to `floor`
- **WHEN** the engine trials the purchase and refund together
- **THEN** `new_items` SHALL contain only the purchase allocation of 10 and `total` SHALL be 10
- **AND** confirm SHALL create exactly one accrual of 10 and no accrual for the refund
- **AND** the test SHALL compare each preview item to the confirmed row, including both window boundaries

### Requirement: First reward preview body

The 409 JSON SHALL contain `new_items` (each new accrual's final amount, source identity, rule and window), `adjustments` (changed pre-request accruals with stable `accrual_id`, `entry_id`, rule, window, `before`, `after`), `total` (new amounts plus adjustment deltas), and `first_reward_token`. Amounts SHALL be exact decimal strings; dates ISO dates. Rows created by this request SHALL NOT be adjustments.

#### Scenario: Keep cap displacement separates new allocations from existing changes
- **GIVEN** a later existing accrual of 8 under a cap of 10 with `total_rounding` set to `keep`
- **WHEN** two earlier MOZE-era candidates allocate 1 and 5 in that order
- **THEN** `new_items` SHALL list 1 and 5, `adjustments` SHALL list the existing accrual changing from 8 to 4, and `total` SHALL be 2
- **AND** confirmed rows SHALL match each preview item in entry, rule, window and amount

### Requirement: First reward preview equals confirmed rows

Item identity and adjustment baselines SHALL precede request writes. The trial SHALL still evaluate candidate effects against the post-write cap base. Each item SHALL equal its confirmed row in source identity, rule, both window boundaries and final amount. Confirm SHALL recreate only surviving candidates in trial insertion order. Tests SHALL compare every new row, including ordinary new members, and adjustment item by item.

#### Scenario: Window aggregation pushes total above zero
- **GIVEN** a window holding an accrual of 50 at 1% with `total_rounding` set to `floor` (total 0)
- **WHEN** a MOZE-era purchase of 50 in the same window triggers its first accrual for that rule
- **THEN** the window delta SHALL be 1 and the update SHALL answer 409 `first_reward_unconfirmed`
- **AND** `new_items` SHALL report 0.5 and `adjustments` SHALL report the existing row changing from 0 to 0.5
- **AND** confirm SHALL write exactly those amounts, compared item by item in the test

### Requirement: Confirmation for first engine reward

When surviving candidates have nonzero effects, the write SHALL roll back with HTTP 409 `first_reward_unconfirmed: <JSON>` in the existing envelope. The five entry, transfer, split, convert and rule-update routes SHALL require `confirm_first_reward=true` (admin scope) and the preview's `first_reward_token` to confirm. Missing tokens, changed requests or changed final plans SHALL be refused with 409.

#### Scenario: Multi-member split collects all previews before raising
- **GIVEN** a split with two MOZE-era members each gaining a different new rule (+10 and +20)
- **WHEN** `PUT /splits/{id}` is called without confirmation
- **THEN** the answer SHALL be 409 `first_reward_unconfirmed` listing both members and `total 30`
- **AND** nothing SHALL be written (entries, links, groups, and accruals unchanged)
- **AND** resending with `?confirm_first_reward=true` and the preview token SHALL post exactly 10 and 20

#### Scenario: Unconfirmed edit rolls back
- **GIVEN** a MOZE-era purchase linked to a 2% rule with no accrual
- **WHEN** `PUT /entries/{id}` changes its amount to 2000 without confirmation
- **THEN** the answer SHALL be 409 `first_reward_unconfirmed` with JSON detail listing the actual new accruals, separate existing-row adjustments, and net total
- **AND** the purchase's stored amount and accruals SHALL remain unchanged

#### Scenario: Admin confirms and write-only token is refused
- **GIVEN** the same purchase
- **WHEN** `PUT /entries/{id}?confirm_first_reward=true` is called with a write-only token
- **THEN** the answer SHALL be 403 `scope` and nothing SHALL be written
- **AND** calling the same request with the preview token and an `admin` or `legacy` token SHALL succeed and book the accrual


### Requirement: Stable identity for request-created entries

New items on pre-request entries SHALL use `entry_id`. Items on new split members SHALL use `request_key` equal to `members.<index>` (zero-based submitted position), `entry_date`, and nullable `entry_name`, with no database ids. A newly created refund SHALL use `request_key` equal to `refund`. Each new accrual SHALL appear once at its final amount. The confirm token SHALL bind the request and final stable plan without request-created ids.

#### Scenario: Cross-day convert survives sequence advancement
- **GIVEN** an anchor of 600 on March 5 and a new member of 700 on March 10 sharing a cap of 10 at 1%
- **WHEN** converting previews and rolls back
- **THEN** the anchor SHALL be a new item of 6 with its existing id, the member a new item of 4 with its submitted position, adjustments empty, and total 10
- **AND** confirm with the preview token SHALL succeed despite rebuilt entry and accrual ids differing
- **AND** all preview database ids SHALL exist after confirm and member keys SHALL map by submitted position

#### Scenario: Existing and new rows share a window
- **GIVEN** a later pre-request accrual of 8 and a new member of 100 alongside an anchor of 600, sharing a cap of 10 at 1%
- **WHEN** the request previews
- **THEN** the existing accrual SHALL be an adjustment from 8 to 3 with its real ids
- **AND** new items SHALL contain the anchor's 6 and the new member's final 1 with its request key, total 2
- **AND** confirm SHALL match every item exactly

#### Scenario: Changed request is refused even if its capped amount is unchanged
- **GIVEN** a cross-day convert preview with a token and a new member capped at 4
- **WHEN** the member amount changes from 700 to 701 before confirmation with that token
- **THEN** the request SHALL receive 409 and write nothing

#### Scenario: Changed allocation returns a fresh preview
- **GIVEN** a preview adjusting a pre-request row from 8 to 3
- **WHEN** that row changes to 7 before confirmation
- **THEN** confirmation SHALL return 409 with a fresh preview and a different token
- **AND** confirming that fresh preview SHALL match every new item and adjustment

### Requirement: Independent split confirmations

Split PUT SHALL check group, schedule, count, members and protected members, then require member `confirm_token` before preparation or locks. Reward confirmation SHALL follow with distinct `first_reward_token`; both may be sent together. Each 409 SHALL write nothing. The reward digest SHALL exclude query tokens; adding a reward token SHALL preserve the member token.

#### Scenario: Delete a member and create a first reward
- **WHEN** a split PUT omits a member and needs a first engine reward
- **THEN** it SHALL first return `members_unconfirmed` without writes
- **AND** the identical body with `confirm_token` SHALL return `first_reward_unconfirmed` without writes
- **AND** the same body with both tokens and `confirm_first_reward=true` SHALL write exactly the previewed accruals
