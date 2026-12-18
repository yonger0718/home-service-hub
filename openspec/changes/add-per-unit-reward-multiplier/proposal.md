## Why

`per_unit` reward rules previously computed `apply_rounding(|amount| / unit_spend, txn_rounding)`, hard-coding 1 reward unit per `unit_spend` of spend. A card that awards multiple points per whole currency unit on rounded spend (for example, 3 points per 1 currency unit on spend rounded half-up to a whole unit) cannot be represented without rounding drift: `unit_spend = 0.3333` floors `209.72 / 0.3333` to 629 instead of `round(209.72) × 3 = 630` (issue #310).

## What Changes

- Schema & migration: add nullable `unit_reward NUMERIC(20, 4)` (`NULL` means 1) and `NOT NULL spend_rounding` (reusing the existing `rounding_mode` enum, server default `'keep'`) to `reward_rule`.
- Math & engine: `reward_math.estimate` rounds `units = |amount| / unit_spend` to a whole number when `spend_rounding != 'keep'`, multiplies by `unit_reward` (or 1), and applies `txn_rounding` last (negating the magnitude for refunds). Defaults (`unit_reward = None`, `spend_rounding = 'keep'`) preserve bit-identical results.
- API & validation: `RewardRuleIn` / `RewardRuleOut` and rule serialization carry both fields; `reward_rule_service` rejects `unit_reward` (`<= 0` or on non-`per_unit` rules) and non-`keep` `spend_rounding` on non-`per_unit` rules with HTTP 422.
- Frontend (follow-up): rule sheet inputs for `unit_reward` and `spend_rounding`, and updated `per_unit` rule summary text.

## Impact

- API: `reward_rule` model & Alembic migration `f4c2b9e8a1d3`, `reward_math`, `reward_engine`, `reward_rule_service`, `ledger_service`, `schemas/ledger.py`, `schemas/writes.py`, `scripts/reward_oracle.py`.
- SPA (later task): rule sheet fields and rule summary text.
- OpenSpec: `accounting-ledger`.
