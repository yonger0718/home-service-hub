## ADDED Requirements

### Requirement: Existing split members keep omitted dates and project

On `PUT /api/accounting/splits/{group_id}`, an existing full member (with `id`) SHALL keep its stored `entry_date`, `entry_time`, `posted_date` and `project_id` whenever omitted, regardless of group-level values in the body. Sent values replace; `null` clears where allowed (`posted_date` resets to effective `entry_date`), and explicit `entry_date: null` is refused (422). Sending a new `entry_date` while omitting `posted_date` SHALL keep the stored `posted_date`.

#### Scenario: Owner partial amount edit keeps member dates and project
- **GIVEN** a split whose members have `entry_date`, `entry_time`, `posted_date` and `project_id` distinct from the group
- **WHEN** `PUT /api/accounting/splits/{group_id}` sends another group `entry_date` and changes only one member's `amount`, omitting the four fields on every member
- **THEN** every member SHALL keep its own four stored values and only that member's `amount` SHALL change

#### Scenario: New entry date keeps omitted posted date
- **GIVEN** an existing split member with stored `entry_date`, `posted_date`, `entry_time` and `project_id`
- **WHEN** `PUT /api/accounting/splits/{group_id}` sends a new `entry_date` on that member and omits `posted_date`, `entry_time` and `project_id`
- **THEN** `entry_date` SHALL update while `posted_date`, `entry_time` and `project_id` SHALL remain stored

#### Scenario: Explicit null clears nullable member fields
- **GIVEN** an existing split member with `entry_time`, `project_id` and `posted_date` set
- **WHEN** `PUT /api/accounting/splits/{group_id}` sends `null` for `entry_time`, `project_id` and `posted_date`
- **THEN** `entry_time` and `project_id` SHALL become `null` and `posted_date` SHALL reset to `entry_date`

### Requirement: Group defaults apply only to new split members

On split writes, group-level `entry_date`, `entry_time`, `posted_date` and `project_id` SHALL act as defaults only for new members (no `id`), matching `tags`. A new member omitting those fields SHALL inherit the group's values; a new member sending its own `entry_date` while omitting `posted_date` SHALL default `posted_date` to its own `entry_date`.

#### Scenario: New member inherits group defaults
- **GIVEN** an existing split updated with a new member omitting `entry_date`, `entry_time`, `posted_date` and `project_id`
- **WHEN** `PUT /api/accounting/splits/{group_id}` runs
- **THEN** the new member SHALL take those four fields from the request's group values

#### Scenario: New member with own entry date posts on that date
- **GIVEN** a new member that sends its own `entry_date` and omits `posted_date`
- **WHEN** `PUT /api/accounting/splits/{group_id}` runs
- **THEN** the new member's `posted_date` SHALL equal its own `entry_date`

### Requirement: Split group metadata keeps omitted fields on update

On `PUT /api/accounting/splits/{group_id}`, omitted group `name`, `merchant` and `description` SHALL keep the stored group values; explicit `null` SHALL clear the field; a sent value SHALL replace it. Omitted versus `null` SHALL be distinguished by `model_fields_set` at the HTTP boundary only.

#### Scenario: Omitted group metadata stays unchanged
- **GIVEN** a split group with `name`, `merchant` and `description` set
- **WHEN** `PUT /api/accounting/splits/{group_id}` omits `name`, `merchant` and `description`
- **THEN** the stored group `name`, `merchant` and `description` SHALL remain unchanged

#### Scenario: Null clears and sent value replaces group metadata
- **GIVEN** a split group with `name`, `merchant` and `description` set
- **WHEN** `PUT /api/accounting/splits/{group_id}` sends `null` for `merchant` and a new value for `name` while omitting `description`
- **THEN** `name` SHALL take the new value, `merchant` SHALL be `null` and `description` SHALL remain unchanged

### Requirement: Convert anchor keeps omitted dates and project

On `PUT /api/accounting/entries/{id}/split`, the anchor (sent with its `id`) SHALL keep omitted `entry_date`, `entry_time`, `posted_date` and `project_id` like an existing split member, new members SHALL inherit group defaults, and the new group's `name`, `merchant` and `description` SHALL come from the request body.

#### Scenario: Anchor keeps stored dates and project on convert
- **GIVEN** an entry with stored `entry_date`, `entry_time`, `posted_date` and `project_id`
- **WHEN** `PUT /api/accounting/entries/{id}/split` sends different group-level dates and project and omits those four fields on the anchor
- **THEN** the anchor SHALL keep its stored four values, the new member SHALL inherit the group's values, and the new group SHALL take its metadata from the body

### Requirement: Unchanged split guards and Python caller semantics

Keep members (`keep: true`), `children_unconfirmed`, `members_unconfirmed` with `confirm_token`, `first_reward_unconfirmed`, route scopes, `POST /api/accounting/splits`, and direct Python service callers (`keep_omitted=False`) SHALL keep their existing behaviour.

#### Scenario: Direct Python split update keeps schema defaults
- **WHEN** `split_service.update_split` is called in Python with `keep_omitted=False` and omitted optional fields
- **THEN** omitted member fields SHALL inherit group defaults and omitted group metadata SHALL write `null`

#### Scenario: Keep members and child guards stay unchanged
- **GIVEN** a split with a keep member and a member carrying a fee child
- **WHEN** `PUT /api/accounting/splits/{group_id}` keeps the first via `keep: true` and omits the second's fee child
- **THEN** the request SHALL still refuse with 409 `children_unconfirmed` and write nothing
