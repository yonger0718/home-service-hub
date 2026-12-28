## Why

The ledger can split one record into several (the split form), and it can undo that by deleting the extra members. It cannot put records that already exist into one group, and it cannot take a group apart without deleting anything. Today both exist only inside one reconciliation action (併入拆帳, 2 or 3 records of one account and one day that add up to one statement line) and its undo.

The owner approved the design on 2026-12-27 with its nine decisions: the group-based reading (only the group link changes, so each action is the undo of the other), a backend change first and the screens after it. One requirement was added: when a record is refused because a statement line is matched to it, the message says how the match is released.

## What Changes

- **Merge**: `POST /splits/merge` puts 2 to 50 existing top-level records into one new `split` group. Accounts may differ. Refused: a record already in a group, a fee / discount child, a transfer leg, a system record, a record a schedule posted or a posted period lists, records in more than one currency, entry dates more than 7 days apart, an imported record before the cutover, and a record a statement line is matched to.
- **Release**: `POST /splits/{group_id}/release` takes every member out of a `split` group and deletes the group row. The group's name and merchant fill the members' blank ones. Refused: any other group kind, a group a posted period lists, a group holding a transfer leg or a system record, an imported group before the cutover, a group or member a statement line is matched to, and a group an e-invoice is linked to.
- **Only the group link is written**: no amount, date, account, category, project, rule link, e-invoice link or child record changes, and no record is deleted. Rewards are priced per record and are not recomputed.
- **Undo without a new table**: the release answers the group's former name, merchant, description and members; a merge that sends them back builds the group again. The merge answers the new group id, which a release takes apart.
- **How to release a match**: the refusal for a matched record is `409 statement_matched` with the matched records, the statement and the line as ids, the reconciliation action that holds the match when there is one, and a sentence that names the way that exists today.

## Non-goals

- Turning several records into one (amounts summed, the others deleted).
- Merging or releasing a record a statement line is matched to by releasing the match inside the action.
- A route or a screen that releases a match the reconciliation run made by itself. None exists today; the refusal says so.
- Moving an e-invoice link between a group and a member.
- Pricing a group as one purchase in the reward engine.
- Screens (the next change), a multi-select in the lists, a rule for the assistant.

## Impact

- **API**: `app/routers/splits.py`, `app/services/entry_grouping.py`, `app/schemas/writes.py`, `app/services/errors.py`, integration tests, `README.md`.
- **Specs**: `accounting-ledger`.
- **Data / Migration**: none. The single head stays `a1c5e9d3b7f4`.
- **Scope**: `write` for both routes; both are reversible.
- **Existing callers**: none changes. The reconciliation action `group_entries` and its revert keep their own checks and codes.
- **Deploy order**: API only; nothing calls the routes until the screens ship.
