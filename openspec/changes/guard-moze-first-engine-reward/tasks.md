## 1. Accounting service

- [x] Extend `reward_engine.financial_key` with `kind` and `refunds_entry_id`
- [x] Skip `sync_entry` in `reward_engine.after_write` on updates when `financial_key` is unchanged, keeping `_settle_flag(changed=False)` and `move_reward_projects`
- [x] Confirm only `project_id` is synced from a purchase to its engine reward rows (`reward_posting.py` and `move_reward_projects`)
- [x] Guard first engine accrual on MOZE-era purchases (and refunds whose purchase has no accrual for the rule) in `reward_engine`: collect all candidates across multi-entry writes (`PUT /splits/{id}`, `PUT /entries/{id}/split`, `PUT /transfers/{group_id}`) before raising, evaluate in ONE trial savepoint in real shared-cap allocation order (pruning zero-share candidates and zero-effect windows so no 0-amount accrual is created), and raise 409 `first_reward_unconfirmed` listing every item (`entry`, `rule`, `amount`, `window`) and `total` unless `confirm_first_reward=True`
- [x] Add admin-scoped `?confirm_first_reward=true` to `PUT /entries/{id}`, `PUT /transfers/{group_id}`, `PUT /splits/{id}`, `PUT /entries/{id}/split`, and `PUT /entries/{id}/reward-rules`
- [x] Add integration tests for Part A, Part B, multi-member splits, shared-cap single trial, per-rule group rounding, convert-to-split, and transfers (`test_moze_first_reward_585.py`) and update `test_moze_reward_rule_swap.py`

## 2. Frontend

- [x] Add `first_reward_unconfirmed` message to `http-errors.ts` and parser/prompt helper to `moze-reward.ts`
- [x] Add optional `confirmFirstReward` flag to `updateEntry`, `updateEntryRewardRules`, `updateTransfer`, `updateSplit`, and `convertEntryToSplit` in `AccountingService`
- [x] Handle 409 `first_reward_unconfirmed` in `EntryFormComponent` with an alertdialog showing the server detail, keeping the planned request (and inline created counterparties) intact so confirm resends the identical body with `confirm_first_reward=true` and cancel discards it cleanly
- [x] Add unit tests for `http-errors`, `moze-reward`, `AccountingService`, and `EntryFormComponent` (including split with a new counterparty confirm and cancel flows)
