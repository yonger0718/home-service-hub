# Group hint on a foreign amount difference: design

Extends `docs/superpowers/specs/2026-12-07-group-entries-into-split-design.md` (the group-entries spec), §1 only.

## Why

A purchase abroad is recorded with its foreign amount. The card statement prints the same foreign amount and an account amount that differs by a few cents (the bank's rate against the rate the owner recorded). The matcher pairs the line with the entry as a foreign `amount_delta` case, and the owner normally answers with 改金額 (`adjust_amount`).

That answer is refused when the entry is a receivable that is already settled (`protected: settled_original`): the other person paid the amount they were told, so the entry must not change. The difference is the owner's own cost. The natural record is a second, small expense on the same day ("FX difference"), and the two entries together equal the line.

The group-entries feature can join the two, but its hint is never offered here. Group-entries spec §1 looks for sets on a plain `line_unmatched` and on a **near** `amount_delta`, and leaves a **foreign** `amount_delta` alone. `match` cannot be used either: it refuses rows that do not equal the line (`not_conserved`).

Example (invented): a receivable of JPY 5,000 booked at US$31.80 and settled; the statement prints JPY 5,000 as US$31.92. The owner books an expense of US$0.12 on the same day. Today the line stays an `amount_delta` of −0.12 with no way to close it.

## Goal

When a foreign `amount_delta` pairs a line with one entry, and one more entry on the same day makes the sum exact, offer the existing 併入拆帳 answer for that pair.

Non-goals:

- No change to the action, the inbox, the SPA, proposals or owner rules. The case this produces is the existing hinted `line_unmatched`; everything downstream already handles it.
- No help when the bank charged **less** than the recorded amount. The missing piece would be a positive row, which is not of a class a purchase line admits. That case keeps today's behaviour.
- No change to a foreign case that pairs a split group, to an `ambiguous` case, or to the near and plain cases.

Anti-goal: a hint that appears by coincidence on ordinary foreign purchases and hides 改金額. The three conditions below exist for this.

## Approaches

- **A (chosen): replace the case with the hint when an exact pair exists.** The foreign `amount_delta` becomes a `line_unmatched` hinted `group_candidates`, as the near case already does. One place in the matcher changes. Cost: while such a pair exists the line no longer offers 改金額; moving or deleting the small entry brings it back.
- **B: keep the `amount_delta` and add 併入拆帳 beside 改金額.** Both answers on one case. Touches the action registry, the inbox, the review flow and the proposal scope; about three times the work, and two kinds of case would carry sets. Not chosen: the owner picked A on 2026-12-08.

## Design

In `_add_group_hints` (`app/services/statements/matching.py`), one more kind of case qualifies, next to `plain` and `near`:

**foreign-single**: `case.kind == "amount_delta"`, `case.entry_id` is set, the candidates are exactly one `{"entry_id": …, "reason": "foreign"}`, and `context.fee_matches` is not true.

For such a case the **anchor** is the entry the case names. Sets are searched differently from the plain and near cases: only pairs `(anchor, extra)`, where

1. the anchor and the extra pass the existing eligibility (`_group_plain`, the line's gate, `_peer_ok`, unclaimed) and share account and `entry_date` (the existing rule of `group_reading`);
2. **the extra carries no original amount** (`original_currency is None`). The anchor's original amount already equals the line's foreign amount, so a second row with a foreign amount cannot be part of the same charge. *(Owner condition 1.)*
3. **`abs(extra.flow) <= GROUP_RESIDUAL_CAP * abs(anchor.flow)`**, with `GROUP_RESIDUAL_CAP = Decimal("0.05")`, the same 5 % `attach_fee` uses for a fee (`FEE_CAP`; the matcher keeps its own constant because it must not import the action layer). An FX difference is small; a larger row is something else. *(Owner condition 2.)*
4. **exactly one extra**: pairs only, never a triple. *(Owner condition 3.)*
5. `group_reading(line, (anchor, extra), rules) == "group_sum"`: the two flows sum to the line's flow exactly, within the exact window. The foreign reading cannot apply (the extra has no original amount), so the residual listed is always `0.0000`.

When one or more pairs exist, the case is replaced in place by `Case(line.id, None, "line_unmatched", candidates, {"hint": "group_candidates"})` with the same candidate shape, order (nearest member, size, ids), cap of 5 and `truncated` flag as today. When none exists the foreign case is left exactly as it is.

Consequences, all existing behaviour of the hinted case:

- The anchor is no longer designated by an `amount_delta`, so it shows as `entry_unmatched` beside the hinted line until the owner answers (as for a replaced near case). Near the period end the anchor and the extra are instead deferred to the next period, and the card's balance difference grows by the whole line until they are grouped — also as for a replaced near case.
- A learned `dismiss` owner rule for the merchant can apply to the hinted line (its question is the bank-only one); on the foreign `amount_delta` only `accept_bank_amount` rules applied. No rule code changes, but the effect on such a line does. A `record` rule never applies to a hinted line.
- A dismissal is remembered per case kind. A foreign `amount_delta` the owner dismissed earlier does not hide the hint, so such a line comes back as a hint once an exact extra exists.
- 併入拆帳 on the pair writes the group; the next reconcile claims the line with the group in the same-currency reading (sum exact), and the line, both entries and the balance close. Nothing is written to the receivable.
- The action's own checks are unchanged. A settled entry is not refused by `group_entries` (it writes only `group_id`).
- `fee_matches` true is excluded because that case is the bank's foreign-transaction fee, which policy answers with `attach_fee`; replacing it would stop that.

My calls (not discussed with the owner): the `fee_matches` exclusion; the constant's name and its home in the matcher; reading "no original amount" as `original_currency is None`.

## Risk that remains

A same-day entry in the account currency, with no original amount, that equals the difference to the cent, is within 5 % of the anchor and matches no line of its own, pairs by coincidence. The hint only lists; nothing is grouped until the owner applies it, and the action is revertible. The cost is that 改金額 is not offered on that line until the small entry is moved.

## Tests

Matcher (unit, `tests/unit/test_statement_matching.py`):

- a foreign single case with an exact same-day extra → hinted `line_unmatched`, one set `[anchor, extra]`, reason `group_sum`, residual `0.0000`; the anchor is no longer designated;
- no extra → the foreign `amount_delta` is unchanged (same candidates and context);
- each condition's negative leaves the case unchanged: the extra has an original amount; the extra is above 5 % of the anchor; the sum is off by one cent; the extra is on another day; the extra is already claimed by its own line; `fee_matches` is true; the bank charged less (the needed row would be positive);
- two extras that only fit as a triple → unchanged; two extras that each fit as a pair → two sets, in order;
- a foreign case that pairs a group, and an `ambiguous` foreign case → unchanged.

Integration (`tests/integration/test_reconciliation_actions_structural.py`): the anchor is a settled receivable; the hinted case offers `group_entries`; apply → line claimed, no open case on the line or the two entries, the receivable's amount and its settlement untouched; revert → the hint is back.

Docs: group-entries spec §1 gets one sentence pointing here (the "any other case is left alone" list no longer includes the single-entry foreign case when a pair exists); the README's hint paragraph gets the same.

## Rollout

Backend only; no migration, no SPA release. After the deploy the hint appears at the next reconcile of a statement, including on lines whose foreign difference was dismissed before (above).
