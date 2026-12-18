## 1. Backend (#503)

- [x] 1.1 Add `default_rule_ids` and `with_default_reward_rules` in `app/services/entry_write_service.py`
- [x] 1.2 Add `with_default_split_reward_rules` in `app/services/split_service.py` preserving `model_fields_set` on other member fields
- [x] 1.3 Apply the default at the HTTP boundary in `POST /entries`, `POST /splits`, `PUT /splits/{id}`, and `PUT /entries/{id}/split`
- [x] 1.4 Add integration tests covering default attachment, explicit `[]`, explicit non-basic rule, inactive/out-of-range/missing basic rule, eligible vs. non-eligible kinds, `PUT /entries/{id}`, split create/update/convert, and internal writers
- [x] 1.5 Document the default in `services/accounting-service/README.md`
