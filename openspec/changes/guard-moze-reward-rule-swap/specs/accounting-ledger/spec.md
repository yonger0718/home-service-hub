## ADDED Requirements

### Requirement: Rule links held by a MOZE-era reward

A MOZE-era reward row is a `reward` entry with `reward_source_entry_id` and `reward_rule_id` set and no `reward_accrual` pointing at it. While such a row exists for a purchase and a rule, no write SHALL remove the purchase's link to that rule: the write SHALL answer HTTP 409 with code `moze_reward_booked` and a JSON body `{"rewards": [{"entry_id", "rule_id"}, …]}` naming the rows of the removed rules only, and SHALL write nothing.

#### Scenario: Swap refused
- **GIVEN** a purchase linked to rule A with a MOZE-era reward row for rule A
- **WHEN** it is updated with `reward_rule_ids` naming only rule B
- **THEN** the answer SHALL be 409 `moze_reward_booked` naming that row and rule A
- **AND** the purchase's links, accruals and fields SHALL be unchanged

#### Scenario: Unchanged links save
- **GIVEN** the same purchase
- **WHEN** it is updated with `reward_rule_ids` naming rule A and a new name
- **THEN** the update SHALL succeed

#### Scenario: Engine reward does not hold the link
- **GIVEN** a purchase whose only reward row was booked by the engine and has an accrual
- **WHEN** its rule is changed
- **THEN** the update SHALL succeed

### Requirement: Writes covered by the held rule link

The refusal SHALL apply to every route that rewrites an entry's rule links: the entry update, the link-only update, the split update, the conversion to a split and the transfer update. A sent `reward_rule_ids` without the held rule, `[]` included, SHALL count as removing the link. A body that does not send the field keeps the links and SHALL NOT be refused. Adding another rule beside the held one SHALL be allowed.

#### Scenario: Omitted list keeps the link
- **GIVEN** a purchase linked to rule A with a MOZE-era reward row for rule A
- **WHEN** it is updated with a body that carries no `reward_rule_ids`
- **THEN** the update SHALL succeed and the purchase SHALL still be linked to rule A

#### Scenario: Empty list refused
- **GIVEN** the same purchase
- **WHEN** it is updated with `reward_rule_ids: []`
- **THEN** the answer SHALL be 409 `moze_reward_booked`

#### Scenario: Split member refused
- **GIVEN** the same purchase as a member of a split
- **WHEN** the split is updated with that member's `reward_rule_ids` naming only rule B
- **THEN** the answer SHALL be 409 `moze_reward_booked` and no member SHALL change

#### Scenario: Rule added beside
- **GIVEN** the same purchase
- **WHEN** it is updated with `reward_rule_ids` naming rules A and B
- **THEN** the update SHALL succeed
- **AND** an accrual SHALL exist for rule B and none for rule A

### Requirement: MOZE-era rewards in the entry detail

`GET /entries/{id}` SHALL answer `moze_rewards`, the list of `{entry_id, rule_id}` of the MOZE-era reward rows booked for the entry (empty when there are none), and `moze_reward`, true when the entry itself is a MOZE-era reward row that the confirmed delete accepts by its own fields (MOZE-sourced, with a purchase and a rule, no accrual).

#### Scenario: Purchase and row
- **GIVEN** a purchase with one MOZE-era reward row
- **WHEN** both entries are read
- **THEN** the purchase SHALL answer that row in `moze_rewards` and `moze_reward = false`
- **AND** the row SHALL answer `moze_reward = true`

### Requirement: Which reward rows without an accrual can be deleted

A `reward` entry without an accrual SHALL be deletable only when it is MOZE-sourced (`moze_id` set or a MOZE import `source`), has a purchase and a rule, and neither it nor its group has an active statement match. Any other such row SHALL answer 409 `reward_not_deletable`, with or without a confirmation. For a deletable row the cutover lock SHALL be checked before the preview and the delete (409 `locked_until_cutover`). Deleting a reward row that has an accrual SHALL work as before.

#### Scenario: Not deletable
- **WHEN** `DELETE /entries/{id}` is called, with or without `moze_reward=true`, on a no-accrual reward row that is manual, has no purchase or rule, or is matched to a statement line
- **THEN** the answer SHALL be 409 `reward_not_deletable`

