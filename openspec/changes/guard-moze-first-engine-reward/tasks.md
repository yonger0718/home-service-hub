## 1. Accounting service

- [x] Extend `reward_engine.financial_key` with `kind` and `refunds_entry_id`
- [x] Skip `sync_entry` in `reward_engine.after_write` on updates when `financial_key` is unchanged, keeping `_settle_flag(changed=False)` and `move_reward_projects`
- [x] Confirm only `project_id` is synced from a purchase to its engine reward rows (`reward_posting.py` and `move_reward_projects`)
- [x] Guard first engine accrual on MOZE-era purchases (and refunds whose purchase has no accrual for the rule) in `reward_engine`: collect all candidates across multi-entry writes (`PUT /splits/{id}`, `PUT /entries/{id}/split`, `PUT /transfers/{group_id}`) before raising, evaluate in ONE trial savepoint in real shared-cap allocation order (pruning per-source zero allocations and zero-effect windows so no 0-amount accrual is created), and raise 409 `first_reward_unconfirmed` with JSON `new_items`, separate existing-row `adjustments` (identity and before/after), and net `total` unless `confirm_first_reward=True`
- [x] Add admin-scoped `?confirm_first_reward=true` to `PUT /entries/{id}`, `PUT /transfers/{group_id}`, `PUT /splits/{id}`, `PUT /entries/{id}/split`, and `PUT /entries/{id}/reward-rules`
- [x] Add integration tests for Part A, Part B, multi-member splits, shared-cap single trial, per-rule group rounding, convert-to-split, and transfers (`test_moze_first_reward_585.py`) and update `test_moze_reward_rule_swap.py`

## 2. Frontend

- [x] Add `first_reward_unconfirmed` message to `http-errors.ts` and parser/prompt helper to `moze-reward.ts`
- [x] Add optional `confirmFirstReward` flag to `updateEntry`, `updateEntryRewardRules`, `updateTransfer`, `updateSplit`, and `convertEntryToSplit` in `AccountingService`
- [x] Handle 409 `first_reward_unconfirmed` in `EntryFormComponent` with an alertdialog showing 「新增回饋」, 「既有回饋調整」, and 「淨變動」 separately, keeping the planned request (and inline created counterparties) intact so confirm resends the identical body with `confirm_first_reward=true` and cancel discards it cleanly
- [x] Add unit tests for `http-errors`, `moze-reward`, `AccountingService`, and `EntryFormComponent` (including split with a new counterparty confirm and cancel flows)

## 3. Round 3 row equality and refund pruning

- [x] Build each new preview item from its actual surviving trial source row and recreate only those rows on confirm
- [x] List each changed existing accrual separately with identity, window, and before/after; compute the net without attributing deltas to new rows
- [x] Prune zero allocations per source row, including refunds; every iteration exits or strictly shrinks the active set and reruns allocation
- [x] Add a shared integration assertion comparing new rows, changed existing rows, both window boundaries, and net item by item
- [x] Apply that assertion to keep-cap displacement (8 → 4, new 1 and 5), floor aggregation (0.5 / 0.5), zero and nonzero refunds (separate source items), split, shared cap, transfer, and convert-to-split fixtures
- [x] Update frontend preview parser, labels and specs for JSON new items, adjustments, and net; preserve identical planned resends
- [x] Run the specified frontend specs: 17 spec files / 406 tests passed; temporarily narrow compiler inputs to the requested specs to avoid reading the forbidden environment file, then restore the original config
- [ ] Browser screenshot validation: not performed in this session
- [ ] Operator: run Python integration tests (not run in this worktree session; requires the operator's database)


## 4. Round 4 stable item identity

- [x] Capture adjustment identity and amount baselines before batch writes; keep post-write candidate pruning
- [x] Include ordinary new member accruals once at their final settled amount, identified by zero-based submitted position with date/name and no database ids
- [x] Use a request-local refund role for refund-creation previews
- [x] Require the preview token on all five HTTP confirmation routes; bind submitted inputs and stable final rows without request-created ids
- [x] Compare ordinary new rows item by item; cover same-day and cross-day conversion, reversed member order, real existing-row displacement, missing/stale tokens and changed requests
- [x] Show Traditional Chinese member position/date/name labels and replay the preview token with the identical request
- [x] Run the specified frontend specs: 17 spec files / 407 tests passed; temporarily narrow compiler inputs to the requested specs, then restore the original config
- [ ] Strict OpenSpec validation unavailable offline: the requested package is not cached (ENOTCACHED); local checks passed for all requirement texts under 500 characters and at least one scenario each
- [ ] Operator: run Python integration tests (not run here)
- [ ] Browser screenshot validation: not performed in this session


## 5. Merge and independent confirmations

- [x] Resolve all six merge conflicts preserving member deletion checks, both dialogs and both style rules
- [x] Rename the reward query and preview field to `first_reward_token`, independent of member `confirm_token`
- [x] Document members-first ordering, rollback on either 409, query-independent digests and sending both tokens
- [x] Add the split integration test comparing every table after each refusal and accruals item by item after success
- [x] Add frontend replay coverage in both confirmation orders and cancellation at the second step
- [x] Run the specified frontend command: 18 spec files / 520 tests passed; temporarily narrow compiler inputs to avoid the forbidden environment file, then restore the original config
- [x] Check 14 reward requirements / 24 scenarios: every requirement under 500 characters with a scenario
- [ ] Operator: run Python integration tests; syntax parsed here, no Python tests executed
- [ ] Browser screenshot validation: not performed in this session
