"""The reconciliation action engine (R1c; spec §4.9, §7.4, C6; rulings 6, 7, 8, 14, 15, 18, 22, 24, 25, 27, 29): one
transaction per action, never committed here (the router commits; policy commits per candidate).

`apply_action`: registry lookup and params → idempotency key from the case version → replay of a stored row →
`prepare` without locks (the C6 expected snapshot; FX on its own session) → inside one attempt savepoint: the shared
import key → [policy budget row: inserted if absent, FOR UPDATE, refused when the month's total would pass
`monthly_total` (`BudgetExceeded`)] → statements ascending, each swept → the case FOR UPDATE → [the proposal FOR
UPDATE: pending, written at this case version, same action and params; checked before the replay, which a proposal
apply takes only here] → idempotency again under the lock → the case checks (version, status, allowed, historical,
precheck) → [the budget row charged: `used_amount += amount`, `used_count += 1`, only now that the precheck passed]
→ the action's `check_before_locks` → [account row, writer barrier] → schedule rows, groups, entries NOWAIT → `before` = the expected ids re-read (any difference: 409
`snapshot_conflict`) → `validate_before` → creation-family check → the action row (status `applied`, flushed first:
the partial unique index refuses a duplicate effect before any ledger write) → the `app.reconciliation_action_id`
GUC → `apply` → conservation → `after`/`inverse`/ids → case resolution or context → other pending proposals
superseded → audit → counts. Any failure rolls the attempt savepoint back (row locks included) and nothing is
written.

`revert_action` takes the same locks for the action's recorded rows, refuses when a later action touched them or
was applied on the same case, when they differ from the action's `after` (409) or when its coverage is gone (422),
then inverts, releases the action's coverage, marks it `reverted` and reopens its case (and any matcher siblings it
superseded) at a new version (so a re-apply computes a new key)."""
from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import Decimal
from typing import Callable

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import and_, exists, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    Account, AccountStatement, LedgerEntry, PolicyBudget, ReconciliationAction, ReconciliationCase,
    ReconciliationProposal, StatementCoverage,
)
from app.services import coverage_service, settings_service
from app.services import reconciliation_service as rec
from app.services.errors import CodedConflictError, CodedValidationError, NotFoundError, ValidationError
from app.services.schedule_locks import take_import_key_shared

from . import ACTIONS, COVERAGE_ACTIONS, OPEN_STATUSES, allowed, audit, snapshots
from . import engine_locks as locks
from .base import (
    POLICY, Action, ActionParams, Context, Effect, LockSet, NotRevertable, Replay, check_effect_slot, current_line,
)

__all__ = ["BudgetExceeded", "NotRevertable", "apply_action", "canonical_params", "find_by_key", "idempotency_key",
           "key_for", "revert_action"]

EFFECT_INDEX = "ux_reconciliation_action_effect"
KEY_INDEX = "uq_reconciliation_action_idempotency"
CREATE_SLOT = "create"
SNAPSHOT_CONFLICT = "snapshot_conflict"


# --- keys ----------------------------------------------------------------------------------------------------------

def canonical_params(params: ActionParams) -> str:
    """The validated params as canonical JSON: sorted keys, no spaces, Decimals as strings, defaults included."""
    return json.dumps(params.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def idempotency_key(case_id: int, case_version: int, action: str, canonical: str) -> str:
    return hashlib.sha256(f"{case_id}|{case_version}|{action}|{canonical}".encode()).hexdigest()


def revert_key(action_id: int) -> str:
    return hashlib.sha256(f"revert|{action_id}".encode()).hexdigest()


# --- shared steps --------------------------------------------------------------------------------------------------

def _lookup(action: str) -> Action:
    impl = ACTIONS.get(action)
    if impl is None:
        raise ValidationError("action", "unknown action")
    return impl


def _parse(impl: Action, params: dict | None) -> ActionParams:
    try:
        return impl.Params(**(params or {}))
    except PydanticValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first.get("loc", ())) or "params"
        raise ValidationError("params", f"{where}: {first.get('msg')}") from exc
    except TypeError as exc:  # params not a mapping of names
        raise ValidationError("params", str(exc)) from exc


