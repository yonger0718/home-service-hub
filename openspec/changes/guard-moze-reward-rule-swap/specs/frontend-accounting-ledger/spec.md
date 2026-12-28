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

For a stored entry whose detail carries `moze_rewards`, the rules area of the entry form SHALL name the held rules with the count and total of their rewards, and say the save will be refused, as soon as the draft no longer carries a booked rule that the stored entry is linked to. It SHALL show a reminder that a rule added beside them earns a second reward once a rule is ticked that was neither stored nor booked.

#### Scenario: Reminder for a rule added beside
- **GIVEN** a purchase with a MOZE-era reward under 規則甲 in the form
- **WHEN** another rule is ticked and 規則甲 stays ticked
- **THEN** the rules area SHALL show 「這筆消費已有 MOZE 入帳的回饋，新加的規則會另外再算一筆。」

#### Scenario: Booked rule unticked
- **GIVEN** the same purchase
- **WHEN** 規則甲 is unticked
- **THEN** the rules area SHALL show a line containing 「規則甲」 and 「1 筆，共 200」
- **AND** ticking it again SHALL remove the line

### Requirement: Rules area follows the stored links

The rules area SHALL show neither line while the draft carries the stored rules, and for an entry without `moze_rewards`. A reward booked under a rule the stored entry is not linked to SHALL hold nothing: the form SHALL open without a line, unticking another rule SHALL show none, and ticking the booked rule again SHALL show no reminder.

#### Scenario: Linked to another rule than the booked one
- **GIVEN** a purchase linked only to 規則乙 whose MOZE-era reward was booked under 規則甲
- **WHEN** the form opens and nothing is changed
- **THEN** the rules area SHALL show no line

#### Scenario: Booked rule ticked again
- **GIVEN** the same purchase
- **WHEN** 規則甲 is ticked
- **THEN** the rules area SHALL show no reminder

### Requirement: MOZE-era reward delete reads a preview first

On the detail page of an entry whose detail carries `moze_reward = true`, 刪除 SHALL open a dialog that reads `GET /entries/{id}/moze-reward-delete-preview` before offering anything to confirm; while it is read the dialog SHALL NOT offer 刪除. The dialog SHALL NOT send a `DELETE` to obtain the preview. Every other entry SHALL keep the existing delete dialog. Closing the dialog SHALL drop the preview, and opening it again SHALL read a new one.

#### Scenario: No delete to ask
- **WHEN** 刪除 is pressed on a MOZE-era reward row and the preview is read
- **THEN** one `GET` of the preview route SHALL be sent and no `DELETE`

#### Scenario: Other entries
- **WHEN** 刪除 is pressed on an entry without `moze_reward`
- **THEN** no preview call SHALL be sent and the existing dialog SHALL open

#### Scenario: Closed while reading
- **GIVEN** the dialog is open and the preview has not arrived
- **WHEN** 取消 is pressed and the preview arrives afterwards
- **THEN** no dialog SHALL open

### Requirement: Unreadable preview offers no delete

A preview SHALL count as unreadable when the route answers an error, or when its answer does not hold together: a field is missing or mistyped, `count` differs from the number of rows, the first row is not the entry on the page with role `entry` and kind `reward`, a later row is not a `child`, or an amount has more than four decimals. The dialog then SHALL show a line saying so (the app's wording for a known refusal, else a generic line), 取消 and 重試, and SHALL NOT offer 刪除 or show any figure.

#### Scenario: Preview cannot be read
- **WHEN** the preview call fails or its answer does not hold together
- **THEN** the dialog SHALL show an error line, 取消 and 重試, and no 刪除

#### Scenario: First row is no reward
- **WHEN** the answer's first row has the entry's id and role `entry` but kind `expense` and an amount with five decimals
- **THEN** the dialog SHALL show the generic error line, no total and no 刪除

#### Scenario: Another top-level row listed
- **WHEN** the answer lists a second row whose role is not `child`
- **THEN** the dialog SHALL show the generic error line and no 刪除

#### Scenario: Retry
- **GIVEN** a dialog whose preview could not be read
- **WHEN** 重試 is pressed and the preview arrives
- **THEN** the dialog SHALL show the preview and offer 刪除

### Requirement: Totals never leave a row out

A count-and-total line SHALL add amounts exactly as decimals. When one amount of the rows cannot be added, the line SHALL give the count alone and no total.

#### Scenario: Amount that cannot be added
- **GIVEN** two reward rows of which one carries an amount with five decimals
- **THEN** the line SHALL read 「2 筆」 without a total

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

刪除 in the dialog SHALL send the confirmed delete with `moze_reward=true`, and `cascade=true` only when the preview says so. Without a readable preview for the entry on the page no delete SHALL be sent, and the dialog SHALL never send a `DELETE` without `moze_reward=true`. A refused confirmation SHALL keep the dialog open and say why.

#### Scenario: Confirm
- **GIVEN** a dialog showing a preview
- **WHEN** 刪除 is pressed
- **THEN** `DELETE /entries/{id}?moze_reward=true` SHALL be sent and the page SHALL close once it succeeds

#### Scenario: Refused confirmation
- **WHEN** the confirmed delete answers 403
- **THEN** the dialog SHALL stay open with an error line
