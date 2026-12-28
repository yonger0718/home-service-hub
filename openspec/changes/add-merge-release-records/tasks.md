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
- [x] Rehearsal on a copy of the production database before review (five automatically matched groups released, the scan run, counts before and after); the record stays on the host

## 4. Review round 1 (2026-12-28)

- [x] F1: both routes lock the fee / discount children of their entries (one statement, ascending id) after the entries and before the deciding read of the matches; lock order against reconcile, the reconciliation actions, entry edit, split rewrite, delete, the reward posting job and the MOZE importers traced (design 6a)
- [x] Tests on two connections, merge and release, a match landing late on a member and on a child: preview (unconfirmed), `retry` (statement not held), released and named (statement held) (both replaced in section 6: asked again, nothing released), owner's match refused; the real reconcile claiming a carried child while a confirmed merge waits; reconcile yielding while a merge holds the child
- [x] Preview flag `no_group_hint` per line and as a count (one-sided, from the records' shape)
- [x] What a release writes on a member stated (design 9) and listed in the answer (`filled`)

## 5. Preview, confirmed statements, settlement accounts, owner-only (2026-12-28)

- [x] `GET /splits/{group_id}/release-preview` (`read`): no lock, no write, the release's refusals with the same codes, `retry` when the group changed while it was read (replaced in section 6 by one snapshot); one rule (`_would_fill`) for the preview, the unconfirmed answer and the release
- [x] `would_fill` in the preview and in `409 matches_unconfirmed` (always empty for a merge); no merge-side preview route (design 10)
- [x] Preview fields `statement_status`, `outside_period`, `confirmed_statements`; tests that a release on a confirmed statement changes no status, total, due date, case or period summary, and that the balance gap moves only for a match outside the period
- [x] `409 settlement_matched` on both routes and the preview for a match on a settlement / dividend line of an account with a settlement source, and for a record that would become the owner twin of a booked dividend; tests of the refusals and of what happens with each check switched off
- [x] Both write routes need `admin` (or `legacy`); tests with the production labels: the agent token is refused on merge, release and each with the confirmation before any statement is sent; app and admin tokens pass; every reader may read the preview
- [x] README, route docs
- [x] Merge preview flag `reads_as_group` per line and as a count (the matcher's printed-whole test over the released lines; one-sided); tests against the next run for seven amount shapes, the line equal to the total, what the owner finds afterwards

## 6. Review of PR 2 and the confirmation code (2026-12-28)

- [x] Release preview read in one REPEATABLE READ, READ ONLY snapshot (design 16); tests on two connections: the split rewritten between the group read and the member read, a reconcile committing a match mid-read, a release committing mid-read, each with its counter-example at read committed; the connection back at read committed afterwards; `retry` when the snapshot cannot be set
- [x] `confirm_token` in every `matches_unconfirmed` detail and in the release preview; `?release_matches=true&confirm_token=…`; compared on the unlocked read and after the last read under the locks; mismatch = `409 matches_unconfirmed` with the list as it is, its code and `changed` true, nothing written (design 15)
- [x] Tests: the previewed list released exactly; no code, empty, not a code, upper case, cut short, padded, another operation's, another target's, another list's; match replaced, added (between the calls and while the confirmed call waits, on a held statement and on another one), gone; `would_fill` changed; nothing in the way and no code; one code for the preview and the release's 409, stable when asked again; the code without the confirming parameter
- [x] Expectations replaced: a late automatic match is no longer released and named, and a late match on a statement the call does not hold is no longer `retry`; both are `matches_unconfirmed` with `changed` true
- [x] Scopes checked ahead of the request body on the two write routes (`OwnerRoute`, design 17); tests with a body that is cut off, empty, absent, not JSON, of the wrong shape or not text, for the agent, a reader, the worker and a token with `admin` but no `write`: 403 and no statement; the owner is told 422 / 400
- [x] Scope inventory: the two write routes proven owner-only against a token that holds `write` (with a control that the token does write elsewhere); the release preview listed as a read
- [x] README, route docs
- [x] Contract files: `tests/integration/test_merge_release_contract.py` records the routes' real answers for 15 scenarios in `contracts/merge-release/` and fails when one drifts; the app's spec reads the same files

## 7. After merge

- [ ] Screens: 分開 on the group page, 與其他記錄合併 on the record page, the confirm dialog for `matches_unconfirmed`, the owner's sentences for the coded refusals