def _context(db: Session, case: ReconciliationCase, statement: AccountStatement, *, actor: str, label: str,
             run_id: int | None, request_id: str | None, proposal_id: int | None = None) -> Context:
    rules = rec.rules_for(settings_service.reconciliation_rules(db), statement.period_end)
    return Context(db=db, case=case, statement=statement, account=db.get(Account, statement.account_id),
                   line=current_line(db, case, statement), actor=actor, label=label, run_id=run_id,
                   request_id=request_id, rules=rules, proposal_id=proposal_id)


def _by_key(db: Session, key: str) -> ReconciliationAction | None:
    return db.execute(select(ReconciliationAction).where(ReconciliationAction.idempotency_key == key)
                      .execution_options(populate_existing=True)).scalar_one_or_none()


def key_for(case_id: int, version: int, action: str, params: dict) -> str:
    """The idempotency key `apply_action` computes for these params at `version` (raises the same 422s)."""
    return idempotency_key(case_id, version, action, canonical_params(_parse(_lookup(action), params)))


def find_by_key(db: Session, key: str) -> ReconciliationAction | None:
    """The action row stored under an idempotency key, re-read from the database."""
    return _by_key(db, key)


def _replay(db: Session, row: ReconciliationAction, statement_id: int, *, label: str, run_id, request_id):
    """Ruling 6: an applied row replays (no new effect, audited); a reverted one is 409 `action_reverted`, a failed
    one (never written in R1c) 409 `action_failed`."""
    if row.status == "reverted":
        raise CodedConflictError("action_reverted", f"action {row.id}")
    if row.status != "applied":
        raise CodedConflictError("action_failed", f"action {row.id}")
    audit.record(db, event="action_replayed", actor=label, statement_id=statement_id, case_id=row.case_id,
                 action_id=row.id, run_id=run_id, request_id=request_id, detail={"action": row.action})
    return row, True


class BudgetExceeded(CodedConflictError):
    """409 `budget_exceeded`: the policy's monthly total for the currency would be passed (`reason` names the cap the
    policy proposal's rationale cites)."""
    reason = "monthly_total"

    def __init__(self, detail: str | None = None):
        super().__init__("budget_exceeded", detail)


def _reserve_budget(db: Session, month: date, currency: str, amount: Decimal) -> PolicyBudget:
    """Ruling 10/22: the `(month, currency)` budget row, inserted when absent (`ON CONFLICT DO NOTHING`: a concurrent
    insert waits for the first one's commit), then locked FOR UPDATE before any statement lock and re-read under it;
    `used_amount + amount > monthly_total` → `BudgetExceeded`. Nothing is charged here: `_charge_budget` runs only
    after the policy precheck passed under the statement lock."""
    db.execute(pg_insert(PolicyBudget).values(month=month, currency=currency)
               .on_conflict_do_nothing(index_elements=["month", "currency"]))
    row = db.execute(select(PolicyBudget).where(PolicyBudget.month == month, PolicyBudget.currency == currency)
                     .with_for_update().execution_options(populate_existing=True)).scalar_one()
    total = Decimal(str(settings_service.reconciliation_policy(db)["monthly_total"]))
    if Decimal(row.used_amount) + amount > total:
        raise BudgetExceeded(f"{currency} {month:%Y-%m}: {row.used_amount} used of {total}, {amount} asked")
    return row


def _charge_budget(db: Session, row: PolicyBudget, amount: Decimal) -> None:
    row.used_amount = Decimal(row.used_amount) + amount
    row.used_count = row.used_count + 1
    db.flush()


def _check_snapshots(expected: dict, current: dict) -> None:
    paths = snapshots.diff(expected, current)
    if paths:
        raise CodedConflictError(SNAPSHOT_CONFLICT, ", ".join(paths[:5]))


def _insert(db: Session, row: ReconciliationAction, *, indexes: tuple[str, ...],
            duplicate: Callable[[], Exception]) -> ReconciliationAction:
    """Ruling 6: the row goes in first (status `applied`), so a unique index named in `indexes` refuses a duplicate
    before any ledger write; the savepoint keeps the session usable for the caller's rollback."""
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        if any(index in str(exc.orig) for index in indexes):
            raise duplicate() from exc
        raise
    return row


def _set_guc(db: Session, action_id: int) -> None:
    """Every ledger write after this, in this transaction, is tagged with the action (the sweep skips its events)."""
    db.execute(text("SELECT set_config('app.reconciliation_action_id', :id, true)"), {"id": str(action_id)})


