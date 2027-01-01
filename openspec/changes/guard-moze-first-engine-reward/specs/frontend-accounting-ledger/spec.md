## ADDED Requirements

### Requirement: Error message for unconfirmed first engine reward

`http-errors.ts` SHALL map HTTP 409 code `first_reward_unconfirmed` to a user-facing Chinese message explaining that the MOZE-era purchase edit would record an additional engine reward and requires confirmation.

#### Scenario: Conflict code mapped
- **WHEN** `writeErrorMessage` receives a 409 response prefixed with `first_reward_unconfirmed:`
- **THEN** it SHALL return the mapped Chinese message for `first_reward_unconfirmed`

### Requirement: Confirm parameter on entry update service methods

`AccountingService` SHALL accept optional `confirmFirstReward` and `firstRewardToken` arguments on `updateEntry`, `updateEntryRewardRules`, `updateTransfer`, `updateSplit`, and `convertEntryToSplit`, sending `confirm_first_reward=true` and the supplied `first_reward_token` only when confirmed.

#### Scenario: Service sends query param only when confirmed
- **WHEN** any of the five update methods is called with `confirmFirstReward = true`
- **THEN** the HTTP PUT request SHALL carry `confirm_first_reward=true` and the supplied preview token
- **AND** omitting the flag SHALL omit `confirm_first_reward` from the query string

### Requirement: Entry form confirmation dialog for first engine reward

On HTTP 409 `first_reward_unconfirmed`, the entry form SHALL parse the JSON detail and open the shared entry/split/transfer dialog 「這筆消費已有 MOZE 匯入的回饋，確定要記錄這次引擎回饋嗎？」 showing 「新增回饋」 (entry, rule, window, new amount), 「既有回饋調整」 (entry, rule, window, before → after, or 「無」) and 「淨變動」. Malformed identities, missing tokens, zero candidate allocations or inconsistent totals SHALL NOT open a confirmation dialog.

#### Scenario: Transfer cap adjustments are distinct from new rewards
- **GIVEN** a transfer save receiving a preview with new allocations 1 and 5 and an existing accrual changing from 8 to 4
- **WHEN** the dialog opens
- **THEN** 「新增回饋」 SHALL display 1 and 5, 「既有回饋調整」 SHALL display 8 → 4, and 「淨變動」 SHALL display 2
- **AND** confirming SHALL resend the identical transfer body and drop flags with `confirm_first_reward=true`

### Requirement: Confirm replays the planned request

The form SHALL keep the planned request (body, resolved counterparty id, query flags) and inline created counterparties from the first PUT until confirmed or cancelled. Confirming SHALL resend the identical body with `confirm_first_reward=true` and the displayed preview token; cancelling SHALL discard the pending plan without another write or create.

#### Scenario: Confirm resends identical request with confirm_first_reward
- **GIVEN** an entry or split save (including one with a newly created counterparty) that receives 409 `first_reward_unconfirmed` whose JSON lists one new item (entry 9, rule 12, 30, window 2026-02-16..2026-03-15) and `total` 30
- **WHEN** the dialog opens and the user presses 確定
- **THEN** the dialog SHALL display new accruals, existing adjustments and net separately with the required Traditional Chinese labels
- **AND** the form SHALL resend the identical PUT body with `confirm_first_reward=true` without issuing a second counterparty creation request

#### Scenario: Cancel keeps form open and discards pending plan
- **GIVEN** the confirmation dialog is open after a 409 `first_reward_unconfirmed`
- **WHEN** the user presses 取消
- **THEN** the dialog SHALL close, any inline created counterparty SHALL be discarded, no second PUT or counterparty create request SHALL be sent, and the form SHALL remain open


### Requirement: New members have readable request-local identities

The dialog SHALL display a new member's submitted position (one-based Chinese label), date, optional name and final amount from its stable request key without a database id. Existing entries SHALL keep their id labels; adjustments SHALL keep before → after. The parser SHALL reject ambiguous or duplicate new item identities and request keys in adjustments.

#### Scenario: New member after cross-day conversion
- **GIVEN** a preview with anchor 6 and member `members.1` dated March 10 with final reward 4
- **WHEN** the confirmation dialog opens
- **THEN** it SHALL show the anchor by id and the member as 「新增第 2 項」 with date, optional name and amount 4
- **AND** no temporary database id SHALL be shown
- **AND** confirming SHALL resend the identical body and preview token

### Requirement: Replay both split confirmations

The split save flow SHALL handle member and first-reward 409s in either order, keeping the identical planned body and all tokens obtained so far. Member deletion uses `confirm_token`; rewards use `first_reward_token` with `confirm_first_reward=true`. Both tokens MAY be sent together. Cancelling either dialog SHALL send nothing further and keep the draft dirty.

#### Scenario: Both confirmations needed
- **WHEN** confirming one split preview receives the other confirmation's 409
- **THEN** the form SHALL show that preview and wait for explicit confirmation
- **AND** confirming SHALL resend the identical body with both tokens
- **AND** cancelling SHALL send no further PUT
