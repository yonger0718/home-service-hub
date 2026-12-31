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

A MOZE-era purchase has at least one no-accrual reward row under some rule. When a reward-relevant edit would create the first accrual of a non-skipped linked rule for such a purchase, the engine SHALL measure the rule window's money delta after `total_rounding` and `total_cap` inside a savepoint. Refunds of a MOZE-era purchase whose rule has no accrual SHALL follow the same rule.

#### Scenario: Zero money effect creates no accrual
- **GIVEN** a MOZE-era purchase linked to a 0.3% rule with `total_rounding` set to `round`
- **WHEN** its amount is updated to 156 (raw 0.468, rounded window total 0)
- **THEN** the update SHALL succeed with HTTP 200
- **AND** no accrual SHALL be created for that rule

#### Scenario: Window aggregation pushes total above zero
- **GIVEN** a window holding an accrual of 50 at 1% with `total_rounding` set to `floor` (total 0)
- **WHEN** a MOZE-era purchase of 50 in the same window triggers its first accrual for that rule
- **THEN** the window delta SHALL be 1 and the update SHALL answer 409 `first_reward_unconfirmed`

#### Scenario: Purchase without MOZE reward rows
- **GIVEN** a purchase with no MOZE-era reward rows
- **WHEN** a reward-relevant edit attaches a rule for the first time
- **THEN** the update SHALL succeed without confirmation and create the accrual

### Requirement: Confirmation for first engine reward

When the measured window delta is nonzero, the write SHALL fail with HTTP 409 `first_reward_unconfirmed` naming rule id, rule name, estimated amount, and window on one line, and SHALL write nothing. `PUT /entries/{id}`, `PUT /transfers/{group_id}`, `PUT /splits/{id}`, `PUT /entries/{id}/split`, and `PUT /entries/{id}/reward-rules` SHALL accept `?confirm_first_reward=true`, requiring the `admin` scope (403 `scope` otherwise), to book the accrual normally.

#### Scenario: Unconfirmed edit rolls back
- **GIVEN** a MOZE-era purchase linked to a 2% rule with no accrual
- **WHEN** `PUT /entries/{id}` changes its amount to 2000 without confirmation
- **THEN** the answer SHALL be 409 `first_reward_unconfirmed` with one-line detail
- **AND** the purchase's stored amount and accruals SHALL remain unchanged

#### Scenario: Admin confirms and write-only token is refused
- **GIVEN** the same purchase
- **WHEN** `PUT /entries/{id}?confirm_first_reward=true` is called with a write-only token
- **THEN** the answer SHALL be 403 `scope` and nothing SHALL be written
- **AND** calling the same request with an `admin` or `legacy` token SHALL succeed and book the accrual
