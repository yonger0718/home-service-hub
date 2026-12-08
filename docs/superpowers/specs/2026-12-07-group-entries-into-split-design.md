# Reconciliation: group existing entries into a split (`group_entries`)

Status: design. Approach picked by the owner 2026-12-07 ("only in the reconciliation case"; approach B, "the engine hints, the owner confirms"; several combinations are all listed so the assistant can propose one).

## Why

One card charge is sometimes recorded as several separate entries: an expense plus a receivable for the part paid for someone else, or one entry per person. The statement prints the charge once. The matcher sums entries only when they are members of one `split` group (`_representations`, `_foreign_groups` in `app/services/statements/matching.py`), so separate entries end as one `line_unmatched` case for the line and one `entry_unmatched` case per entry.

There is no way to make a split out of entries that already exist:

- `POST /splits` accepts only new members.
- `PUT /entries/{id}/split` keeps one existing entry; the other members must be new, so the second entry has to be deleted and typed again.
- No reconciliation action builds a group. `split_entry` goes the other way (one entry into several).

What the code and the data say today:

- A second statement of a foreign-currency card produced 54 open cases. Four charges, each recorded as two entries, account for 12 of them (4 `line_unmatched`, 8 `entry_unmatched`).
- Production (read only, counts): 333 `split` groups. In every one the top-level members share one `entry_date`. 226 mix kinds (expense with receivable). 36 have a member with a foreign amount.
- Such a `line_unmatched` case has no candidates and no hint, so `backfill_entry` is offered on it and the policy, when enabled, may book a stand-in beside the owner's entries.
- The assistant (`hermes`, scopes `read, propose`) acts through `POST /reconciliation/cases/{id}/proposals`. A proposal may only name ids the case itself carries (`id_out_of_scope`).

## Goals

- The matcher points out, on an unmatched line, the sets of separate entries that together equal the line.
- One action on that case puts a pointed-out set into a new `split` group. The entries keep their ids and every other column.
- After the action the existing matcher handles the line: an exact claim, or the existing foreign-group `amount_delta` case for the FX difference.
- The assistant can propose the action with its `propose` scope; the owner applies it.
- The action can be reverted exactly.

## Non-goals / anti-goals

- The matcher never groups entries by itself, and the policy never applies the action. A group changes the ledger's structure; a person confirms it.
- No entry point outside a reconciliation case (no multi-select in the ledger list). The service function is written so a later route can call it.
- No change to how a group is matched, to what `adjust_amount` does (its revert now also restores the entry's `updated_at`, commit 08af42e6, so an earlier action's `after` snapshot matches again — except when the adjustment raised the `reward_posted` review flag, which its revert keeps on purpose; see Revert), or to `POST /splits` / `PUT /splits/{id}`.
- No adding of an entry to a group that already exists, and no merging of two groups.
- A proposal must not be able to name entries the case does not list. The scope rule is not loosened: it reads one more place where a case lists ids, the members a foreign-group `amount_delta` counts (`context.entry_ids`, for `adjust_amount` with that case's `group_id`, §3).
- No migration and no data pass.

## Approaches

1. **The owner picks the entries.** The action lists the unmatched entries of the statement; the owner ticks some. Smallest: the matcher is untouched. Rejected: the case carries no ids, so an assistant proposal fails `id_out_of_scope` unless the scope rule is loosened, and the owner searches a long list each time.
2. **The matcher hints, a person confirms** (picked). The matcher lists the sets that equal the line on the case; the action accepts only a listed set. One click for the owner, and the ids are in scope for the assistant.
3. **The matcher groups by itself.** Rejected: equal amounts are common (several entries of one amount on one day), and a wrong group silently changes the ledger and then claims a line.

## Design

### 1. The hint (matcher)

A pass in `match` after the line loop and before the unmatched-entry loop. After the line loop it sees the final set of claimed entries; before the unmatched loop, because that loop reads which entries the cases designate (`_designated_by_cases`): an entry whose near case this pass replaces is no longer designated and follows the ordinary next-period deferral rule.

Lines it looks at, when the line kind admits an expense (`"expense" in eligible_kinds(...)`) and is not `installment` (a split group can never claim an installment line):

- a line whose case is a plain `line_unmatched` (empty candidates, empty context);
- a line whose case is a near `amount_delta` (`_near_case`: one entry within the tolerance). An exact sum of several entries is stronger evidence than one approximate entry, so when a set exists the near case is replaced by the hinted case below. Without a set the near case stays as it is. Example: a charge of 40.00 recorded as 31.00 and 9.00 is today a near case on the 31.00 entry.

A line with any other case (a foreign `amount_delta` that pairs a split group, a drift or transfer case, `ambiguous`, a hinted `line_unmatched`) is left alone; a single-entry foreign `amount_delta` is left alone too unless an exact pair of its entry and one small same-day entry exists, in which case it is replaced by the hinted case ([group hint on a foreign amount difference](2026-12-08-group-hint-foreign-delta-design.md)).

Entries it may combine: unclaimed, `claimable`, not a carrier, not a stand-in (`stand_in`, `auto_pay`, `settlement_stand_in`), `_standalone` (no group, no parent, no installment instance), no schedule instance of any kind, no fee or discount child (below), no `transfer_group_id`, of a kind a split member may have (`EDITABLE_KINDS`: expense, income, receivable, payable; one constant shared with the service, so a bank withdrawal, whose gate admits `fee`, never lists a fee entry the action would refuse), of a class the line's gate admits, `_peer_ok`. An entry another line's case names as a near candidate is still eligible.

Two limits of what the matcher can see:

- A member with a fee or discount child is not listed. A group claims its members only; a non-zero child would stay as an `uncovered_child` case and a zero child would tie two readings into `ambiguous`. Such a charge is grouped by hand (`PUT /entries/{id}/split`) as today.
- Every entry a schedule instance lists in `posted_entry_ids` carries an instance in the matcher's view (the loader and the action's `schedule_rows` use the same test), so it is never listed, and one that becomes scheduled after the hint is refused as `candidate_changed`. The service's own `scheduled` reason remains for a row with `source = 'schedule'` that no instance lists; through the action that is the only way to reach it.

