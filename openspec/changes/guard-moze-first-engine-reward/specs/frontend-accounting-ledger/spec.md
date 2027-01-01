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

On HTTP 409 `first_reward_unconfirmed`, the entry form SHALL open a dialog showing 「這筆消費已有 MOZE 匯入的回饋，這次修改會另外記一筆引擎回饋：<detail>，確定要記嗎？」 and keep the planned request (body, resolved counterparty id, query flags) and inline created counterparties until confirmed or cancelled. Confirming SHALL resend the identical body with `confirm_first_reward=true`; cancelling SHALL discard the pending plan and created counterparties without another write or create.

#### Scenario: Confirm resends identical request with confirm_first_reward
- **GIVEN** an entry or split save (including one with a newly created counterparty) that receives 409 `first_reward_unconfirmed: entry 9 rule 12 (規則乙): 30, window 2026-02-16..2026-03-15; total 30`
- **WHEN** the dialog opens and the user presses 確定
- **THEN** the dialog SHALL display that detail in the required Chinese wording
- **AND** the form SHALL resend the identical PUT body with `confirm_first_reward=true` without issuing a second counterparty creation request

#### Scenario: Cancel keeps form open and discards pending plan
- **GIVEN** the confirmation dialog is open after a 409 `first_reward_unconfirmed`
- **WHEN** the user presses 取消
- **THEN** the dialog SHALL close, any inline created counterparty SHALL be discarded, no second PUT or counterparty create request SHALL be sent, and the form SHALL remain open
