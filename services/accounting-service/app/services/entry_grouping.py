"""Put existing, separate ledger entries into one new split group, and take them out again (design: group entries
into a split, §2). Only `group_id` changes on the members: no amount, reward accrual or schedule row moves, because
nothing prices or posts from the group link. With dirty tracking on, the existing triggers add `coverage_dirty` rows
for the members and the group.

Two callers. The reconciliation action `group_entries` uses `group_entries` / `ungroup_entries`: its engine holds
the entry and group locks. The ledger routes `POST /splits/merge` and `POST /splits/{group_id}/release` use
`merge_entries` / `release_group`, which take their own locks in the order every group write uses (the
`entry_group` row, then the entries in one SELECT … FOR UPDATE by ascending id) and check again under them. No
function here commits or reads a reconciliation case."""
from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import delete, exists, or_, select, update
from sqlalchemy.orm import Session

from app.models import (
    AccountStatement, EinvoiceLink, EntryGroup, LedgerEntry, ReconciliationAction, StatementCoverage,
)
from app.schemas.writes import MAX_SPLIT_MEMBERS
from app.services import entry_write_service as ews
from app.services import schedule_entry_hooks
from app.services.edit_lock import assert_editable
from app.services.errors import (
    ALREADY_GROUPED,
    GROUP_SCHEDULED,
    INVOICE_LINKED,
    NOT_MERGEABLE,
    NOT_RELEASABLE,
    RETRY,
    STATEMENT_MATCHED,
    CodedConflictError,
    CodedValidationError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.services.reconciliation_actions.base import NotRevertable, schedule_rows


def _not_groupable(reason: str, entry_id: int) -> CodedValidationError:
    return CodedValidationError("entry_ids", "not_groupable", f"{reason}: entry {entry_id}")


def _ungroupable(db: Session, entry: LedgerEntry) -> str | None:
    """The preflight's first failing reason, in the spec's order; None when the entry may join a split."""
    if entry.group_id is not None:
        return "grouped"
    if entry.parent_entry_id is not None:
        return "child"
    if entry.transfer_group_id is not None:
        return "transfer"
    if db.execute(select(exists().where(LedgerEntry.parent_entry_id == entry.id))).scalar_one():
        return "children"
    if entry.source == "schedule" or any(schedule_rows(db, [entry.id])):
        return "scheduled"
    if entry.kind not in ews.EDITABLE_KINDS:
        return entry.kind
    if db.execute(select(exists().where(StatementCoverage.entry_id == entry.id,
                                        StatementCoverage.status == "active"))).scalar_one():
        return "covered"
    return None


def group_entries(db: Session, entry_ids: Sequence[int]) -> EntryGroup:
    """One new split group over the entries (two or more, distinct); name and merchant come from the lowest id."""
    ids = list(entry_ids)
    if len(ids) < 2:
        raise ValidationError("entry_ids", "a split groups at least two entries")
    if len(set(ids)) != len(ids):
        raise ValidationError("entry_ids", "entry_ids repeat an entry")
    members = []
    for entry_id in sorted(ids):
        entry = db.get(LedgerEntry, entry_id)
        if entry is None:
            raise ValidationError("entry_ids", f"entry {entry_id} not found")
        reason = _ungroupable(db, entry)
        if reason is not None:
            raise _not_groupable(reason, entry.id)
        ews.assert_entry_editable(db, entry)
        members.append(entry)
    first = members[0]
    group = EntryGroup(kind="split", name=first.name, merchant=first.merchant, description=None)
    db.add(group)
    db.flush()
    for entry in members:
        entry.group_id = group.id
    db.flush()
    return group


def ungroup_entries(db: Session, group_id: int, entry_ids: Sequence[int]) -> None:
    """Undo `group_entries`: the group's top-level members must be exactly `entry_ids`, and no e-invoice may be linked
    to the group (the link's `group_id` cascades on the delete and no snapshot holds links: it would be lost)."""
    current = set(db.scalars(select(LedgerEntry.id).where(LedgerEntry.group_id == group_id,
                                                          LedgerEntry.parent_entry_id.is_(None))))
    if current != set(entry_ids):
        raise NotRevertable(f"group {group_id} no longer holds exactly the entries it was made from")
    if db.execute(select(exists().where(EinvoiceLink.group_id == group_id))).scalar_one():
        raise NotRevertable(f"an e-invoice is linked to group {group_id}")
    for entry in db.scalars(select(LedgerEntry).where(LedgerEntry.id.in_(current))):
        entry.group_id = None
    db.flush()
    db.execute(delete(EntryGroup).where(EntryGroup.id == group_id))
    db.flush()


# --- the ledger routes: POST /splits/merge and POST /splits/{group_id}/release ----------------------------------------

MERGE_SPAN_DAYS = 7  # the entry dates of one merge lie at most this many days apart

MATCHED = "A statement line is matched to these records; release the match before their group changes."
RELEASE_BY_ACTION = (
    "A match made by a reconciliation action (action_id is set) is released by reverting that action: "
    "POST /reconciliation/actions/{action_id}/revert (in the app: 提醒中心 › 待處理 › 已處理 › 撤銷, which lists "
    "the last 50 actions)."
)
RELEASE_BY_RUN = (
    "A match the reconciliation run made by itself (action_id is null) has no release route and no screen today."
)
UNLINK_INVOICE = (
    "Unlink the e-invoice first with POST /einvoices/{invoice_id}/unlink (in the app: 解除連結 on the e-invoice "
    "card of any record of the group), or link it to one record instead."
)


@dataclass(frozen=True)
class Merged:
    """`merge_entries`: the new group, its members (ascending id) and the fields it was given. Releasing
    `group_id` undoes the merge."""

    group_id: int
    member_ids: list[int]
    name: str | None
    merchant: str | None
    description: str | None


@dataclass(frozen=True)
class Released:
    """`release_group`: the group that is gone, its former fields and its former top-level members (ascending id):
    what `merge_entries` needs to build it again. `remergeable` is False when that merge would be refused (the
    members are in several currencies, their dates lie more than MERGE_SPAN_DAYS apart, or there are more than
    MAX_SPLIT_MEMBERS of them)."""

    group_id: int
    member_ids: list[int]
    name: str | None
    merchant: str | None
    description: str | None
    remergeable: bool


def _matches(db: Session, entry_ids: Sequence[int], group_id: int | None = None) -> list[dict]:
    """The active statement matches of the entries, of their fee / discount children and (release) of the group:
    one item per coverage row, ids only. `account_id` and `statement_id` address the statement page;
    `action_id` is the applied reconciliation action that holds the match (reverting it releases the match), null
    for a match the reconciliation run made by itself."""
    ids = sorted(entry_ids)
    related = ids + list(db.scalars(
        select(LedgerEntry.id).where(LedgerEntry.parent_entry_id.in_(ids)).order_by(LedgerEntry.id)))
    claimed = StatementCoverage.entry_id.in_(related)
    if group_id is not None:
        claimed = or_(claimed, StatementCoverage.group_id == group_id)
    rows = db.execute(
        select(StatementCoverage.id, StatementCoverage.entry_id, StatementCoverage.group_id,
               StatementCoverage.statement_id, StatementCoverage.line_id, AccountStatement.account_id)
        .join(AccountStatement, AccountStatement.id == StatementCoverage.statement_id)
        .where(StatementCoverage.status == "active", claimed)
        .order_by(StatementCoverage.id)).all()
    if not rows:
        return []
    holders: dict[int, int] = {}  # coverage id → the newest applied action whose effect holds it
    matched = sorted({row.entry_id for row in rows if row.entry_id is not None})
    if matched:
        for action_id, after in db.execute(
                select(ReconciliationAction.id, ReconciliationAction.after)
                .where(ReconciliationAction.status == "applied", ReconciliationAction.action != "revert",
                       ReconciliationAction.touched_entry_ids.overlap(matched))
                .order_by(ReconciliationAction.id)):
            for coverage_id in (after or {}).get("coverage_ids", []):
                holders[coverage_id] = action_id
    return [{"entry_id": row.entry_id, "group_id": row.group_id, "account_id": row.account_id,
             "statement_id": row.statement_id, "line_id": row.line_id, "action_id": holders.get(row.id)}
            for row in rows]


def _refuse_matched(db: Session, entry_ids: Sequence[int], group_id: int | None = None) -> None:
    """409 `statement_matched` when a statement line is matched to one of the rows: changing `group_id` would make
    the match stale at the next sweep, so the owner releases it first. The detail is JSON: `matches` (`_matches`)
    and `how`, the way each kind of match is released today."""
    matches = _matches(db, entry_ids, group_id)
    if not matches:
        return
    how = [MATCHED]
    if any(match["action_id"] is not None for match in matches):
        how.append(RELEASE_BY_ACTION)
    if any(match["action_id"] is None for match in matches):
        how.append(RELEASE_BY_RUN)
    raise CodedConflictError(STATEMENT_MATCHED, json.dumps({"matches": matches, "how": " ".join(how)},
                                                            ensure_ascii=False))


def _member_refusal(entry: LedgerEntry) -> str | None:
    """Why a row can be neither merged nor released, from its own columns: a fee / discount child, a transfer leg,
    or a kind outside `EDITABLE_KINDS` (reward, interest, fee, discount, refund, balance adjustment)."""
    if entry.parent_entry_id is not None:
        return "child"
    if entry.transfer_group_id is not None or entry.kind in ("transfer_out", "transfer_in"):
        return "transfer"
    if entry.kind not in ews.EDITABLE_KINDS:
        return "kind"
    return None


def _set_refusal(entries: Sequence[LedgerEntry]) -> tuple[str, str] | None:
    """Why these rows cannot be one merge: several currencies, or entry dates too far apart."""
    currencies = sorted({entry.currency for entry in entries})
    if len(currencies) > 1:
        return "currency", f"the entries are in {', '.join(currencies)}; one merge holds one currency"
    first, last = min(e.entry_date for e in entries), max(e.entry_date for e in entries)
    if (last - first).days > MERGE_SPAN_DAYS:
        return "date_span", (f"the entry dates run from {first.isoformat()} to {last.isoformat()}; "
                             f"one merge spans at most {MERGE_SPAN_DAYS} days")
    return None


def _refuse_merge(db: Session, entries: Sequence[LedgerEntry]) -> None:
    """The merge refusals in order, on the unlocked read and again on the locked rows: a row already in a group →
    `already_grouped`; a child, a transfer leg or a system kind, a row a schedule posted or a posted period lists,
    several currencies, dates more than MERGE_SPAN_DAYS apart → `not_mergeable`; an imported row before cutover →
    `locked_until_cutover`; a statement match → `statement_matched`. A fee / discount child of a member stays with
    its parent (it carries no `group_id`); a settled or settling row is accepted, nothing is rewritten."""
    for entry in entries:
        if entry.group_id is not None:
            raise CodedConflictError(ALREADY_GROUPED, f"entry {entry.id} already belongs to group {entry.group_id}")
    for entry in entries:
        reason = _member_refusal(entry)
        if reason is not None:
            detail = f"entry {entry.id} ({entry.kind})" if reason == "kind" else f"entry {entry.id}"
            raise CodedConflictError(NOT_MERGEABLE, f"{reason}: {detail}")
    scheduled = {entry.id for entry in entries if entry.source == "schedule"}
    if not scheduled and any(schedule_rows(db, [entry.id for entry in entries])):
        scheduled = {entry.id for entry in entries if any(schedule_rows(db, [entry.id]))}
    if scheduled:
        raise CodedConflictError(NOT_MERGEABLE, f"scheduled: entry {min(scheduled)}")
    refusal = _set_refusal(entries)
    if refusal is not None:
        raise CodedConflictError(NOT_MERGEABLE, f"{refusal[0]}: {refusal[1]}")
    for entry in entries:
        ews.assert_entry_editable(db, entry)
    _refuse_matched(db, [entry.id for entry in entries])


def merge_entries(db: Session, entry_ids: Sequence[int], *, fields: dict | None = None) -> Merged:
    """POST /splits/merge: put 2 to MAX_SPLIT_MEMBERS existing top-level entries into one new `split` group. Only
    `group_id` is written on them; nothing is repriced, re-dated or deleted. `fields` may carry `name`, `merchant`
    and `description` for the group (the undo of a release passes what the release answered); a key it does not
    carry falls back to the lowest-id member's name / merchant and no description, as `group_entries` does.

    Phases: the unlocked read and its refusals (so no lock is ever taken on a grouped row or a transfer leg without
    its group or its other leg) → the entries FOR UPDATE in one statement by ascending id → the same refusals on the
    locked rows (a concurrent merge of one of them then answers `already_grouped`, a concurrent match
    `statement_matched`); a row deleted meanwhile is 409 `retry`. Reconcile takes its entry locks NOWAIT before it
    claims, so no match can land between the check and the commit. Raises NotFoundError for an unknown id."""
    ids = sorted(set(entry_ids))
    if len(ids) != len(entry_ids):
        raise ValidationError("entry_ids", "an entry is listed twice")
    if not 2 <= len(ids) <= MAX_SPLIT_MEMBERS:
        raise ValidationError("entry_ids", f"a merge takes 2 to {MAX_SPLIT_MEMBERS} entries")
    found = {entry.id: entry for entry in db.scalars(select(LedgerEntry).where(LedgerEntry.id.in_(ids)))}
    for entry_id in ids:
        if entry_id not in found:
            raise NotFoundError(f"entry {entry_id} not found")
    _refuse_merge(db, [found[entry_id] for entry_id in ids])
    locked = list(db.scalars(
        select(LedgerEntry).where(LedgerEntry.id.in_(ids)).order_by(LedgerEntry.id)
        .with_for_update().execution_options(populate_existing=True)))
    if [entry.id for entry in locked] != ids:
        raise CodedConflictError(RETRY, "an entry of the merge was deleted concurrently; read the entries again")
    _refuse_merge(db, locked)
    fields = fields or {}
    group = EntryGroup(
        kind="split",
        name=fields["name"] if "name" in fields else locked[0].name,
        merchant=fields["merchant"] if "merchant" in fields else locked[0].merchant,
        description=fields.get("description"),
    )
    db.add(group)
    db.flush()
    for entry in locked:
        entry.group_id = group.id
    db.flush()
    return Merged(group.id, ids, group.name, group.merchant, group.description)


def _group_rows(db: Session, group_id: int, *, lock: bool) -> list[LedgerEntry]:
    """Every row carrying the group id (a release clears them all), ascending id; FOR UPDATE with `lock`."""
    query = select(LedgerEntry).where(LedgerEntry.group_id == group_id).order_by(LedgerEntry.id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return list(db.scalars(query))


def _refuse_scheduled_group(db: Session, group_id: int) -> None:
    """409 `group_scheduled` naming the posted period that lists a member (as every split write, D29)."""
    try:
        schedule_entry_hooks.assert_group_not_scheduled(db, group_id)
    except ConflictError as exc:
        raise CodedConflictError(GROUP_SCHEDULED, str(exc)) from exc


def release_group(db: Session, group_id: int) -> Released:
    """POST /splits/{group_id}/release: take every member out of a `split` group and delete the group row. No entry
    is deleted, repriced or re-dated; the group's non-blank name and merchant fill the members' blank ones, as a
    dissolve does for its survivor (a report reads the group's merchant for a member without one). The answer
    carries what `merge_entries` needs to build the group again; the group id and the group's `moze_id` are not
    restored by that.

    Refused: 404 for a missing group and for any kind but `split` (installments and reward claims are never
    released); 409 `group_scheduled`; 409 `locked_until_cutover`; 409 `not_releasable` when a row of the group is a
    transfer leg, a system kind or a child (a merge could not take such a row back, so the release would not be
    reversible); 409 `statement_matched` when a line is matched to the group, a member or a member's child; 409
    `invoice_linked` when an e-invoice is linked to the group (the link is ON DELETE CASCADE: deleting the group
    would drop it silently). Phases: unlocked read → the group row FOR UPDATE → its rows FOR UPDATE by ascending id
    → every check again under the locks; a member set that moved since the unlocked read is 409 `retry`. The group
    lock also keeps a new e-invoice link or group match from landing before the commit (both reference the row)."""
    group = db.get(EntryGroup, group_id)
    if group is None:
        raise NotFoundError(f"split {group_id} not found")
    _refuse_scheduled_group(db, group_id)  # before the kind check, as every split route
    if group.kind != "split":
        raise NotFoundError(f"split {group_id} not found")
    assert_editable(group)
    seen = [row.id for row in _group_rows(db, group_id, lock=False)]
    group = ews.lock_group(db, group_id)
    if group is None or group.kind != "split":
        raise NotFoundError(f"split {group_id} not found")
    rows = _group_rows(db, group_id, lock=True)
    if [row.id for row in rows] != seen:
        raise CodedConflictError(RETRY, f"split {group_id} changed concurrently; read it again")
    assert_editable(group)
    for row in rows:
        assert_editable(row)
    _refuse_scheduled_group(db, group_id)
    for row in rows:
        reason = _member_refusal(row)
        if reason is not None:
            detail = f"entry {row.id} ({row.kind})" if reason == "kind" else f"entry {row.id}"
            raise CodedConflictError(NOT_RELEASABLE, f"{reason}: {detail}")
    ids = [row.id for row in rows]
    _refuse_matched(db, ids, group_id)
    invoice_id = db.scalar(select(EinvoiceLink.invoice_id).where(EinvoiceLink.group_id == group_id))
    if invoice_id is not None:
        raise CodedConflictError(INVOICE_LINKED, json.dumps(
            {"group_id": group_id, "invoice_id": invoice_id, "how": UNLINK_INVOICE}, ensure_ascii=False))
    out = Released(group_id, ids, group.name, group.merchant, group.description,
                   remergeable=2 <= len(rows) <= MAX_SPLIT_MEMBERS and _set_refusal(rows) is None)
    for field, value in (("name", group.name), ("merchant", group.merchant)):
        if ews.is_blank(value):
            continue
        for row in rows:
            if ews.is_blank(getattr(row, field)):
                setattr(row, field, value)
    db.flush()
    db.execute(update(LedgerEntry).where(LedgerEntry.group_id == group_id).values(group_id=None)
               .execution_options(synchronize_session=False))
    db.execute(delete(EntryGroup).where(EntryGroup.id == group_id))
    db.expire_all()
    return out
