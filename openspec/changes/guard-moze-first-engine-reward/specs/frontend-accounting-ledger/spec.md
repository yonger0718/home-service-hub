## ADDED Requirements

### Requirement: Error message for unconfirmed first engine reward

`http-errors.ts` SHALL map HTTP 409 code `first_reward_unconfirmed` to a user-facing Chinese message explaining that the MOZE-era purchase edit would record an additional engine reward and requires confirmation.

#### Scenario: Conflict code mapped
- **WHEN** `writeErrorMessage` receives a 409 response prefixed with `first_reward_unconfirmed:`
- **THEN** it SHALL return the mapped Chinese message for `first_reward_unconfirmed`

### Requirement: Confirm parameter on entry update service methods

`AccountingService` SHALL accept an optional `confirmFirstReward` boolean flag on `updateEntry`, `updateEntryRewardRules`, `updateTransfer`, `updateSplit`, and `convertEntryToSplit`, sending `?confirm_first_reward=true` only when true.

#### Scenario: Service sends query param only when confirmed
- **WHEN** any of the five update methods is called with `confirmFirstReward = true`
- **THEN** the HTTP PUT request SHALL carry `confirm_first_reward=true`
- **AND** omitting the flag SHALL omit `confirm_first_reward` from the query string

### Requirement: Entry form confirmation dialog for first engine reward

When saving in the entry form fails with HTTP 409 `first_reward_unconfirmed`, the form SHALL open a confirmation dialog showing 「這筆消費已有 MOZE 匯入的回饋，這次修改會另外記一筆引擎回饋：<detail>，確定要記嗎？」 using the server's one-line detail. Confirming SHALL resend the same request with `confirm_first_reward=true`; cancelling SHALL close the dialog and keep the form open without resending.

#### Scenario: Confirm resends with confirm_first_reward
- **GIVEN** an entry form save that receives 409 `first_reward_unconfirmed: rule 12 (規則乙): 30, window 2026-02-16..2026-03-15`
- **WHEN** the dialog opens and the user presses 確定
- **THEN** the dialog SHALL display that detail in the required Chinese wording
- **AND** the form SHALL resend the same PUT request with `confirm_first_reward=true`

#### Scenario: Cancel keeps form open
- **GIVEN** the confirmation dialog is open after a 409 `first_reward_unconfirmed`
- **WHEN** the user presses 取消
- **THEN** the dialog SHALL close, no second request SHALL be sent, and the form SHALL remain open
