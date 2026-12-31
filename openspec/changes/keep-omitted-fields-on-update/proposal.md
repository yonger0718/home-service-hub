## Why

`PUT /entries/{id}`, `PUT /transfers/{group_id}`, `PUT /splits/{group_id}` and `PUT /entries/{id}/split` previously kept only omitted `reward_rule_ids` and `tags`; every other omitted optional field was overwritten with its schema default (`None` or `entry_date`), and omitting `amount` failed with 422. Callers such as scripts or assistants that edit one attribute and omit unchanged optional fields silently cleared stored metadata (`name`, `merchant`, `description`, `category_id`, `project_id`, `counterparty_id`, `entry_time`, `posted_date`, `invoice_number`, `invoice_random`).

Owner decision (#588): extend the existing `omitted_keepable` mechanism so omitted optional fields on `PUT` keep their stored values; explicit `null` (and `[]` for lists) clears them.

## What Changes

- `PUT /entries/{id}`: omitted `name`, `merchant`, `description`, `category_id`, `project_id`, `counterparty_id`, `entry_time`, `posted_date`, `invoice_number`, `invoice_random` (in addition to `reward_rule_ids` and `tags`) keep their stored value. Sent values replace; `null` (`[]` for lists) clears.
- Amount group (`amount`, `original_amount`, `original_currency`, `fx_rate`) on `PUT /entries/{id}` and existing split members: when none of the four is sent, all four keep their stored values (amount in account currency and FX triple, re-signed if `kind` changes). When any one is sent, all four are taken from the body and validated as today.
- `PUT /transfers/{group_id}`: omitted `entry_time`, `posted_date`, `category_id`, `name`, `merchant`, `description`, `project_id` (in addition to `reward_rule_ids` and `tags`) keep their stored value. `out_amount` stays required; `in_amount` is not keepable.
- `PUT /splits/{group_id}` and `PUT /entries/{id}/split` (existing full members with `id`): keep omitted `name`, `merchant`, `description`, `category_id`, `counterparty_id`, `invoice_number`, `invoice_random`, `reward_rule_ids`, `tags`, and the amount group. `entry_date`, `entry_time`, `posted_date` and `project_id` continue to default to the group when omitted.
- Kept values are read under `FOR UPDATE` (entries, transfers) or verified under locks with 409 `retry` (splits, conversions). A kept value that no longer fits the new body answers 422 naming that field with guidance to send it (or `null`), writing nothing.
- HTTP routes only: payloads built in Python (imports, schedule posting, card feed, reconciliation actions) keep their default semantics.

## Not in this change

- New split members (no `id`), `POST` routes, and split group fields (`SplitIn.name`, `merchant`, `description`, etc.).
- Fee and discount children (`fee`, `discount`, `out_fee`, `out_discount`, `in_fee`, `in_discount`; governed by 409 `children_unconfirmed`, #396).
- Frontend changes (the app always sends every field explicitly, `null` to clear).

## Impact

- Spec: `accounting-ledger` (added requirements extending omitted-field retention on `PUT`).
- Code: `services/accounting-service/app/services/entry_write_service.py`, `transfer_service.py`, `split_service.py`, `split_compare.py`, routers and README. No schema change, no migration, no frontend change.
