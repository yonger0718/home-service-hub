## Decisions

1. **Group-based.** A merge sets `group_id` on the members and inserts one `entry_group` row of kind `split`; a release clears `group_id` and deletes that row. Nothing else is written, so each is the undo of the other. Children carry no `group_id` and stay with their parent.
2. **A matched record is refused, not released.** `group_id` is a structural key of a statement match: changing it makes the match stale at the next sweep. Both routes answer `409 statement_matched` instead. The check covers the members, their fee / discount children and, on release, the group.
3. **What the refusal can honestly say.** Three things release a match today: reverting the reconciliation action that made it (`POST /reconciliation/actions/{action_id}/revert`; in the app 提醒中心 › 待處理 › 已處理 › 撤銷, which lists the last 50 actions), the API-only action `unmatch` on a `duplicate_claim` or `recheck` case, and a statement being revised or retired. A match the reconciliation run made by itself has no owner-facing release. The refusal therefore carries `action_id` per match (the newest applied action whose effect holds that coverage row, else null) and `how` names the revert for the first kind and says plainly that the second kind has none.
4. **Release stays reversible.** An imported `split` group may hold a transfer leg or a system record. A merge refuses those, so a release would be one-way; such a group answers `409 not_releasable`. A group whose members are in several currencies, lie more than 7 days apart or number more than 50 is released (those are rules for what the owner may newly combine), and the answer says `remergeable: false`.
5. **E-invoice.** A link on a member is never touched. A link on the group refuses the release (`409 invoice_linked`, with the invoice id): the link is `ON DELETE CASCADE` and would go silently.
6. **Locks.** The order every group write uses: the `entry_group` row, then the entries in one `SELECT … FOR UPDATE` by ascending id. The merge reads and refuses without a lock first, so it never locks a grouped row without its group or a transfer leg without its other leg; it then locks the entries and runs every refusal again. Reconcile takes its entry and group locks NOWAIT before it claims, and an e-invoice link or a group match references the group row, so none of them can land between the check and the commit.
7. **Codes.** State refusals are 409 with a code, as in the split rework: `already_grouped`, `not_mergeable`, `not_releasable`, `group_scheduled`, `statement_matched`, `invoice_linked`, `locked_until_cutover`, `retry`. The two refusals the app needs ids from carry a JSON detail, the pattern `moze_reward_booked` uses.
8. **The reconciliation action's undo.** A group built by `group_entries` is matched to its line, so the release is refused and names that action. Once that match is gone the group can be released by hand; the action's own revert then answers `409 snapshot_conflict` (the rows are not as the action left them) and writes nothing.

## Not restored by the undo

- The group id (a merge makes a new row) and the group's `moze_id`.
- A blank name or merchant the release filled on a member stays filled.

## Note for the screens (next change)

The app renders the owner's sentence from the code and the ids, not from `how`. Proposed wording:

- `statement_matched`, every match with an `action_id`: 「這筆記錄已對到帳單，要先取消對應。請到「提醒中心 › 待處理 › 已處理」找到這次對帳，按「撤銷」後再試。」 with a link to the statement (`/accounting/accounts/{account_id}/statements/{statement_id}`).
- `statement_matched`, a match without an `action_id`: 「這筆記錄是對帳時自動對到帳單的，目前沒有取消對應的功能，所以不能合併或分開。」 with the same link.
- `invoice_linked`: 「這組記錄連著一張電子發票。請先在記錄頁的發票卡片按「解除連結」，或改連到其中一筆，再分開。」
- `remergeable: false` after a release: no 復原 is offered; the line says the group cannot be rebuilt by a merge.
