# Group hint on a foreign amount difference: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A foreign `amount_delta` that pairs a line with one entry becomes the existing hinted `line_unmatched` when one same-day account-currency entry makes the sum exact.

**Architecture:** One more qualifying case in `_add_group_hints` (`app/services/statements/matching.py`), with its own pair search (anchor + one extra). Nothing downstream changes: the case produced is the existing `group_candidates` hint.

**Tech Stack:** Python 3.13, pytest. No migration, no SPA change.

**Spec:** `docs/superpowers/specs/2026-12-08-group-hint-foreign-delta-design.md` (extends `docs/superpowers/specs/2026-12-07-group-entries-into-split-design.md` §1).

## Global Constraints

- Public repository: every example in code, tests, docs and commit messages is invented (no real merchant, person, date, amount or id).
- Run from `services/accounting-service`: `PYTHONPATH=../shared-python-lib <venv>/bin/python -m pytest -p no:cacheprovider <paths> -q`. One shared PostgreSQL test database: never two pytest processes at once, never in the background.
- No change to `reconciliation_actions/`, `inbox_service`, `proposal_service`, `owner_rule_service`, schemas or `frontend/`.
- `GROUP_RESIDUAL_CAP = Decimal("0.05")` lives in `matching.py`; the matcher does not import the action layer.
- The candidate shape, order, cap of 5 and `truncated` flag are the existing ones; reason is always `group_sum`, residual `"0.0000"`.
- Never bare `git stash` (shared stash). Commit messages end with the session's Co-Authored-By trailer.

## Review Focus

1. A foreign case whose `fee_matches` is true is replaced → policy's `attach_fee` stops working. Expected: unchanged.
2. An extra that carries an original amount (another purchase abroad the same day) pairs by coincidence. Expected: never listed.
3. The anchor's own eligibility is skipped because it is named by the case. Expected: an anchor that fails `group_eligible` (a group member, an entry with a fee child, a transfer leg) gives no hint.
4. A foreign case that pairs a split group (`context.group_id`), or an `ambiguous` foreign case, is touched. Expected: unchanged.
5. The existing plain/near search changes behaviour (a triple, or a pair without the anchor, on a foreign-single line). Expected: the foreign-single search lists only pairs that contain the anchor; plain and near results are byte-identical to before (no existing test edited except the one sentence noted in Task 1).

---

### Task 1: Matcher lists the anchor + extra pair on a foreign-single case

**Files:**
- Modify: `services/accounting-service/app/services/statements/matching.py` (`_add_group_hints`, constants beside `GROUP_CANDIDATES_MAX`)
- Test: `services/accounting-service/tests/unit/test_statement_matching.py` (beside the existing `test_group_hint_*` tests; helpers `L`, `E`, `run`, `_hint`, `J`, `DAY`, `R`)
- Modify: `docs/superpowers/specs/2026-12-07-group-entries-into-split-design.md` (§1, the "any other case is left alone" sentence), `services/accounting-service/README.md` (the group-hint paragraph)

**Interfaces:**
- Consumes: `Case`, `Line`, `Entry`, `Rules`, `group_eligible(kind, line, entry)`, `group_reading(line, members, rules)`, `group_distance`, `GROUP_HINT`, `GROUP_CANDIDATES_MAX`.
- Produces: `GROUP_RESIDUAL_CAP: Decimal`; `_add_group_hints` signature unchanged.

- [ ] **Step 1: Write the failing tests**

