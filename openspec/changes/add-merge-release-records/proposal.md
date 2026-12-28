## Why

The ledger can split one record into several (the split form), and it can undo that by deleting the extra members. It cannot put records that already exist into one group, and it cannot take a group apart without deleting anything. Today both exist only inside one reconciliation action (併入拆帳, 2 or 3 records of one account and one day that add up to one statement line) and its undo.

The owner approved the design on 2026-12-27 with its nine decisions: the group-based reading (only the group link changes, so each action is the undo of the other), a backend change first and the screens after it. One requirement was added: when a record is refused because a statement line is matched to it, the message says how the match is released.

That first version refused every matched record, and found that a match the reconciliation run makes by itself has no release at all (no route, no screen). On 2026-12-28 the owner chose to let the merge and the release free such matches themselves, after a preview the server computes and the owner confirms, in the same transaction as the group write, with a log line per freed match. A match the owner or the policy made stays refused.

## What Changes

- **Merge**: `POST /splits/merge` puts 2 to 50 existing top-level records into one new `split` group. Accounts may differ. Refused: a record already in a group, a fee / discount child, a transfer leg, a system record, a record a schedule posted or a posted period lists, records in more than one currency, entry dates more than 7 days apart, an imported record before the cutover, and a record whose statement match the owner or the policy made.
- **Release**: `POST /splits/{group_id}/release` takes every member out of a `split` group and deletes the group row. The group's name and merchant fill the members' blank ones (a member without a merchant is reported and found under the group's while grouped); the answer lists the members it filled. Refused: any other group kind, a group a posted period lists, a group holding a transfer leg or a system record, an imported group before the cutover, a group or member whose statement match the owner or the policy made, and a group an e-invoice is linked to.
- **Only the group link is written**, plus that fill on a release: no amount, date, account, category, project, description, rule link, e-invoice link or child record changes, and no record is deleted. Rewards are priced per record and are not recomputed.
- **Undo without a new table**: the release answers the group's former name, merchant, description and members; a merge that sends them back builds the group again. The merge answers the new group id, which a release takes apart.
- **Automatic matches, preview then confirm**: when only matches the reconciliation run made by itself are in the way, the call answers `409 matches_unconfirmed` with a preview from the server: per statement line the statement's date, the line's date, amount and currency, the matched records, whether the line is matched to the group as a whole, the count, and the facts that the next run may match differently, that a line a group was printed as goes back to the inbox, and whether the inbox can offer to put those records together again (`no_group_hint`). The preview carries a confirmation code (`confirm_token`) computed from the operation, its target and the list. `?release_matches=true&confirm_token=<code>` confirms that list: exactly those matches are released and the group written in one transaction; a confirmation whose code is missing or no longer fits what would be released writes nothing and answers the preview again with the list as it is (`changed` true). The answer lists the released matches, and the API log gets one line per released match (ids and the caller's label).
- **Owner and policy matches stay refused**: `409 statement_matched` with the matched records, the statement and the line as ids, the reconciliation action that holds the match when there is one, and a sentence naming the revert (提醒中心 › 待處理 › 已處理 › 撤銷). Also when automatic matches are in the way too: nothing is released then.
- **Release preview**: `GET /splits/{group_id}/release-preview` (`read`, no lock, no write, read in one snapshot) answers what the release would do: the members whose blank name or merchant it would fill, the automatic matches it would release (the same detail as `409 matches_unconfirmed`, which now also carries that list), and the release's own refusals with the same codes. Each previewed match says whether its statement is confirmed and whether a matched record lies outside the statement's period.
- **Feed lines stay matched**: on an account with a settlement source, a match on a securities settlement or dividend line, and a match that keeps an owner record from being read as the owner's own record of a booked dividend, is refused with `409 settlement_matched`, confirmed or not. Without the match the next run would book the settlement or dividend from the portfolio feed a second time, or delete the booked dividend.
- **No scan in the request**: the released lines are matched again by the next reconciliation batch or by the statement's reconcile route. The reverse action does not bring a released match back.

## Non-goals

- Turning several records into one (amounts summed, the others deleted).
- Releasing a match the owner or the policy made inside the action; reverting the reconciliation action stays the way.
- A general route or screen that releases an automatic match outside a merge or a release.
- Running the reconciliation inside the request, or restoring a released match when the action is undone.
- Moving an e-invoice link between a group and a member.
- Pricing a group as one purchase in the reward engine.
- Screens (the next change), a multi-select in the lists, a rule for the assistant.

## Impact

- **API**: `app/routers/splits.py`, `app/services/entry_grouping.py`, `app/schemas/writes.py`, `app/services/errors.py`, integration tests, `README.md`.
- **Specs**: `accounting-ledger`.
- **Data / Migration**: none. The single head stays `a1c5e9d3b7f4`.
- **Scope**: both routes, with or without the confirmation, need `admin` beside `write`, or `legacy` (the app's token), in this first version (owner ruling 2026-12-28, replacing the earlier `write`): an agent token gets 403 before anything is read, the request body included. The read-only release preview needs `read`. If the routes are opened to an agent token later, the plain merge and release that touch no statement match come first.
- **Existing callers**: none changes. The reconciliation action `group_entries` and its revert keep their own checks and codes.
- **Deploy order**: API only; nothing calls the routes until the screens ship.
