## Why

`add-merge-release-records` gave the API two routes: merge existing records into one group and release a group back into its records, without deleting any record. Nothing in the app calls them yet. The owner approved the screens on 2026-12-27 and 2026-12-28 with these conditions: the confirmation is built from the server's preview and lists what will be released; a manual match stays refused with the way to revert it; a refusal says how to release the match; a release lists, before anything is written, the members that will take the group's name or merchant; and the dialog says what releasing a match does to a statement the owner already confirmed.

## What Changes

- **分開 on the group page**: reads `GET /splits/{group_id}/release-preview` every time and opens a confirm dialog from the answer: the members that will take the group's name / merchant, the statement matches to be released (if any), and whether a merge can undo it. Nothing is written before the owner confirms. The confirm sends `POST /splits/{group_id}/release`, with `release_matches=true` and the list's `confirm_token` only when the dialog listed matches.
- **與其他記錄合併 on the record page**: a sheet lists the records the server would take (same currency, within 7 days, in no group, 支出 / 收入 / 應收 / 應付), the owner ticks 1 to 49 of them, and the app sends `POST /splits/merge`. A 409 `matches_unconfirmed` is shown as the same confirmation, built from the refusal's body.
- **Confirmation from the server's preview only**: one row per statement line (statement date, posting date, amount), the count, and the sentences the preview's fields call for. A body that does not hold together shows no figures and offers no confirm. The confirmation carries the code the server gave that list (`confirm_token`), so the server releases exactly the list that was shown or nothing. Any refusal withdraws the confirmation: the list leaves the screen, and a new one is confirmed only after it has been read again and shown.
- **Refusals in the owner's words** for every code of the two routes, with a link to the statement where the refusal names one. A 403 (a token that is neither `admin` nor the app's own) says that the current permission cannot merge or release.
- **After the write**: a notice on the pages of the records concerned says what was released and what was filled; each statement named in `released_matches` is reconciled once; 復原 is offered only where the reverse call can work.

## Non-goals

- A merge-side preview route: a merge fills nothing, and its unconfirmed call is already write-free when there is something to confirm.
- Releasing a manual match from these screens: it stays refused; the owner reverts it in the reminder centre.
- Merging from a multi-select in the ledger list, or naming the new group in the sheet (the group page's 編輯 does that).
- Restoring statement matches on 復原: it restores the group only; matches come back at the next reconciliation.

## Impact

- **Frontend**: `models/accounting.model.ts`, `services/accounting.service.ts`, `components/accounting/merge-release.ts` (new), `components/accounting/group-change.service.ts` (new), `components/accounting/group-change/*` (new), `components/accounting/merge-sheet/*` (new), `components/accounting/split-group/*`, `components/accounting/entry-detail/*`, `components/accounting/moze-reward.ts` (helpers exported).
- **Specs**: `frontend-accounting-ledger`.
- **API**: none in this change. It depends on the release preview route and the added preview fields (`statement_status`, `outside_period`, `confirmed_statements`, `would_fill`) and on 409 `settlement_matched`, which ship with the API change that accompanies it.
- **Deploy order**: API first, then the SPA. A SPA facing an API without the preview route shows 「讀不到分開的內容」 and offers no confirm; nothing is written.
