## ADDED Requirements

### Requirement: Updates keep rule links and tags the body does not send

`PUT /api/accounting/entries/{id}`, `PUT /api/accounting/transfers/{group_id}`, an existing full member (one with `id`) of `PUT /api/accounting/splits/{group_id}` and the converted entry of `PUT /api/accounting/entries/{id}/split` SHALL keep the stored `reward_rule_ids` and `tags` when the request body does not send the field. A sent value, `[]` included, SHALL replace the stored one. Every other optional field SHALL be written as sent, its default when left out.

#### Scenario: Omitted fields keep
- **GIVEN** an entry linked to rule A with two tags
- **WHEN** it is updated with a new amount and a body without `reward_rule_ids` and `tags`
- **THEN** the entry SHALL still be linked to rule A and carry both tags

#### Scenario: Empty lists clear
- **GIVEN** the same entry
- **WHEN** it is updated with `reward_rule_ids: []` and `tags: []`
- **THEN** the entry SHALL have no rule link and no tag

#### Scenario: One kept, one replaced
- **GIVEN** the same entry
- **WHEN** it is updated with `tags` naming one new tag and no `reward_rule_ids`
- **THEN** the entry SHALL carry only the new tag and still be linked to rule A

### Requirement: Kept values per route

For a transfer the kept links SHALL be the out leg's and each leg SHALL keep its own tags. For a split, an existing full member SHALL keep its own tags, not take the group's. A new split member (no `id`) SHALL be unchanged: it takes the group's tags when it sends none and the default basic rule when it sends no `reward_rule_ids`. A member that, with its kept values, equals its stored row SHALL NOT be rewritten.

#### Scenario: Transfer legs
- **GIVEN** a transfer whose out leg is linked to rule A and whose legs carry different tags
- **WHEN** it is updated with a new name and no `reward_rule_ids` and `tags`
- **THEN** the out leg SHALL still be linked to rule A and each leg SHALL keep its own tags

#### Scenario: Existing and new split members
- **GIVEN** a split with a member linked to rule A and tagged, and a card with a basic rule
- **WHEN** the split is updated with that member by `id` without the two fields, a new member without them and group `tags`
- **THEN** the existing member SHALL keep rule A and its own tags
- **AND** the new member SHALL take the group's tags and the basic rule

### Requirement: Kept rule links must fit the update

Kept rule links SHALL be checked against the account of the update. A kept link whose rule does not belong to that account SHALL be refused with HTTP 422 naming `reward_rule_ids` (`members.{i}.reward_rule_ids` for a split member), with a message that asks the caller to send the field; nothing SHALL be written and no link SHALL be dropped. A kept link whose rule was disabled or expired SHALL pass, as a current link does when it is sent back.

#### Scenario: Account changed
- **GIVEN** an entry on card X linked to a rule of card X
- **WHEN** it is updated to card Y with a body without `reward_rule_ids`
- **THEN** the answer SHALL be 422 naming `reward_rule_ids`
- **AND** no row, link or accrual SHALL have changed

#### Scenario: Caller decides
- **GIVEN** the same entry
- **WHEN** it is updated to card Y with `reward_rule_ids: []`
- **THEN** the update SHALL succeed and the entry SHALL have no rule link

### Requirement: Kept values are the ones the write replaces

The kept values SHALL be those of the rows the update holds locked. For an entry and a transfer they SHALL be read after the row locks are taken. For a split and a conversion they are read before the locks: the server SHALL check inside the locks that they are still the row's and SHALL answer HTTP 409 `retry` without writing when they are not.

#### Scenario: Changed just before the lock
- **GIVEN** an entry linked to rule A
- **WHEN** another request links it to rule B after an update without `reward_rule_ids` has started and before that update locks the entry
- **THEN** the entry SHALL be linked to rule B after the update

#### Scenario: Split member changed before the locks
- **GIVEN** a split member linked to rule A
- **WHEN** another request changes its link while a split update without that member's `reward_rule_ids` is between its read and its locks
- **THEN** the split update SHALL answer 409 `retry` and write nothing

### Requirement: Kept links are judged on one read

Kept links SHALL count as already attached in the rule check, judged on the same read the kept links came from and not on a later one. A kept link whose rule is disabled or expired and that another request removes while the update runs SHALL therefore never be refused with HTTP 422. A split update or a conversion SHALL answer 409 `retry` and write nothing; an entry or transfer update SHALL succeed and keep the links the locked row has. A kept link of another account SHALL still answer 422.

#### Scenario: Lapsed link removed during a split update
- **GIVEN** a split member linked to rule A, which is disabled or expired
- **WHEN** another request removes that link after a split update without the member's `reward_rule_ids` has read it and before its locks
- **THEN** the split update SHALL answer 409 `retry`, not 422
- **AND** no row, link or accrual SHALL have been written by it

#### Scenario: Lapsed link removed during a conversion
- **GIVEN** an entry linked to rule A, which is disabled or expired
- **WHEN** another request removes that link after a conversion without the entry's `reward_rule_ids` has read it and before its lock
- **THEN** the conversion SHALL answer 409 `retry`, not 422, and no group SHALL exist

#### Scenario: Lapsed link removed before an entry update locks
- **GIVEN** an entry linked to rule A, which is disabled or expired
- **WHEN** another request removes that link before an update without `reward_rule_ids` locks the entry
- **THEN** the update SHALL succeed and the entry SHALL have no rule link

### Requirement: Only request bodies keep

The rule SHALL apply to fields missing from an HTTP request body. A payload built inside the service (a reconciliation action, a schedule) SHALL be written as it is: a field it does not set SHALL mean its default.

#### Scenario: Internal conversion
- **WHEN** the reconciliation split action converts an entry with a payload that sets no `reward_rule_ids` for the converted entry
- **THEN** the conversion SHALL write that member with no rule link, as before
