## Why

`EntryIn.reward_rule_ids` defaults to `[]`, so an entry created over HTTP without the field gets no reward rule. Only the web form preselects a card's basic rule (`is_basic`). API callers that omit `reward_rule_ids` leave purchases without any rule, so no accrual is recorded and the reward account silently falls behind. Issue #503.

## What Changes

- Backend: add `entry_write_service.resolve_default_rules` / `with_default_reward_rules` / `confirm_default_rules` and `split_service.with_default_split_reward_rules`, invoked at the HTTP boundary (`POST /entries`, `POST /splits`, `PUT /splits/{id}`, `PUT /entries/{id}/split`).
- When a new `expense` or `receivable` entry omits `reward_rule_ids` (checked via Pydantic `model_fields_set`), attach the account's active basic reward rule (`is_basic`, `is_enabled`, `starts_on <= entry_date <= ends_on` with null bounds open) if one exists; explicit `[]`, edits of existing entries, other kinds, and internal writers (schedules, reconciliation actions, imports) stay unchanged.

## Impact

- Backend: `app/services/entry_write_service.py`, `app/services/split_service.py`, `app/routers/entries.py`, `app/routers/splits.py`, integration tests, `services/accounting-service/README.md`. No database migration or schema response change.
- OpenSpec: `accounting-ledger` (`Default basic reward rule on a new entry`).
