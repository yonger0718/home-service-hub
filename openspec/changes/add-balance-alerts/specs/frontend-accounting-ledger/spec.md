## ADDED Requirements

### Requirement: Balance alert row in account settings

帳戶設定 SHALL show one alert row per account: 「餘額低於…時提醒」 in 基本 for a non-credit account, 「可用額度低於…時提醒」 in 信用卡 for a credit account. The row SHALL open the amount sheet, read 未設定 when empty, and save an empty value as no alert. On a credit account without a credit limit the row SHALL be disabled with the hint 「先設定信用額度」. A validation error SHALL show under the row.

#### Scenario: Set a threshold on a bank account
- **WHEN** the owner enters 5,000 in 餘額低於…時提醒 and saves
- **THEN** the row SHALL read `$5,000` and the account SHALL be saved with `balance_alert_below = 5000`

#### Scenario: Clear a threshold
- **WHEN** the owner empties the amount and saves
- **THEN** the row SHALL read 未設定 and the account SHALL be saved with `balance_alert_below = null`

#### Scenario: Card without a limit
- **GIVEN** a credit account with no credit limit
- **THEN** 可用額度低於…時提醒 SHALL be disabled and SHALL show 「先設定信用額度」

### Requirement: Balance alert row on combined cards

On a credit account that has a credit limit, belongs to a combined-card family (a master with combined cards, or a card combined into another account) and is in no shared credit limit group, 可用額度低於…時提醒 SHALL be disabled with the hint 「先設定共用額度」, and a threshold already stored on the account SHALL be kept. In a shared credit limit group the row SHALL be enabled.

#### Scenario: Combined card without a shared limit group
- **GIVEN** a card combined into another account, with a credit limit and no shared credit limit group
- **THEN** 可用額度低於…時提醒 SHALL be disabled and SHALL show 「先設定共用額度」

#### Scenario: Combined card in a shared limit group
- **GIVEN** a card combined into another account, with a credit limit and a shared credit limit group
- **THEN** 可用額度低於…時提醒 SHALL be enabled
