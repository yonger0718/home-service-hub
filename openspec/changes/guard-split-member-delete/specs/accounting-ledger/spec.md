## ADDED Requirements

### Requirement: Preview omitted split members
PUT /splits/{group_id} SHALL refuse omitted current members with 409 `members_unconfirmed`, listing id, entry date, account, signed amount, currency, name and fee/discount children, plus `confirm_token`. It SHALL write nothing.

#### Scenario: Partial body
- **WHEN** PUT omits a current member without confirmation
- **THEN** 409 lists that member and children and all stored rows remain unchanged

### Requirement: Confirm the current deletion set
An omitted member SHALL be deleted only with the query `confirm_token` of the current deletion preview, bound to the group and displayed rows. A wrong or stale token SHALL return the same 409 with the current list and write nothing, even if the list is empty.

#### Scenario: Stale token
- **WHEN** a child changes after preview
- **THEN** the old token returns 409 with a refreshed preview and no deletion

### Requirement: Owner scope for member deletion
Member deletion confirmation SHALL require `admin` or `legacy` via `require_admin_to_confirm`. A write-only caller with a token SHALL receive 403 `scope` without writes; without a token it SHALL receive the deletion preview.

#### Scenario: Write-only confirmation
- **WHEN** a write-only caller supplies a valid deletion token
- **THEN** 403 `scope` leaves every row unchanged

### Requirement: Split deletion check precedence
The deletion preview SHALL follow group lookup, `group_scheduled`, cardinality, membership and `member_locked` checks, before preparation, locks or writes. A protected omitted member SHALL retain its own 409.

#### Scenario: Protected omission
- **WHEN** PUT omits a protected member
- **THEN** 409 `member_locked` precedes deletion confirmation

### Requirement: Recheck confirmed deletion under locks
Split PUT SHALL recheck the deletion preview with group, member and child locks held before writes. Confirmation SHALL delete the listed members and their fee/discount children atomically. Retained members SHALL keep `children_unconfirmed` independently.

#### Scenario: Owner confirms
- **WHEN** admin or legacy resends the body with its current token
- **THEN** 200 removes the listed members and children together
