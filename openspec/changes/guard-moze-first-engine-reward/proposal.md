## Why

A MOZE-era purchase (a purchase with at least one no-accrual reward row booked by MOZE under some rule) can also be linked to another rule that has never had an engine accrual. Today `reward_engine.after_write` calls `sync_entry` on every update, so even a cosmetic edit (description, name, merchant, tags, project) silently creates an engine accrual and later posts a duplicate or unwanted reward row. Reward-relevant edits can likewise create a first engine reward silently (#585).

## What Changes

- **Skip recompute on non-reward edits**: extend `financial_key` with `kind` and `refunds_entry_id` alongside account-currency `amount`, `entry_date`, `account_id`, and linked rule ids. On updates whose key is unchanged, `after_write` skips `sync_entry` while still running `_settle_flag(changed=False)` and `move_reward_projects`.
- **Guard first engine accrual on MOZE-era purchases**: when a reward-relevant edit (or a refund of a MOZE-era purchase whose rule has no accrual) would create the first accrual of a linked rule, collect all candidates across the whole request (`PUT /splits/{id}`, `PUT /entries/{id}/split`, and `PUT /transfers/{group_id}` batch all affected members/legs before raising) and evaluate them together in ONE trial savepoint in real shared-cap allocation order (`total_rounding` and `total_cap` included). Prune individual source rows (including refunds) whose allocation is zero, rerunning the trial after each strictly shrinking round; zero-effect windows are skipped. Nonzero effects answer 409 `first_reward_unconfirmed` with JSON detail containing `new_items` (one per actual new source accrual), `adjustments` (only changed pre-request accruals with stable identity, before and after), and net `total`. Each item must match the confirmed row exactly in source identity, rule, window, and amount. Ordinary new members are included once at their final amount; new entries use `request_key` (zero-based `members.<index>` or `refund`) and date/name instead of rollback-invalidated ids. Adjustment baselines precede request writes; candidate zero-effect gating still uses the post-write cap base. Existing-row deltas are never attributed to new items. The whole write rolls back on 409.
- **Confirmation parameter**: require `?confirm_first_reward=true&first_reward_token=<preview token>` (requiring the `admin` scope, like `drop_children`) on `PUT /entries/{id}`, `PUT /transfers/{group_id}`, `PUT /splits/{id}`, `PUT /entries/{id}/split`, and `PUT /entries/{id}/reward-rules`.
- **Token binding**: hash the submitted request and final stable preview, never ids allocated inside it; missing or stale tokens and changed requests are refused with 409, even when caps keep the same final amounts.
- **Body shape change**: replace the previous prose detail with `message: "first_reward_unconfirmed: <JSON>"`; keep the code and existing error envelope. Amounts remain exact decimal strings.
- **Frontend**: map `first_reward_unconfirmed` in `http-errors.ts`, add an optional `confirmFirstReward` flag to the five update methods in `AccountingService`, and show separate 「新增回饋」, 「既有回饋調整」 (before → after), and 「淨變動」 sections in the shared entry/split/transfer confirmation dialog. The entry form keeps the original planned request (body, resolved counterparty id, query flags) across the 409 prompt so confirming replays the identical body with `confirm_first_reward=true` and cancelling discards it (and any inline created counterparties) without creating anything more.

## Non-goals

- Changing how `_desired` skips placeholder rules or rules with a MOZE reward row (disabled or expired already-linked rules keep their existing pricing behavior and are covered by the same guard).
- Adding `?confirm_first_reward=true` to reconciliation actions or refund creation (they receive 409 without a confirmation parameter).
- Database migrations.

## Impact

- **API**: `app/services/reward_engine.py`, `app/services/entry_write_service.py`, `app/services/transfer_service.py`, `app/services/split_service.py`, `app/routers/entries.py`, `app/routers/transfers.py`, `app/routers/splits.py`, integration tests.
- **Frontend**: `components/accounting/http-errors.ts`, `components/accounting/moze-reward.ts`, `services/accounting.service.ts`, `components/accounting/entry-form/*`, `components/accounting/transfer-panel/transfer-panel.ts`, unit tests.
- **Specs**: `accounting-ledger`, `frontend-accounting-ledger`.

Split member deletion uses the separate `confirm_token`. On split PUT, members confirmation precedes preparation,
locks and writes; first-reward confirmation follows. The reward digest hashes path, payload and child-drop flag,
not query tokens. A reward 409 after member confirmation rolls back all rows. Resend the identical body with
both `confirm_token` and `first_reward_token` plus `confirm_first_reward=true` to complete both confirmations.
