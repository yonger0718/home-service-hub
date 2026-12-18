## 1. Backend

- [x] 1.1 Add `unit_reward` (`NUMERIC(20, 4) NULL`) and `spend_rounding` (`rounding_mode NOT NULL DEFAULT 'keep'`) to `RewardRule` and Alembic migration `f4c2b9e8a1d3`
- [x] 1.2 Extend `reward_math.estimate` with `unit_reward` and `spend_rounding`, preserving bit-identical output for defaults
- [x] 1.3 Thread `unit_reward` and `spend_rounding` through `reward_engine`, `reward_oracle`, `reward_rule_service`, `ledger_service`, and request/response schemas
- [x] 1.4 Enforce validation in `reward_rule_service._check_payload` (`unit_reward` only on `per_unit` and `> 0`, non-`keep` `spend_rounding` only on `per_unit`)
- [x] 1.5 Add unit, rule API, and engine accrual/refund tests, and update `services/accounting-service/README.md`

## 2. Frontend

- [ ] 2.1 Add `unit_reward` and `spend_rounding` fields to the reward rule sheet for `per_unit` rules
- [ ] 2.2 Update the `per_unit` rule summary text to display `unit_reward` and `spend_rounding`
