## ADDED Requirements

### Requirement: Per-unit reward multiplier and spend rounding

A `per_unit` reward rule SHALL accept `unit_reward` (> 0; `null` = 1) and `spend_rounding` (`keep`, `round`, `floor`, `ceil`; default `keep`). Estimates SHALL take `units = |amount| / unit_spend`, round `units` to a whole number when `spend_rounding != keep`, multiply by `unit_reward` (or 1), and apply `txn_rounding` (negated for refunds). Non-`per_unit` rules SHALL reject `unit_reward` or non-`keep` `spend_rounding` with HTTP 422.

#### Scenario: Rounded spend multiplied by unit reward
- **GIVEN** a `per_unit` rule with `unit_spend = 1`, `unit_reward = 3`, `spend_rounding = round`, and `txn_rounding = keep`
- **WHEN** an expense of `213.58` accrues under the rule
- **THEN** the estimated reward SHALL be `642.0000`

#### Scenario: Defaults reproduce legacy per-unit calculation
- **GIVEN** a `per_unit` rule with `unit_spend = 30`, `unit_reward = null`, and `spend_rounding = keep`
- **WHEN** an expense of `100` accrues with `txn_rounding = keep` or `floor`
- **THEN** `units` SHALL not be quantized before `txn_rounding`, yielding `3.3333` for `keep` and `3.0000` for `floor`

#### Scenario: Unit reward rejected on percent rule
- **GIVEN** a card account
- **WHEN** a `percent` reward rule is submitted with `unit_reward = 3`
- **THEN** the response SHALL be HTTP 422 naming `unit_reward`

#### Scenario: Refund claws back the same magnitude
- **GIVEN** a `per_unit` rule with `unit_spend = 1`, `unit_reward = 3`, `spend_rounding = round`, and `txn_rounding = keep`
- **WHEN** a full refund of `213.58` linked to the purchase accrues under the rule
- **THEN** the refund accrual SHALL be `-642.0000`

#### Scenario: PUT without the two fields keeps them
- **GIVEN** a `per_unit` rule with `unit_spend = 1`, `unit_reward = 3`, and `spend_rounding = round`
- **WHEN** `PUT /accounts/{id}/reward-rules/{rule_id}` is sent with a `per_unit` payload that omits `unit_reward` and `spend_rounding`
- **THEN** the rule SHALL keep `unit_reward = 3` and `spend_rounding = round`

#### Scenario: Explicit values and a method change reset them
- **GIVEN** the same rule
- **WHEN** a `PUT` carries `unit_reward = null` and `spend_rounding = keep`, or changes the method to `percent` without the two keys
- **THEN** the rule SHALL be saved with `unit_reward = null` and `spend_rounding = keep`
