## Decisions

1. **Group-based.** A merge sets `group_id` on the members and inserts one `entry_group` row of kind `split`; a release clears `group_id` and deletes that row. Nothing else is written, so each is the undo of the other. Children carry no `group_id` and stay with their parent.
2. **No match goes silently.** `group_id` is a structural key of a statement match: changing it makes the match stale at the next sweep. The check covers the members, their fee / discount children and, on release, the group, and it is taken per statement line (a line is claimed and released as a whole, so every active row of a touched line counts).
3. **Two kinds of match.** *Automatic*: every row of the line has `match_kind` `auto` and no applied reconciliation action holds it. Reconcile itself treats such rows as derived state: each run re-derives them from the ledger and never depends on its previous `auto` rows. *Owned*: `manual` or `agent` rows, or any row an applied action holds. Reverting the action releases an owned match (`POST /reconciliation/actions/{action_id}/revert`; in the app 提醒中心 › 待處理 › 已處理 › 撤銷, the last 50 actions); the routes refuse it with `409 statement_matched`, `action_id` per row and `how`. One owned line refuses the whole call, confirmed or not, and nothing is released; `also_automatic` counts the other lines.
3a. **Preview, then confirmation (owner decision 2026-12-28, option C).** Only automatic matches in the way and no confirmation: `409 matches_unconfirmed`, computed by the server, nothing written. With `?release_matches=true` the matches are released and the group is written in one transaction. The statement checks run last, so a preview is offered only for a call that would otherwise go through. `write` scope is enough: no ledger record changes, and the freed match is derived state.
3b. **How a match is released.** The way the `unmatch` action does it, not by leaving it to the sweep: `coverage_service.release_line` marks every active row of the line `stale` (reason `split:merge` / `split:release`), the statement (unless retired) is flagged `needs_recheck` and its counts are taken again. Leaving it to the sweep would depend on dirty tracking being on, would open a `recheck` case per line for a change the owner just confirmed, and would not be visible in the answer. With dirty tracking on, the group write still records its events; the next sweep finds those rows already stale and opens nothing.
3c. **No scan in the request.** Structural edits and `unmatch` do not scan either. The flagged statements are picked up by the next batch (`POST /reconciliation/sweep`, the worker's daily run) or at once by `POST /accounts/{account_id}/statements/{statement_id}/reconcile`, whose ids the answer carries. Until then the line has no match and no case. That run matches from the ledger as it then is: a member can be matched alone again (a group the statement does not print whole leaves its members apart), a line matched to two or more records of a released group finds no single record and gets a `line_unmatched` case on a live statement (none on a historical one), each of those records is then listed as `entry_unmatched` (in the ledger only) if it falls in the statement's period, and another record or another statement may take the place of the old match. The preview says so: `rematch_may_differ`, `back_to_inbox`.
3d. **Preview out of date.** The confirmed call does not take a list from the caller. It reads the matches again under its locks and releases the automatic ones that are there then; the answer and the log name what was released. A match that became owned in between refuses the call.
3e. **Not undone.** The reverse action restores the group and nothing else. A released match comes back only if the next run finds it again.
4. **Release stays reversible.** An imported `split` group may hold a transfer leg or a system record. A merge refuses those, so a release would be one-way; such a group answers `409 not_releasable`. A group whose members are in several currencies, lie more than 7 days apart or number more than 50 is released (those are rules for what the owner may newly combine), and the answer says `remergeable: false`.
5. **E-invoice.** A link on a member is never touched. A link on the group refuses the release (`409 invoice_linked`, with the invoice id): the link is `ON DELETE CASCADE` and would go silently.
6. **Locks.** A confirmed call with matches first takes their statement rows `FOR UPDATE NOWAIT` in ascending id order (the order reconcile and the reconciliation actions use: statement, group, entries); a held row answers `409 retry`, and a match found under the entry locks on a statement the call does not hold answers `409 retry` too. While the rows are held no reconcile, sweep, revision or action of those statements runs. Then the order every group write uses: the `entry_group` row, then the entries in one `SELECT … FOR UPDATE` by ascending id. The merge reads and refuses without a lock first, so it never locks a grouped row without its group or a transfer leg without its other leg; it then locks the entries and runs every refusal again. Reconcile takes its entry and group locks NOWAIT before it claims, and an e-invoice link or a group match references the group row, so none of them can land between the check and the commit.
7. **Codes.** State refusals are 409 with a code, as in the split rework: `already_grouped`, `not_mergeable`, `not_releasable`, `group_scheduled`, `statement_matched`, `matches_unconfirmed`, `invoice_linked`, `locked_until_cutover`, `retry`. The three refusals the app needs ids from carry a JSON detail, the pattern `moze_reward_booked` uses.
8. **The reconciliation action's undo.** A group built by `group_entries` is matched to its line by that action (an owned match), so the release is refused and names that action. Once that match is gone the group can be released by hand; the action's own revert then answers `409 snapshot_conflict` (the rows are not as the action left them) and writes nothing.

## Not restored by the undo

- The group id (a merge makes a new row) and the group's `moze_id`.
- A blank name or merchant the release filled on a member stays filled.
- A statement match the confirmed call released (decision 3e).

## Known interactions

- A line that goes unmatched is an ordinary inbox case. The group hint (併入拆帳) is offered for 2 or 3 records of one account and one day that add up; for other shapes the case is a plain 「只有銀行有」 question, which an owner rule taught for that merchant may answer by recording a new entry at the next run. That action is listed in 已處理 and can be reverted.
- Between the confirmed call and the next run the released records are unclaimed, so a run of another statement may match them first.
- The log line is written after the commit, with entry, group, statement and line ids and the caller's label; the time is the log's own.

## Note for the screens (next change)

The app renders the owner's sentence from the code and the ids, not from `how`. Proposed wording:

- `matches_unconfirmed` (a confirm dialog built from the preview; one row per match with the statement date, the line date and the amount):
  - title: 「要先取消 {count} 筆帳單對應」
  - body: 「這些記錄已自動對到帳單。合併（或分開）後會先取消下列對應，下次對帳時再重新配對。」
  - always: 「重新配對的結果可能和現在不同。」
  - when `back_to_inbox` > 0: 「帳單印成一行的群組，分開後那一行會回到收件匣。」 (the records of the group are then listed there too, as 只有帳本有)
  - buttons: 「取消對應並合併」 / 「取消對應並分開」, 「先不要」. The confirm sends the same call with `?release_matches=true`.
  - after success: 「已取消 {n} 筆對應，下次對帳時會重新配對。」 The screen may call the reconcile route for each statement in `released_matches` so the inbox is current at once. 復原 restores the group only: 「復原只會把群組合回去（或拆開），帳單對應要等下次對帳。」
- `statement_matched`, every match with an `action_id`: 「這筆記錄的帳單對應是手動處理的，要先撤銷。請到「提醒中心 › 待處理 › 已處理」找到這次對帳，按「撤銷」後再試。」 with a link to the statement (`/accounting/accounts/{account_id}/statements/{statement_id}`).
- `statement_matched`, a match without an `action_id`: 「這筆記錄的帳單對應是手動處理的，但找不到可以撤銷的那一筆處理，所以不能合併或分開。」 with the same link.
- `invoice_linked`: 「這組記錄連著一張電子發票。請先在記錄頁的發票卡片按「解除連結」，或改連到其中一筆，再分開。」
- `remergeable: false` after a release: no 復原 is offered; the line says the group cannot be rebuilt by a merge.
