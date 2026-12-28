## Why

The 通知 page shows one 系統 task per pending 國泰 daily statement date. When several dates are held at once (a symbol the name table does not know yet, a week of margin trades), the dates fill the 系統 section, each is counted on the bell, and the tasks that are about something else sink below them (issue #421, follow-up of PR #419).

## What Changes

- With more than three pending dates listed, the page shows one task for all of them: 「國泰對帳單 · N 天待處理」, the range from the oldest to the newest date, and how many dates are of each kind (保留, 對不上 CSV, 內容不同). It is counted once.
- The folded task has no 已處理 of its own: one press cannot answer several dates. Its 查看 leads to the 國泰每日對帳單 card of the import page, where every date keeps its own 已處理 (unchanged).
- When the server cut its list, the folded task says the server's total and 「MM/DD 起」 from the oldest date, without the kinds (those of the unlisted dates are unknown), and the page's note 「還有 N 天未列出」 is not shown beside it.
- Three or fewer listed dates are one task each, exactly as before.
- A snoozed folded task comes back early when a date is new since the snooze or a date listed then and now changed its status or reason. A handled date does not bring it back, and neither does a date that is only listed in its place when the server cut its list.
- The page cannot name a new date on a cut list, so it counts: the growth of the server's total plus the dates that were listed at the snooze and are no longer listed. Above zero means at least one date is new. On a full list this is exactly "a date is new".
- One case cannot be seen with today's answer: an unlisted date is handled and another date becomes pending in the same interval, so the listed dates and the total are both the same. The task stays snoozed until the snooze runs out. Seeing it would need the server to say more (not in this change).
- The snooze stores the total and the listed dates with their status and reason. A snooze stored without them (an older build) wakes the task.
- Snoozes are kept per task, and the folded task and the per-date tasks are different tasks: when the dates go from four to three the three rows show even if the folded task was snoozed, and the other way round.
- The 匯入 dot and the import page card are not changed.

Owner ruling 2026-12-27: fold beyond three dates, one task.

## Impact

- Spec: `frontend-notification-center` (two added requirements).
- Code: `frontend/src/app/components/notifications/sources/cathay.ts` (`cathayTasks`, `cathayFolds`, `cathayNoteMore`), `frontend/src/app/components/notifications/snooze.ts` and `notif-task.ts` (`NotifWake.listed`), `frontend/src/app/services/notification-center.service.ts` (`cathayMore`), tests. No API change.
