## ADDED Requirements

### Requirement: Available credit of a combined family

`available_credit` SHALL be null for every member of a combined family (a master and the cards combined into it, archived members and nested chains included) unless all members are in the same shared credit limit group. For a family wholly in one group, and for a credit account in no family, it SHALL be the `credit_limit` plus the account's balance, or plus the group's summed balances when in a group. It SHALL be null without a `credit_limit`.

#### Scenario: Family without a shared limit group
- **GIVEN** a master card and a card combined into it, both with a credit limit and neither in a shared credit limit group
- **THEN** `available_credit` SHALL be null for both

#### Scenario: Only some members in a group
- **GIVEN** a master card and one combined card in a shared credit limit group, and a second combined card in none
- **THEN** `available_credit` SHALL be null for all three

#### Scenario: Family across two groups
- **GIVEN** a master card in one shared credit limit group and a card combined into it in another
- **THEN** `available_credit` SHALL be null for both

#### Scenario: Archived member outside the group
- **GIVEN** a master card and a combined card in one shared credit limit group, and an archived combined card in none
- **THEN** `available_credit` SHALL be null for all members, also when the list leaves the archived card out

#### Scenario: Nested chain
- **GIVEN** card C combined into card B, card B combined into card A, and only A and B in a shared credit limit group
- **THEN** `available_credit` SHALL be null for all three

#### Scenario: Whole family in one group
- **GIVEN** a master card with a balance of 4,000 and a combined card with a balance of -9,000, both with a credit limit of 100,000 and in one shared credit limit group
- **THEN** `available_credit` SHALL be 95,000 for both

#### Scenario: Card outside any family
- **GIVEN** a card in no family and no group with a credit limit of 50,000 and a balance of -700
- **THEN** `available_credit` SHALL be 49,300
