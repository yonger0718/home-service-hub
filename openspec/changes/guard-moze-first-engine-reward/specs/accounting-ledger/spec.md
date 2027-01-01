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

A MOZE-era purchase has at least one no-accrual reward row under some rule. When a reward-relevant edit (or refund) would create a first accrual for a linked rule, the engine SHALL collect all candidates across the request and evaluate them in ONE trial savepoint in real shared-cap allocation order (`total_rounding` and `total_cap` included), pruning each individual zero-allocation source row (purchase or refund) and rerunning without it until stable. Each round SHALL exit or strictly shrink the active source-row set. Zero-effect windows SHALL be skipped; no zero-allocation source accrual SHALL be previewed or created.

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

#### Scenario: Window aggregation pushes total above zero
- **GIVEN** a window holding an accrual of 50 at 1% with `total_rounding` set to `floor` (total 0)
- **WHEN** a MOZE-era purchase of 50 in the same window triggers its first accrual for that rule
- **THEN** the window delta SHALL be 1 and the update SHALL answer 409 `first_reward_unconfirmed`
- **AND** `new_items` SHALL report 0.5 and `adjustments` SHALL report the existing row changing from 0 to 0.5
- **AND** confirm SHALL write exactly those amounts, compared item by item in the test

#### Scenario: Purchase without MOZE reward rows
- **GIVEN** a purchase with no MOZE-era reward rows
- **WHEN** a reward-relevant edit attaches a rule for the first time
- **THEN** the update SHALL succeed without confirmation and create the accrual

### Requirement: Confirmation for first engine reward

When surviving candidates have nonzero effects, the write SHALL fail with HTTP 409, keeping the existing error envelope and code. Its `message` SHALL be `first_reward_unconfirmed: <JSON>` (replacing the previous prose detail), and the write SHALL roll back. The JSON object SHALL contain:

- `new_items`: one item per new accrual the confirmed guard creates, with `entry_id` (the actual source row, including a refund), `rule_id`, `rule_name`, `window_start`, `window_end`, and `amount`.
- `adjustments`: one item per existing accrual whose amount the trial changes, with `accrual_id`, `entry_id`, `rule_id`, `rule_name`, `window_start`, `window_end`, `before`, and `after`. Unchanged rows SHALL be omitted.
- `total`: the net effect, equal to the sum of new amounts plus the sum of existing `after - before` changes.

All amount fields SHALL be exact decimal strings; dates SHALL be ISO dates. The baseline SHALL be the final state of non-candidate writes in this request, immediately before the guarded trial. Each new item and each adjustment SHALL equal the confirmed accrual row item by item in source entry, rule, both window boundaries, and amount; adjustment identity and before/after SHALL also match. Existing-row deltas SHALL NOT be folded into new amounts. Confirm SHALL recreate only surviving trial source rows in the same insertion order before recomputing under the held locks. Integration tests SHALL compare these row identities and amounts, including adjustments and net total, rather than only comparing sums. The five update routes (`PUT /entries/{id}`, `PUT /transfers/{group_id}`, `PUT /splits/{id}`, `PUT /entries/{id}/split`, `PUT /entries/{id}/reward-rules`) SHALL accept `?confirm_first_reward=true` (`admin` scope) to post the previewed accruals.

#### Scenario: Multi-member split collects all previews before raising
- **GIVEN** a split with two MOZE-era members each gaining a different new rule (+10 and +20)
- **WHEN** `PUT /splits/{id}` is called without confirmation
- **THEN** the answer SHALL be 409 `first_reward_unconfirmed` listing both members and `total 30`
- **AND** nothing SHALL be written (entries, links, groups, and accruals unchanged)
- **AND** resending with `?confirm_first_reward=true` SHALL post exactly 10 and 20

#### Scenario: Unconfirmed edit rolls back
- **GIVEN** a MOZE-era purchase linked to a 2% rule with no accrual
- **WHEN** `PUT /entries/{id}` changes its amount to 2000 without confirmation
- **THEN** the answer SHALL be 409 `first_reward_unconfirmed` with JSON detail listing the actual new accruals, separate existing-row adjustments, and net total
- **AND** the purchase's stored amount and accruals SHALL remain unchanged

#### Scenario: Admin confirms and write-only token is refused
- **GIVEN** the same purchase
- **WHEN** `PUT /entries/{id}?confirm_first_reward=true` is called with a write-only token
- **THEN** the answer SHALL be 403 `scope` and nothing SHALL be written
- **AND** calling the same request with an `admin` or `legacy` token SHALL succeed and book the accrual


#### Scenario: Keep cap displacement separates new allocations from existing changes
- **GIVEN** a later existing accrual of 8 under a cap of 10 with `total_rounding` set to `keep`
- **WHEN** two earlier MOZE-era candidates allocate 1 and 5 in that order
- **THEN** `new_items` SHALL list 1 and 5, `adjustments` SHALL list the existing accrual changing from 8 to 4, and `total` SHALL be 2
- **AND** confirmed rows SHALL match each preview item in entry, rule, window and amount

#### Scenario: A zero-allocation refund is pruned independently of its purchase
- **GIVEN** a MOZE-era purchase of 1000 with a refund of 1 and a newly attached 1% rule with `txn_rounding` set to `floor`
- **WHEN** the engine trials the purchase and refund together
- **THEN** `new_items` SHALL contain only the purchase allocation of 10 and `total` SHALL be 10
- **AND** confirm SHALL create exactly one accrual of 10 and no accrual for the refund
- **AND** the test SHALL compare each preview item to the confirmed row, including both window boundaries
