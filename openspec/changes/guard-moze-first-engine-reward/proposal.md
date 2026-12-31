## Why

A MOZE-era purchase (a purchase with at least one no-accrual reward row booked by MOZE under some rule) can also be linked to another rule that has never had an engine accrual. Today `reward_engine.after_write` calls `sync_entry` on every update, so even a cosmetic edit (description, name, merchant, tags, project) silently creates an engine accrual and later posts a duplicate or unwanted reward row. Reward-relevant edits can likewise create a first engine reward silently (#585).

## What Changes

- **Skip recompute on non-reward edits**: extend `financial_key` with `kind` and `refunds_entry_id` alongside account-currency `amount`, `entry_date`, `account_id`, and linked rule ids. On updates whose key is unchanged, `after_write` skips `sync_entry` while still running `_settle_flag(changed=False)` and `move_reward_projects`.
- **Guard first engine accrual on MOZE-era purchases**: when a reward-relevant edit (or a refund of a MOZE-era purchase whose rule has no accrual) would create the first accrual of a linked rule, measure the rule window's money delta inside a savepoint (`total_rounding` and `total_cap` included). Zero delta skips creating the accrual; nonzero delta answers 409 `first_reward_unconfirmed` with a one-line detail (rule id, name, estimated amount, window) unless confirmed.
- **Confirmation parameter**: accept `?confirm_first_reward=true` (requiring the `admin` scope, like `drop_children`) on `PUT /entries/{id}`, `PUT /transfers/{group_id}`, `PUT /splits/{id}`, `PUT /entries/{id}/split`, and `PUT /entries/{id}/reward-rules`.
- **Frontend**: map `first_reward_unconfirmed` in `http-errors.ts`, add an optional `confirmFirstReward` flag to the five update methods in `AccountingService`, and show a confirmation dialog in the entry form that resends with `confirm_first_reward=true` on confirm.

## Non-goals

- Changing how `_desired` skips placeholder rules or rules with a MOZE reward row (disabled or expired already-linked rules keep their existing pricing behavior and are covered by the same guard).
- Adding `?confirm_first_reward=true` to reconciliation actions or refund creation (they receive 409 without a confirmation parameter).
- Database migrations.

## Impact

- **API**: `app/services/reward_engine.py`, `app/services/entry_write_service.py`, `app/services/transfer_service.py`, `app/services/split_service.py`, `app/routers/entries.py`, `app/routers/transfers.py`, `app/routers/splits.py`, integration tests.
- **Frontend**: `components/accounting/http-errors.ts`, `components/accounting/moze-reward.ts`, `services/accounting.service.ts`, `components/accounting/entry-form/*`, `components/accounting/transfer-panel/transfer-panel.ts`, unit tests.
- **Specs**: `accounting-ledger`, `frontend-accounting-ledger`.
