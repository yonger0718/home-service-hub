"""Put existing, separate ledger entries into one new split group, and take them out again (design: group entries
into a split, §2). Only `group_id` changes on the members: no amount, reward accrual or schedule row moves, because
nothing prices or posts from the group link. With dirty tracking on, the existing triggers add `coverage_dirty` rows
for the members and the group. Callers hold the entry and group locks; neither function commits or reads a
reconciliation case."""
from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import delete, exists, select
from sqlalchemy.orm import Session

from app.models import EinvoiceLink, EntryGroup, LedgerEntry, StatementCoverage
from app.services import entry_write_service as ews
from app.services.errors import CodedValidationError, ValidationError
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
