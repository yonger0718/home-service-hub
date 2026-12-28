## ADDED Requirements

### Requirement: Release a group from its page

The group page SHALL offer 分開 for a group the owner may delete, disabled while the group is locked and absent for a scheduled group. Pressing it SHALL read `GET /splits/{group_id}/release-preview` and open a confirm dialog built from the answer; it SHALL send no write. Confirming SHALL send `POST /splits/{group_id}/release`, adding `release_matches=true` and the list's `confirm_token` only when the dialog listed matches. Cancelling or Escape SHALL close the dialog without a write.

#### Scenario: Preview before any write
- **WHEN** the owner presses 分開 on a group of two records
- **THEN** the app SHALL send one GET to the release preview route and no POST
- **AND** the dialog SHALL ask 「把「…」分開成 2 筆獨立的記錄？」 and say that every record is kept

#### Scenario: Confirm without matches
- **GIVEN** a preview whose `matches` is null
- **WHEN** the owner presses 分開 in the dialog
- **THEN** the release SHALL be sent without `release_matches` and without `confirm_token`

#### Scenario: Scheduled or locked group
- **WHEN** the group belongs to a schedule
- **THEN** no 分開 button SHALL be shown
- **AND** for a locked group the button SHALL be disabled

### Requirement: Release dialog names what the release writes

The release dialog SHALL list, from the preview's `would_fill`, each member that takes the group's name or merchant, with the member, the field and the value, under a line saying how many records are filled and that the values stay afterwards. When `remergeable` is false it SHALL say, before the action, that a merge cannot undo the release and that no 復原 will be offered.

#### Scenario: Members to fill
- **GIVEN** a preview with `would_fill` naming one member for `merchant` and one for `name` and `merchant`
- **THEN** the dialog SHALL show 「這 2 筆記錄沒有自己的名稱／商家，分開後會補上群組的，之後不會自動清掉：」
- **AND** one line per member with 名稱「…」 and 商家「…」 as the preview names them

#### Scenario: Release that a merge cannot undo
- **GIVEN** a preview with `remergeable` false
- **THEN** the dialog SHALL show a warning line containing 「不能用「合併」還原」 and 「不會有「復原」」

### Requirement: Match confirmation from the server preview

When statement matches stand in the way, the app SHALL show a confirmation built only from the server's preview: the count in the title, one row per statement line with the statement date, the posting date and the signed amount in the line's currency, and the sentence 「重新配對的結果可能和現在不同。」. The confirm button SHALL read 取消對應並合併 or 取消對應並分開 and the other 先不要. Confirming SHALL send the same call with `release_matches=true` and the `confirm_token` of the list on screen, unchanged.

#### Scenario: Member-level match on a merge
- **WHEN** a merge answers 409 `matches_unconfirmed` with one match
- **THEN** the sheet SHALL show 「要先取消 1 筆帳單對應」, one row with 帳單日 and 入帳日, and the amount
- **AND** 取消對應並合併 SHALL send the same record ids with `release_matches=true` and the `confirm_token` that answer carried

#### Scenario: Release with matches
- **GIVEN** a release preview whose `matches` lists two lines
- **THEN** the dialog SHALL list two rows and the confirm SHALL read 取消對應並分開

### Requirement: Match confirmation sentences follow the preview fields

The confirmation SHALL add a sentence for each preview count above zero: `back_to_inbox` (the line of a group printed as one line returns to the inbox), `no_group_hint` (the inbox may not offer 併入拆帳 and an auto-record rule may book the line again), `confirmed_statements` (the statement stays 已確認, is marked 需重新檢查, amount and paid state unchanged), `outside_period` (a 差額 may show until the line is matched again). Each row SHALL carry the matching text marks.

#### Scenario: Group line that returns to the inbox
- **GIVEN** a release preview with one group-level line, `back_to_inbox` 1
- **THEN** the row SHALL be marked 整組對一行 and 會回到收件匣
- **AND** the dialog SHALL show 「帳單印成一行的群組，分開後那一行會回到收件匣。」

#### Scenario: No group hint
- **GIVEN** a preview with `no_group_hint` 1
- **THEN** the dialog SHALL show a sentence containing 「收件匣可能不會提示「併入拆帳」」 and 「下次對帳可能會再記一筆」

