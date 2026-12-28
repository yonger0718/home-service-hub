## 1. Rulings

- [x] Owner approval of the six decisions, 2026-12-27, and the added requirement: list count and amount before a reward is deleted, delete only after a confirmation

## 2. Accounting service

- [x] `reward_engine`: `moze_rewards`, `is_moze_reward`, `prepare_moze_reward_delete` (purchase row, rule share lock, window lock); the skip and the cap use share one no-accrual condition
- [x] `write_rule_links`: 409 `moze_reward_booked` for a removed rule with a MOZE-era row, before any link write
- [x] `delete_entry_result`: eligibility, preview (409 `moze_reward_unconfirmed`), confirmed delete, link removal with the last row, window recompute; cutover lock first; `reward_not_deletable` for the rest
- [x] `DELETE /entries/{id}?moze_reward=true` as a confirming parameter (`admin`), one log line with ids and label, `unlinked` in the answer
- [x] `GET /entries/{id}/moze-reward-delete-preview` (`read`, plain reads, no lock, never deletes; coded 409 for every other row)
- [x] `reward_not_alone`: no reward row goes with another row's delete, a no-accrual reward row goes only alone with its children; both directions, the engine reward rider included
- [x] No write statement before a `reward_not_alone` refusal (an engine row's purchase flag is cleared with the forfeit, not while the locks are taken); the preview route answers 404 / 409 `retry` when the row, its purchase or its rule goes while it reads
- [x] Entry detail: `moze_rewards`, `moze_reward`
- [x] Integration tests for the two items above: nothing written (ledger rows, rule links, groups, accruals, statement matches compared before and after)
- [x] Integration tests: every row of the case table; all five write routes; preview body; scopes; stale preview deletes only the row in the URL; cap given back; group member and emptied group; statement match; posting date of a reward booked for a new rule on an old purchase
- [x] README API section
- [x] No migration; single head unchanged

## 3. Frontend

- [x] `EntryDetail.moze_rewards?`, `moze_reward?`; `previewMozeRewardDelete`, `deleteMozeReward`
- [x] `moze-reward.ts`: strict parsers for both refusals, exact decimal totals per reward account, the owner's lines
- [x] Entry form: refusal line with count and total, blocked line once the booked rule is unticked, reminder line for a rule added beside
- [x] Reward row page: preview dialog (loading, ready, failed with 重試) reading the preview route, 刪除 only when the preview was read, confirmation with `moze_reward=true` and `cascade=true` when the preview asks; no delete is sent to ask
- [x] Form lines follow the API's removed set (a booked rule the stored entry is not linked to holds nothing)
- [x] Preview parser: first row `entry` and `reward`, later rows `child`, at most four decimals, no partial total
- [x] Unit tests for the parsers, the lines, the service calls, the dialog states and the form lines
- [x] Rendered check at 390 and 1440, light and dark, with invented data

## 4. After merge (operations, not in this change)

- [ ] Full `accounting_db` backup before the first confirmed delete in production
- [ ] One line in the assistant's notes about `moze_reward_booked`, after the owner approves the text