#### Scenario: Before the cutover
- **GIVEN** the import lock is not released
- **WHEN** `DELETE /entries/{id}` is called on a MOZE-era reward row
- **THEN** the answer SHALL be 409 `locked_until_cutover`

#### Scenario: Engine reward row
- **WHEN** `DELETE /entries/{id}` is called on a reward row that has an accrual
- **THEN** the row SHALL be deleted as before, without a preview

### Requirement: MOZE-era reward delete preview route

`GET /entries/{id}/moze-reward-delete-preview` SHALL answer, for a deletable MOZE-era reward row, the preview of its delete: `count`, `rows` (every row the delete would remove, the reward row first as `entry`, then its children, each with id, role, kind, name, amount, currency, account and date), `purchase`, `rule`, `unlink`, `linked`, `others_remaining`, `group` and `cascade`. It SHALL require the `read` scope, SHALL take no row lock and SHALL write nothing.

#### Scenario: Preview
- **GIVEN** a deletable MOZE-era reward row of 200 on a points account
- **WHEN** its preview is read with a token that holds only `read`
- **THEN** the answer SHALL be 200 with `count = 1`, that row with its amount and account, the purchase, the rule and `unlink = true`
- **AND** the row and the purchase's link SHALL still exist

#### Scenario: Member of a reward group
- **GIVEN** a deletable MOZE-era reward row that is one of two members of a `reward_claim` group
- **WHEN** its preview is read
- **THEN** `group.members_left` SHALL be 1
- **AND** deleting both members with the confirmation SHALL remove the group

### Requirement: The preview route never deletes

For a row that is not a deletable MOZE-era reward row the preview route SHALL answer a coded HTTP 409 and SHALL leave every row as it was. An entry that is no reward row, or a reward row with an accrual, SHALL get `not_moze_reward`, whatever `DELETE /entries/{id}` answers for it. A reward row without an accrual SHALL get the code the delete answers: `reward_not_deletable`, `locked_until_cutover` or `reward_not_alone`. An unknown id SHALL answer 404.

#### Scenario: Engine reward row
- **WHEN** the preview of a reward row that has an accrual is read
- **THEN** the answer SHALL be 409 `not_moze_reward`
- **AND** the row and its accrual SHALL be unchanged

#### Scenario: Ordinary entry
- **WHEN** the preview of an expense entry is read
- **THEN** the answer SHALL be 409 `not_moze_reward` and the entry SHALL still exist

#### Scenario: Ordinary entry tied to a reward row
- **GIVEN** an expense entry whose transfer leg or child is a MOZE-era reward row
- **WHEN** the preview of the expense entry is read
- **THEN** the answer SHALL be 409 `not_moze_reward`, while its delete answers 409 `reward_not_alone`

#### Scenario: Not deletable
- **WHEN** the preview of a no-accrual reward row that is manual, has no rule, or is matched to a statement line is read
- **THEN** the answer SHALL be 409 `reward_not_deletable`

### Requirement: The preview route under concurrent changes

The preview route reads without a lock, so another request can change the rows while it reads. It SHALL answer 404 when the row was deleted meanwhile and 409 `retry` when the row's purchase or rule went away meanwhile. A 200 answer SHALL always list the row itself first; it SHALL never be an empty list or a body with a part missing.

#### Scenario: Row deleted while the preview is read
- **GIVEN** a deletable MOZE-era reward row whose confirmed delete commits after the route read the row
- **WHEN** the route goes on reading
- **THEN** the answer SHALL be 404

#### Scenario: Purchase deleted while the preview is read
- **GIVEN** a deletable MOZE-era reward row whose purchase is deleted after the route read the row
- **WHEN** the route goes on reading
- **THEN** the answer SHALL be 409 `retry`
- **AND** reading the preview again SHALL answer 409 `reward_not_deletable`

### Requirement: Unconfirmed MOZE-era reward delete

`DELETE /entries/{id}` without `moze_reward=true` on a deletable MOZE-era reward row SHALL write nothing and SHALL answer 409 `moze_reward_unconfirmed` whose JSON body equals the answer of the preview route for that row.

#### Scenario: Same body
- **GIVEN** a deletable MOZE-era reward row with a fee child on another account
- **WHEN** the preview route is read and `DELETE /entries/{id}` is called without parameters
- **THEN** the delete SHALL answer 409 `moze_reward_unconfirmed` with the body the route answered, `count = 2` and `cascade = true`
- **AND** both rows SHALL still exist