def _coverage_entry_ids(db: Session, coverage_ids: list[int]) -> set[int]:
    if not coverage_ids:
        return set()
    return set(db.execute(select(StatementCoverage.entry_id).where(StatementCoverage.id.in_(coverage_ids),
                                                                   StatementCoverage.entry_id.is_not(None))).scalars())


def _after(db: Session, entry_ids, group_ids, coverage_ids: list[int], extra: dict | None = None) -> dict:
    return {**snapshots.snapshot_set(db, entry_ids, group_ids), **(extra or {}), "coverage_ids": sorted(coverage_ids)}


def _finish(db: Session, statements: dict[int, AccountStatement]) -> None:
    for statement in statements.values():
        coverage_service.assert_conserved(db, statement)


def _recount(db: Session, statements: dict[int, AccountStatement]) -> None:
    for statement in statements.values():
        rec._recount(db, statement)  # counts only (ruling 29): needs_recheck stays as the action left it


# --- apply ---------------------------------------------------------------------------------------------------------

def apply_action(db: Session, *, case_id: int, action: str, params: dict, actor: str, label: str,
                 proposal_id: int | None = None, run_id: int | None = None, request_id: str | None = None,
                 budget: tuple[date, str, Decimal] | None = None,
                 precheck: Callable[[Context], None] | None = None) -> tuple[ReconciliationAction, bool]:
    """Apply `action` with `params` to case `case_id` (module docstring for the steps); returns (row, replayed).
    Raises ValidationError 422 (`unknown action`, params, actor, not allowed, `historical_statement`,
    `duplicate_effect`, `budget`, the action's own codes), CodedConflictError 409 (`action_reverted`, `action_failed`,
    `case_moved`, `case_closed`, `action_busy`, `snapshot_conflict`, `sweep_barrier_busy`, `reconcile_busy`),
    NotFoundError; with `budget` (policy only: `(month, currency, amount)`; a `budget_exempt` action — R7
    `book_settlement` — runs without one) also `BudgetExceeded` 409. An action's `validate_before` may raise `Replay`
    (an applied row already holds the effect): that row is replayed. Never commits; on any error nothing is written
    (the budget charge included)."""
    impl = _lookup(action)
    parsed = _parse(impl, params)
    if actor not in impl.actors:
        raise ValidationError("actor", f"{action} cannot be applied by {actor}")
    if budget is not None and actor != POLICY:
        raise ValidationError("actor", "only the policy spends the policy budget")
    if actor == POLICY and budget is None and not getattr(impl, "budget_exempt", False):
        raise ValidationError("budget", "the policy must spend the policy budget")  # R1d item 6 (R7: `budget_exempt` aside)
    case = db.get(ReconciliationCase, case_id)
    if case is None:
        raise NotFoundError(f"case {case_id} not found")
    canonical = canonical_params(parsed)
    key_version = case.version
    key = idempotency_key(case.id, key_version, action, canonical)
    found = _by_key(db, key) if proposal_id is None else None  # a proposal apply replays only under its lock
    if found is not None:
        return _replay(db, found, case.statement_id, label=label, run_id=run_id, request_id=request_id)
    statement = db.get(AccountStatement, case.statement_id)
    ctx0 = _context(db, case, statement, actor=actor, label=label, run_id=run_id, request_id=request_id,
                    proposal_id=proposal_id)
    targets = impl.lock_targets(ctx0, parsed)  # read without locks; C6 covers what changes before the locks
    prepared = impl.prepare(ctx0, parsed)
    prepared.lock_set = targets
    with db.begin_nested():  # the attempt savepoint: any failure rolls back every write and row lock below
        take_import_key_shared(db)
        reserved = _reserve_budget(db, *budget) if budget is not None else None
        statements = locks.lock_statements(db, [case.statement_id, *targets.statement_ids], run_id=run_id)
        case = locks.lock_case(db, case_id)
        # the proposal checks come before the replay: a rejected or superseded proposal is 409, never a 200 replay
        proposal = _lock_proposal(db, proposal_id, case, action, canonical) if proposal_id is not None else None
        found = _by_key(db, key)  # ruling 24: a concurrent identical request replays
        if found is not None:
            return _replay(db, found, case.statement_id, label=label, run_id=run_id, request_id=request_id)
        if case.version != key_version:
            raise CodedConflictError("case_moved", f"case {case.id} is at version {case.version}")
        statement = statements[case.statement_id]
        ctx = _context(db, case, statement, actor=actor, label=label, run_id=run_id, request_id=request_id,
                       proposal_id=proposal_id)
        ctx.lock_set = targets
        ctx.budget_amount = budget[2] if budget is not None else None
        if case.status not in OPEN_STATUSES:
            raise CodedConflictError("case_closed", f"case {case.id} is {case.status}")
        if action not in allowed(case):
            raise ValidationError("action", "not allowed for this case")
        if statement.mode == "historical" and action not in COVERAGE_ACTIONS:
            raise CodedValidationError("action", "historical_statement")
        if precheck is not None:  # policy re-validation under the locks, after the case checks (ruling 22)
            precheck(ctx)
        if reserved is not None:  # ruling 22: charged only once the precheck passed; a later failure rolls it back
            _charge_budget(db, reserved, budget[2])
        impl.check_before_locks(ctx, parsed)
        locks.lock_account_and_barrier(db, targets, statement)
        locks.lock_rows(db, targets, prepared.expected)
        before = snapshots.snapshot_set(db, *snapshots.ids_of(prepared.expected))
        _check_snapshots(prepared.expected, before)
        try:
            impl.validate_before(ctx, parsed, prepared, before)
        except Replay as replay:  # R7: an applied row already holds the effect (nothing written or charged yet)
            if reserved is not None:
                raise RuntimeError(f"{action} replayed after a budget charge") from replay
            return _replay(db, replay.row, case.statement_id, label=label, run_id=run_id, request_id=request_id)
        slot = check_effect_slot(impl.effect_slot(ctx, parsed))
        _check_creation_family(db, case, slot)
        row = _insert(db, ReconciliationAction(
            idempotency_key=key, event_id=case.event_id, effect_slot=slot, case_id=case.id, proposal_id=proposal_id,
            action=action, params=json.loads(canonical), actor=actor, run_id=run_id, status="applied", before=before),
            indexes=(EFFECT_INDEX,),
            duplicate=lambda: CodedValidationError("action", "duplicate_effect", f"{action} on event {case.event_id}"))
        ctx.action_id = row.id  # R6c: a peer case resolved inside apply names this row
        _set_guc(db, row.id)
        effect = Effect(before=before)
        impl.apply(ctx, parsed, prepared, effect)
        _finish(db, statements)
        _record_effect(db, row, effect)
        if action == "replace_stand_in" and effect.inverse.get("backfill_action_id"):  # R6b.5: attribute the retirement
            db.get(ReconciliationAction, effect.inverse["backfill_action_id"]).reverted_by_action_id = row.id
        if budget is not None:  # what this row spent: the per-statement caps are recounted from it
            month, currency, amount = budget
            row.after = {**row.after, "policy_budget": {"month": month.isoformat(), "currency": currency,
                                                        "amount": str(amount)}}
        _resolve(case, effect, actor, row)
        _supersede_proposals(db, case, proposal_id, row, label=label, run_id=run_id, request_id=request_id)
        superseded = _supersede_siblings(db, case, effect, row, label=label, run_id=run_id, request_id=request_id)
        if proposal is not None:
            proposal.status, proposal.applied_action_id, proposal.decided_at = "applied", row.id, func.now()
            audit.record(db, event="proposal_applied", actor=label, statement_id=case.statement_id, case_id=case.id,
                         action_id=row.id, run_id=run_id, request_id=request_id, detail={"proposal_id": proposal.id})
        audit.record(db, event="action_applied", actor=label, statement_id=case.statement_id, case_id=case.id,
                     action_id=row.id, run_id=run_id, request_id=request_id,
                     detail={"action": action, "actor": actor, "params": row.params, "effect_slot": slot,
                             "created_entry_ids": row.created_entry_ids, "deleted_entry_ids": row.deleted_entry_ids,
                             "touched_entry_ids": row.touched_entry_ids,
                             "touched_group_ids": row.touched_group_ids, "coverage_ids": row.after["coverage_ids"],
                             "superseded_case_ids": superseded})
        _recount(db, statements)
        db.flush()
        return row, False


