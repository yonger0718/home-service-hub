## Why

A card bill is debited from a bank account on a known day, and the notification center already knows both figures:
the debit account's balance and the bill's amount still to pay. Nothing compares them, so an account that cannot
cover the debit is only noticed after the bank has refused it. `add-balance-alerts` listed this as a non-goal; the
owner asked for it on 2026-12-27 and ruled on the open points the same day (recorded below).

## What Changes

- **A new kind of task in the notification center**: for each debit account whose balance is strictly below what
  its cards' bills will take from it from today through three days ahead, one task in 今天, counted, snoozable.
  The id is `debit:<debit account id>`.
- **What counts as a debit**: a card with a debit account (`auto_pay_account_id`), whose current bill is resolved
  with something left to pay and whose debit day (the due date moved to a business day) is inside the window. An
  estimated bill counts and its amount is marked 「（估算）」 (ruling i). Every such bill of one debit account is
  summed (ruling ii). HomeHub's own auto-pay switch and caps play no part: the bank debits either way (ruling vii).
- **What never raises a task**: no debit account on the card, a bill that is unread or cannot be computed, a debit
  account that is archived, a credit account, valuation-backed or without a readable balance, and a card whose
  currency differs from its debit account's (nothing is converted).
- **After the debit day** the task is gone; an unpaid bill is then the existing overdue bill row's business
  (ruling vi).
- **Snooze**: a snoozed task wakes early when the summed amount or the earliest debit day changes, not when only
  the balance moves.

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
  (one more call beside the balance alerts); `components/notifications/notif-task.ts` (id comment);
  `components/notifications/sources/balance.ts` (its exact-decimal helper is exported and reused).
- **Specs**: `frontend-notification-center` gains two requirements.
- **API / Data / Migration**: none.
