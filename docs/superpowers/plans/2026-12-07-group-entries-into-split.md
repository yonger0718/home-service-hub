# Group Existing Entries Into a Split (`group_entries`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** On an unmatched statement line, the matcher lists the sets of separate entries that together equal the line, and one owner-confirmed action puts a listed set into a new `split` group so the existing matcher handles the line.

**Architecture:** A pass at the end of `matching.match` rewrites a plain `line_unmatched` (or near `amount_delta`) case into a `line_unmatched` with hint `group_candidates` and `entry_ids` candidates. A new service function creates the group; a new reconciliation action validates a listed set, calls it and re-reconciles the statement (the `move_account` pattern). The inbox API exposes the sets in a `group` field and the notification review flow offers the answer.

**Tech Stack:** FastAPI + SQLAlchemy + Pydantic (accounting-service, pytest unit + integration against PostgreSQL), Angular 21 + Vitest.

**Spec:** `docs/superpowers/specs/2026-12-07-group-entries-into-split-design.md`

## Global Constraints

- No migration, no setting, no new route. Everything stays behind the existing reconciliation feature flag.
- The matcher never creates a group; `group_entries` has `actors = {owner}` and is not in `policy_service.POLICY_ACTIONS`.
- The action writes one `entry_group` row and `ledger_entry.group_id` on the members. No other ledger column changes except `updated_at`. With dirty tracking on, the existing triggers add `coverage_dirty` rows for the members and the group: expected, not an amount change.
- Hint string: `group_candidates`. Reasons: `group_sum`, `group_foreign`. Set size 2 or 3. At most 5 sets listed; more → context `"truncated": true`.
- Codes: 422 `id_out_of_scope`, 422 `not_groupable: <reason>` (reasons `grouped`, `child`, `transfer`, `children`, `scheduled`, the entry kind, `covered`), 409 `candidate_changed`, 409 `duplicate_effect` (the engine's, for a second applied `group_entries` on one event).
- Effect slot: `group`.
- Synthetic data only in tests and documents; no production ids, names or amounts.
- Test day: every new test uses `date(2026, 9, 5)` (inside the fixtures' `SEP`). A file that already has a `DAY` with another value gets a module constant `GDAY = date(2026, 9, 5)` for the new tests; snippets below write `DAY` for either.
- All paths below are relative to `services/accounting-service/` unless they start with `frontend/` or `docs/`.
- Backend tests need the repository root `.env` (untracked; in a worktree, link the main checkout's). Run from `services/accounting-service` with the service virtualenv: `pytest <path>`.
- Frontend tests: `cd frontend && npm test`. Do not commit changes to `package.json` or `angular.json`.
- Commit after each task: `feat(accounting): …` / `feat(spa): …`, ending with the repository's co-author line.

## Review Focus

1. Two lines of one statement list the same entry in their sets; the owner groups for the first. The second line's case must lose that set at the reconcile inside the action, and a stale request for it must be refused (409 `candidate_changed` or 409 `case_moved`), never build a second group. Test in Task 4.
2. A member is edited (amount or date) between the hint and the tap. The action must refuse with 409 `candidate_changed` and write nothing. Test in Task 4.
3. The owner reverts the grouping after `adjust_amount` settled the FX difference. The revert must be refused (`not_revertable`) until the adjustment is reverted, and then restore the members exactly. Test in Task 4.
4. A line whose near case names entry A, while A + B equal the line exactly: the near case must be replaced by the hint, and A must not stay "designated" (it would escape the next-period deferral). Test in Task 1.
5. An inbox client that predates the `group` field (the older inbox panel) reads a hinted case as a plain bank-only line: it must not be bulk-recorded with other lines. `group_key` and `rule_hint` are null. Test in Task 5.

---

### Task 1: Matcher — group sets and the hint

**Files:**
- Modify: `app/services/statements/matching.py`
- Test: `tests/unit/test_statement_matching.py`

**Interfaces:**
- Produces:
  - `GROUP_HINT = "group_candidates"`, `GROUP_SET_SIZES = (2, 3)`, `GROUP_CANDIDATES_MAX = 5`
  - `group_reading(line: Line, members: Sequence[Entry], rules: Rules) -> str | None` — `"group_sum"`, `"group_foreign"` or None. Pure: checks one account, one `entry_date`, the window and the two readings of spec §1 (sum first, with `exact_window_days`; else foreign, with `foreign_window_days`). The window distance is `min(_date_distance(line, mem) for mem in members)`. Does not check eligibility.
  - `group_distance(line: Line, members: Sequence[Entry]) -> int` — that minimum; also the first sort key.
  - `group_eligible(kind: str, line: Line, entry: Entry) -> bool` — spec §1 "Entries it may combine" (no children included: `not entry.children and not entry.all_children`), except the claimed test.
  - In `match`: after the line loop and before `designated = _designated_by_cases(result.cases)` (spec §1 pins this: a replaced near case must not leave its entry designated), `_add_group_hints(statement_kind, lines, principals, claimed, result, rules)` rewrites cases in `result.cases`.
- Case written: `Case(line.id, None, "line_unmatched", candidates, {"hint": GROUP_HINT})` plus `"truncated": True` when cut; each candidate `{"entry_ids": [ascending ints], "reason": str, "residual": str}`.

- [ ] **Step 1: Write the failing tests** (helpers `L`, `E`, `run`, `R` already exist in the file)

```python
J = dict(original_currency="JPY")
DAY = date(2026, 9, 5)


def _hint(res, line_id=1):
    (case,) = [c for c in res.cases if c.line_id == line_id]
    return case


def test_group_hint_foreign_pair():
    es = [E(70, DAY, "-19.17", original_amount="-3000", **J), E(71, DAY, "-19.17", kind="receivable", original_amount="-3000", **J)]
    case = _hint(run([L(1, DAY, "-38.40", foreign_amount="6000", foreign_currency="JPY")], es))
    assert (case.kind, case.entry_id, case.context) == ("line_unmatched", None, {"hint": "group_candidates"})
    assert case.candidates == ({"entry_ids": [70, 71], "reason": "group_foreign", "residual": "-0.0600"},)
    es = [E(70, DAY, "-12.78", original_amount="-2000", **J), E(71, DAY, "-12.78", original_amount="-2000", **J), E(72, DAY, "-12.78", original_amount="-2000", **J)]
    case = _hint(run([L(1, DAY, "-38.40", foreign_amount="6000", foreign_currency="JPY")], es))
    assert [(c["entry_ids"], c["reason"]) for c in case.candidates] == [([70, 71, 72], "group_foreign")]


def test_group_hint_same_currency_triple_and_foreign_line_with_plain_entries():
    es = [E(70, DAY, "-300"), E(71, DAY, "-200"), E(72, DAY, "-80")]
    assert _hint(run([L(1, DAY, "-580")], es)).candidates == ({"entry_ids": [70, 71, 72], "reason": "group_sum", "residual": "0.0000"},)
    es = [E(70, DAY, "-300"), E(71, DAY, "-280")]
    assert _hint(run([L(1, DAY, "-580")], es)).candidates == ({"entry_ids": [70, 71], "reason": "group_sum", "residual": "0.0000"},)
    case = _hint(run([L(1, DAY, "-580", foreign_amount="2600", foreign_currency="JPY")], es))
    assert case.candidates[0]["reason"] == "group_sum"


@pytest.mark.parametrize("change", [
    dict(entry_date=DAY - timedelta(days=1)), dict(account_id=2), dict(group_id=5), dict(parent_entry_id=9),
    dict(transfer_group_id="t"), dict(stand_in=True), dict(auto_pay=True), dict(settlement_stand_in=True),
    dict(carrier=True), dict(children=(m.Child(id=31, kind="fee", flow=D("0")),)),
    dict(instance=m.InstanceRef(1, 1, 1, "recurring")),  # four fields; check the dataclass order at matching.py:44
])
def test_group_hint_excludes(change):
    es = [E(70, DAY, "-300"), E(71, DAY, "-280", **change)]
    assert _hint(run([L(1, DAY, "-580")], es)).context == {}


def test_group_hint_window_and_claimed_and_line_kinds():
    far = DAY + timedelta(days=R.exact_window_days + 1)
    assert _hint(run([L(1, far, "-580")], [E(70, DAY, "-300"), E(71, DAY, "-280")])).context == {}
    # 71 is claimed exactly by line 2: no set for line 1
    res = run([L(1, DAY, "-580"), L(2, DAY, "-280")], [E(70, DAY, "-300"), E(71, DAY, "-280")])
    assert _hint(res).context == {}
    assert _hint(run([L(1, DAY, "-580", kind="installment", seq=1, total=3)], [E(70, DAY, "-300"), E(71, DAY, "-280")])).context.get("hint") != "group_candidates"
    assert _hint(run([L(1, DAY, "580", kind="payment")], [E(70, DAY, "300", kind="income"), E(71, DAY, "280", kind="income")])).context.get("hint") != "group_candidates"


def test_group_hint_window_is_the_nearest_member():
    # same entry_date, different posted dates: the nearer member decides the window and the order
    edge = DAY + timedelta(days=R.exact_window_days)
    es = [E(70, DAY - timedelta(days=2), "-300", entry_date=DAY - timedelta(days=2)), E(71, DAY, "-280", entry_date=DAY - timedelta(days=2))]
    assert _hint(run([L(1, edge, "-580")], es)).context == {"hint": "group_candidates"}


def test_group_hint_uses_an_entry_another_lines_near_case_names():
    # line 2 (-35) takes entry 70 (-31) as a near candidate; line 1 (-40) still lists 70 + 71
    res = run([L(1, DAY, "-40", merchant="甲"), L(2, DAY, "-35", merchant="乙")], [E(70, DAY, "-31"), E(71, DAY, "-9")])
    assert [c["entry_ids"] for c in _hint(res, 1).candidates] == [[70, 71]]
    assert _hint(res, 2).kind == "amount_delta" and _hint(res, 2).entry_id == 70


def test_group_hint_leaves_other_cases_and_refund_lines():
    pair = [E(70, DAY, "-300"), E(71, DAY, "-280")]
    # drift: an exact single entry far away; transfer / ambiguous / an already hinted line_unmatched: build each the way
    # the file's existing test for that case does, add `pair`, and assert the case's kind and context are unchanged
    far = DAY + timedelta(days=R.near_window_days + 2)  # beyond the near window: a drift case, not a near one
    res = run([L(1, DAY, "-580")], pair + [E(72, far, "-580")])
    assert _hint(res).context.get("hint") == "date_drift"
    res = run([L(1, DAY, "-580", merchant="")], pair + [E(72, DAY, "-580", merchant="A"), E(73, DAY, "-580", merchant="B")])
    assert _hint(res).kind == "ambiguous"
    res = run([L(1, DAY, "-580", kind="transfer_out")], pair, kind="bank")
    assert _hint(res).context == {"hint": m.PEER_HINT}
    res = run([L(1, DAY, "580", kind="refund")], [E(70, DAY, "300", kind="refund"), E(71, DAY, "280", kind="refund")])
    assert _hint(res).context.get("hint") != "group_candidates"


def test_group_hint_lists_every_set_in_order_and_truncates():
    es = [E(70 + i, DAY, "-290") for i in range(4)]  # C(4,2) = 6 pairs of -580
    case = _hint(run([L(1, DAY, "-580")], es))
    assert [c["entry_ids"] for c in case.candidates] == [[70, 71], [70, 72], [70, 73], [71, 72], [71, 73]]
    assert case.context == {"hint": "group_candidates", "truncated": True}
    near_day = [E(80, DAY - timedelta(days=1), "-290"), E(81, DAY - timedelta(days=1), "-290")]
    case = _hint(run([L(1, DAY, "-580")], near_day + es[:2]))
    assert [c["entry_ids"] for c in case.candidates] == [[70, 71], [80, 81]]  # date distance first


def test_group_hint_drops_a_superset_of_a_listed_set():
    es = [E(70, DAY, "-300"), E(71, DAY, "-280"), E(72, DAY, "0")]
    assert [c["entry_ids"] for c in _hint(run([L(1, DAY, "-580")], es)).candidates] == [[70, 71]]


def test_group_hint_replaces_a_near_case_and_leaves_other_cases():
    es = [E(70, DAY, "-31"), E(71, DAY, "-9")]
    res = run([L(1, DAY, "-40")], es)
    assert _hint(res).context == {"hint": "group_candidates"} and _hint(res).kind == "line_unmatched"
    # without a set the near case stays
    assert _hint(run([L(1, DAY, "-40")], es[:1])).kind == "amount_delta"
    # a single-entry foreign case is left alone even when a pair also sums
    es = [E(70, DAY, "-39", original_amount="-6000", **J), E(71, DAY, "-19", original_amount="-3000", **J), E(72, DAY, "-19", original_amount="-3000", **J)]
    assert _hint(run([L(1, DAY, "-38.40", foreign_amount="6000", foreign_currency="JPY")], es)).kind == "amount_delta"


def test_group_hint_near_entry_is_not_designated():
    late = R.period_end  # inside deferral_days
    res = run([L(1, late, "-40")], [E(70, late, "-31"), E(71, late, "-9")])
    assert res.explained == {70: "deferred_next_period", 71: "deferred_next_period"}
```

- [ ] **Step 2: Run them, expect failures**

Run: `pytest tests/unit/test_statement_matching.py -k group_hint -q`
Expected: every new test FAILS (no hint is produced).

- [ ] **Step 3: Implement** the constants, `group_eligible`, `group_reading` and `_add_group_hints` in `matching.py`, and call the pass in `match`.

Decisions the tests do not fully fix:
- Candidate lines: `"expense" in eligible_kinds(kind, line.line_kind)`, `line.line_kind != "installment"`, and the line's case is either a `line_unmatched` with no candidates and an empty context, or an `amount_delta` whose candidates all have `reason == "near"`.
- `group_eligible`: `e.claimable`, not `carrier`, not `stand_in`, not `auto_pay`, not `settlement_stand_in`, `_standalone(e)`, `e.instance is None`, no children, `e.transfer_group_id is None`, `_entry_class(e) in gate`, `_peer_ok(kind, line, e)`.
- Search: bucket the eligible, unclaimed entries by `(account_id, entry_date)`, then `itertools.combinations` of sizes 2 and 3 inside a bucket. `claimed` is the final set after the line loop.
- Order: `(group_distance(line, members), len(members), entry_ids)`. Superset drop, before the cut to 5: a set is dropped when another valid set of the same line is a proper subset of it.
- `residual`: `str((line.flow - sum(member flows)).quantize(Q))`.
- `Case` is replaced in place in `result.cases` (same index), so case order by line is unchanged.

- [ ] **Step 4: Run the file**

Run: `pytest tests/unit/test_statement_matching.py -q`
Expected: all pass (the existing tests included; if an existing test asserted a plain `line_unmatched` for a line that now gets a hint, the hint is correct only if spec §1 says so — otherwise the eligibility is wrong).

- [ ] **Step 5: Commit** — `feat(accounting): matcher lists entry sets that equal an unmatched line`

---

### Task 2: Readers of `case.candidates` accept an item without `entry_id`

**Files:**
- Modify: `app/services/reconciliation_actions/__init__.py` (`_names_an_entry`), and any reader found below
- Test: `tests/integration/test_reconciliation_service.py`, `tests/integration/test_reconciliation_policy.py`

**Interfaces:**
- Consumes: Task 1's case shape.
- Produces: `reconciliation_actions.GROUP_HINT` re-exported from `matching`; `_names_an_entry(case)` is False for a case with that hint.

- [ ] **Step 1: List the readers.** Run `grep -rn "candidates" app --include="*.py" | grep -v "peer_candidates"` and check each that iterates `case.candidates`: `structural_actions._case_entry_ids`, `matching._designated_by_cases`, `reconciliation_service._sibling_candidates` / `_key`, `proposal_service._allowed_ids`, `policy_service` candidate builders, `inbox_service` (`_single_candidate`, `_listed_candidates`, `adjustable`), `stand_ins`, `statement_ingest_service`. Each must treat an `entry_ids` item as naming no single entry (most use `.get("entry_id")` already; fix any that index `["entry_id"]`).

- [ ] **Step 2: Write the failing tests**

```python
# tests/integration/test_reconciliation_service.py
def test_reconcile_writes_the_group_hint_and_keeps_it_across_reconciles(seed, db_session, run):
    card = _card(seed, db_session)
    a = seed.entry(card, "-300", day=DAY, name="晚餐")
    b = seed.entry(card, "-280", day=DAY, kind="receivable", name="代墊晚餐")
    db_session.commit()
    stmt, (line,), _ = _submit(db_session, run, card, [_line(1, DAY, "餐廳", 580)])
    (case,) = [c for c in _cases(db_session, stmt.id, "open") if c.line_id == line.id]
    assert case.context == {"hint": "group_candidates"}
    assert case.candidates == [{"entry_ids": sorted([a.id, b.id]), "reason": "group_sum", "residual": "0.0000"}]
    assert registry.allowed(case) == ["match", "create_entry", "dismiss"]  # no backfill_entry, no split_entry; group_entries arrives in Task 4
    _reconcile(db_session, stmt.id)
    assert [c.id for c in _cases(db_session, stmt.id, "open") if c.line_id == line.id] == [case.id]  # same row: the key is stable


# tests/integration/test_reconciliation_policy.py
def test_policy_never_backfills_a_line_with_group_candidates(...):
    # policy enabled with backfill on every account (the file's `_set_policy` helper), grace elapsed:
    # the same card / two entries / one line as above → policy result applied == [] and proposed == [],
    # no entry with source 'statement' exists.
```

Use the fixtures and helpers the two files already import (`_card`, `_submit`, `_line`, `_cases`, `_reconcile`, `_set_policy`); `seed.entry(..., kind="receivable")` needs a counterparty if the seed helper requires one — follow an existing receivable in the file.

- [ ] **Step 3: Run, expect failure** on `registry.allowed` (it lists `split_entry`).

Run: `pytest tests/integration/test_reconciliation_service.py -k group_hint tests/integration/test_reconciliation_policy.py -k group_candidates -q`

- [ ] **Step 4: Implement.** `_names_an_entry` returns False when `_context(case).get("hint") == GROUP_HINT`. Fix any reader from Step 1.

- [ ] **Step 5: Run both files in full, expect pass. Commit** — `feat(accounting): a group-candidates case offers neither split nor backfill`

---

### Task 3: The grouping service

**Files:**
- Create: `app/services/entry_grouping.py`
- Test: `tests/integration/test_entry_grouping.py`

**Interfaces:**
- Produces:
  - `group_entries(db: Session, entry_ids: Sequence[int]) -> EntryGroup` — the preflight of spec §2, then one `EntryGroup(kind="split", name=…, merchant=…)` (`description` None) with `name` / `merchant` of the member with the lowest id, and `group_id` set on the members; `db.flush()`. Callers hold the locks. Raises `CodedValidationError("entry_ids", "not_groupable", "<reason>: entry <id>")`.
  - `ungroup_entries(db: Session, group_id: int, entry_ids: Sequence[int]) -> None` — sets `group_id` to None on exactly those members and deletes the group row; raises `NotRevertable` (from `reconciliation_actions.base`) when the group's top-level members are not exactly `entry_ids`.
  - Neither reads a reconciliation case.

- [ ] **Step 1: Verify the "writes nothing else" claim before coding.** Run `grep -rn "group_id" app/services/reward_engine.py app/services/reward_reprice.py app/services/settlement_service.py app/services/schedule*.py app/models/*.py alembic/versions | grep -i -v "transfer_group_id\|account_group\|shared_cap\|rule"` and read each hit. Known from the review (AGENT-680): the reward engine and `settlement_service` do not read it; `reconciliation_dirty_entry` and `reconciliation_dirty_group` (`alembic/versions/e2a9c4d1b7f0_dirty_barrier.py`) add `coverage_dirty` rows on the `group_id` update and the group insert when dirty tracking is on — expected. If anything else changes a stored amount, an accrual or a schedule row when an entry joins a group, stop and report it.

- [ ] **Step 2: Write the failing tests**

```python
def test_group_entries_links_the_members_and_changes_nothing_else(seed, db_session):
    # two entries on one card, one day; one is a receivable with a JPY original amount and a settlement against it
    before = {e.id: {c.key: getattr(e, c.key) for c in inspect(LedgerEntry).column_attrs} for e in (a, b)}
    accruals = db_session.scalar(select(func.count()).select_from(RewardAccrual))
    group = entry_grouping.group_entries(db_session, [b.id, a.id])
    db_session.commit()
    assert (group.kind, group.name, group.merchant, group.description) == ("split", a.name, a.merchant, None)  # a.id < b.id
    for e in (_fresh(db_session, LedgerEntry, a.id), _fresh(db_session, LedgerEntry, b.id)):
        after = {c.key: getattr(e, c.key) for c in inspect(LedgerEntry).column_attrs}
        assert {k for k in after if after[k] != before[e.id][k]} <= {"group_id", "updated_at"} and e.group_id == group.id
    assert db_session.scalar(select(func.count()).select_from(RewardAccrual)) == accruals


def test_group_entries_marks_the_rows_dirty_when_tracking_is_on(dirty_on, seed, db_session):
    # coverage_dirty gains rows for both members and the group (the existing triggers); nothing else


@pytest.mark.parametrize("make, reason", [
    (lambda seed, card, a: seed.entry(card, "-1", day=DAY, group_id=seed.group().id), "grouped"),
    (lambda seed, card, a: seed.entry(card, "-1", day=DAY, kind="fee", parent_entry_id=a.id), "child"),
    (_transfer_leg, "transfer"),            # one leg of a seeded transfer
    (_with_fee_child, "children"),          # a standalone entry that has a fee child
    (_listed_by_a_posted_period, "scheduled"),  # a row `schedule_rows` finds, built as the schedule tests build one
    (_reward_row, "reward"),                # a kind outside EDITABLE_KINDS
    (_covered, "covered"),                  # an entry with an active StatementCoverage row
])
def test_group_entries_refuses(seed, db_session, make, reason):
    card = _card(seed, db_session); a = seed.entry(card, "-300", day=DAY); other = make(seed, card, a); db_session.commit()
    exc = _refuse(db_session, lambda: entry_grouping.group_entries(db_session, [a.id, other.id]))
    assert exc.code == "not_groupable" and exc.message.startswith(f"not_groupable: {reason}")  # match the file's way of reading a coded detail
    assert db_session.scalar(select(func.count()).select_from(EntryGroup)) == 0


def test_group_entries_accepts_a_settled_receivable(seed, db_session): ...  # protected_reason is not consulted


def test_ungroup_restores_and_refuses_a_changed_group(seed, db_session): ...
```

- [ ] **Step 3: Run, expect failure** (`ModuleNotFoundError`).

Run: `pytest tests/integration/test_entry_grouping.py -q`

- [ ] **Step 4: Implement.** Preflight order: `grouped`, `child`, `transfer`, `children` (any row with `parent_entry_id` = the member), `scheduled` (`entry.source == "schedule" or any(schedule_rows(db, [id]))`, as `SplitEntryAction._unsplittable`), kind not in `ews.EDITABLE_KINDS`, `covered` (active `StatementCoverage` on the member), then `ews.assert_entry_editable`. Also refuse fewer than 2 or duplicate ids (`ValidationError("entry_ids", …)`).

- [ ] **Step 5: Run, expect pass. Commit** — `feat(accounting): service that puts existing entries into a split group`

---

### Task 4: The `group_entries` action

**Files:**
- Modify: `app/services/reconciliation_actions/structural_actions.py`, `app/services/reconciliation_actions/__init__.py`, `app/services/proposal_service.py`
- Test: `tests/integration/test_reconciliation_actions_structural.py`, `tests/integration/test_reconciliation_proposals.py`

**Interfaces:**
- Consumes: `matching.group_reading`, `matching.group_eligible`, `matching.GROUP_HINT`, `entry_grouping.group_entries` / `ungroup_entries`, `_reconcile_keeping_case`, `rec.entry_view`, `rec._as_line`.
- Produces:
  - `GROUP = "group"` slot; `class GroupEntriesParams(ActionParams): entry_ids: list[Int32] = Field(min_length=2, max_length=3)` (distinct, validated).
  - `class GroupEntriesAction(ActionBase)`: `name = "group_entries"`, `case_kinds = frozenset({"line_unmatched"})`, `slot = GROUP`, owner only.
  - `KIND_ACTIONS["line_unmatched"]` gains `"group_entries"` first; `CONDITIONS[("line_unmatched", "group_entries")]` = hint is `GROUP_HINT`.
  - `listed_set(case, entry_ids) -> bool` in `structural_actions` (the sorted ids equal one candidate's `entry_ids`), used by the action and by `proposal_service._validate`.

- [ ] **Step 1: Write the failing tests** (fixture next to `move`)

```python
@pytest.fixture
def pair(seed, db_session, run):
    """One card; 晚餐 -300 and 代墊晚餐 -280 on DAY; the statement prints one 580 line. JPY variant: `pair_jpy`
    (originals -3000 each, flows -19.17 each, line 38.40 with foreign_amount 6000 JPY on a USD card)."""
    ...
    return SimpleNamespace(card=card, a=a, b=b, stmt=stmt, line=line, case=case)


def test_group_entries_claims_the_line_and_reverts(dirty_on, pair, db_session):
    s = pair
    row, replayed = _apply(db_session, s.case, "group_entries", {"entry_ids": [s.b.id, s.a.id]})
    assert (replayed, row.effect_slot, row.touched_entry_ids) == (False, "group", sorted([s.a.id, s.b.id]))
    group_id = _fresh(db_session, LedgerEntry, s.a.id).group_id
    assert group_id is not None and _fresh(db_session, LedgerEntry, s.b.id).group_id == group_id
    assert (_fresh(db_session, ReconciliationCase, s.case.id).status) == "resolved"
    assert {c.entry_id for c in _active(db_session, s.stmt.id)} == {s.a.id, s.b.id}
    assert _cases(db_session, s.stmt.id, "open") == []
    _revert(db_session, row.id)
    assert _fresh(db_session, LedgerEntry, s.a.id).group_id is None and db_session.get(EntryGroup, group_id) is None
    assert _active(db_session, s.stmt.id) == []
    (again,) = [c for c in _cases(db_session, s.stmt.id, "open") if c.line_id == s.line.id]
    assert again.context == {"hint": "group_candidates"}


def test_group_entries_foreign_leaves_one_amount_delta_then_adjust_and_revert_order(dirty_on, pair_jpy, db_session):
    s = pair_jpy
    row, _ = _apply(db_session, s.case, "group_entries", {"entry_ids": [s.a.id, s.b.id]})
    assert _fresh(db_session, ReconciliationCase, s.case.id).status == "resolved"
    opened = _cases(db_session, s.stmt.id, "open")
    (delta,) = [c for c in opened if c.kind == "amount_delta"]
    assert (delta.line_id, delta.context["group_id"], delta.context["residual"]) == (
        s.line.id, _fresh(db_session, LedgerEntry, s.a.id).group_id, "-0.0600")
    # the members stay unmatched until the difference is settled, as for any foreign group (designated, not deferred)
    # and the card's balance_gap of the residual (-0.06) is open with them
    rest = [c for c in opened if c is not delta]
    assert sorted((c.kind, c.entry_id) for c in rest if c.kind != "balance_gap") == [("entry_unmatched", s.a.id), ("entry_unmatched", s.b.id)]
    assert [c.kind for c in rest if c.kind == "balance_gap"] == ["balance_gap"]
    adjust, _ = _apply(db_session, delta, "adjust_amount", {"entry_id": s.a.id, "line_id": s.line.id, "group_id": delta.context["group_id"]})
    exc = _refuse(db_session, lambda: _revert(db_session, row.id))
    assert _code(exc) == "not_revertable"
    assert _cases(db_session, s.stmt.id, "open") == []  # the group now claims the line; the member cases are gone
    _revert(db_session, adjust.id)
    _revert(db_session, row.id)
    # every column of a and b except updated_at equals the values read before the first apply


def test_group_entries_refuses_an_unlisted_set(pair, seed, db_session):
    other = seed.entry(pair.card, "-1", day=DAY); db_session.commit()
    exc = _refuse(db_session, lambda: _apply(db_session, pair.case, "group_entries", {"entry_ids": [pair.a.id, other.id]}))
    assert (_code(exc), exc.field) == ("id_out_of_scope", "entry_ids") and _actions(db_session) == []


@pytest.mark.parametrize("change", [
    dict(amount=Decimal("-301")),             # the reading no longer holds
    dict(entry_date=date(2026, 9, 6)),        # no longer one day
    dict(source="statement"),                 # a stand-in row: no longer eligible (use whatever makes `entry_view` set stand_in)
])
def test_group_entries_refuses_a_member_changed_since_the_hint(pair, db_session, change):
    db_session.execute(update(LedgerEntry).where(LedgerEntry.id == pair.a.id).values(**change)); db_session.commit()  # dirty tracking off: no reconcile runs
    exc = _refuse(db_session, lambda: _apply(db_session, pair.case, "group_entries", {"entry_ids": [pair.a.id, pair.b.id]}))
    assert _code(exc) == "candidate_changed" and _fresh(db_session, LedgerEntry, pair.a.id).group_id is None
    assert _actions(db_session) == []


def test_group_entries_refuses_a_member_covered_since_the_hint(pair, db_session):
    # an active StatementCoverage row on pair.a written by hand (as the file's coverage tests do) → 409 candidate_changed


def test_group_entries_shared_entry_serves_one_line_only(dirty_on, seed, db_session, run):
    card = _card(seed, db_session)
    x, y, z = (seed.entry(card, amt, day=DAY) for amt in ("-300", "-280", "-280")); db_session.commit()
    stmt, (l1, l2), _ = _submit(db_session, run, card, [_line(1, DAY, "餐廳", 580), _line(2, DAY, "餐廳", 580)])
    c1, c2 = ([c for c in _cases(db_session, stmt.id, "open") if c.line_id == ln.id][0] for ln in (l1, l2))
    assert [x.id, y.id] in [c["entry_ids"] for c in c1.candidates] and [x.id, y.id] in [c["entry_ids"] for c in c2.candidates]
    old_id, old_version = c2.id, c2.version
    _apply(db_session, c1, "group_entries", {"entry_ids": [x.id, y.id]})
    exc = _refuse(db_session, lambda: _apply(db_session, old_id, "group_entries", {"entry_ids": [x.id, z.id]}))
    assert _code(exc) in ("candidate_changed", "case_moved", "case_closed", "id_out_of_scope")
    assert db_session.scalar(select(func.count()).select_from(EntryGroup)) == 1
    assert all(x.id not in c["entry_ids"] for case in _cases(db_session, stmt.id, "open") for c in (case.candidates or []) if "entry_ids" in c)


def test_group_entries_is_one_applied_effect_per_event(pair_jpy, seed, db_session):
    s = pair_jpy
    _apply(db_session, s.case, "group_entries", {"entry_ids": [s.a.id, s.b.id]})
    c, d = (seed.entry(s.card, "-19.17", day=DAY, original_amount="-3000", original_currency="JPY") for _ in range(2)); db_session.commit()
    twin = _hand_case(db_session, s.stmt, "line_unmatched", line=s.line, context={"hint": "group_candidates"},
                      candidates=[{"entry_ids": sorted([c.id, d.id]), "reason": "group_foreign", "residual": "-0.0600"}])
    exc = _refuse(db_session, lambda: _apply(db_session, twin, "group_entries", {"entry_ids": [c.id, d.id]}))
    assert _code(exc) == "duplicate_effect"


def test_group_entries_is_owner_only(db_session):
    assert registry.ACTIONS["group_entries"].actors == frozenset({"owner"})
    assert "group_entries" not in policy_service.POLICY_ACTIONS
```

```python
# tests/integration/test_reconciliation_proposals.py
def test_hermes_proposes_group_entries_only_for_a_listed_set(client, db_session, ...):
    # POST /reconciliation/cases/{id}/proposals as H: {"action": "group_entries", "params": {"entry_ids": [a, b]}, ...} → 201, case proposed
    # the same with an unlisted id → 422 whose message starts with "id_out_of_scope"
    # POST /reconciliation/proposals/{id}/apply as H → 403; as S → 201 and the group exists
```

- [ ] **Step 2: Run, expect failure** (`group_entries` not registered).

Run: `pytest tests/integration/test_reconciliation_actions_structural.py -k group_entries tests/integration/test_reconciliation_proposals.py -k group_entries -q`

- [ ] **Step 3: Implement the action.**
  - `_scoped`: `listed_set(ctx.case, params.entry_ids)`; out of scope → `_refuse("entry_ids", "id_out_of_scope", …)` in `_plan`, and `lock_targets` returns an empty `LockSet`.
  - `lock_targets`: `lockset_for(ctx.db, entry_ids=params.entry_ids)`.
  - `_plan` (called from `validate_before` and again from `apply`): every failure here is `CodedConflictError("candidate_changed", …)`. Load the locked members (any missing fails); `ctx.line` None fails; build the matcher's views of the line and the members exactly as the reconcile loader does (`rec._as_line`, and the same call the loader uses to build an `Entry` with its children, instance and stand-in flags — reuse `rec.load_candidates` with the reconcile call's own arguments, copied from `reconciliation_service.py` `_match_and_record`: `accounts=rec.participating_accounts(db, statement.account_id)`, `window_days=matching.population_window_days(rules)`, `include_reward` and `exclude` (from `rec.owned_coverage`) as that call passes them — the defaults load a narrower population and would refuse a set the hint listed; pick the members out of the claimable, non-carrier rows, never hand-build views with `entry_view` (it leaves children, instance and the stand-in flags empty). `load_candidates` takes no row locks, so calling it under the member locks adds no lock-order edge; it runs once in `validate_before` and once in `apply`); a member absent from the loaded population, `not matching.group_eligible(statement.kind, line, view)`, a member with active statement coverage (`_active_coverage_on`), or `matching.group_reading(line, views, ctx.rules) is None` fails.
  - `apply`: `group = entry_grouping.group_entries(db, ids)`; `_reconcile_keeping_case(db, ctx.case, [ctx.statement.id])`; `effect.touched_entry_ids = sorted(ids)`, `effect.touched_group_ids = [group.id]`, `effect.inverse = {"group_id": group.id, "entry_ids": sorted(ids)}`, `effect.coverage_ids = sorted(_active_coverage_on(db, ids))` (the auto coverage the reconcile wrote in the same-currency outcome; empty in the foreign one — the entry snapshots carry coverage ids, so they must be recorded for the revert's row check). `resolves_case` stays True in both outcomes.
  - `invert`: `_release(ctx, action)` if the action recorded coverage ids (as `move_account`), `entry_grouping.ungroup_entries(db, inverse["group_id"], inverse["entry_ids"])`, `_reopen(ctx.case)`, `_reconcile_keeping_case(db, ctx.case, [ctx.statement.id])`; return `Effect(touched_entry_ids=inverse["entry_ids"])`.
  - The new group reaches the `after` snapshot only through `effect.touched_group_ids` (`engine.py` builds `after` from the touched ids; `split_entry` does the same at `structural_actions.py:351`). The same list is what makes a later `adjust_amount` on the group block this action's revert (`_refuse_later`).
  - `invert` calling `_release` and the engine releasing again afterwards is fine: `release_rows` only touches rows still active.
  - `proposal_service._validate`: after the `_id` loop, `if action == "group_entries" and not listed_set(case, parsed.entry_ids): raise CodedValidationError("params", "id_out_of_scope", "entry_ids")`.

- [ ] **Step 4: Run both files in full, then the whole reconciliation suite**

Run: `pytest tests/integration -k "reconciliation or inbox or stand_in" -q`
Expected: all pass.

- [ ] **Step 5: Commit** — `feat(accounting): group_entries reconciliation action`

---

### Task 5: Inbox API and README

**Files:**
- Modify: `app/schemas/inbox.py`, `app/services/inbox_service.py`, `README.md` (accounting service)
- Test: `tests/integration/test_inbox_api.py`

**Interfaces:**
- Produces, on `InboxItem`: `group: InboxGroup | None = None`
  - `InboxGroupMember`: `id: int`, `date: date` (entry date), `title: str` (`_title`), `amount: Decimal`, `original_amount: Decimal | None`, `original_currency: str | None`
  - `InboxGroupCandidate`: `entry_ids: list[int]`, `members: list[InboxGroupMember]` (same order), `reason: str`, `residual: str`
  - `InboxGroup`: `candidates: list[InboxGroupCandidate]`, `truncated: bool`
- `group` is set when the case context's hint is `group_candidates`, whatever the status (a proposed case keeps it so the card can name the proposed set). With it, `group_key` and `rule_hint` are None.

- [ ] **Step 1: Write the failing tests**

```python
def test_inbox_item_carries_the_group_sets(client, ...):
    # the Task 2 scenario through GET /reconciliation/inbox
    assert item["question"] == "bank_only" and item["candidates"] == []
    assert item["group"] == {"truncated": False, "candidates": [{
        "entry_ids": [a, b], "reason": "group_sum", "residual": "0.0000",
        "members": [{"id": a, "date": DAY.isoformat(), "title": "晚餐", "amount": "-300.0000", "original_amount": None, "original_currency": None},
                    {"id": b, ...}]}]}
    assert item["group_key"] is None and item["rule_hint"] is None


def test_inbox_item_without_the_hint_has_no_group(client, ...):
    assert item["group"] is None


def test_inbox_batch_record_never_takes_a_group_item(client, ...):
    # three lines of one merchant and amount: lines 1 and 2 plain bank_only, line 3 hinted (two entries sum to it).
    # GET: items 1 and 2 share a group_key; item 3 has group_key None.
    # POST /reconciliation/inbox/apply with button "record" for cases 1 and 2 (the merged card) → both recorded;
    # case 3 is still open with its hint and no entry with source 'statement' matches line 3.
```

Match the amount formatting to what the file's other assertions show for `InboxEntry.amount`.

- [ ] **Step 2: Run, expect failure.** `pytest tests/integration/test_inbox_api.py -k group -q`

- [ ] **Step 3: Implement.** In `_item`: `grouped = (case.context or {}).get("hint") == GROUP_HINT`; `group_key` is None when `grouped` (beside the existing `part_of` condition) and `learn` is False when `grouped` (so `rule_hint` is None). The entries of every listed set must be loaded with the item's other entries (find where `entries: dict[int, LedgerEntry]` is built in `build_inbox` and add the `entry_ids`), not one query per member. A member that no longer exists drops its whole candidate.

- [ ] **Step 4: README.** In the actions table add the `group_entries` row from spec §2; document the `group_candidates` hint and its candidate shape next to the other `line_unmatched` hints; add `not_groupable` to the 422 code table and `group_entries` to the `candidate_changed` 409 row; add `group` to the inbox item description.

- [ ] **Step 5: Run the file in full, expect pass. Commit** — `feat(accounting): inbox item lists the entry sets of a group-candidates case`

---

### Task 6: Review flow answer (SPA)

**Files:**
- Modify: `frontend/src/app/components/accounting/inbox/inbox.model.ts`, `inbox.service.ts`, `inbox-view.ts`, `testing.ts`; `frontend/src/app/components/notifications/recon-flow/recon-flow-view.ts`, `recon-flow.ts`
- Test: `frontend/src/app/components/notifications/recon-flow/recon-flow-view.spec.ts`, `recon-flow.spec.ts`; `frontend/src/app/components/accounting/inbox/inbox-view.spec.ts`

**Interfaces:**
- Consumes: Task 5's JSON.
- Produces:
  - `inbox.model.ts`: `InboxGroupMember`, `InboxGroupCandidate`, `InboxGroup` mirroring Task 5 (amounts are strings); `InboxItem.group?: InboxGroup | null`; `CaseAction` gains `'group_entries'`.
  - `InboxService.caseAction(caseId, action, params: Record<string, number | number[]>)`.
  - `recon-flow-view.ts`: `groupSetLabel(set: InboxGroupCandidate, currency: string): string`; `'group_entries'` in `CASE_ACTIONS`; `flowActions` puts it first when `item.question !== 'proposed'` and `item.group?.candidates.length`; `flowAnswerLabel` → `併入拆帳` for one set, `併入拆帳…` for several.
  - `inbox-view.ts`: `proposalLabel('group_entries')` → `併入拆帳`.

- [ ] **Step 1: Write the failing tests**

```ts
// recon-flow-view.spec.ts
it('labels a foreign set by its original amounts and a plain set by its amounts', () => {
  expect(groupSetLabel(jpySet, 'USD')).toBe('車票 3,000 + 代墊車票 3,000 = JPY 6,000');
  expect(groupSetLabel(plainSet, 'TWD')).toBe('晚餐 $300 + 代墊晚餐 $280 = $580');
});
it('leads with 併入拆帳 for one set and 併入拆帳… for several, and not on a proposed item', () => {
  expect(flowActions(oneSet)[0]).toBe('group_entries');
  expect(flowAnswerLabel('group_entries', oneSet, 'TWD')).toBe('併入拆帳');
  expect(flowAnswerLabel('group_entries', twoSets, 'TWD')).toBe('併入拆帳…');
  expect(flowActions({ ...oneSet, question: 'proposed' })).not.toContain('group_entries');
  expect(flowActions({ ...oneSet, group: null })).not.toContain('group_entries');
});

// recon-flow.spec.ts
it('one set: one tap posts group_entries with the entry ids and offers 復原', ...);   // POST /cases/{id}/actions body {action: 'group_entries', params: {entry_ids: [70, 71]}}
it('several sets: opens the pick sheet with one row per set, none picked; picking posts that set', ...);
it('truncated: the pick sheet sub-line reads 還有其他組合沒有列出', ...);
it('names the set under the card when there is one', ...);       // the extra line (the function that returns the part-of / transfer note)
it('a pending group_entries proposal names the proposed set', ...); // 系統有提議：併入拆帳 + the set label from item.group matching params.entry_ids
it('shows 這幾筆帳已經變動，請重新整理 on candidate_changed and 這幾筆帳不能併成拆帳 on not_groupable', ...);
```

Use `formatMoney` and the amount conventions the neighbouring labels use (`legRowLabel`); build fixtures with `testing.ts`'s item factory, adding a `group` option to it.

- [ ] **Step 2: Run, expect failure.** `cd frontend && npm test` (the new specs fail to compile or fail their expectations).

- [ ] **Step 3: Implement.**
  - `groupSetLabel`: members joined by ` + `, each `title` then its magnitude: the original amount (no currency sign) when every member has `original_currency`, else `formatMoney` of the amount; then ` = ` and the sum (`<CUR> <sum>` for the foreign form).
  - `recon-flow.ts`: in the answer switch, `group_entries` with one set calls `sendCaseAction(item, 'group_entries', { entry_ids }, '併入拆帳')`; with several it sets `pick` with `kind: 'group_entries'`, `heading: '哪幾筆是這一筆？'`, options `{ id: index, label: groupSetLabel(...) }`, and `picked` maps the index back to the set. The pick sheet pre-picks only when there is one option, which never happens here.
  - Refusal texts: add the two codes where the flow maps action error codes to text.

- [ ] **Step 4: Run, expect pass.** `cd frontend && npm test` and `npm run build`.

- [ ] **Step 5: Commit** — `feat(spa): 併入拆帳 answer in the review flow`

---

### Task 7: Whole-branch check

- [ ] **Step 1:** `cd services/accounting-service && pytest -q` — expect the full suite to pass (about 16 minutes).
- [ ] **Step 2:** `cd frontend && npm test && npm run build`.
- [ ] **Step 3:** `git status --short` shows no change to `frontend/package.json`, `frontend/angular.json` or any untracked local file staged.
- [ ] **Step 4:** Read-only check against a copy of production data is the owner's step after the deploy (spec, Rollout); do not run a reconcile against production from the branch.