def _check_creation_family(db: Session, case: ReconciliationCase, slot: str) -> None:
    """Ruling 18: one creation per statement event, whichever creation action made it."""
    if slot != CREATE_SLOT or case.event_id is None:
        return
    taken = db.execute(select(exists().where(ReconciliationAction.event_id == case.event_id,
                                             ReconciliationAction.effect_slot == CREATE_SLOT,
                                             ReconciliationAction.status == "applied"))).scalar_one()
    if taken:
        raise CodedValidationError("action", "duplicate_effect", f"a creation is applied on event {case.event_id}")


def _record_effect(db: Session, row: ReconciliationAction, effect: Effect) -> None:
    """Ruling 25: the ids behind the coverage rows are always touched, also for coverage-only actions."""
    touched = sorted(set(effect.touched_entry_ids) | _coverage_entry_ids(db, effect.coverage_ids))
    created, deleted = sorted(set(effect.created_entry_ids)), sorted(set(effect.deleted_entry_ids))
    groups = sorted(set(effect.touched_group_ids))
    extra = {k: v for k, v in effect.after.items() if k not in ("entries", "groups", "coverage_ids")}
    effect.after = _after(db, set(touched) | set(created), groups, effect.coverage_ids, extra)
    row.before, row.after, row.inverse = effect.before, effect.after, effect.inverse
    row.created_entry_ids, row.deleted_entry_ids = created, deleted
    row.touched_entry_ids, row.touched_group_ids = touched, groups
    db.flush()


