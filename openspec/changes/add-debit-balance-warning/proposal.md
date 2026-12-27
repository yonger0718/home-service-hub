## Why

A card bill is debited from a bank account on a known day, and the notification center already knows both figures:
the debit account's balance and the bill's amount still to pay. Nothing compares them, so an account that cannot
cover the debit is only noticed after the bank has refused it. `add-balance-alerts` listed this as a non-goal; the
owner asked for it on 2026-12-27 and ruled on the open points the same day (recorded below).

## What Changes

- **A new kind of task in the notification center**: for each debit account whose balance falls short of what its
  cards' bills will take from it from today through three days ahead, one task in 今天, counted, snoozable. The
  id is `debit:<debit account id>`.
- **Amounts follow the debit account's currency** (owner ruling 2026-12-27, second round): whole units for TWD
  and JPY, two decimals with the currency's mark otherwise (`US$0.77`). A shortfall under the smallest amount shown
  (one whole unit, or 0.01) raises no task, so the row never reads 「差 $0」.
- **What counts as a debit**: a card with a debit account (`auto_pay_account_id`), whose current bill is resolved
  with something left to pay and whose debit day (the due date moved to a business day) is inside the window. An
  estimated bill counts and its amount is marked 「（估算）」 (ruling i). Every such bill of one debit account is
  summed (ruling ii). HomeHub's own auto-pay switch and caps play no part: the bank debits either way (ruling vii).
- **What never raises a task**: no debit account on the card, a bill that is unread or cannot be computed, a debit
  account that is archived, a credit account, valuation-backed or without a readable balance, and a card or a bill
  whose currency differs from the debit account's (nothing is converted).
- **After the debit day** the task is gone; an unpaid bill is then the existing overdue bill row's business
  (ruling vi).
- **Snooze** (owner ruling 2026-12-27, second round): a snoozed task wakes early only when the shortfall shown is
  bigger than when it was snoozed (the bills rose or the balance fell), when another card's debit joins, or when
  the earliest debit day arrives. A smaller sum, a top-up that still leaves a gap and a card dropping out do not
  wake it. The existing wake values carry this (`count` = the shortfall, `members` = the cards and, on the debit
  day, a mark for that day); the shared snooze comparison is unchanged.
- **Figures from a completed read only** (review of the first round): the bills service keeps the previous figures
  until a re-read lands. Once the 帳單 source is marked failed, a bill whose re-read is still unanswered is left out
  of the warning until its answer lands, like any unreadable bill; the other cards of the debit account still
  count. Understating the sum can miss a warning but never raises a false one. The bill rows themselves keep
  showing the previous figures as before (out of scope here).

The task is computed in the frontend from data the center already reads: the account list and the cards' bills.

## Non-goals

- Scheduled income and expenses before the debit day (ruling iii): the balance is today's balance, so the task can
  come early; 稍後提醒 covers that.
- A switch in 設定 (ruling v): the warning is always on in this version.
- A 轉帳 action on the row (ruling iv: only if small). The entry form has no query parameter that opens a transfer
  with an account preset, so it would need new plumbing there; left for a later change.
- Debits other than card bills (loans, insurance, utilities).
- Push, e-mail or Discord delivery.
- Any backend change, migration or new API read.

## Impact

- **Frontend**: new `components/notifications/sources/debit.ts` (+ spec); `services/notification-center.service.ts`
  (one more call beside the balance alerts, and which bills it may use); `components/accounting/billing/billing.service.ts`
  (`pending(event)`: the statement has a read still unanswered); `components/notifications/notif-task.ts` (comments);
  `components/notifications/sources/balance.ts` (its exact-decimal helper is exported and reused).
- **Specs**: `frontend-notification-center` gains five requirements.
- **API / Data / Migration**: none.
