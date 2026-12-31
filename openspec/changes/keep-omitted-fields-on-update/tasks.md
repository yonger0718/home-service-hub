## 1. Service

- [x] 1.1 Extend `entry_write_service` (`KEEPABLE_FIELDS`, `SPLIT_MEMBER_KEEPABLE_FIELDS`, `TRANSFER_KEEPABLE_FIELDS`, `AMOUNT_GROUP_FIELDS`, `omitted_keepable`, `kept_fields_checked`, `with_kept_fields`, `update_entry`) to keep omitted optional fields and the all-or-nothing amount group under the `FOR UPDATE` lock
- [x] 1.2 Extend `transfer_service.update_transfer` to keep omitted `entry_time`, `posted_date`, `category_id`, `name`, `merchant`, `description`, `project_id`, `reward_rule_ids` and `tags` from the locked legs (`out_amount` required, `in_amount` unchanged)
- [x] 1.3 Extend `split_service` and `split_compare` for existing full members (with `id`) on `PUT /splits/{group_id}` and `PUT /entries/{id}/split` while preserving group-default inheritance for `entry_date`, `entry_time`, `posted_date` and `project_id`, and verifying kept values under locks (409 `retry`)
- [x] 1.4 Return HTTP 422 naming the offending field with guidance to send it (or `null`) whenever a kept value no longer fits the updated body, writing nothing
- [x] 1.5 Keep the mechanism at the HTTP boundary only so imports, schedule posting, card feed and in-code payloads remain unaffected

## 2. Tests

- [x] 2.1 Add `tests/integration/test_update_keeps_omitted_fields.py` covering entries, transfers, split members and conversions: omitted keeps, sent replaces, `null`/`[]` clears, amount group kept vs partial, kept-value 422s writing nothing, locked-row concurrency, and in-code payloads
- [x] 2.2 Update existing integration tests that relied on omitted `merchant` or `posted_date` clearing/resetting on `PUT`

## 3. Documents

- [x] 3.1 Update `services/accounting-service/README.md` and router docstrings
- [x] 3.2 Validate OpenSpec change `keep-omitted-fields-on-update --strict`
