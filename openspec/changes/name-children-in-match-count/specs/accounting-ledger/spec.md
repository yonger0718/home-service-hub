## ADDED Requirements

### Requirement: Preview rows say which are fee or discount children

Each item of `rows` in a `matches_unconfirmed` detail and in `matches` of the release preview SHALL carry `child`: `fee` or `discount` when the row's entry has a parent entry and that kind, else null. `child` SHALL only describe the row: it SHALL NOT be part of `confirm_token`, and `count`, the matches listed and `released_matches` SHALL be the same as without it.

#### Scenario: A member's fee child on the group's line
- **GIVEN** a group of two members, one with a fee child, printed as one statement line the run matched to the group and to the child
- **WHEN** the release preview is read
- **THEN** the match SHALL carry three `rows`: the two members with `child` null and the fee child with `child` `fee`
- **AND** `count` SHALL be 1 and `confirm_token` SHALL be the code of the three rows' ids

#### Scenario: A fee and a discount child
- **GIVEN** the same group whose first member has a fee child and a discount child, all covered by the one line
- **WHEN** the group is released without the confirmation
- **THEN** the 409 detail SHALL carry four `rows`, with `child` null, null, `fee` and `discount` for the members and the two children

#### Scenario: A fee record of its own
- **GIVEN** a statement line matched to an entry of kind `fee` that has no parent entry
- **WHEN** the matches in the way of that entry are previewed
- **THEN** its row SHALL carry `child` null
