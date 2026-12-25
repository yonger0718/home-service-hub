## ADDED Requirements

### Requirement: Balance alert tasks

The page SHALL show one task in 今天 for each account whose figure is below its `balance_alert_below`: the balance for a non-credit account, the `available_credit` returned by the account API for a credit account (the page SHALL NOT compute available credit itself). The task SHALL count, SHALL be snoozable, SHALL belong to the 財務 source, and SHALL disappear when the figure is at or above the threshold.

#### Scenario: Bank account below its threshold
- **GIVEN** 國泰活存 with a balance of 3,200 and a threshold of 5,000
- **WHEN** the page renders
- **THEN** 今天 SHALL show 「國泰活存 餘額偏低」 with 「剩 $3,200」 and 「提醒值 $5,000」, and the count SHALL include it

#### Scenario: One unit below a large threshold
- **GIVEN** a non-credit account with `balance_alert_below = 1000000000000.0001` and a balance of `1000000000000.0000`
- **THEN** the task SHALL show (amounts are compared as exact decimals, not as floating-point numbers)

#### Scenario: At the threshold
- **GIVEN** an account with a balance of 5,000 and a threshold of 5,000
- **THEN** no task SHALL show

#### Scenario: Card close to its limit
- **GIVEN** a card with a credit limit of 100,000, an `available_credit` of 12,000 and a threshold of 20,000
- **WHEN** the page renders
- **THEN** 今天 SHALL show 「可用額度偏低」 for that card with 「剩 $12,000」

#### Scenario: Topped up
- **GIVEN** a balance alert task for 國泰活存
- **WHEN** a transfer brings its balance to 8,000 and the center reloads
- **THEN** the task SHALL be gone and the count SHALL drop by one

### Requirement: Accounts that never raise a balance alert

Archived accounts, valuation-backed accounts, accounts whose balance is unavailable and credit accounts whose `available_credit` is null (no credit limit) SHALL produce no balance alert task.

#### Scenario: Card without a limit
- **GIVEN** a credit account with a threshold and no credit limit
- **THEN** no task SHALL show

#### Scenario: Archived account
- **GIVEN** an archived account below its threshold
- **THEN** no task SHALL show

### Requirement: One balance alert per shared credit limit group

Accounts sharing one credit limit SHALL produce at most one balance alert task: the member whose `available_credit` is furthest below its own threshold, the lowest account id on a tie.

#### Scenario: Two cards on one limit
- **GIVEN** two cards in one sharing group, each with an `available_credit` of 10,000, one of them with a threshold of 20,000
- **WHEN** the page renders
- **THEN** exactly one task SHALL show, with 「剩 $10,000」

#### Scenario: Equal shortfalls
- **GIVEN** two cards in one group, the first with threshold 0.30 and available credit 0.20, the second with threshold 0.20 and available credit 0.10
- **THEN** the task SHALL be the one of the lower account id (both are 0.10 below)

#### Scenario: Two members below their thresholds
- **GIVEN** two cards in one sharing group, card A with an `available_credit` of 10,000 and a threshold of 20,000, card B with an `available_credit` of 10,000 and a threshold of 50,000
- **WHEN** the page renders
- **THEN** exactly one task SHALL show, for card B

### Requirement: Combined cards without a shared limit group raise no balance alert

A credit account that belongs to a combined-card family (a master with combined cards, or a card combined into another account) and is in no shared credit limit group SHALL produce no balance alert task, because its `available_credit` does not reflect the family. In a shared credit limit group the family SHALL follow the group rule.

#### Scenario: Combined cards without a shared limit group
- **GIVEN** a master card and a card combined into it, neither in a shared credit limit group, each with a threshold above its `available_credit`
- **THEN** no task SHALL show for either

#### Scenario: Combined cards in a shared limit group
- **GIVEN** a master card and a card combined into it, both in one shared credit limit group, one of them with a threshold above its `available_credit`
- **THEN** exactly one task SHALL show for the group

### Requirement: Balance alert snooze

A snoozed balance alert task SHALL wake when its account's threshold changes and SHALL NOT wake when only the balance changes.

#### Scenario: Snoozed task and a changed threshold
- **GIVEN** a snoozed balance alert task
- **WHEN** the owner changes that account's threshold
- **THEN** the task SHALL show again if the figure is still below the new threshold

#### Scenario: Snoozed task and a new entry
- **GIVEN** a snoozed balance alert task
- **WHEN** a new expense lowers the balance further
- **THEN** the task SHALL stay snoozed

#### Scenario: Snoozed task that went away and came back
- **GIVEN** a snoozed balance alert task whose account rose to its threshold or above, so the task left the page
- **WHEN** the account later falls below its threshold again
- **THEN** the task SHALL show again without waiting for the earlier snooze to end
