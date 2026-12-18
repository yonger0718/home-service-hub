## 1. Backend (#503)

- [x] 1.1 Add `resolve_default_rules` and `with_default_reward_rules` in `app/services/entry_write_service.py`
- [x] 1.2 Add `with_default_split_reward_rules` in `app/services/split_service.py` preserving `model_fields_set` on other member fields
- [x] 1.3 Apply the default at the HTTP boundary in `POST /entries`, `POST /splits`, `PUT /splits/{id}`, and `PUT /entries/{id}/split`
- [x] 1.4 Add integration tests covering default attachment, explicit `[]`, explicit non-basic rule, inactive/out-of-range/missing basic rule, eligible vs. non-eligible kinds, `PUT /entries/{id}`, split create/update/convert, and internal writers
- [x] 1.5 Document the default in `services/accounting-service/README.md`
- [x] 1.6 Review fix (one view per request): resolve every new member of a request with one statement; `confirm_default_rules` after the write takes the inferred rules under the engine's share lock and answers 409 `retry` when the answer moved; two active basic rules answer 409 `basic_rule_ambiguous`
- [x] 1.7 Tests for 1.6: one statement per split, drift on each of the four routes, explicit ids skip the check, ambiguity, inclusive date edges, the rule lock held until the commit
- [x] 1.8 Re-check fix: `default_rules_confirmed` wraps the four writes, so a rule change before `check_rules` answers 409 `retry` instead of a 422 on the omitted field; explicit invalid ids stay 422 (tests on each route)
- [x] 1.9 Second re-check fix: the retry is decided by the field that failed (`InferredRules.fields`, the paths the server filled in), not by resolving again: a rule disabled and enabled again stays a retry, and an explicit invalid id stays 422 when another member's default moved
