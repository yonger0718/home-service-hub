## Why

A combined-card family books its payments on the master and its purchases on each card. Unless the whole family is in one shared-limit group, the `available_credit` the account API returns (a card's own limit plus its own balance, or a group's pool that misses a member) is wrong for every member, and the accounts list and the account picker show it (issue #554). `add-balance-alerts` only kept such cards from alerting, and only when they were in no group at all.

The owner ruled on 2026-12-26: no pooled figure is worked out for such a family; the API returns null and every reader follows the null.

## What Changes

- **API**: `available_credit` is null for every member of a combined family whose members are not all in the same shared-limit group. Archived members and nested chains count. A family wholly in one group and a card outside any family are unchanged.
- **Accounts list and account picker**: a credit account with a credit limit and a null `available_credit` shows 「可用額度 —」, and the list adds 「先設定共用額度」. A card without a credit limit stays as it was, inside a family too: no 可用額度 in the list, its own balance in the picker.
- **Balance alerts**: a null figure is the only rule, so partly grouped families and families across two groups raise no task either. The settings row applies the same family rule to the unsaved form.

## Non-goals

- A merged available credit for a family without a shared-limit group.
- Any new API field, migration, or change to `family_balance` and `combined_child_ids`.

## Impact

- **API**: `services/accounting-service/app/services/ledger_service.py`, its integration tests and README. `available_credit` was already nullable.
- **Frontend**: `accounting/balance-alert.ts`, `accounting/accounts`, `accounting/account-picker`, `accounting/account-settings`, `notifications/sources/balance.ts`.
- **Specs**: `accounting-ledger`, `frontend-accounting-ledger`, `frontend-notification-center`.
- **Release order**: the API before the SPA, because the SPA's alerts now rely on the API's null.