```python
FJ = {"foreign_amount": "5000", "foreign_currency": "JPY"}


def _anchor(flow="-31.80", **kw):
    return E(70, DAY, flow, kind="receivable", original_amount="-5000", **J, **kw)


def test_group_hint_foreign_single_with_an_exact_extra():
    res = run([L(1, DAY, "-31.92", **FJ)], [_anchor(), E(71, DAY, "-0.12")])
    case = _hint(res)
    assert (case.kind, case.entry_id, case.context) == ("line_unmatched", None, {"hint": "group_candidates"})
    assert case.candidates == ({"entry_ids": [70, 71], "reason": "group_sum", "residual": "0.0000"},)


def test_group_hint_foreign_single_without_an_extra_is_unchanged():
    alone = _hint(run([L(1, DAY, "-31.92", **FJ)], [_anchor()]))
    assert (alone.kind, alone.entry_id, alone.candidates) == ("amount_delta", 70, ({"entry_id": 70, "reason": "foreign"},))
    assert alone.context["residual"] == "-0.1200"


@pytest.mark.parametrize("extra", [
    E(71, DAY, "-0.12", original_amount="-19", **J),            # carries an original amount
    E(71, DAY, "-0.11"),                                        # one cent short
    E(71, DAY + timedelta(days=1), "-0.12"),                    # another day
], ids=["original", "cent", "day"])
def test_group_hint_foreign_single_negatives(extra):
    assert _hint(run([L(1, DAY, "-31.92", **FJ)], [_anchor(), extra])).kind == "amount_delta"


def test_group_hint_foreign_single_extra_above_the_cap():
    # 5 % of 31.80 is 1.59: an extra of 1.60 is not an FX difference
    assert _hint(run([L(1, DAY, "-33.40", **FJ)], [_anchor(), E(71, DAY, "-1.60")])).kind == "amount_delta"
    assert _hint(run([L(1, DAY, "-33.39", **FJ)], [_anchor(), E(71, DAY, "-1.59")])).kind == "line_unmatched"


def test_group_hint_foreign_single_bank_charged_less_is_unchanged():
    # the row that would complete the line is positive; a purchase line admits no such kind (spec non-goal)
    assert _hint(run([L(1, DAY, "-31.70", **FJ)], [_anchor(), E(71, DAY, "0.10", kind="income")])).kind == "amount_delta"


def test_group_hint_foreign_single_keeps_a_fee_match():
    # the account's fee on the purchase equals the difference: attach_fee's case, never replaced. `run` matches in
    # TWD (quantum 1), so the fee is a whole unit, still under 5 % of the anchor
    res = run([L(1, DAY, "-32.80", **FJ)], [_anchor(), E(71, DAY, "-1.00")], fee=lambda e: Decimal("1"))
    assert (_hint(res).kind, _hint(res).context["fee_matches"]) == ("amount_delta", True)


def test_group_hint_foreign_single_extra_claimed_by_its_own_line():
    res = run([L(1, DAY, "-31.92", **FJ), L(2, DAY, "-0.12")], [_anchor(), E(71, DAY, "-0.12")])
    assert [c.kind for c in res.cases if c.line_id == 1] == ["amount_delta"]


def test_group_hint_foreign_single_pairs_only():
    # two extras that fit only as a triple: not listed
    es = [_anchor(), E(71, DAY, "-0.07"), E(72, DAY, "-0.05")]
    assert _hint(run([L(1, DAY, "-31.92", **FJ)], es)).kind == "amount_delta"
    # two extras that each fit: two sets, ids ascending
    es = [_anchor(), E(71, DAY, "-0.12"), E(72, DAY, "-0.12")]
    assert [c["entry_ids"] for c in _hint(run([L(1, DAY, "-31.92", **FJ)], es)).candidates] == [[70, 71], [70, 72]]


def test_group_hint_foreign_single_anchor_must_be_eligible():
    # an anchor `_foreign_case` still returns (standalone) but `group_eligible` refuses: a transfer leg
    leg = _anchor(transfer_group_id=5)
    case = _hint(run([L(1, DAY, "-31.92", **FJ)], [leg, E(71, DAY, "-0.12")]))
    assert (case.kind, case.candidates) == ("amount_delta", ({"entry_id": 70, "reason": "foreign"},))
    # if a transfer leg never reaches `_foreign_case` in this helper's setup, use a non-installment `instance` or a fee
    # child that does not complete the line instead; the requirement is: foreign-single case, ineligible anchor, unchanged


def test_group_hint_foreign_group_and_ambiguous_cases_are_unchanged():
    # a foreign case that pairs a split group (entry_id None, group_id candidate), with an exact same-day extra
    members, groups = _jpy_group()  # use the helper's real return shape, as test_foreign_split_group_whose_originals_sum_to_the_line_is_a_delta_case does
    res = run([<the line of that test, its flow lowered by 0.12>], [*members, E(79, <the group's day>, "-0.12")], groups)
    case = _hint(res)
    assert case.kind == "amount_delta" and case.entry_id is None and "group_id" in case.candidates[0]
    # two foreign twins (ambiguous) plus an extra that would complete either
    twins = [E(70, DAY, "-31.80", original_amount="-5000", **J), E(72, DAY, "-31.80", original_amount="-5000", **J)]
    assert _hint(run([L(1, DAY, "-31.92", **FJ)], [*twins, E(71, DAY, "-0.12")])).kind == "ambiguous"


def test_group_hint_foreign_single_anchor_is_not_designated():
    late = R.period_end
    res = run([L(1, late, "-31.92", **FJ)], [E(70, late, "-31.80", kind="receivable", original_amount="-5000", **J), E(71, late, "-0.12")])
    assert res.explained == {70: "deferred_next_period", 71: "deferred_next_period"}
```

