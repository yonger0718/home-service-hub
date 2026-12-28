## Why

The month overview's 近期到期 (the right pane of 記帳記錄 at ≥ 1280 px) lists every unposted period of a schedule as a row of its own, while the 通知 page shows the same schedule as one task with a count (issue #416, item 2). A schedule three periods behind fills all three rows with the same name and hides the card bill that is due next, and the two screens read as different numbers for the same thing.

## What Changes

- In 近期到期 a schedule's periods that are due (pending, due date today or earlier) make one row. With more than one period the row reads 「名稱 · N 期未入帳」, the 通知 page's own words, with the sum of those periods; it is dated by the oldest period. With one period the row is as before.
- The grouping is the one the 通知 page builds its schedule tasks from: both read one shared function, so the count cannot differ.
- A period that is not due yet is not a task on the 通知 page; it keeps a row of its own, as before.
- A schedule with only a partly posted period (金額未入滿 on the 通知 page) is still not a due and has no row, as before.

Owner ruling 2026-12-27: issue #416 item 2, "the right column 近期到期 uses the notification page's merged counting".

Not in this change: items 1 and 3 of the issue; the card bills of the list (already one row per bill on both screens).

## Impact

- Spec: `frontend-accounting-ledger` (requirement "Empty pane shows the month" modified; requirement "Overview dues count a schedule's due periods once" added).
- Code: `frontend/src/app/components/accounting/reminders/schedule-groups.ts` (new, the shared rule), `frontend/src/app/components/notifications/sources/schedules.ts` (reads it; output unchanged), `frontend/src/app/components/accounting/month-overview/due-items.ts`, tests. No API change.