#### Scenario: Confirmed statement
- **GIVEN** a preview with `confirmed_statements` 1
- **THEN** the row SHALL be marked 帳單已確認
- **AND** the dialog SHALL show 「其中 1 張帳單你已確認過。取消對應後帳單仍是「已確認」，但會標示「需重新檢查」；下次對帳若配不回去，會再出現待處理項目。帳單金額與已繳狀態不變。」

#### Scenario: Record outside the statement period
- **GIVEN** a preview with `outside_period` 1
- **THEN** the dialog SHALL show a sentence containing 「不在該帳單的期間內」 and 「差額」

### Requirement: Merge confirmation names lines that will read as the group

When a merge's preview has `reads_as_group` above zero, the sheet SHALL mark each such row and say, after the general sentence, that the merged total is too close to that many statement lines, that those lines will not be matched back to their record, where the owner will find the line and the records, and that the line can be matched back by hand in the inbox. A row without the mark SHALL be promised nothing. A release SHALL show neither the mark nor the sentence.

#### Scenario: Merged total close to a matched line
- **GIVEN** a merge refusal with `reads_as_group` 1
- **THEN** the row SHALL be marked 會被當成整組金額
- **AND** the sheet SHALL show, after 「重新配對的結果可能和現在不同。」, 「合併後的總額和帳單上 1 行的金額太接近，系統會把那一行當成整組的金額，不會再配回原本那一筆。那一行會回到收件匣（只有銀行有），這幾筆記錄會列在只有帳本有；可以在收件匣手動把那一行對回原本那一筆。」

#### Scenario: No line reads as the group
- **GIVEN** a merge refusal with `reads_as_group` 0
- **THEN** the sheet SHALL show 「重新配對的結果可能和現在不同。」 and no sentence about the merged total

### Requirement: Preview bodies are read strictly

The app SHALL show figures only from a preview that holds together: the count equals the listed lines, each line appears once, every field has its type, the per-line flags add up to the top-level counts, the lines of one statement agree on its account, date, status and currency, and the members to fill belong to the group and name a value it has. Otherwise it SHALL show no figure and no confirm button, and say that the content could not be read.

#### Scenario: Count beside the list
- **WHEN** a merge answers `matches_unconfirmed` whose `count` differs from its list
- **THEN** the sheet SHALL show 「讀不到要取消的帳單對應，現在不能合併。請重新載入後再試。」 and no confirm button

#### Scenario: One statement, two statuses
- **WHEN** a preview lists two lines of one `statement_id`, one `open` and one `reconciled`, with `confirmed_statements` 1
- **THEN** the app SHALL show no figure and no confirm button

#### Scenario: Release preview unreadable
- **WHEN** the release preview route answers a server error
- **THEN** the dialog SHALL show 「讀不到分開的內容，現在不能分開。請稍後再試。」 with 重試 and no 分開 button
- **AND** 重試 SHALL not be offered for a preview the server refused with a code

### Requirement: Preview bodies are read for their operation

A merge's preview SHALL be refused when it carries a line matched to a group as a whole, a line returning to the inbox, a missing group hint, or members to fill. A release preview SHALL be refused when a line reads as a group, when `group_level` disagrees with the line's rows of the released group, when `changed` is true, or when members or fields to fill are out of order. Either SHALL be refused without a `confirm_token` of 64 lowercase hex characters.

#### Scenario: Release preview with a merge's mark
- **WHEN** a release preview's `matches` has a line with `reads_as_group` true and `reads_as_group` 1
- **THEN** the dialog SHALL show 「讀不到分開的內容，現在不能分開。請稍後再試。」 and no 分開 button

#### Scenario: Merge preview with members to fill
- **WHEN** a merge answers `matches_unconfirmed` with a non-empty `would_fill`
- **THEN** the sheet SHALL show no figure and no confirm button

#### Scenario: List without a confirmation code
- **WHEN** a list of matches carries no `confirm_token`, or one of another shape
- **THEN** the app SHALL show no figure and no confirm button

### Requirement: A refusal withdraws the confirmation

