## ADDED Requirements

### Requirement: Merging existing entries into a split

`POST /splits/merge` (`write`) SHALL put 2 to 50 distinct existing top-level entries into one new `entry_group` of kind `split` and answer HTTP 201 with `group_id`, `member_ids` (ascending) and the group's `name`, `merchant` and `description`. The entries MAY be on different accounts. An omitted `name` or `merchant` SHALL take the lowest-id entry's; an omitted `description` SHALL be null.

#### Scenario: Two entries merged
- **GIVEN** two ungrouped expenses of one day on two accounts in one currency
- **WHEN** they are merged
- **THEN** both SHALL carry the new group's id
- **AND** the group SHALL carry the name and merchant of the entry with the lower id

#### Scenario: Group fields given
- **WHEN** a merge carries `name`, `merchant` and `description`
- **THEN** the new group SHALL carry exactly those values

#### Scenario: Too few, too many, repeated
- **WHEN** a merge names 1 entry, 51 entries, or one entry twice
- **THEN** the answer SHALL be HTTP 422 and nothing SHALL be written

#### Scenario: Unknown entry
- **WHEN** a merge names an id that is no entry
- **THEN** the answer SHALL be HTTP 404

### Requirement: Merge and release write the group link only

A merge SHALL write `group_id` on its members and one `entry_group` row, and nothing else. A release SHALL clear `group_id`, fill blank member names and merchants from the group, delete the `entry_group` row, and write nothing else. Neither SHALL delete an entry or change an amount, date, account, category, project, reward rule link, reward accrual, reward entry, e-invoice link or child entry.

#### Scenario: Rewards untouched
- **GIVEN** two purchases with reward rule links and accruals, one with a reward entry booked for it
- **WHEN** they are merged and the group is released
- **THEN** every rule link, accrual and reward entry SHALL be as before

#### Scenario: Children and settlements stay
- **GIVEN** an entry with a fee child and a receivable with a settlement
- **WHEN** the two are merged
- **THEN** the child and the settlement SHALL carry no group id and SHALL be unchanged

#### Scenario: E-invoice on a member stays
- **GIVEN** a group one of whose members has an e-invoice linked to it
- **WHEN** the group is released
- **THEN** the link SHALL still point at that member

### Requirement: Merge refusals

A merge SHALL answer HTTP 409 and write nothing when an entry is already in a group (`already_grouped`), or (`not_mergeable: <reason>`) is a fee / discount child (`child`), a transfer leg (`transfer`), of a kind the entry form cannot write (`kind`), posted by a schedule or listed by a posted period (`scheduled`), or when the entries are in more than one currency (`currency`) or their entry dates lie more than 7 days apart (`date_span`).

#### Scenario: Already grouped
- **WHEN** a merge names a member of an existing group
- **THEN** the answer SHALL be 409 `already_grouped`

#### Scenario: System entry
- **WHEN** a merge names a reward, interest, fee or balance adjustment entry
- **THEN** the answer SHALL be 409 `not_mergeable` with reason `kind`

#### Scenario: Transfer leg
- **WHEN** a merge names one leg of a transfer
- **THEN** the answer SHALL be 409 `not_mergeable` with reason `transfer`

#### Scenario: Scheduled entry
- **WHEN** a merge names an entry a posted schedule period lists
- **THEN** the answer SHALL be 409 `not_mergeable` with reason `scheduled`

#### Scenario: Two currencies
- **WHEN** a merge names a TWD entry and a USD entry
- **THEN** the answer SHALL be 409 `not_mergeable` with reason `currency`

#### Scenario: Seven days and eight days
- **WHEN** two entries dated 7 days apart are merged
- **THEN** the merge SHALL succeed
- **AND** two entries dated 8 days apart SHALL answer 409 `not_mergeable` with reason `date_span`

### Requirement: Releasing a split

`POST /splits/{group_id}/release` (`write`) SHALL take every member out of a `split` group, delete the group row and answer HTTP 200 with the former `group_id`, `member_ids` (ascending), `name`, `merchant`, `description` and `remergeable`. A merge of those members with those three fields SHALL build an equal group under a new id. `remergeable` SHALL be false when that merge would be refused for currency, date span or member count.

#### Scenario: Split built by the form
- **GIVEN** a split of two members made by `POST /splits`, one member without a name or merchant
- **WHEN** it is released
- **THEN** both members and every child SHALL still exist with no group id
- **AND** the member without a name or merchant SHALL carry the group's

#### Scenario: Merge, release, merge
- **GIVEN** two entries merged and then released
- **WHEN** they are merged again with the fields the release answered
- **THEN** every entry SHALL be as after the first merge except for the group id

