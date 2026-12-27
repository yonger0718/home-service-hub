## 1. Source

- [x] `sources/debit.ts`: `debitTasks` — window of today through three days ahead by debit day, sum per debit
      account, comparison in exact units of 0.0001, a task only when the shortfall is at least the smallest amount
      the currency is shown in, one task per debit account in account-list order
- [x] Amounts in the debit account's currency: whole dollars for TWD (and JPY), two decimals with the currency's
      mark otherwise
- [x] Excluded: no debit account, unresolved bill, nothing left to pay, debit account archived / credit /
      valuation-backed / without a readable balance, currency mismatch (no conversion)
- [x] Row text: title, `MM/DD 扣款 · 差 …` (今天扣款 on the day), balance and total, card names (with each amount when
      there are several), 「（估算）」 after an estimated amount; 查看帳戶 and, for a single card, 查看帳單
- [x] Wake values: `count` = the shortfall as shown, `members` = the cards plus a mark on the earliest debit day,
      so only a bigger shortfall, a joining card or the debit day arriving wakes a snoozed task
- [x] `sources/debit.spec.ts`: enough / short / equal / the one-dollar and one-cent boundaries, partly paid, paid,
      estimate mark, day 0 / 3 / 4 / past, two and three bills summed, mixed with excluded bills, two debit accounts,
      every exclusion, a USD account (cents, under one cent, two cards with an estimate, overdrawn), JPY, and the
      wake rule against `wakes` of `snooze.ts`

## 2. Notification center

- [x] `NotificationCenterService.allTasks`: `debitTasks` under the `accounts` guard with the bill rows' dues and
      bills; the task belongs to the 帳單 source (`from: 'bills'`), so no new source status
- [x] `BillingService.pending(event)` (+ spec); the warning leaves out a bill whose re-read is unanswered once the
      帳單 source is marked failed
- [x] `notification-center.service.spec.ts`: shows in 今天 and counts, weekend due date and two cards summed, nothing
      to warn about, auto-pay switch ignored, gone after a top-up / a payment / the debit day, unreadable statement,
      snooze wake rule (bigger / smaller shortfall, card joining / dropping out, debit day arriving, snoozed again
      on the debit day), snooze dropped once covered, re-read in flight / given up on / late answer / other card
- [x] `notifications.integration.spec.ts`: the task renders in 今天 with both actions and counts once

## 3. Close

- [x] `npm test`, type check, production build
- [x] Rendered check at 1440 and 390, light and dark, with stubbed, invented data
- [ ] Deploy the frontend
- [ ] Archive this change