Also keep the existing assertion in `test_group_hint_replaces_a_near_case_and_leaves_other_cases` ("a single-entry foreign case is left alone even when a pair also sums"): its extras carry original amounts, so it still holds; only reword its comment to say why.

If a helper does not accept a keyword used above (`group_id=`, `fee=`), use the form the neighbouring tests use; the assertions are the requirement.

- [ ] **Step 2: Run them, expect failures on the positive cases**

Run: `… -m pytest -p no:cacheprovider tests/unit/test_statement_matching.py -q -k "group_hint_foreign_single"`
Expected: the positive tests fail with `amount_delta` where `line_unmatched` is expected; the negatives pass.

- [ ] **Step 3: Implement in `_add_group_hints`**

Add `GROUP_RESIDUAL_CAP = Decimal("0.05")` beside `GROUP_CANDIDATES_MAX` with a one-line comment (same 5 % as the fee cap; spec condition 2).

A case also qualifies when it is foreign-single: `kind == "amount_delta"`, `entry_id is not None`, `candidates == ({"entry_id": entry_id, "reason": "foreign"},)` and `context.get("fee_matches") is not True`. For it, the search is not the bucket × sizes loop: find the anchor among `principals` by id; require it unclaimed and `group_eligible`; the extras are the entries of the anchor's `(account_id, entry_date)` bucket other than the anchor that pass the same `usable` filter as today, have `original_currency is None`, and `abs(extra.flow) <= GROUP_RESIDUAL_CAP * abs(anchor.flow)`; keep a pair only when `group_reading(line, (anchor, extra), rules) == "group_sum"`. Members are listed in id order. The found tuples feed the existing superset filter, sort, cap and case construction unchanged.

Update the docstring: the three kinds of case, and the pair rule with its three conditions.

- [ ] **Step 4: Run the file, all green**

Run: `… -m pytest -p no:cacheprovider tests/unit/test_statement_matching.py -q`
Expected: all pass, no existing test edited beyond the comment above.

- [ ] **Step 5: Docs**

Group-entries spec §1: in the sentence listing cases left alone, change "a foreign `amount_delta`" to say the single-entry foreign case is replaced when an exact pair exists, with a link to the new spec. README hint paragraph: one sentence with the three conditions.

- [ ] **Step 6: Commit**

`feat(accounting): group hint on a foreign amount difference with an exact same-day extra`

---

### Task 2: End to end on a settled receivable

**Files:**
- Test: `services/accounting-service/tests/integration/test_reconciliation_actions_structural.py` (beside the `pair_jpy` tests; helpers `_card`, `_submit`, `_line`, `_cases`, `_apply`, `_revert`, `_fresh`, `seed`, `DAY`)

