## Context

- The engine skips a purchase and rule when a `reward` row with that `reward_source_entry_id` and `reward_rule_id` has no `reward_accrual` pointing at it (`reward_engine._has_moze_reward`), and counts such rows as cap use (`_external_used`). The check does not look at the row's `source`.
- Every route that rewrites an entry's rule links ends in `entry_write_service.write_rule_links`: the entry create and update, the link-only update, the split update and the conversion to a split, and both legs of a transfer.
- A unique partial index on `(reward_source_entry_id, reward_rule_id)` allows one reward row per purchase and rule. The migration that adds it skips the index when duplicates already exist, so a database without it is possible.
- Until this change a `reward` row without an accrual could not be deleted at all, and that refusal came before the cutover lock.

## Decisions

1. **Guard at the single write point.** `write_rule_links` compares the stored links with the wanted ones; for a removed rule with a MOZE-era row it raises 409 `moze_reward_booked: {"rewards": [{"entry_id", "rule_id"}, …]}` before any link is written. The guard uses the engine's own condition (any reward row of the purchase with a rule and no accrual), so the two cannot disagree. Only removed rules are named.
2. **Adding beside is allowed** and only warned about in the app: the engine prices the new rule, the MOZE row keeps the old one.
3. **Which rows can be deleted.** A `reward` row that is MOZE-sourced (`moze_id` set, or `source` one of the two MOZE sources), has a purchase and a rule, has no accrual, and has no active statement match on itself or on its group. Any other no-accrual reward row answers 409 `reward_not_deletable`. Rows inside a `reward_claim` group may be deleted; a group left empty is removed by the existing cascade.
4. **A preview that cannot delete, then a confirmation.** `GET /entries/{id}/moze-reward-delete-preview` answers what the confirmed delete would remove. It only reads: plain SELECTs, no row lock, nothing written, `read` scope. A lock would be released with the answer, long before the owner confirms, so it would not make the preview truer; the confirmed call repeats every check under its own locks. For a row that is not a deletable MOZE-era reward it answers a coded 409 and nothing else, also where a plain delete would delete the row (an engine reward row, an ordinary entry: `not_moze_reward`). The app reads only this route before the owner confirms. Reading without a lock, the route can see another request's commit between two of its reads: it answers 404 when the row was deleted meanwhile and 409 `retry` when the purchase or the rule went away meanwhile, never an empty preview.
   The unconfirmed `DELETE /entries/{id}` on such a row still answers 409 `moze_reward_unconfirmed: <JSON>` with the same body, for callers that send a delete without knowing. That call holds the schedule, group and target row locks of a delete while it builds the body and writes nothing; it does not take the purchase row or the rule's window. Only the confirmed call takes those. Either preview is a snapshot: it can be stale by the time the owner confirms, which decision 5 makes harmless. The cutover lock is checked before both.
5. **Per row, never by set, and never with another row.** The confirmed call deletes the row named in the URL and its children, nothing else. If the set of MOZE-era rows changed between the preview and the confirmation, rows the owner did not see are not touched. `DELETE /entries/{id}` also takes the other top-level rows of the entry's `transfer_group_id` and every child of a target, and the reward checks look at the row in the URL only. Nothing writes a reward row into a transfer or under a parent, but no constraint forbids it and the backup import pairs the two records of a MOZE transfer without looking at their kind. So, under the target locks and before anything is written, a delete answers 409 `reward_not_alone` naming the other rows when (a) the row asked for is a reward row without an accrual and another top-level row would go with it, or (b) any other row of the delete, a transfer leg or a child, is a reward row, with or without an accrual (an engine reward row deleted that way would keep a `posted` accrual without a ledger row). The refusal comes before the first write statement: for an engine reward row in the URL the purchase and the accrual window are only locked beforehand, and the purchase's `reward_posted` flag is cleared with the forfeit, once the delete goes ahead. The unconfirmed delete refuses the same way, and so does the preview route for the rows it has a preview for (a reward row without an accrual in the URL; every other row gets `not_moze_reward` from it, whatever its delete would answer), instead of showing a preview that leaves a row out. The split routes already refuse groups that hold reward rows.
6. **The link goes with the last row.** The purchase's link to the rule is removed only when no other MOZE-era row of the same purchase and rule remains; the preview says `unlink`, `linked` and `others_remaining`. With the unique index in place `others_remaining` is always 0; the general rule covers a database where the index was skipped.
7. **Locks.** The confirmed call takes, at the point where the delete of an engine reward row takes its purchase and window (after the group locks, before the target rows): the purchase row `FOR UPDATE`, the rule row shared, and the rule's window for the purchase date. Then it deletes, removes the link, and recomputes that window so the cap the row used is given back. A confirmed call that could not take the window (the purchase or rule vanished) answers 409 `retry`.
8. **Confirmation needs `admin`.** `moze_reward=true` is a confirming parameter like `cascade` and `drop_children`. The preview route needs `read`; the unconfirmed delete needs the scope of a delete (`write`).
9. **No table for the audit.** One log line with the reward id, purchase id, rule id, whether the link was removed and the caller's token label; no amounts, no names. The answer carries `unlinked`.
10. **The app never builds the figures of the confirmation itself, and never asks with a delete.** The dialog shows the count and amounts of the preview route's answer. An answer that cannot be read or does not hold together offers no 刪除: every field typed, `count` equal to the rows, the first row the entry on the page as `entry` and `reward`, only `child` rows after it, amounts of at most four decimals so that every row enters the total. The only `DELETE` the dialog sends carries `moze_reward=true`. `moze_reward` in the entry detail decides which dialog opens; a detail that is stale or wrong about it costs nothing, because the preview route cannot delete.
11. **The form mirrors the API's removed set.** The rules area warns only about a booked rule that the stored entry is linked to and the draft no longer carries. A purchase linked to another rule than the one MOZE booked under (possible after the link was removed some other way) opens without a warning, and ticking the booked rule again shows no reminder: the engine keeps skipping it.

## Cases

| Case | Answer |
|---|---|
| Update keeps the booked rule | saved |
| Update removes the booked rule (swap, clear, omitted list, account change, split or transfer leg) | 409 `moze_reward_booked`, nothing written |
| Update adds a rule beside the booked one | saved; the new rule is priced, the booked one stays skipped |
| Purchase with an engine-booked reward only | not affected |
| `GET …/moze-reward-delete-preview` on a deletable MOZE-era row | 200 with the preview; nothing written |
| Same route on an engine reward row or an entry that is no reward | 409 `not_moze_reward`; the row stays |
| Delete of a MOZE-era row, no parameter | 409 `moze_reward_unconfirmed` with the same preview |
| A delete whose rows hold a reward row besides the one in the URL, or a no-accrual reward row with a transfer leg | 409 `reward_not_alone`, no write statement issued (both deletes; the preview route when its row is a no-accrual reward row, else `not_moze_reward`) |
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
