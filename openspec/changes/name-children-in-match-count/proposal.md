## Why

In the confirmation that a merge or a release shows before it frees statement matches, each statement line says how many records it is matched to: 「對到 N 筆記錄」. The number was every covered ledger row of the line. A fee or discount child of a record is a row of its own, so a group of two members whose line also covers one fee child read 「對到 3 筆記錄」, one more than the group has members (issue #587).

## What Changes

- Server: each item of `rows` in a `matches_unconfirmed` detail and in `matches` of the release preview gains `child`: `fee` or `discount` for a fee / discount child of a record (a ledger row with a parent), else null. Additive and read only. The list of matches, `count`, `confirm_token` (the code is built from the ids only) and `released_matches` are unchanged.
- App: the row's sentence counts records, fee children and discount children apart, records first, each named only when above zero: 「對到 2 筆記錄與 1 筆手續費」, 「對到 2 筆記錄、1 筆手續費與 1 筆折扣」. One function builds it. A line matched to a single row still says nothing, as before.
- The app reads `child` strictly, as every other field of the preview: a row without it, with another value, or with a child that names no entry makes the preview unreadable (no figure, no confirm button).

Owner ruling 2026-12-28: name the children separately.

## Impact

- Specs: `accounting-ledger` and `frontend-accounting-ledger` (one added requirement each).
- Code: `services/accounting-service/app/services/entry_grouping.py` (`_preview`), `frontend/src/app/components/accounting/merge-release.ts` (`matchItem`, `matchedRowsText`, `matchPreviewView`), `contracts/merge-release/*.contract.json` (recorded again), tests on both sides.
- No migration. No route, scope or status code changes: merge and release stay the owner's, the preview stays readable with `read`.
- Ships with the API and SPA release that first carries merge and release (API first, as the app requires the field).
