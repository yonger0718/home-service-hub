## MODIFIED Requirements

### Requirement: Accounts that never raise a balance alert

Archived accounts, valuation-backed accounts, accounts whose balance is unavailable and credit accounts whose `available_credit` is null (no credit limit, or a combined-card family not wholly in one shared credit limit group) SHALL produce no balance alert task.

#### Scenario: Card without a limit
- **GIVEN** a credit account with a threshold and no credit limit
- **THEN** no task SHALL show

#### Scenario: Archived account
- **GIVEN** an archived account below its threshold
- **THEN** no task SHALL show

### Requirement: Combined cards without a shared limit group raise no balance alert

A credit account that belongs to a combined-card family (a master with combined cards, or a card combined into another account) that is not wholly in one shared credit limit group SHALL produce no balance alert task: the API returns no `available_credit` for it, and the page SHALL follow that null without judging the family itself. Wholly in one group the family SHALL follow the group rule.

#### Scenario: Combined cards without a shared limit group
- **GIVEN** a master card and a card combined into it, neither in a shared credit limit group, each with a threshold
- **THEN** no task SHALL show for either

#### Scenario: Combined cards in a shared limit group
- **GIVEN** a master card and a card combined into it, both in one shared credit limit group, one of them with a threshold above its `available_credit`
- **THEN** exactly one task SHALL show for the group

#### Scenario: Only some members in a group
- **GIVEN** a master card and one combined card in a shared credit limit group and a second combined card in none, each with a threshold
- **THEN** no task SHALL show for any of them

#### Scenario: Family across two groups
- **GIVEN** a master card in one shared credit limit group and a card combined into it in another, each with a threshold
- **THEN** no task SHALL show for either