### Requirement: A reward row is deleted only by its own id

`DELETE /entries/{id}` SHALL answer 409 `reward_not_alone`, naming the other rows, and SHALL write nothing when the row asked for is a reward row without an accrual and another row of its transfer would be deleted with it, or when any other row the delete would remove (a transfer leg or a child) is a reward row, with or without an accrual. No parameter SHALL lift the refusal, and it SHALL come before any write statement of the request.

#### Scenario: Two reward rows in one transfer
- **GIVEN** two MOZE-era reward rows of different purchases that share a transfer group
- **WHEN** the preview of one is read, or its delete is called with or without `moze_reward=true`
- **THEN** each answer SHALL be 409 `reward_not_alone` naming the other row
- **AND** both rows, both purchases' rule links and every accrual SHALL be unchanged

#### Scenario: Reward row as the other leg or a child
- **GIVEN** an ordinary entry whose transfer group, or whose children, hold a reward row without an accrual
- **WHEN** `DELETE /entries/{id}` is called on the ordinary entry, with or without `cascade=true`
- **THEN** the answer SHALL be 409 `reward_not_alone` naming the reward row and nothing SHALL be deleted

#### Scenario: Engine reward row as the other leg
- **GIVEN** an ordinary entry whose transfer group holds a reward row with a `posted` accrual
- **WHEN** `DELETE /entries/{id}` is called on the ordinary entry
- **THEN** the answer SHALL be 409 `reward_not_alone`
- **AND** the accrual SHALL stay `posted` with its ledger row

#### Scenario: Engine reward row in the URL with a flagged purchase
- **GIVEN** a reward row with a `posted` accrual whose purchase carries the `reward_posted` flag, and a second reward row in its transfer group
- **WHEN** `DELETE /entries/{id}` is called on the first reward row
- **THEN** the answer SHALL be 409 `reward_not_alone` and the request SHALL have issued no INSERT, UPDATE or DELETE
- **AND** once the second row is out of the transfer the same delete SHALL clear the flag and forfeit the accrual

### Requirement: MOZE-era reward delete confirmation

`moze_reward=true` SHALL be a confirming parameter: a request that sets it SHALL need the `admin` scope (`legacy` passes), else 403. The confirmed call SHALL delete the row named in the URL and its children, and no other reward row, whatever a preview read earlier listed. A child on another account SHALL also need `cascade=true`.

#### Scenario: Confirmation without admin
- **WHEN** `DELETE /entries/{id}?moze_reward=true` is called with the `write` scope only
- **THEN** the answer SHALL be 403 and nothing SHALL be deleted

#### Scenario: Stale preview
- **GIVEN** a purchase with MOZE-era reward rows for two rules, and a preview read for the first row
- **WHEN** the confirmed delete of the first row is called
- **THEN** only the first row SHALL be deleted and the second row and its link SHALL remain

### Requirement: Effects of a confirmed MOZE-era reward delete

The confirmed call SHALL remove the purchase's link to the rule only when no other MOZE-era row of the same purchase and rule remains, SHALL recompute the rule's window for the purchase date, and SHALL answer `{deleted: [...], unlinked: {entry_id, rule_id} | null}`. The service SHALL log one line with the reward id, purchase id, rule id, whether the link was removed and the caller's label, without amounts or names.

#### Scenario: Confirmed delete
- **GIVEN** a deletable MOZE-era reward row whose purchase is linked to its rule
- **WHEN** `DELETE /entries/{id}?moze_reward=true` is called with the `admin` scope
- **THEN** the row SHALL be gone, the purchase SHALL no longer be linked to the rule, and the answer SHALL carry `unlinked`
- **AND** a later update of the purchase to another rule SHALL succeed and create an accrual for that rule only

#### Scenario: Cap given back
- **GIVEN** a rule with a cap that a MOZE-era reward row uses up
- **WHEN** that row is deleted with the confirmation
- **THEN** another purchase's accrual in the same window SHALL be recomputed without that use

#### Scenario: Purchase not linked
- **GIVEN** a deletable MOZE-era reward row whose purchase is not linked to the rule
- **WHEN** it is deleted with the confirmation
- **THEN** the answer SHALL carry `unlinked = null`
