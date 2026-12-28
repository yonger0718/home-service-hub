## ADDED Requirements

### Requirement: Rule change refused by a MOZE-era reward

When a save is refused with 409 `moze_reward_booked`, the entry form SHALL show how many MOZE rewards stand in the way, their total per reward account, each row's rule and amount, and that the reward record has to be deleted first from the purchase's detail page. Row ids SHALL come from the refusal; names and amounts from the detail the form loaded. A row the form did not load SHALL be counted without an amount or a total. The form SHALL stay open.

#### Scenario: Refusal with count and total
- **GIVEN** an edited purchase whose detail has one MOZE-era reward of 200 on a points account under 規則甲
- **WHEN** the save answers 409 `moze_reward_booked` naming that row
- **THEN** the form SHALL show a line containing 「1 筆，共 200」, the points account's name and 「規則甲」
- **AND** the form SHALL not leave

#### Scenario: Row the form did not load
- **WHEN** the refusal names a row that is not among the loaded rewards
- **THEN** the line SHALL give the count and the rule, and no total

### Requirement: Rules area lines for a purchase with MOZE-era rewards

For a stored entry whose detail carries `moze_rewards`, the rules area of the entry form SHALL name the held rules with the count and total of their rewards, and say the save will be refused, as soon as the draft no longer carries one of those rules, and SHALL show a reminder that a rule added beside them earns a second reward once a rule that was not stored is ticked. With the stored rules, and for an entry without `moze_rewards`, it SHALL show neither.

#### Scenario: Reminder for a rule added beside
- **GIVEN** a purchase with a MOZE-era reward under 規則甲 in the form
- **WHEN** another rule is ticked and 規則甲 stays ticked
- **THEN** the rules area SHALL show 「這筆消費已有 MOZE 入帳的回饋，新加的規則會另外再算一筆。」

#### Scenario: Booked rule unticked
- **GIVEN** the same purchase
- **WHEN** 規則甲 is unticked
- **THEN** the rules area SHALL show a line containing 「規則甲」 and 「1 筆，共 200」
- **AND** ticking it again SHALL remove the line

### Requirement: MOZE-era reward delete reads a preview first

On the detail page of an entry whose detail carries `moze_reward = true`, 刪除 SHALL open a dialog that reads the server's preview (the unconfirmed delete) before offering anything to confirm; while it is read the dialog SHALL NOT offer 刪除. The preview call SHALL be sent only for an entry marked `moze_reward`; every other entry SHALL keep the existing delete dialog. Closing the dialog SHALL drop the preview, and opening it again SHALL read a new one.

#### Scenario: Other entries
- **WHEN** 刪除 is pressed on an entry without `moze_reward`
- **THEN** no preview call SHALL be sent and the existing dialog SHALL open

#### Scenario: Closed while reading
- **GIVEN** the dialog is open and the preview has not arrived
- **WHEN** 取消 is pressed and the preview arrives afterwards
- **THEN** no dialog SHALL open

### Requirement: Unreadable preview offers no delete

A preview SHALL count as unreadable when the answer is not 409 `moze_reward_unconfirmed`, when a field is missing or mistyped, when `count` differs from the number of rows, or when its first row is not the entry on the page. The dialog then SHALL show a line saying so (the app's wording for a known refusal, else a generic line), 取消 and 重試, and SHALL NOT offer 刪除 or show any figure.

#### Scenario: Preview cannot be read
- **WHEN** the preview call fails or its answer does not hold together
- **THEN** the dialog SHALL show an error line, 取消 and 重試, and no 刪除

#### Scenario: Retry
- **GIVEN** a dialog whose preview could not be read
- **WHEN** 重試 is pressed and the preview arrives
- **THEN** the dialog SHALL show the preview and offer 刪除

### Requirement: MOZE-era reward delete dialog content

With a preview the dialog SHALL show the count and amount of the reward row in its unit, every row the delete removes, the purchase, whether the purchase's link to the rule goes with it (or how many MOZE rewards of the pair remain, or that the purchase is not linked), what happens to its reward group, and that the delete cannot be undone. All figures SHALL come from the preview, not from the page's own data.

#### Scenario: Dialog with count and amount
- **GIVEN** a MOZE-era reward row of 200 on a points account
- **WHEN** 刪除 is pressed and the preview arrives
- **THEN** the dialog SHALL show 「將刪除 1 筆，共 200」 with the account's name, the purchase, 「這筆消費也會解除 「規則甲」。」 and 「刪除後無法復原。」

#### Scenario: Figures from the preview
- **GIVEN** a page that loaded the row with 200 and a preview that says 180
- **THEN** the dialog SHALL show 180 and not 200

### Requirement: MOZE-era reward delete confirmation call

刪除 in the dialog SHALL send the confirmed delete with `moze_reward=true`, and `cascade=true` only when the preview says so. Without a readable preview for the entry on the page no confirmed delete SHALL be sent. A refused confirmation SHALL keep the dialog open and say why.

#### Scenario: Confirm
- **GIVEN** a dialog showing a preview
- **WHEN** 刪除 is pressed
- **THEN** `DELETE /entries/{id}?moze_reward=true` SHALL be sent and the page SHALL close once it succeeds

#### Scenario: Refused confirmation
- **WHEN** the confirmed delete answers 403
- **THEN** the dialog SHALL stay open with an error line