A set is 2 or 3 such entries that:

- are on the same account and have the same `entry_date`;
- lie within the window of the line: the smallest `_date_distance(line, member)` over the members (the rule `_score` and `_foreign_groups` use; members share `entry_date` but may differ in `posted_date`) is at most `exact_window_days` for a same-currency reading and `foreign_window_days` for a foreign reading;
- equal the line in one of two readings:
  - **foreign**: the line has a non-zero `foreign_amount`; every member has `original_currency` equal to the line's `foreign_currency` and a non-zero `original_amount`; the absolute sum of the original amounts equals the absolute `foreign_amount` (`_same`). The account-currency amounts may differ: that is the FX difference.
  - **same currency**: the members' flows sum to the line's flow (`conserved`). The line may have a foreign amount: a charge abroad recorded as account-currency entries that add up exactly is listed in this reading.

When a set satisfies both readings it is listed once, as `group_sum`.

A set is not listed when a proper subset of it is itself a listed set for the same line.

When at least one set exists the line's case becomes:

```
kind       line_unmatched
context    {"hint": "group_candidates"}            (+ "truncated": true, see below)
candidates [{"entry_ids": [a, b], "reason": "group_foreign" | "group_sum", "residual": "0.0600"}, ...]
```

- `entry_ids` ascending. `residual` = line flow minus the sum of the member flows, quantized like the other cases (zero for `group_sum`).
- Order: that smallest date distance, then size, then `entry_ids`.
- Supersets are dropped first; then at most 5 sets are listed. With more, the first 5 are listed and the context carries `"truncated": true`.
- One entry may appear in sets of several lines. The first group built removes it from the others at the next reconcile.
- On an account with co-branded siblings `_desired_cases` adds its `sibling_candidates` key to the context of every `line_unmatched`, this one included. The key is written again by every reconcile, so the case's identity stays stable.

