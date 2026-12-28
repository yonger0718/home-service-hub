## Why

A purchase imported from MOZE can carry a reward row that MOZE booked for it under a rule. That row has no accrual, and the reward engine skips the purchase and rule for good, counting the row's amount against the rule's cap. When the owner changes the purchase's rule, the engine prices the new rule and books its reward on the posting day, while the MOZE row for the old rule stays: the reward is booked twice (#509). Nothing in the app could remove the MOZE row either: deleting a reward row without an accrual was refused outright.

The owner approved the design on 2026-12-27 with its six decisions, and added one requirement: before a reward is deleted, the app lists how many rows and how much the delete removes, and deletes only after a confirmation.

## What Changes

- **Guard**: while a MOZE-era reward row exists for a purchase and a rule, no write removes the purchase's link to that rule. Every route that rewrites an entry's rule links answers 409 `moze_reward_booked` naming the rows, and writes nothing. Adding a rule beside it stays allowed.
- **Delete after a preview**: `GET /entries/{id}/moze-reward-delete-preview` (`read`, never deletes) answers what the delete would remove: the rows, their amounts, the purchase, the rule link that goes with it. `DELETE /entries/{id}` without a confirmation on such a row answers 409 `moze_reward_unconfirmed` with the same body. `DELETE /entries/{id}?moze_reward=true` is the owner's confirmation (`admin`); it deletes that one row with its children, removes the purchase's link to the rule when no other MOZE-era row of the pair remains, and recomputes the rule's window.
- **No reward row goes with another row**: a delete that would take a reward row besides the one in the URL (the other leg of its transfer, a child), or a no-accrual reward row together with a transfer leg, answers 409 `reward_not_alone` and writes nothing.
- **Entry detail**: `moze_rewards` on the purchase and `moze_reward` on the row, so the app knows which rules are held and which row needs the preview.
- **App**: the entry form says how many MOZE rewards and how much stand in the way of a rule change, and reminds that a rule added beside them earns a second reward. The reward row's page reads the preview route before 刪除 and offers no 刪除 when the preview cannot be read; it never sends a delete to ask.

## Non-goals

- A copy of the deleted row, an undo, or an audit table: the delete is not reversible; the API log keeps one line with ids and the caller's label.
- Repairing purchases whose rule was changed before this change (a separate issue).
- Deleting reward rows that are not MOZE-sourced, have no purchase or rule, or are matched to a statement line.
- Changing how the engine treats a MOZE-era row (skip and cap use stay as they are).
- A lock for the assistant beyond its scope: it holds no `admin`, so it can read the preview and cannot confirm.
- Repairing rows that are tied to another row (`reward_not_alone`): they are refused, not untied.

## Impact

- **API**: `app/services/reward_engine.py`, `app/services/entry_write_service.py`, `app/services/ledger_service.py`, `app/schemas/ledger.py`, `app/routers/entries.py`, integration tests, `README.md`.
- **Frontend**: `models/accounting.model.ts`, `services/accounting.service.ts`, `components/accounting/moze-reward.ts` (new), `components/accounting/http-errors.ts`, `components/accounting/entry-detail/*`, `components/accounting/entry-form/*`.
- **Specs**: `accounting-ledger`, `frontend-accounting-ledger`.
- **Data / Migration**: none. The single head stays `a1c5e9d3b7f4`.
- **Deploy order**: API first, then the SPA. A SPA facing an API without the fields shows the plain delete dialog and the generic refusal line; an older SPA facing the new API gets the refusals as an unnamed conflict.
- **Behaviour changes for existing callers**: a `PUT` that used to drop the rule of such a purchase is now refused (an omitted `reward_rule_ids` no longer drops it: change `keep-omitted-rules-and-tags-on-update`); before the cutover a delete of such a row answers `locked_until_cutover` instead of the old reward refusal; the delete answer gains `unlinked`; a delete of an entry whose transfer leg or child is a reward row, which used to delete both, is now refused with `reward_not_alone`.
