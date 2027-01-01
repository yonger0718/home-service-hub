## ADDED Requirements

### Requirement: Confirm split member removal on save
After 移除此項 and save, the SPA SHALL send PUT without a member token. On 409 `members_unconfirmed`, it SHALL show the server's members and children in a confirmation step. Confirm SHALL resend the identical body with that preview's token; cancel SHALL send no further PUT.

#### Scenario: Confirm removal
- **WHEN** the owner confirms the shown deletion list
- **THEN** the second PUT carries the same body and the token

### Requirement: Cancel or refresh member confirmation
Cancel SHALL keep the draft editable and dirty. A stale-token 409 SHALL show the current list and require another explicit confirmation. An unreadable preview SHALL offer no confirmation.

#### Scenario: Cancel removal
- **WHEN** the owner cancels the confirmation step
- **THEN** no second PUT is sent and the unsaved draft remains

### Requirement: Preserve members in other split saves
Every SPA split PUT that intends no member deletion SHALL include every loaded current member. Period-member editing SHALL keep the full group list. Merge/release undo SHALL keep using its existing POST routes.

#### Scenario: Ordinary member edit
- **WHEN** the owner edits one member without removing another
- **THEN** PUT sends every current member and no deletion token
