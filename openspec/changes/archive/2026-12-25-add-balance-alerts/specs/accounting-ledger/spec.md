## ADDED Requirements

### Requirement: Account balance alert threshold

The `account` table SHALL carry `balance_alert_below` (NUMERIC(20,4), nullable, `>= 0`), an amount in the account's currency; NULL means no alert. Account reads SHALL return it and account writes SHALL accept it. A write that omits the field SHALL keep the stored value; an explicit null SHALL clear it. A write that changes `is_credit` without setting `balance_alert_below` SHALL clear it. An import SHALL NOT change it.

#### Scenario: Round trip
- **WHEN** an account is updated with `balance_alert_below = 5000`
- **THEN** reading the account SHALL return `balance_alert_below = "5000.0000"`

#### Scenario: Omitted on a write
- **GIVEN** an account with `balance_alert_below = 5000`
- **WHEN** the account is updated by a body that does not carry `balance_alert_below` and does not change `is_credit`
- **THEN** reading the account SHALL still return `balance_alert_below = "5000.0000"`

#### Scenario: Negative threshold rejected
- **WHEN** an account is updated with `balance_alert_below = -1`
- **THEN** the API SHALL reject the write with a validation error naming the field

#### Scenario: Cleared when the account kind changes
- **GIVEN** a non-credit account with `balance_alert_below = 5000`
- **WHEN** it is updated with `is_credit = true` and no `balance_alert_below`
- **THEN** `balance_alert_below` SHALL be NULL

#### Scenario: Import leaves it alone
- **GIVEN** an account with `balance_alert_below = 5000` and `settings_locally_edited = false`
- **WHEN** a MOZE backup import overwrites the account's settings
- **THEN** `balance_alert_below` SHALL still be 5000
