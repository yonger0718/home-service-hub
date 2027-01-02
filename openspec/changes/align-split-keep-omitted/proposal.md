# Change: Align split updates to keep omitted fields

## Why

Since #588, `PUT /entries/{id}` and `PUT /transfers/{group_id}` keep every omitted optional field on HTTP updates while explicit `null` (and `[]` for lists) clears. Split updates only partly followed this rule: omitting `entry_date`, `entry_time`, `posted_date` or `project_id` on an existing full member overwrote the member's stored values with the group's values, and omitting group `name`, `merchant` or `description` on `PUT /splits/{group_id}` silently cleared them.

Owner decision (#652 part 2): align split updates so existing full members keep omitted `entry_date`, `entry_time`, `posted_date` and `project_id`, group-level defaults apply only to new members, and `PUT /splits/{group_id}` keeps omitted group `name`, `merchant` and `description`.

## What Changes

- Expand `SPLIT_MEMBER_KEEPABLE_FIELDS` to `KEEPABLE_FIELDS | {"entry_date"}` so existing full members (with `id`) on `PUT /splits/{group_id}` and the anchor on `PUT /entries/{id}/split` always keep omitted `entry_date`, `entry_time`, `posted_date` and `project_id` regardless of group-level values.
- Keep group-level `entry_date`, `entry_time`, `posted_date` and `project_id` as defaults only for new members (without `id`), preserving `posted_date` defaulting to a new member's own `entry_date`.
- On `PUT /splits/{group_id}` (HTTP boundary only, via `model_fields_set`), keep stored group `name`, `merchant` and `description` when omitted, clear on explicit `null`, and replace on a sent value.
- Leave keep members (`keep: true`), `children_unconfirmed`, `members_unconfirmed` + `confirm_token`, `first_reward_unconfirmed`, scopes, `POST /splits`, direct Python callers (`keep_omitted=False`), and the SPA unchanged.
- Add integration tests covering all rules (including the owner's partial-update case) and add before/after all-table snapshot checks to the preview calls in `test_split_member_confirmation.py`.

## Impact

- Spec: `accounting-ledger` (added requirements aligning split omitted-field retention on `PUT`).
- Code: `services/accounting-service/app/services/entry_write_service.py`, `split_service.py`, routers `splits.py` and `entries.py`, `README.md`, and integration tests. No schema change, no migration, no frontend change.
