## Why

The 通知 page shows one 系統 task per pending 國泰 daily statement date. When several dates are held at once (a symbol the name table does not know yet, a week of margin trades), the dates fill the 系統 section, each is counted on the bell, and the tasks that are about something else sink below them (issue #421, follow-up of PR #419).

## What Changes

- With more than three pending dates listed, the page shows one task for all of them: 「國泰對帳單 · N 天待處理」, the range from the oldest to the newest date, and how many dates are of each kind (保留, 對不上 CSV, 內容不同). It is counted once.
- The folded task has no 已處理 of its own: one press cannot answer several dates. Its 查看 leads to the 國泰每日對帳單 card of the import page, where every date keeps its own 已處理 (unchanged).
- When the server cut its list, the folded task says the server's total and 「MM/DD 起」 from the oldest date, without the kinds (those of the unlisted dates are unknown), and the page's note 「還有 N 天未列出」 is not shown beside it.
- Three or fewer listed dates are one task each, exactly as before.
- A snoozed folded task comes back early when the number grows or a date is new or changed; a handled date does not bring it back.
- Snoozes are kept per task, and the folded task and the per-date tasks are different tasks: when the dates go from four to three the three rows show even if the folded task was snoozed, and the other way round.
- The 匯入 dot and the import page card are not changed.

Owner ruling 2026-12-27: fold beyond three dates, one task.

## Impact

- Spec: `frontend-notification-center` (one added requirement).
- Code: `frontend/src/app/components/notifications/sources/cathay.ts` (`cathayTasks`, `cathayFolds`, `cathayNoteMore`), `frontend/src/app/services/notification-center.service.ts` (`cathayMore`), tests. No API change.
