## 1. Rulings

- [x] Owner approval of the nine decisions, 2026-12-27, and the added requirement: a refusal for a matched record says how the match is released

## 2. Accounting service

- [x] `entry_grouping.merge_entries`: unlocked read and refusals, entries locked by ascending id, the same refusals under the locks, group row and `group_id` only
- [x] `entry_grouping.release_group`: group row then its rows locked, member set re-read (409 `retry`), refusals, blank name / merchant filled, `group_id` cleared, group row deleted
- [x] `409 statement_matched` with ids (`entry_id`, `group_id`, `account_id`, `statement_id`, `line_id`, `action_id`) and `how`; `409 invoice_linked` with ids and `how`
- [x] `POST /splits/merge`, `POST /splits/{group_id}/release` (`write`), schemas, error codes
- [x] Write-route inventory and cutover-lock cases; scope tests
- [x] Integration tests: every refusal with no write statement sent; happy paths; merge → release → merge; a split the form built; a member matched after the merge; e-invoice on the group and on a member; reward rows, rule links and accruals compared before and after; accounts; 7 and 8 days; currencies; 1, 2, 50 and 51 records; concurrent merge, delete, match and release; the reconciliation action's revert after a release by hand
- [x] README API section
- [x] No migration; single head unchanged

## 3. Automatic matches (owner decision 2026-12-28, option C)

- [x] Matches taken per statement line; automatic (`auto`, held by no applied action) or owned
- [x] `409 matches_unconfirmed` preview computed by the server; `?release_matches=true` (`write`) on both routes
- [x] Release of the lines as `unmatch` does (rows `stale`, statement flagged and recounted) in the same transaction as the group write; statement rows NOWAIT before the group and entry locks; matches read again under the locks
- [x] Owned matches refused with `statement_matched`, also beside automatic ones and with the confirmation; `also_automatic`
- [x] `released_matches` in both answers; one API log line per released row (ids and caller label)
- [x] Tests: exact preview bodies; confirmed merge and release; next run (member matched again, group line back in the inbox, dirty tracking on and off); owned beside automatic; child match; group-level and member-level; historical statement; preview out of date (match gone, added, taken over by the owner); injected failure after the release and after the group write; statement row held; match on another statement while waiting; log line; scope
- [ ] Rehearsal on a copy of the production database before review (five automatically matched groups released, the scan run, counts before and after); the record stays on the host

## 4. After merge

- [ ] Screens: 分開 on the group page, 與其他記錄合併 on the record page, the confirm dialog for `matches_unconfirmed`, the owner's sentences for the coded refusals