def _resolve(case: ReconciliationCase, effect: Effect, actor: str, row: ReconciliationAction) -> None:
    if effect.resolves_case:
        case.status, case.explanation = effect.case_status, effect.explanation
        case.resolved_by, case.resolved_action_id, case.resolved_at = actor, row.id, func.now()
    else:
        case.context = {**(case.context or {}), **effect.case_context}


def _lock_proposal(db: Session, proposal_id: int, case: ReconciliationCase, action: str,
                   canonical: str) -> ReconciliationProposal:
    """Ruling 27: the proposal row FOR UPDATE after the statement and case locks; it must still be pending (a reject
    or another apply committed meanwhile: 409 `proposal_not_pending`) and written against this case version (409
    `proposal_superseded`). The error rolls the attempt back, so the caller (the route) persists the superseded status
    through `proposal_service.supersede_stale`."""
    proposal = db.execute(select(ReconciliationProposal).where(ReconciliationProposal.id == proposal_id)
                          .with_for_update().execution_options(populate_existing=True)).scalar_one_or_none()
    if proposal is None or proposal.case_id != case.id:
        raise NotFoundError(f"proposal {proposal_id} not found")
    if proposal.status != "pending":
        raise CodedConflictError("proposal_not_pending", f"proposal {proposal.id} is {proposal.status}")
    if proposal.case_version != case.version:
        raise CodedConflictError("proposal_superseded", f"proposal {proposal.id} was made at version "
                                                       f"{proposal.case_version}, the case is at {case.version}")
    stored = ACTIONS[proposal.action].Params(**proposal.params) if proposal.action in ACTIONS else None
    if proposal.action != action or stored is None or canonical_params(stored) != canonical:
        raise CodedConflictError("proposal_mismatch", f"proposal {proposal.id} proposes {proposal.action}")
    return proposal


SIBLING_KINDS = ("line_unmatched", "ambiguous", "amount_delta", "entry_unmatched")


