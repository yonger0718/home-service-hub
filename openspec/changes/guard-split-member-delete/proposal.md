# Change: Guard split member deletion

## Why

A partial `PUT /splits/{group_id}` body currently deletes omitted members and their children silently. The owner must see and confirm the exact deletion set before it can be removed (#652, added scope only).

## What Changes

- Return 409 `members_unconfirmed` with omitted members, fee / discount children and a confirmation token before preparation, locks or writes.
- Accept deletion only with the current preview's query `confirm_token`; require admin or legacy through `require_admin_to_confirm`. Recheck the preview under locks.
- Keep group lookup, scheduled-group, cardinality and protected-member refusals ahead of the preview.
- Show the SPA a confirmation step on that 409; retry the identical captured body only after confirmation. Cancellation sends no further PUT.
- Audit all SPA callers and add invented integration fixtures and frontend specs.

## Scope

Only the higher-priority deletion guard is implemented. Group/member omitted-field alignment (issue body items 1–3) is deferred. Retained members keep the independent `children_unconfirmed` rule. Hermes skill files are outside this checkout and are excluded from this run.

## Impact

- Specs: accounting-ledger, frontend-accounting-ledger.
- API: split PUT callers omitting members now receive 409 until the owner confirms. No migration.
- SPA: the entry-form dispatcher is the only production `updateSplit` caller. Period-member editing opens that form and loads all group members; merge/release undo calls POST endpoints.
- Token: canonical deletion preview plus operation and group id; includes displayed member and child values so stale previews cannot confirm changed content. This token grants no permission.
