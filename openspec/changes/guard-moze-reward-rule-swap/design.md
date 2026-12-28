## Context

- The engine skips a purchase and rule when a `reward` row with that `reward_source_entry_id` and `reward_rule_id` has no `reward_accrual` pointing at it (`reward_engine._has_moze_reward`), and counts such rows as cap use (`_external_used`). The check does not look at the row's `source`.
- Every route that rewrites an entry's rule links ends in `entry_write_service.write_rule_links`: the entry create and update, the link-only update, the split update and the conversion to a split, and both legs of a transfer.
- A unique partial index on `(reward_source_entry_id, reward_rule_id)` allows one reward row per purchase and rule. The migration that adds it skips the index when duplicates already exist, so a database without it is possible.
- Until this change a `reward` row without an accrual could not be deleted at all, and that refusal came before the cutover lock.

## Decisions

1. **Guard at the single write point.** `write_rule_links` compares the stored links with the wanted ones; for a removed rule with a MOZE-era row it raises 409 `moze_reward_booked: {"rewards": [{"entry_id", "rule_id"}, …]}` before any link is written. The guard uses the engine's own condition (any reward row of the purchase with a rule and no accrual), so the two cannot disagree. Only removed rules are named.
2. **Adding beside is allowed** and only warned about in the app: the engine prices the new rule, the MOZE row keeps the old one.
3. **Which rows can be deleted.** A `reward` row that is MOZE-sourced (`moze_id` set, or `source` one of the two MOZE sources), has a purchase and a rule, has no accrual, and has no active statement match on itself or on its group. Any other no-accrual reward row answers 409 `reward_not_deletable`. Rows inside a `reward_claim` group may be deleted; a group left empty is removed by the existing cascade.
4. **Two calls, the first one is the preview.** The unconfirmed delete takes the same locks as the delete, builds the delete report, and answers 409 `moze_reward_unconfirmed: <JSON>` instead of deleting. The preview therefore lists exactly the rows the confirmed call would remove at that moment. The cutover lock is checked before it.
5. **Per row, never by set.** The confirmed call deletes the row named in the URL and its children, nothing else. If the set of MOZE-era rows changed between the preview and the confirmation, rows the owner did not see are not touched.
6. **The link goes with the last row.** The purchase's link to the rule is removed only when no other MOZE-era row of the same purchase and rule remains; the preview says `unlink`, `linked` and `others_remaining`. With the unique index in place `others_remaining` is always 0; the general rule covers a database where the index was skipped.
7. **Locks.** The confirmed call adds, after the purchase row lock the reward delete already takes: the rule row (share) and the rule's window for the purchase date, then deletes, removes the link, and recomputes that window so the cap the row used is given back. A confirmed call that could not take the window (the purchase or rule vanished) answers 409 `retry`.
8. **Confirmation needs `admin`.** `moze_reward=true` is a confirming parameter like `cascade` and `drop_children`. The preview needs only the scope a delete needs.
9. **No table for the audit.** One log line with the reward id, purchase id, rule id, whether the link was removed and the caller's token label; no amounts, no names. The answer carries `unlinked`.
10. **The app never builds the figures of the confirmation itself.** The dialog shows the count and amounts of the preview; a preview that cannot be read, or does not hold together (count and rows disagree, another row first, a missing field), offers no 刪除. The preview call is sent only for a row the detail marks `moze_reward`, because the same call on any other row is a real delete.

## Cases

| Case | Answer |
|---|---|
| Update keeps the booked rule | saved |
| Update removes the booked rule (swap, clear, omitted list, account change, split or transfer leg) | 409 `moze_reward_booked`, nothing written |
| Update adds a rule beside the booked one | saved; the new rule is priced, the booked one stays skipped |
| Purchase with an engine-booked reward only | not affected |
| Delete of a MOZE-era row, no parameter | 409 `moze_reward_unconfirmed` with the preview |
| Delete of a MOZE-era row, `moze_reward=true`, `admin` | row and children deleted, link removed if last, window recomputed |
| Same, without `admin` | 403 |
| Same, before the cutover | 409 `locked_until_cutover` |
| No-accrual reward row that is manual, statement-booked, without purchase or rule, or statement-matched | 409 `reward_not_deletable` |
| Engine-booked reward row | deleted as before |
| Child of the row on another account | preview says `cascade`; the confirmation needs both parameters |

## Risks

- The delete cannot be undone. Mitigation: preview and confirmation, `admin` only, and a full database backup before the first use in production (operations, not code).
- A caller that relied on an omitted `reward_rule_ids` clearing the links of such a purchase is now refused. The assistant's notes get one line (shown to the owner before it is applied).
- One more read per rule-link write and two per entry detail.