def _supersede_siblings(db: Session, case: ReconciliationCase, effect: Effect, row: ReconciliationAction,
                        *, label: str, run_id, request_id) -> list[int]:
    """A coverage write settles more than the acted case: the other open matcher cases of the same statement that
    name one of the touched entries or one of the claimed lines (the entry's own `entry_unmatched` card when the
    owner answered on the bank line's card, the line's `line_unmatched` when the answer came from the entry's side)
    describe a state that no longer exists. They are superseded here, as the next `reconcile` would do, so the
    inbox does not keep asking about an entry that is already matched (owner report 2026-10-23). Their pending
    proposals go with them. Reverting the action reopens the siblings it superseded (unless they are stale or an open
    case of the same identity already exists); their superseded proposals are not restored.
    The statement lock held by the caller serialises case writers (no row lock, as in `_write_cases`)."""
    if not effect.coverage_ids:
        return []
    entries = set(row.touched_entry_ids or ())
    lines = set(db.execute(select(StatementCoverage.line_id)
                           .where(StatementCoverage.id.in_(effect.coverage_ids))).scalars())
    siblings = db.execute(
        select(ReconciliationCase)
        .where(ReconciliationCase.statement_id == case.statement_id, ReconciliationCase.id != case.id,
               ReconciliationCase.kind.in_(SIBLING_KINDS), ReconciliationCase.status.in_(OPEN_STATUSES),
               or_(ReconciliationCase.entry_id.in_(entries) if entries else False,
                   ReconciliationCase.line_id.in_(lines) if lines else False))
        .order_by(ReconciliationCase.id)).scalars().all()
    for sibling in siblings:
        sibling.status, sibling.version = "superseded", sibling.version + 1
        sibling.context = {**(sibling.context or {}), "superseded_by_action_id": row.id}
        _supersede_proposals(db, sibling, None, row, label=label, run_id=run_id, request_id=request_id)
    db.flush()
    return [sibling.id for sibling in siblings]


def _candidate_entry_ids(candidates) -> set[int]:
    """Entry ids named by a case's `candidates` JSON list (`entry_id` or `entry_ids`)."""
    ids: set[int] = set()
    for cand in candidates or ():
        if not isinstance(cand, dict):
            continue
        entry_id = cand.get("entry_id")
        if entry_id is not None:
            ids.add(int(entry_id))
        for eid in cand.get("entry_ids") or ():
            if eid is not None:
                ids.add(int(eid))
    return ids


def _sibling_stale(db: Session, sibling: ReconciliationCase, statement: AccountStatement) -> bool:
    """True when what a superseded sibling asks about is already answered or gone now (after the revert released its
    own coverage): its entry is deleted or covered elsewhere, its line left the current revision or is covered on
    this statement, or any candidate entry it names is deleted or actively covered."""
    if sibling.kind == "entry_unmatched" and sibling.entry_id is None:
        return True
    line = None
    if sibling.line_id is not None:
        line = current_line(db, sibling, statement)
        if line is None:
            return True
    line_conds = []
    if line is not None:
        line_conds.append(StatementCoverage.line_id == line.id)
    event_ids = {eid for eid in (sibling.event_id, line.event_id if line is not None else None) if eid is not None}
    if event_ids:
        line_conds.append(StatementCoverage.event_id.in_(event_ids))
    if line_conds and db.execute(select(exists().where(
        StatementCoverage.statement_id == statement.id,
        StatementCoverage.status == "active",
        or_(*line_conds),
    ))).scalar_one():
        return True
    cand_ids = _candidate_entry_ids(sibling.candidates)
    if cand_ids:
        existing = db.execute(select(func.count(LedgerEntry.id)).where(LedgerEntry.id.in_(cand_ids))).scalar_one()
        if existing != len(cand_ids):
            return True
    entry_ids = cand_ids | ({sibling.entry_id} if sibling.entry_id is not None else set())
    if entry_ids and db.execute(select(exists().where(
        StatementCoverage.entry_id.in_(entry_ids),
        StatementCoverage.status == "active",
    ))).scalar_one():
        return True
    return False