The candidate item has no `entry_id` key. Every reader of `case.candidates` must be checked to treat such an item as naming no single entry (`_case_entry_ids`, `_designated_by_cases`, `_sibling_candidates`, the policy's candidate builders, the proposal scope helpers, the SPA).

Effect on existing actions of that case:

- `backfill_eligibility` already returns None for a case with a hint or candidates, so `backfill_entry` is no longer offered and the policy no longer backfills the line. This is intended: the listed entries probably record the charge already.
- `split_entry` must not be offered: its condition `_names_an_entry` is `bool(case.candidates)` and would turn true. The condition excludes the `group_candidates` hint.
- `create_entry`, `match` and `dismiss` stay as they are for the owner. A learned owner rule never applies `create_entry` (a `record` rule) to a hinted case: its question is still `bank_only`, but the listed entries probably record the line already (`owner_rule_service._eligible`).

### 2. The action

| Action | Params | Case kinds | Policy |
| --- | --- | --- | --- |
| `group_entries` | `entry_ids` (2 or 3 distinct ids) | `line_unmatched` with hint `group_candidates` | no |

- Registered in `KIND_ACTIONS["line_unmatched"]`, with a `CONDITIONS` entry on the hint. `actors` = owner only. Effect slot: its own fixed slot `group`.
- **Scope**: the set of `entry_ids` must equal the `entry_ids` of one listed candidate. Otherwise 422 `id_out_of_scope`. The proposal path checks this too: `proposal_service._validate` scopes only params whose name ends in `_id`, so the list needs its own check there, with the same code. A proposal of this action by a `propose`-only token is otherwise accepted like any other.
- **Validation under the locks** (`validate_before`): the set is recomputed against the locked rows and must still be a valid set for the line by every rule of section 1 — eligibility (`group_eligible`, which covers grouped, child, transfer, stand-in, children, gate and peer), not claimed (no active statement coverage on a member), and the reading (`group_reading`). Otherwise 409 `candidate_changed`, the status that code already has in `adjust_amount` and the README. Then the preflight of the service function, 422 `not_groupable: <reason>`, in this order: `grouped`, `child`, `transfer`, `children`, `scheduled` (as `split_entry` tests it), a kind outside `EDITABLE_KINDS`, `covered` (active statement coverage on a member), and `assert_entry_editable`. Through the action only `scheduled` (the `source = 'schedule'` row above) and `assert_entry_editable` (a MOZE-sourced member before cutover) can still be reached; the others, the kind included (the matcher lists only editable kinds, §1), are caught earlier as `candidate_changed` and are tested on the service function.
- `protected_reason` is not part of the preflight. It guards a rewrite of a member (`settled_original`: a receivable already repaid, the main case here). The action rewrites nothing, and a split with a protected member is a legal state that `PUT /splits/{id}` already handles with the keep form.
- A member may have a foreign amount, reward links, settlements or refunds: the action writes none of those rows. Neither the reward engine nor the settlement service reads `ledger_entry.group_id` (checked in review, AGENT-680); the builder re-checks before coding.
- A later `PUT /splits/{id}` on the new group follows the existing rules of any split (a protected member takes the keep form; 409 `group_scheduled` when a posted period lists a member).
- **Apply**: insert one `entry_group` row (`kind='split'`; `name` and `merchant` copied from the member with the lowest id; `description` null) and set `group_id` on the members. Nothing else is written by the action: no amount, date, category, child or reward row changes. The database does its usual bookkeeping for any ledger write: `updated_at` of the members moves, and with dirty tracking on the triggers add `coverage_dirty` rows for the members and the new group. Then the statement is reconciled in the same transaction, the way `move_account` does it (`_reconcile_keeping_case`). The action does not claim the line itself (`split_entry` does, through `_claim`; that path cannot produce the foreign outcome). The claim is therefore the matcher's own `auto` coverage, renewed by every reconcile while the group exists.
- **Outcome**, one of two, never anything else:
  - the line is claimed by the new group (same-currency reading): the case resolves;
  - the line gets the existing foreign-group `amount_delta` case (`group_id`, `entry_ids`, `residual`): the `line_unmatched` case is resolved by the action and the new case is open. The owner settles the difference with the existing `adjust_amount` (with `group_id`).
  In the first outcome the members' `entry_unmatched` cases go away. In the second they stay, as for any foreign group today (the members are designated by the `amount_delta`, so they are not deferred), until `adjust_amount` lets the group claim the line. A card statement's `balance_gap` case of the size of the residual is open beside them; it closes at the next reconcile after the `adjust_amount`, not at the `adjust_amount` itself (that action runs no reconcile).
  - With two identical lines that both list the set, the group claims the lowest-id line (lines are matched in id order); the other line's case is superseded by that reconcile, and a request built from it is refused `case_closed`.
  - A `group_foreign` set whose account amounts also sum to the line exactly (listed `group_foreign` because its nearest member is beyond the exact window but inside the foreign one) gets the foreign-group `amount_delta` with residual 0: the engine's behaviour for any such foreign group, not changed here.
- **Lock set**: the members (`lockset_for`); the new group is recorded in `touched_group_ids`, so it is in the `after` snapshot, as `split_entry` records its group.
- **One per event**: the slot `group` allows one applied `group_entries` per statement event until it is reverted; a second one is refused as `duplicate_effect`.
- **Revert** (`invert`): set `group_id` back to null on the members and delete the group row, then reconcile. Refused as `not_revertable` by the engine's existing rules (a later action on the same rows or the same group, such as an `adjust_amount` on the group, which is reverted first; a changed row). The entry snapshots include the ids of the coverage rows on the members, so the action records the coverage the reconcile wrote (`effect.coverage_ids`) and `invert` releases it before ungrouping, as `move_account` does. After a revert the hint comes back. One known limit: when a member has a reward that is already posted, `adjust_amount` flags the member `reward_posted` and reverting the adjustment keeps that flag, so the member no longer equals this action's `after` snapshot and reverting the grouping is refused 409 `snapshot_conflict` (nothing is written and the group stays). An e-invoice linked to the new group makes the revert `not_revertable` (the link's `group_id` cascades on the group's delete and no snapshot holds links).

The grouping itself (preflight, insert, link) lives in one service function that takes the member ids and returns the group id, without reading the case, so a ledger route can reuse it later.

### 3. API and documents

- No new route. `GET /reconciliation/cases/{id}` shows the hint, the candidates and `group_entries` in `actions_allowed`; the action runs through the existing action and proposal routes.
- The SPA must be able to show each listed member (id, date, title, amount, original amount and currency) without one request per entry. It reads `GET /reconciliation/inbox`, where `inbox_service._listed_candidates` skips a candidate without `entry_id` (and stays that way: `candidates` there means single entries for `match`). The inbox item gets a field of its own, `group`, the way the transfer answers have `transfer`: `{"candidates": [{"entry_ids", "members": [...], "reason", "residual"}], "truncated": bool}`, null without the hint.
- An inbox item with the hint stands alone: `group_key` and `rule_hint` are null, as for a part-of line, so one tap never records several such lines and the SPA offers no 以後都這樣 on it.
- The case detail (`GET /reconciliation/cases/{id}`) carries the stored candidates as they are (`entry_ids`, `reason`, `residual`); the assistant reads the entries through the entry routes its `read` scope already has.
- The foreign outcome (final-review ruling F1): the person always chooses which member absorbs the difference, never the engine (on a set with a receivable that choice changes what someone else is billed). The inbox item of a foreign-group `amount_delta` (`amount_differs`, `entry` null) lists the members the case counts (`context.entry_ids`) as its `candidates`, each in the candidate shape with the entry's `original_amount` / `original_currency`, `group_id` and the case's `residual`, and lists the case action `adjust_amount` in `actions` (not the one-tap `accept_bank_amount`, which needs a single entry). The members are read in the inbox's one entry query.
- Proposal scope: `adjust_amount` `{entry_id, line_id, group_id}` with the case's `group_id` may name any member in its `context.entry_ids`; any other id stays `id_out_of_scope`. The owner applies it.
- `group_entries` sorts `entry_ids` on parse, so `[b, a]` and `[a, b]` are one request (one idempotency key).
- `README.md` of the accounting service: the action table row, the `group_candidates` hint, the new 422 code `not_groupable`, and `candidate_changed` (409) listed for this action.
- The assistant's own skill file is outside this repository; the owner updates it after the deploy. The README is its reference.

### 4. SPA

Cases are answered in the notification centre's review flow (`components/notifications/recon-flow`), which reads the inbox API and posts parameterised case actions through `InboxService.caseAction` (as 照帳單改轉帳 and 配成轉帳 do). The statement view's case rows are read-only ("the action sheet is R3b") and the older inbox panel has no parameterised actions. The action is therefore built in the review flow only; the other two show the case as they show any `line_unmatched`.

The review-flow card, for a case with the hint (a sketch; the flow's own card layout applies):

```
YAMANEKO RAIL 09/08   JPY 6,000   US$38.40
  可併成拆帳
  車票 3,000 + 代墊車票 3,000 = JPY 6,000，差額 US$0.06
  [併入拆帳]
```

- The answer 併入拆帳 leads the card's answers.
- One listed set: one tap applies it; a line under the card names the set (the members and their sum). A set reads by its members' original amounts only when its `reason` is `group_foreign`; a `group_sum` set reads by the account amounts, whatever originals its members carry. A `group_foreign` set whose `residual` is not zero names it after the sum (「，差額 US$0.06」), in this line and in the pick rows.
- Several: the answer reads 併入拆帳… and opens the flow's pick sheet, one row per set, none pre-picked. When the sets do not all share one date, each row starts with its members' date (M/D), so two rows never read the same. With `truncated`, the sheet's sub-line says more combinations exist and are not shown.
- A pending proposal of the action reads 系統有提議：併入拆帳 with the proposed set named, and the existing 套用 / 退回.
- After a successful apply the flow re-reads as after any case action (the case is resolved, or replaced by the `amount_delta` question), with 復原 offered.
- A refusal shows the flow's inline error; `not_groupable` and `candidate_changed` get a Traditional Chinese text.
- The foreign group's difference (the `amount_delta` the foreign outcome leaves): the item offers 改金額…, which opens the pick sheet over the members (差額算在哪一筆？, sub-line 差額 US$0.06, rows 「日期 標題 金額 → 改成的金額」, none pre-picked) and posts `adjust_amount` with `{entry_id: <picked>, line_id, group_id}` through the case-action call; 復原 as for other answers. The item compares no single member (no headline, compare row or follower from the first one), and 對到… never lists the members (one member alone is never the line). The older inbox panel shows only its buttons on it and compares the line with the members' sum.

## Tests

- Matcher (unit): a pair and a triple in each reading; a foreign line with account-currency entries that sum exactly (listed as `group_sum`); a near case replaced when a set exists and kept when none does, and its entry no longer designated; an installment line and an entry with a schedule instance get nothing; members on different dates, on different accounts, outside the window, grouped, a child, with a child, a transfer leg, a stand-in of each kind, claimed by another line → no set; the window measured by the nearest member; a superset of a listed set is dropped; several sets are all listed in the stated order; more than 5 → 5 and `truncated`; a line with a single-entry foreign, drift, transfer, `ambiguous` or hinted `line_unmatched` case keeps it; a payment and a refund line get none; an entry named by another line's near case is still used.
- Action (integration): apply in the same-currency reading → group exists, line claimed, case resolved, members' `entry_unmatched` gone; apply in the foreign reading → one open `amount_delta` with the `group_id` and the members' `entry_unmatched` cases still open, and `adjust_amount` then settles all three; no column of a member other than `group_id` and `updated_at` changes; revert restores the rows exactly and the hint returns; an unlisted set → `id_out_of_scope`; each preflight reason; a member changed between the hint and the apply → `candidate_changed`; a second apply on the same event is refused by the slot (`duplicate_effect`); two lines sharing an entry: after the first apply a request built from the second line's old case is refused and one group exists; revert after `adjust_amount` is refused until that is reverted.
- Proposal: a `propose`-only token proposes a listed set (201) and an unlisted set (422 `id_out_of_scope`); the owner applies the proposal; a `propose`-only token cannot apply.
- Policy: with the policy and backfill enabled, a line with the hint is not backfilled and the action is never applied by the policy.
- Inbox API: the `group` field with members, null without the hint, `group_key` / `rule_hint` null with it; a batch `record` of two same-merchant lines of which one is hinted records only what the request names.
- SPA (Vitest): one set, several sets, `truncated`, a pending proposal, the two error texts.
- Final-review additions: matcher — an entry of a non-editable kind is never listed, the foreign reading's negatives (another currency, a zero or missing original, a zero line amount), a set beyond the exact window but inside the foreign one (`group_foreign`) and one beyond it (none); action — a member deleted or scheduled since the hint (`candidate_changed`), a member under the cutover lock, the shared-entry case pinned to `case_closed`, either id order is one request, the revert refused while an e-invoice is linked; rules — a `record` rule never books a hinted line; inbox — `truncated`, a proposed hinted item keeps `group`, the foreign-group item's members, residual and `adjust_amount`; proposal — a member with the group accepted, a non-member or a member without the group refused, the owner's apply and the next reconcile leave nothing open; SPA — the 改金額… pick and its posted body, 差額 on the set, dated rows, row 0 of several sets, the set label by `reason`, the panel and 對到… on the foreign group's item.

## Rollout

- No migration, no setting. Behind the existing reconciliation feature flag.
- The first reconcile of an open statement after the deploy rewrites the affected `line_unmatched` cases with the hint (a case's identity includes its candidates, so the old row is superseded and pending proposals on it with it).
- Check on production after the deploy (read only): the second statement of the foreign-currency card shows four hinted lines, one set each.

## Left to the builder

- The helper names of the matcher pass.
- The exact Traditional Chinese texts.