#### Scenario: Group that a merge would refuse
- **GIVEN** an imported split whose two members are in different currencies
- **WHEN** it is released
- **THEN** the release SHALL succeed and `remergeable` SHALL be false

### Requirement: Release refusals

A release SHALL answer HTTP 404 for an unknown group and for a group of kind `installment` or `reward_claim`. It SHALL answer HTTP 409 and write nothing for a group a posted schedule period lists (`group_scheduled`), a group holding a transfer leg, a child or an entry of a kind the entry form cannot write (`not_releasable: <reason>`), and a group an e-invoice is linked to (`invoice_linked`, a JSON detail with `group_id`, `invoice_id` and `how`).

#### Scenario: Installment group
- **WHEN** an installment group is released
- **THEN** the answer SHALL be 404 and the group SHALL be unchanged

#### Scenario: Imported group with a reward entry
- **GIVEN** an imported split holding a purchase and the reward entry booked for it
- **WHEN** it is released
- **THEN** the answer SHALL be 409 `not_releasable` with reason `kind`

#### Scenario: E-invoice on the group
- **GIVEN** a split an e-invoice is linked to
- **WHEN** it is released
- **THEN** the answer SHALL be 409 `invoice_linked` naming the invoice
- **AND** after the invoice is unlinked the release SHALL succeed

### Requirement: Statement matches block merge and release

Both routes SHALL answer HTTP 409 `statement_matched` and write nothing when an active statement match exists for a named entry, for a fee / discount child of one, or (release) for the group. The JSON detail SHALL carry `matches`, each with `entry_id`, `group_id`, `account_id`, `statement_id`, `line_id` and `action_id` (the applied reconciliation action holding the match, else null), and `how`, which names how each kind of match is released.

#### Scenario: Match made by the reconciliation run
- **GIVEN** an entry the reconciliation run matched to a statement line by itself
- **WHEN** it is named in a merge
- **THEN** the answer SHALL be 409 `statement_matched` naming the entry, the statement and the line with `action_id` null
- **AND** `how` SHALL say that no route or screen releases such a match

#### Scenario: Match made by an owner action
- **GIVEN** a split the reconciliation action `group_entries` built and matched to a line
- **WHEN** it is released
- **THEN** the answer SHALL be 409 `statement_matched` with that action's id on every match
- **AND** `how` SHALL name `POST /reconciliation/actions/{action_id}/revert`

#### Scenario: Member matched after the merge
- **GIVEN** two merged entries, one of which a later statement matched alone
- **WHEN** the group is released
- **THEN** the answer SHALL be 409 `statement_matched` naming that member

#### Scenario: Matched child
- **GIVEN** an entry whose fee child a statement line is matched to
- **WHEN** the entry is named in a merge
- **THEN** the answer SHALL be 409 `statement_matched` naming the child

### Requirement: Merge and release locks, cutover lock and scope

Both routes SHALL refuse an imported entry or group before the cutover with 409 `locked_until_cutover`, and SHALL need the `write` scope. A merge SHALL lock its entries in one `SELECT … FOR UPDATE` by ascending id and run every refusal again under the locks; a release SHALL lock the group row, then its entries, and answer 409 `retry` when the member set changed since its unlocked read. An entry deleted while a merge waited SHALL answer 409 `retry`.

#### Scenario: Two merges of one entry
- **WHEN** two merges that share an entry run at the same time
- **THEN** one SHALL succeed and the other SHALL answer 409 `already_grouped`

#### Scenario: Match committed while the merge waited
- **WHEN** a statement match of an entry commits while a merge waits for that entry's lock
- **THEN** the merge SHALL answer 409 `statement_matched`

#### Scenario: Member deleted before the release locks
- **WHEN** a member is deleted while a release waits for the group lock
- **THEN** the release SHALL answer 409 `retry`

#### Scenario: Read scope
- **WHEN** a caller holding only `read` calls either route
- **THEN** the answer SHALL be 403

### Requirement: Reconciliation group action after a release by hand

A split the reconciliation action `group_entries` built SHALL be released only by reverting that action while its statement match is active. When the match is no longer active and the group was released by `POST /splits/{group_id}/release`, a later revert of that action SHALL answer HTTP 409 `snapshot_conflict`, SHALL write nothing and SHALL leave the action applied.

#### Scenario: Revert after a release by hand
- **GIVEN** an applied `group_entries` action whose match was released and whose group was then released by hand
- **WHEN** the action is reverted
- **THEN** the answer SHALL be 409 `snapshot_conflict` and the entries SHALL stay ungrouped