def _reopen_siblings(db: Session, case: ReconciliationCase, statement: AccountStatement,
                     original: ReconciliationAction) -> list[int]:
    """Reopen the matcher siblings of the same statement that `original` superseded, ordered by id. A candidate is
    skipped when what it asks about is already answered or gone (`_sibling_stale`) or another open/proposed case of
    the same identity already exists on the statement (e.g. a reconcile ran in between and re-raised it). Reopening
    strips `superseded_by_action_id` from `context` without adding new keys so the next reconcile keeps the same
    case id (the audit row's `reopened_case_ids` is the record). Superseded proposals of those siblings are not
    restored — the next reconcile or policy pass proposes again. The statement lock held by the caller serialises
    case writers (no extra row locks)."""
    db.flush()
    candidates = db.execute(
        select(ReconciliationCase)
        .where(ReconciliationCase.statement_id == case.statement_id, ReconciliationCase.id != case.id,
               ReconciliationCase.status == "superseded",
               ReconciliationCase.context["superseded_by_action_id"].astext == str(original.id))
        .order_by(ReconciliationCase.id)).scalars().all()
    if not candidates:
        return []
    reopened: list[int] = []
    for sibling in candidates:
        if _sibling_stale(db, sibling, statement):
            continue
        same_entry = (ReconciliationCase.entry_id.is_(None) if sibling.entry_id is None
                      else ReconciliationCase.entry_id == sibling.entry_id)
        if sibling.event_id is not None:
            same_line = ReconciliationCase.event_id == sibling.event_id
        else:
            same_line = and_(
                ReconciliationCase.event_id.is_(None),
                ReconciliationCase.line_id.is_(None) if sibling.line_id is None
                else ReconciliationCase.line_id == sibling.line_id,
            )
        duplicate = db.execute(select(exists().where(
            ReconciliationCase.statement_id == sibling.statement_id, ReconciliationCase.id != sibling.id,
            ReconciliationCase.kind == sibling.kind, same_entry, same_line,
            ReconciliationCase.status.in_(OPEN_STATUSES)))).scalar_one()
        if duplicate:
            continue
        sibling.status, sibling.version, sibling.explanation = "open", sibling.version + 1, None
        sibling.resolved_by = sibling.resolved_action_id = sibling.resolved_at = None
        sibling.context = {k: v for k, v in (sibling.context or {}).items() if k != "superseded_by_action_id"}
        reopened.append(sibling.id)
        db.flush()
    return reopened


def _supersede_proposals(db: Session, case: ReconciliationCase, proposal_id: int | None, row: ReconciliationAction,
                         *, label: str, run_id, request_id) -> None:
    pending = db.execute(select(ReconciliationProposal).where(
        ReconciliationProposal.case_id == case.id, ReconciliationProposal.status == "pending",
        *([ReconciliationProposal.id != proposal_id] if proposal_id is not None else []))
        .order_by(ReconciliationProposal.id)).scalars().all()
    for proposal in pending:
        proposal.status, proposal.decided_at = "superseded", func.now()
        audit.record(db, event="proposal_superseded", actor=label, statement_id=case.statement_id, case_id=case.id,
                     action_id=row.id, run_id=run_id, request_id=request_id, detail={"proposal_id": proposal.id})


# --- revert --------------------------------------------------------------------------------------------------------

def _revertable(row: ReconciliationAction) -> Action:
    if row.action == "revert":
        raise NotRevertable("a revert cannot be reverted")
    if row.status != "applied":
        raise NotRevertable(f"action {row.id} is {row.status}")
    impl = ACTIONS.get(row.action)
    if impl is None:
        raise NotRevertable(f"unknown action {row.action}")
    return impl


def _refuse_later(db: Session, row: ReconciliationAction) -> None:
    """Ruling 14: a later applied action (not a revert) touching the same entries or groups blocks the revert; so
    does any later applied action on the same case (Multica AGENT-107), since an action that records no rows
    (`defer_next_period`, `dismiss`) would otherwise be reverted over a later resolution of its case."""
    entries = sorted(set(row.touched_entry_ids or ()) | set(row.created_entry_ids or ()))
    groups = sorted(set(row.touched_group_ids or ()))
    overlaps = [ReconciliationAction.case_id == row.case_id]  # NOT NULL
    if entries:
        overlaps += [ReconciliationAction.touched_entry_ids.overlap(entries),
                     ReconciliationAction.created_entry_ids.overlap(entries)]
    if groups:
        overlaps.append(ReconciliationAction.touched_group_ids.overlap(groups))
    later = db.execute(select(ReconciliationAction.id).where(
        ReconciliationAction.id > row.id, ReconciliationAction.status == "applied",
        ReconciliationAction.action != "revert", or_(*overlaps)).order_by(ReconciliationAction.id).limit(1)
    ).scalar_one_or_none()
    if later is not None:
        raise NotRevertable(f"later action {later}")


def _coverage_still_active(db: Session, coverage_ids: list[int]) -> None:
    if not coverage_ids:
        return
    rows = db.execute(select(StatementCoverage.id, StatementCoverage.status)
                      .where(StatementCoverage.id.in_(coverage_ids))).all()
    active = {cid for cid, status in rows if status == "active"}
    gone = sorted(set(coverage_ids) - active)
    if gone:
        raise NotRevertable(f"coverage {gone[0]} was released")


