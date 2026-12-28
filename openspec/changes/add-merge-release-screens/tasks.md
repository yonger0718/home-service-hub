## 1. Rulings

- [x] Owner approval of the screens with option C's conditions (2026-12-28): preview from the server, manual matches stay refused with the way to revert, refusals say how to release the match
- [x] Owner additions (2026-12-28): the release preview lists the members that take the group's name / merchant; the dialog says what releasing a match does to a confirmed statement

## 2. Frontend

- [x] `SplitMergeInput`, `SplitMergeResult`, `SplitReleaseResult`; `mergeEntries`, `releaseSplit` (confirming parameter only when asked), `getReleasePreview`
- [x] `merge-release.ts`: strict parsers (release preview, `matches_unconfirmed`, `statement_matched`, `settlement_matched`), the dialog's rows and sentences, the owner's line for every coded refusal, merge candidates and span, after-write lines
- [x] Group page: 分開 (not for a scheduled group, off for a locked one), dialog states loading / failed (重試 only for an unreadable preview) / ready, fill list, not-remergeable line, matches, changed preview read again and never resent
- [x] Record page: 合併 for a record the server would take, merge sheet (candidates within 7 days, 1 to 49 picks, span warning), confirmation from the 409 body, refusals with links
- [x] `GroupChangeService` and the notice: heading, released and filled lines, reconcile once per statement without retry, 復原 only where the reverse can work, pages read again after 復原
- [x] Unit tests: parsers with malformed bodies, every sentence, service calls, dialog and sheet states, notice, 復原 paths, 403
- [x] Rendered check at 390 and 1440, light and dark, with invented data

## 3. After merge (operations, not in this change)

- [ ] Tick the screens item of `add-merge-release-records` and archive both changes together