A confirmation SHALL be valid for the list on screen and for one call. After any refusal of a merge sent with it, the sheet SHALL drop the list, return to the picks, show the refusal and say that 合併 must be pressed again; it SHALL not send a merge by itself. After any refusal of a release, the dialog SHALL drop what it listed, show the refusal and offer 重新讀取; a confirm button SHALL return only with a preview read after the refusal.

#### Scenario: Confirmed merge refused
- **WHEN** a merge sent with `release_matches=true` answers `statement_matched`, `settlement_matched`, `retry`, 403 or a server error
- **THEN** the sheet SHALL show the picks with the refusal and 「剛才列出的對應已經不算數。要再試，請再按一次「合併」；還有要取消的對應時會重新列出。」
- **AND** it SHALL show no list and no 取消對應並合併, and send nothing further
- **AND** the next 合併 SHALL be sent without `release_matches`

#### Scenario: Release refused
- **WHEN** a release answers `settlement_matched`, `retry`, `statement_matched`, 403 or a server error
- **THEN** the dialog SHALL show the refusal and 「要再試，請按「重新讀取」，看過最新的內容後再確認。」, no list and no confirm button
- **AND** it SHALL send nothing further until the owner presses 重新讀取

#### Scenario: Preview read again after a refusal
- **WHEN** the owner presses 重新讀取
- **THEN** the app SHALL send one GET to the preview route
- **AND** the dialog SHALL show that preview with 「這是重新讀取的內容，還沒有寫入任何東西。請再看一次再確認。」 and confirm it with its own `confirm_token`

### Requirement: A changed list needs a new press

When a call answers 409 `matches_unconfirmed` to a confirmation, nothing SHALL be resent. A merge SHALL show the answer's list, which SHALL have `changed` true, under 「帳單對應剛剛有變動，還沒有寫入任何東西。請再看一次下面的內容。」 and confirm it only on a new press with the new code; an empty list SHALL return to the picks and say that the matches are gone. A release SHALL read its preview again and show it under the same line, also after a preview without matches.

#### Scenario: Merge list changed under the confirmation
- **WHEN** a merge sent with a `confirm_token` answers `matches_unconfirmed` with `changed` true and two matches
- **THEN** the sheet SHALL show the two rows under the changed line and send nothing
- **AND** the next 取消對應並合併 SHALL send the new `confirm_token`

#### Scenario: Matches gone under the confirmation
- **WHEN** a merge sent with a `confirm_token` answers `matches_unconfirmed` with `count` 0 and `changed` true
- **THEN** the sheet SHALL show the picks with 「這些對應已經不在了，還沒有寫入任何東西。要合併，請再按一次「合併」。」 and send nothing

#### Scenario: Match made after a release preview
- **GIVEN** a release dialog built from a preview without matches
- **WHEN** the release answers 409 `matches_unconfirmed`
- **THEN** the app SHALL send one GET to the preview route and no further POST
- **AND** the dialog SHALL show 「帳單對應剛剛有變動，還沒有寫入任何東西。請再看一次下面的內容。」

### Requirement: Merge a record with others from its page

The record page SHALL offer 合併 (labelled 與其他記錄合併) for a top-level 支出, 收入, 應收 or 應付 record that is in no group, is no transfer leg, was not written by a schedule and is not locked. It SHALL open a sheet listing the other such records in the same currency within 7 days of the record's date, nearest first. The owner SHALL pick 1 to 49; the app SHALL send `POST /splits/merge` with the opened record first.

#### Scenario: Merge two records
- **WHEN** the owner ticks one record and presses 合併 2 筆
- **THEN** the app SHALL send the two ids without `release_matches`
- **AND** on success the sheet SHALL close and the page SHALL read the record again

#### Scenario: Picks more than 7 days apart
- **WHEN** the ticked records' dates span more than 7 days
- **THEN** the sheet SHALL show 「選的記錄日期相差超過 7 天，不能合併成一組。」 and 合併 SHALL be disabled

#### Scenario: Record that cannot be merged
- **WHEN** the opened record is in a group, a transfer leg, a child row, a system record, locked or scheduled
- **THEN** no 合併 button SHALL be shown

### Requirement: Merge and release refusals in the owner's words

