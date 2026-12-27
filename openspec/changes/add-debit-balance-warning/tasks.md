## 1. Source

- [x] `sources/debit.ts`: `debitTasks` — window of today through three days ahead by debit day, sum per debit
      account, strictly-below comparison in exact units of 0.0001, one task per debit account in account-list order
- [x] Excluded: no debit account, unresolved bill, nothing left to pay, debit account archived / credit /
      valuation-backed / without a readable balance, currency mismatch (no conversion)
- [x] Row text: title, `MM/DD 扣款 · 差 …` (今天扣款 on the day), balance and total, card names (with each amount when
      there are several), 「（估算）」 after an estimated amount; 查看帳戶 and, for a single card, 查看帳單
- [x] Wake values: the summed amount and the earliest debit day; the balance is not part of them
- [x] `sources/debit.spec.ts`: enough / short / equal / one-unit boundary, partly paid, paid, estimate mark, day
      0 / 3 / 4 / past, two and three bills summed, mixed with excluded bills, two debit accounts, every exclusion,
      same-currency foreign card, wake values

## 2. Notification center

- [x] `NotificationCenterService.allTasks`: `debitTasks` under the `accounts` guard with the bill rows' dues and
      bills; the task belongs to the 帳單 source (`from: 'bills'`), so no new source status
- [x] `notification-center.service.spec.ts`: shows in 今天 and counts, weekend due date and two cards summed, nothing
      to warn about, auto-pay switch ignored, gone after a top-up / a payment / the debit day, unreadable statement,
      snooze wake rule, snooze dropped once covered
- [x] `notifications.integration.spec.ts`: the task renders in 今天 with both actions and counts once

## 3. Close

- [x] `npm test`, type check, production build
- [x] Rendered check at 1440 and 390, light and dark, with stubbed, invented data
- [ ] Deploy the frontend
- [ ] Archive this change
