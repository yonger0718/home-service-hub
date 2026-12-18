## ADDED Requirements

### Requirement: Default basic reward rule on a new entry

When a new `expense` or `receivable` entry is created over HTTP (`POST /entries`, or a new member without `id` on `POST /splits`, `PUT /splits/{id}`, or `PUT /entries/{id}/split`) and omits `reward_rule_ids`, the service SHALL attach the account's active basic reward rule on the entry date (`is_basic`, `is_enabled`, date within `[starts_on, ends_on]` with null open), if any. Explicit `[]`, edits of existing entries, other kinds, and internal writers SHALL NOT auto-attach.

#### Scenario: Absent field on a card with an active basic rule
- **GIVEN** an account with an enabled `is_basic` reward rule active on `2026-06-15`
- **WHEN** `POST /entries` creates an `expense` (or `receivable`) on `2026-06-15` without `reward_rule_ids` in the JSON body
- **THEN** the response SHALL include that basic rule in `rules` and a reward accrual row SHALL exist for it

#### Scenario: Explicit empty list opts out
- **GIVEN** an account with an active basic reward rule on `2026-06-15`
- **WHEN** `POST /entries` is sent with `"reward_rule_ids": []`
- **THEN** no reward rule SHALL be attached and no accrual SHALL be created

#### Scenario: No basic rule or rule not active on the entry date
- **GIVEN** an account with no basic rule, or whose basic rule is disabled, starts after `entry_date`, or ended before `entry_date`
- **WHEN** `POST /entries` creates an `expense` without `reward_rule_ids`
- **THEN** the entry SHALL be created (HTTP 201) with `rules` empty

#### Scenario: Kind not eligible
- **GIVEN** an account with an active basic reward rule
- **WHEN** `POST /entries` creates an `income` or `payable` entry without `reward_rule_ids`
- **THEN** `rules` SHALL be empty

#### Scenario: Edit of an existing entry
- **GIVEN** an existing entry that currently has the account's basic reward rule linked
- **WHEN** `PUT /entries/{id}` is sent without `reward_rule_ids`
- **THEN** the entry's reward rule links SHALL be cleared (existing whole-row replace behaviour)

#### Scenario: New split member
- **GIVEN** an account with an active basic reward rule
- **WHEN** `POST /splits`, `PUT /splits/{id}`, or `PUT /entries/{id}/split` includes a new full member without `id` and without `reward_rule_ids`
- **THEN** that new member SHALL attach the active basic rule for its own `entry_date` (or the group's when omitted), while an explicit `"reward_rule_ids": []` member or an existing member with `id` SHALL NOT auto-attach

#### Scenario: Entries created by schedules or reconciliation
- **GIVEN** an account with an active basic reward rule
- **WHEN** an entry is created internally by schedule posting, schedule loan creation, or a reconciliation action without specifying `reward_rule_ids`
- **THEN** no basic reward rule SHALL be attached automatically