**Interfaces:**
- Consumes: Task 1's behaviour through `reconcile`; `group_entries` action as it is.

- [ ] **Step 1: Write the test**

```python
def test_group_entries_closes_a_foreign_difference_on_a_settled_receivable(dirty_on, seed, db_session, run):
    """A receivable of JPY 5000 booked at 31.80 and settled; the statement prints 31.92. An expense of 0.12 on the
    same day makes the pair exact: the foreign amount_delta gives way to the hint, and the receivable is never edited."""
    card = _card(seed, db_session, "美元卡", currency="USD")
    friend = seed.counterparty("示範友人")
    owed = seed.entry(card, "-31.80", day=DAY, kind="receivable", name="代墊門票", counterparty_id=friend.id,
                      original_amount=Decimal("-5000"), original_currency="JPY", fx_rate=Decimal("0.00636"), fx_source="fx_api")
    # settled in full: the row adjust_amount refuses as `protected: settled_original`
    paid = seed.entry(<a bank account>, "31.80", day=DAY, kind="receivable", is_settlement=True, settles_entry_id=owed.id)  # the shape the suite uses
    diff = seed.entry(card, "-0.12", day=DAY, name="匯差")
    db_session.commit()
    stmt, (line,), _ = _submit(db_session, run, card, [_line(1, DAY, "YAMANEKO RAIL", Decimal("31.92"),
                                                             foreign_amount=Decimal("-5000"), foreign_currency="JPY")])
    (case,) = [c for c in _cases(db_session, stmt.id, "open") if c.line_id == line.id]
    assert (case.kind, case.context) == ("line_unmatched", {"hint": "group_candidates"})
    assert case.candidates == [{"entry_ids": sorted([owed.id, diff.id]), "reason": "group_sum", "residual": "0.0000"}]
    assert "group_entries" in registry.allowed(case)

    row, _ = _apply(db_session, case, "group_entries", {"entry_ids": [owed.id, diff.id]})
    assert [c for c in _cases(db_session, stmt.id, "open") if c.line_id == line.id or c.entry_id in (owed.id, diff.id)] == []
    after = _fresh(db_session, LedgerEntry, owed.id)
    assert (after.amount, after.original_amount) == (Decimal("-31.8000"), Decimal("-5000.0000"))
    <the settlement row still points at `owed` and is unchanged>

    _revert(db_session, row.id)
    (back,) = [c for c in _cases(db_session, stmt.id, "open") if c.line_id == line.id]
    assert back.context == {"hint": "group_candidates", "reverted_action_id": row.id}
```

The `<…>` parts are left to the implementer: the bank account fixture, and the assertion that `paid` still has `settles_entry_id == owed.id` and its amount.

- [ ] **Step 2: Run it**

Run: `… -m pytest -p no:cacheprovider tests/integration/test_reconciliation_actions_structural.py -q -k "foreign_difference_on_a_settled"`
Expected: PASS (Task 1 already makes it pass; before Task 1 the first assertion would fail with `amount_delta`).

If `group_entries` refuses the settled receivable, STOP and report (status BLOCKED): the spec assumes it is accepted, as it was observed on production data.

- [ ] **Step 3: Run the neighbours**

Run: `… -m pytest -p no:cacheprovider tests/integration/test_reconciliation_actions_structural.py tests/integration/test_inbox_api.py tests/integration/test_owner_rules.py -q`
Expected: all pass.

- [ ] **Step 4: Commit**

`test(accounting): group_entries closes a foreign difference on a settled receivable`

---

### Task 3: Verify

- [ ] Full backend suite, one process: `… -m pytest -p no:cacheprovider -q` → all pass (baseline on main: 6272 passed, 3 skipped, plus the new tests).
- [ ] `git status --short` shows only intended files; `git diff origin/main --stat` touches only `matching.py`, the two test files, the two specs, the plan and the README.
