## Why

The 通知 page shows one 系統 task per pending 國泰 daily statement date. When several dates are held at once (a symbol the name table does not know yet, a week of margin trades), the dates fill the 系統 section, each is counted on the bell, and the tasks that are about something else sink below them (issue #421, follow-up of PR #419).

## What Changes

- With more than three pending dates listed, the page shows one task for all of them: 「國泰對帳單 · N 天待處理」, the range from the oldest to the newest date, and how many dates are of each kind (保留, 對不上 CSV, 內容不同). It is counted once.
- The folded task has no 已處理 of its own: one press cannot answer several dates. Its 查看 leads to the 國泰每日對帳單 card of the import page, where every date keeps its own 已處理 (unchanged).
- When the server cut its list, the folded task says the server's total and 「MM/DD 起」 from the oldest date, without the kinds (those of the unlisted dates are unknown), and the page's note 「還有 N 天未列出」 is not shown beside it.
- Three or fewer listed dates are one task each, exactly as before.
- A snoozed folded task comes back early when a date is new since the snooze (it was not pending then) or a date listed then and now changed its status or reason. A handled date does not bring it back, and neither does a later date that is only listed in its place when the server cut its list.
- The server lists the oldest dates first (`pending_days`: `order_by(trade_date).limit(50)`), and the page cannot name every new date on a cut list, so "new" is what the answer proves, with one rule for full and cut lists. The task wakes when any of these holds:
  1. a date listed now and not at the snooze is earlier than the latest date listed then (had it been pending, it would have been listed), or the list at the snooze was whole (every pending date was listed);
  2. the growth of the server's total plus the dates that were listed at the snooze and are no longer listed is above zero (at least that many dates are new);
  3. a date listed then and now changed its status or reason.
- What stays invisible with today's answer: dates later than the latest date listed at the snooze become pending while at least as many unlisted dates are handled in the same interval, and no other wake condition holds. The listed dates (or the dates listed in place of handled ones) and the numbers then also fit "no new date". With more new later dates than handled unlisted ones the total grows and the task wakes through condition 2. The task stays snoozed until the snooze runs out. Seeing it would need the server to say more (not in this change).
- The snooze stores the total and the listed dates with their status and reason. A snooze stored without them (an older build) wakes the task, and a stored value that cannot be a real snapshot (no listed date, a total that is not a whole number or is below the listed dates) is dropped, so the task shows.
- Snoozes are kept per task, and the folded task and the per-date tasks are different tasks: when the dates go from four to three the three rows show even if the folded task was snoozed, and the other way round.
- The 匯入 dot and the import page card are not changed.

Owner ruling 2026-12-27: fold beyond three dates, one task.

## Impact

- Spec: `frontend-notification-center` (three added requirements).
- Code: `frontend/src/app/components/notifications/sources/cathay.ts` (`cathayTasks`, `cathayFolds`, `cathayNoteMore`), `frontend/src/app/components/notifications/snooze.ts` and `notif-task.ts` (`NotifWake.listed`), `frontend/src/app/services/notification-center.service.ts` (`cathayMore`), tests. No API change.
