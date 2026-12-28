## Why

`PUT /entries/{id}`, `PUT /transfers/{group_id}` and `PUT /splits/{group_id}` replace the whole record. A body that leaves out `reward_rule_ids` or `tags` gets their defaults, `[]`: the entry loses its reward rule links (and with them its accruals) and its tags, with no error. The app always sends both fields. A script or an assistant that edits an amount or a date and sends only what it thought of clears them by accident. For an existing split member the tags were replaced by the group's.

Owner ruling 2026-12-28: a field that was not sent keeps its stored value; only an explicit empty list clears. Scope: single entries, transfers and split members, for `reward_rule_ids` and `tags`.

## What Changes

- `PUT /entries/{id}`: `reward_rule_ids` and `tags` keep their stored value when the body does not send them. Sent, `[]` included, the value replaces the stored one as before.
- `PUT /transfers/{group_id}`: the same. The kept links are the out leg's; each leg keeps its own tags.
- `PUT /splits/{group_id}` and the converted entry of `PUT /entries/{id}/split`: an existing member sent in the full form (it has `id`) keeps both. Until now it lost its links and took the group's tags. A new member is unchanged: the group's tags, and the card's basic rule when it sends no `reward_rule_ids`. Keep-form members already kept what they did not send.
- Kept links that the update no longer fits (the entry or member moved to another account, so the rule is not that account's) answer 422 naming `reward_rule_ids` with a message that asks for the field. Nothing is written and no link is dropped for the caller. A kept link whose rule was disabled or expired since passes, as it does when a caller sends it back.
- The kept values are the ones the write replaces: read from the locked row (entries, transfers), or read before the locks and confirmed inside them (splits, the conversion; 409 `retry` when they moved). The rule check treats kept links as already attached on that same read, so a disabled or expired link another request removes meanwhile is never a 422.
- An update that does not send `reward_rule_ids` removes no link, so it is no longer refused with `moze_reward_booked` (#509). An explicit `[]` or another rule still is. The open change `guard-moze-reward-rule-swap` is aligned.
- The rule applies at the HTTP boundary (`model_fields_set` of the body). Payloads built in code (the reconciliation split action, schedules) keep their meaning.
- **Behaviour change for existing callers**: a caller that left the fields out in order to clear them must now send `[]`. The app is not affected: every update body it builds carries both fields.

## Not in this change

Every other optional field of the three bodies is still written as sent, its default when left out (name, merchant, description, category, project, time, posting date, invoice fields). A partial update (`PATCH`) or keeping more fields is a separate evaluation, not scheduled.

## Impact

- Spec: `accounting-ledger` (one added requirement); the delta of `guard-moze-reward-rule-swap` (one sentence, one scenario).
- Code: `app/services/entry_write_service.py` (`omitted_keepable`, `with_kept_fields`, `kept_rules_checked`, `update_entry`), `transfer_service.update_transfer`, `split_service` (`_full_member`, `_assert_kept`, `update_split`, `convert_to_split`), the four routes; README. No schema change, no migration, no frontend change.