A coded refusal of a merge, a release or the release preview SHALL be shown as the owner's sentence for its code, built from the code and the ids and not from the server's text. A refusal that names a statement (`statement_matched`, `settlement_matched`) SHALL carry a link to that statement's page. A manual match SHALL name 提醒中心 › 待處理 › 已處理 › 撤銷 as the way to release it. A 403 SHALL say that the current permission cannot do it. Other errors SHALL show the app's usual write-error line.

#### Scenario: Manual match with an action
- **WHEN** a call answers `statement_matched` whose match has an `action_id`
- **THEN** the app SHALL show 「這筆記錄的帳單對應是手動處理的，要先撤銷。請到「提醒中心 › 待處理 › 已處理」找到這次對帳，按「撤銷」後再試。」
- **AND** a link 查看帳單 to `/accounting/accounts/{account_id}/statements/{statement_id}`

#### Scenario: Manual match beside automatic ones
- **WHEN** `also_automatic` is 2
- **THEN** the sentence SHALL add that 2 automatic matches will be listed after the revert

#### Scenario: Settlement or dividend match
- **WHEN** a release answers `settlement_matched` with `reason` `settlement_line`, `dividend_line` or `dividend_twin`
- **THEN** the app SHALL show 「這些記錄對到的是證券交割或股利。分開後，系統下次對帳可能會自己再記一筆，或刪掉已記的股利，所以這裡不能分開。」 with the statement link

#### Scenario: E-invoice on the group
- **WHEN** a release answers `invoice_linked`
- **THEN** the app SHALL show 「這組記錄連著一張電子發票。請先在記錄頁的發票卡片按「解除連結」，或改連到其中一筆，再分開。」

#### Scenario: Token without the owner's permission
- **WHEN** a merge or a release answers 403
- **THEN** the app SHALL show 「目前的權限不能合併記錄。」 or 「目前的權限不能分開記錄。」

#### Scenario: Concurrent change
- **WHEN** a call answers `retry`
- **THEN** the app SHALL show 「記錄或帳單對應剛剛有變動，沒有寫入任何東西。」; a merge SHALL add 「請再按一次合併。」 and a release SHALL offer 重新讀取

### Requirement: Notice after a merge or a release

After a merge or a release the app SHALL show a toast and, on the pages of the records concerned, a notice that states what happened, how many statement lines were released, and which members a release filled. It SHALL call the reconcile route once for each distinct statement in `released_matches`, and state when a statement was not reconciled; it SHALL not retry. The notice SHALL stay until the owner closes it or undoes the change.

#### Scenario: Released matches reconciled
- **GIVEN** a merge whose answer names matches on two statements
- **THEN** the app SHALL send one reconcile call per statement
- **AND** the notice SHALL read 「已取消 2 筆對應，相關的 2 張帳單已經重新對過；配對結果可能和原本不同，請到收件匣確認。」

#### Scenario: Reconcile failed
- **WHEN** one of the reconcile calls fails
- **THEN** the notice SHALL read 「已取消 2 筆對應，但有 1 張帳單沒有重新對過；下次對帳時會重新嘗試配對。」 and no further reconcile call SHALL be sent

#### Scenario: Members filled by a release
- **GIVEN** a release whose answer has `filled` for one member's merchant
- **THEN** the notice SHALL name that member and 商家

### Requirement: Undo of a merge or a release

The toast SHALL offer 復原 after a merge (it releases the new group) and after a release only when the answer said `remergeable` (it merges the former members with the group's name, merchant and description). 復原 SHALL send neither `release_matches` nor a `confirm_token`. With released matches the notice SHALL say 「復原只會把群組拆開，帳單對應要等下次對帳。」 or its release form. A refused 復原 SHALL say why; pages showing the records SHALL read them again after a 復原.

#### Scenario: Release that cannot be merged back
- **GIVEN** a release answer with `remergeable` false
- **THEN** the toast SHALL carry no 復原
- **AND** the notice SHALL say that the group cannot be restored by a merge

#### Scenario: Undo refused by new matches
- **WHEN** 復原 of a merge answers `matches_unconfirmed`
- **THEN** the toast SHALL read 「復原沒成功：這些記錄又對到帳單了。請到群組頁按「分開」，會先列出要取消的對應。」
- **AND** nothing further SHALL be sent
