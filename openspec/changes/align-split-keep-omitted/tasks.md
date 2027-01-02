## 1. Specification
- [x] Write proposal and accounting-ledger delta for #652 part 2 rules 1-5.
- [x] Validate with `openspec validate align-split-keep-omitted --strict`.

## 2. Backend
- [x] Expand `SPLIT_MEMBER_KEEPABLE_FIELDS` to `KEEPABLE_FIELDS | {"entry_date"}` and update `omitted_keepable` docstring.
- [x] Keep omitted `entry_date`, `entry_time`, `posted_date` and `project_id` on existing full members and convert anchors; reject explicit `entry_date: null` on existing members at the HTTP boundary; keep group defaults for new members and Python callers (`keep_omitted=False`).
- [x] Keep omitted group `name`, `merchant` and `description` on `PUT /splits/{group_id}` via `model_fields_set` when `keep_omitted=True`; clear on explicit `null`.
- [x] Update docstrings in `split_service.py`, `entry_write_service.py`, `routers/splits.py`, `routers/entries.py`, `schemas/writes.py` and `README.md`.

## 3. Tests
- [x] Add `services/accounting-service/tests/integration/test_split_keep_omitted_652.py` with invented fixtures covering all rules and DB read-back assertions.
- [x] Update existing split omitted-field / dissolve tests whose assertions reflected the superseded group-inheritance behaviour.
- [x] Add before/after `all_rows(client)` snapshot assertions on token-fetching preview PUTs in `test_split_member_confirmation.py`.
- [ ] Operator: run backend integration tests against the reachable test database (not run in this session).