def revert_action(db: Session, *, action_id: int, actor: str, label: str,
                  request_id: str | None = None) -> ReconciliationAction:
    """Revert an applied action (module docstring); returns the new `revert` row. Raises NotRevertable 422
    (`not_revertable`: a revert, already reverted, a later action, coverage gone, the action's own refusal),
    ValidationError 422 `historical_statement`, CodedConflictError 409 (`snapshot_conflict`, `action_busy`,
    `sweep_barrier_busy`), NotFoundError. Never commits; on any error nothing is written."""
    original = db.get(ReconciliationAction, action_id)
    if original is None:
        raise NotFoundError(f"action {action_id} not found")
    impl = _revertable(original)
    case = db.get(ReconciliationCase, original.case_id)
    statement = db.get(AccountStatement, case.statement_id)
    ctx0 = _context(db, case, statement, actor=actor, label=label, run_id=None, request_id=request_id)
    targets: LockSet = impl.revert_lock_targets(ctx0, original)
    with db.begin_nested():  # the attempt savepoint (as apply_action)
        take_import_key_shared(db)
        statements = locks.lock_statements(db, [case.statement_id, *targets.statement_ids], run_id=None)
        original = locks.lock_action(db, action_id)
        impl = _revertable(original)  # re-read under the lock (ruling 25)
        case = locks.lock_case(db, original.case_id)
        statement = statements[case.statement_id]
        ctx = _context(db, case, statement, actor=actor, label=label, run_id=None, request_id=request_id)
        ctx.lock_set = targets
        if statement.mode == "historical" and original.action not in COVERAGE_ACTIONS:
            raise CodedValidationError("action", "historical_statement")
        locks.lock_account_and_barrier(db, targets, statement)
        after = original.after or {}
        expected = {"entries": after.get("entries", {}), "groups": after.get("groups", {})}
        locks.lock_rows(db, targets, expected)
        _refuse_later(db, original)
        current = snapshots.snapshot_set(db, *snapshots.ids_of(expected))
        _check_snapshots(expected, current)
        _coverage_still_active(db, after.get("coverage_ids", []))
        row = _insert(db, ReconciliationAction(
            idempotency_key=revert_key(action_id), event_id=original.event_id,
            effect_slot=check_effect_slot(f"r{action_id}"), case_id=original.case_id, action="revert",
            params={"action_id": action_id}, actor=actor, status="applied", before=current),
            indexes=(EFFECT_INDEX, KEY_INDEX),
            duplicate=lambda: NotRevertable(f"action {action_id} is already reverted"))
        _set_guc(db, row.id)
        effect = impl.invert(ctx, original)
        coverage_service.release_rows(db, after.get("coverage_ids", []), reason="revert")
        _finish(db, statements)
        original.status, original.reverted_by_action_id = "reverted", row.id
        case.status, case.version, case.explanation = "open", case.version + 1, None
        case.resolved_by = case.resolved_action_id = case.resolved_at = None
        case.context = {**(case.context or {}), "reverted_action_id": action_id}
        reopened = _reopen_siblings(db, case, statement, original)
        entry_ids, group_ids = snapshots.ids_of(expected)
        touched = sorted(set(original.touched_entry_ids or ()) | set(original.created_entry_ids or ())
                         | set(effect.touched_entry_ids))
        groups = sorted(set(original.touched_group_ids or ()) | set(effect.touched_group_ids))
        row.after = _after(db, set(entry_ids) | set(touched) | set(effect.created_entry_ids),
                           set(group_ids) | set(groups), effect.coverage_ids)
        row.touched_entry_ids, row.touched_group_ids = touched, groups
        row.created_entry_ids, row.deleted_entry_ids = (sorted(set(effect.created_entry_ids)),
                                                        sorted(set(effect.deleted_entry_ids)))
        row.inverse = effect.inverse
        audit.record(db, event="action_reverted", actor=label, statement_id=case.statement_id, case_id=case.id,
                     action_id=row.id, request_id=request_id,
                     detail={"reverted_action_id": action_id, "action": original.action, "actor": actor,
                             "coverage_ids": row.after["coverage_ids"], "reopened_case_ids": reopened})
        _recount(db, statements)
        db.flush()
        return row
