"""Put existing, separate ledger entries into one new split group, and take them out again (design: group entries
into a split, §2). Only `group_id` changes on the members: no amount, reward accrual or schedule row moves, because
nothing prices or posts from the group link. With dirty tracking on, the existing triggers add `coverage_dirty` rows
for the members and the group.

Two callers. The reconciliation action `group_entries` uses `group_entries` / `ungroup_entries`: its engine holds
the entry and group locks. The ledger routes `POST /splits/merge` and `POST /splits/{group_id}/release` use
`merge_entries` / `release_group`, which take their own locks in the order every group write uses (the
`entry_group` row, then the entries in one SELECT … FOR UPDATE by ascending id) and check again under them. With the
owner's confirmation they first release the automatic statement matches that stand in the way, in the same
transaction, under the statement rows taken NOWAIT before any group or entry lock. After the entries they lock the
entries' fee / discount children (`_lock_children`), because a statement match can sit on a child alone. No function
here commits or reads a reconciliation case."""
from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from psycopg2.errors import LockNotAvailable
from sqlalchemy import delete, exists, or_, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.models import (
    AccountStatement, EinvoiceLink, EntryGroup, LedgerEntry, ReconciliationAction, StatementCoverage, StatementLine,
)
from app.schemas.writes import MAX_SPLIT_MEMBERS
from app.services import coverage_service, schedule_entry_hooks
from app.services import entry_write_service as ews
from app.services.edit_lock import assert_editable
from app.services.errors import (
    ALREADY_GROUPED,
    GROUP_SCHEDULED,
    INVOICE_LINKED,
    MATCHES_UNCONFIRMED,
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
from app.services.statements import retired
from app.services.statements.matching import GROUP_SET_SIZES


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
CONFIRM = "release_matches"  # the query parameter that confirms the release of the automatic matches

MATCHED = "A statement line is matched to these records by the owner or the policy; release the match first."
RELEASE_BY_ACTION = (
    "A match held by a reconciliation action (action_id is set) is released by reverting that action: "
    "POST /reconciliation/actions/{action_id}/revert (in the app: 提醒中心 › 待處理 › 已處理 › 撤銷, which lists "
    "the last 50 actions)."
)
RELEASE_NOT_FOUND = (
    "A match of that kind whose action cannot be found (action_id is null) has no release route and no screen today."
)
UNLINK_INVOICE = (
    "Unlink the e-invoice first with POST /einvoices/{invoice_id}/unlink (in the app: 解除連結 on the e-invoice "
    "card of any record of the group), or link it to one record instead."
)


@dataclass(frozen=True)
class Merged:
    """`merge_entries`: the new group, its members (ascending id), the fields it was given and the statement matches
    the merge released (`_released`; empty without the confirmation). Releasing `group_id` undoes the merge; it does
    not bring a released match back, the next reconciliation run decides that."""

    group_id: int
    member_ids: list[int]
    name: str | None
    merchant: str | None
    description: str | None
    released_matches: list[dict]


@dataclass(frozen=True)
class Released:
    """`release_group`: the group that is gone, its former fields and its former top-level members (ascending id):
    what `merge_entries` needs to build it again. `remergeable` is False when that merge would be refused (the
    members are in several currencies, their dates lie more than MERGE_SPAN_DAYS apart, or there are more than
    MAX_SPLIT_MEMBERS of them). `filled`: the members whose blank `name` or `merchant` took the group's value, one
    `{"entry_id", "fields"}` each (a merge does not blank them again). `released_matches`: as on `Merged`."""

    group_id: int
    member_ids: list[int]
    name: str | None
    merchant: str | None
    description: str | None
    remergeable: bool
    filled: list[dict]
    released_matches: list[dict]


@dataclass(frozen=True)
class MatchedLine:
    """One statement line with an active match that a merge or a release would make stale: every active coverage
    row of the line (a line is claimed and released as a whole). `automatic`: every row is the reconciliation run's
    own (`match_kind` auto) and no applied reconciliation action holds it; the next run derives such a match again
    from the ledger, so it may be released. `group_level`: the line is matched to the group being released;
    `member_ids`: the top-level records the line is matched to (its rows that are not a fee / discount child)."""

    statement_id: int
    account_id: int
    line_id: int
    rows: tuple[dict, ...]  # {"entry_id", "group_id", "action_id"}, coverage id order
    automatic: bool
    group_level: bool
    member_ids: tuple[int, ...]


def _matched_lines(db: Session, entry_ids: Sequence[int], group_id: int | None = None) -> list[MatchedLine]:
    """The statement lines matched to the entries, to their fee / discount children or (release) to the group, by
    (statement, line) id. `action_id` of a row is the newest applied reconciliation action whose effect holds that
    coverage row (reverting it releases the match), else None."""
    ids = sorted(entry_ids)
    related = ids + list(db.scalars(
        select(LedgerEntry.id).where(LedgerEntry.parent_entry_id.in_(ids)).order_by(LedgerEntry.id)))
    claimed = StatementCoverage.entry_id.in_(related)
    if group_id is not None:
        claimed = or_(claimed, StatementCoverage.group_id == group_id)
    line_ids = sorted(set(db.scalars(
        select(StatementCoverage.line_id).where(StatementCoverage.status == "active", claimed))))
    if not line_ids:
        return []
    rows = db.execute(
        select(StatementCoverage.id, StatementCoverage.entry_id, StatementCoverage.group_id,
               StatementCoverage.statement_id, StatementCoverage.line_id, StatementCoverage.match_kind,
               StatementCoverage.role, AccountStatement.account_id)
        .join(AccountStatement, AccountStatement.id == StatementCoverage.statement_id)
        .where(StatementCoverage.status == "active", StatementCoverage.line_id.in_(line_ids))
        .order_by(StatementCoverage.statement_id, StatementCoverage.line_id, StatementCoverage.id)).all()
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
    by_line: dict[tuple[int, int, int], list] = {}
    for row in rows:
        by_line.setdefault((row.statement_id, row.account_id, row.line_id), []).append(row)
    return [MatchedLine(
        statement_id=statement_id, account_id=account_id, line_id=line_id,
        rows=tuple({"entry_id": row.entry_id, "group_id": row.group_id, "action_id": holders.get(row.id)}
                   for row in found),
        automatic=all(row.match_kind == "auto" and row.id not in holders for row in found),
        group_level=group_id is not None and any(row.group_id == group_id for row in found),
        member_ids=tuple(sorted({row.entry_id for row in found if row.role != "child" and row.entry_id is not None})),
    ) for (statement_id, account_id, line_id), found in by_line.items()]


def _preview(db: Session, lines: Sequence[MatchedLine]) -> dict:
    """The body of 409 `matches_unconfirmed`: the automatic matches a confirmed call releases, one item per
    statement line (`count` of them), with the statement's date (its closing date, else the end of its period), the
    line's posting date and its signed amount (the ledger's sign: a purchase is negative) in the statement's
    currency. `back_to_inbox`: the line is matched to two or more records of the group being released, on a live
    statement; apart, no single one of them equals the line, so the next run is expected to open it as unmatched (a
    historical statement writes no case: there the line just stays unmatched). `no_group_hint`: such a line whose
    records the inbox cannot offer to put together again, because 併入拆帳 (`matching.GROUP_SET_SIZES`,
    `group_reading`, `_group_plain`) lists only 2 or 3 records of one account and one entry date, none with a fee /
    discount child. The line may then come back as a plain bank-only question, which a `record` rule the owner
    taught may answer by booking a new entry beside the former members (another record or another set may still
    match it). The flag is one-sided: true rules out the hint for this set as it is, false means only that the
    records have the shape the hint needs, not that a hint will appear (the matcher's other conditions are not
    run here).
    `rematch_may_differ` is always true: the next run matches from the ledger as it then is, and may match another
    record or none."""
    statements = {row.id: row for row in db.scalars(
        select(AccountStatement).where(AccountStatement.id.in_({line.statement_id for line in lines})))}
    printed = {row.id: row for row in db.scalars(
        select(StatementLine).where(StatementLine.id.in_({line.line_id for line in lines})))}
    member_ids = sorted({entry_id for line in lines if line.group_level for entry_id in line.member_ids})
    shape = {row.id: (row.account_id, row.entry_date) for row in db.execute(
        select(LedgerEntry.id, LedgerEntry.account_id, LedgerEntry.entry_date)
        .where(LedgerEntry.id.in_(member_ids)))} if member_ids else {}
    parents = set(db.scalars(select(LedgerEntry.parent_entry_id)
                             .where(LedgerEntry.parent_entry_id.in_(member_ids)))) if member_ids else set()
    matches = []
    for line in lines:
        statement, row = statements[line.statement_id], printed[line.line_id]
        back = line.group_level and len(line.member_ids) > 1 and statement.mode == "live"
        offered = (len(line.member_ids) in GROUP_SET_SIZES and len({shape.get(i) for i in line.member_ids}) == 1
                   and not parents & set(line.member_ids))
        matches.append({
            "statement_id": statement.id, "account_id": statement.account_id,
            "statement_date": (statement.closing_date or statement.period_end).isoformat(),
            "line_id": row.id, "line_date": row.posted_date.isoformat(), "amount": str(row.flow_amount),
            "currency": statement.currency, "group_level": line.group_level,
            "back_to_inbox": back, "no_group_hint": back and not offered,
            "rows": [{"entry_id": item["entry_id"], "group_id": item["group_id"]} for item in line.rows],
        })
    return {"count": len(matches), "matches": matches, "rematch_may_differ": True,
            "back_to_inbox": sum(1 for match in matches if match["back_to_inbox"]),
            "no_group_hint": sum(1 for match in matches if match["no_group_hint"]), "confirm": CONFIRM}


def _releasable(db: Session, entry_ids: Sequence[int], group_id: int | None, *, confirmed: bool) -> list[MatchedLine]:
    """The matched lines a merge or a release has to release first, or a refusal. Changing `group_id` makes a match
    stale at the next sweep, so no match is left to go silently:

    - a line the owner or the policy matched (any row not `automatic`) → 409 `statement_matched`: JSON with those
      rows (`matches`: entry, group, account, statement, line, action), `also_automatic` (how many other lines an
      automatic match holds) and `how`. Nothing is released, whether confirmed or not;
    - only automatic matches and no confirmation → 409 `matches_unconfirmed` with the preview (`_preview`);
    - only automatic matches and `confirmed` → the lines, for `_release_lines`."""
    lines = _matched_lines(db, entry_ids, group_id)
    owned = [line for line in lines if not line.automatic]
    if owned:
        matches = [{"entry_id": row["entry_id"], "group_id": row["group_id"], "account_id": line.account_id,
                    "statement_id": line.statement_id, "line_id": line.line_id, "action_id": row["action_id"]}
                   for line in owned for row in line.rows]
        how = [MATCHED]
        if any(match["action_id"] is not None for match in matches):
            how.append(RELEASE_BY_ACTION)
        if any(match["action_id"] is None for match in matches):
            how.append(RELEASE_NOT_FOUND)
        raise CodedConflictError(STATEMENT_MATCHED, json.dumps(
            {"matches": matches, "also_automatic": len(lines) - len(owned), "how": " ".join(how)},
            ensure_ascii=False))
    if lines and not confirmed:
        raise CodedConflictError(MATCHES_UNCONFIRMED, json.dumps(_preview(db, lines), ensure_ascii=False))
    return lines


def _lock_statements(db: Session, statement_ids: set[int]) -> dict[int, AccountStatement]:
    """The statement rows of the matches a confirmed call releases, FOR UPDATE NOWAIT in ascending id order, before
    any group or entry lock (the order reconcile and the reconciliation actions use: statement, then groups, then
    entries). NOWAIT inside a savepoint, because a reconcile that holds one of them may itself be about to write
    another statement's row, and waiting could close a cycle: a held row is 409 `retry` and the session stays
    usable. While these are held no reconcile, sweep, revision or action of those statements runs."""
    ids = sorted(statement_ids)
    if not ids:
        return {}
    try:
        with db.begin_nested():
            rows = db.scalars(select(AccountStatement).where(AccountStatement.id.in_(ids))
                              .order_by(AccountStatement.id).with_for_update(nowait=True)
                              .execution_options(populate_existing=True))
            return {row.id: row for row in rows}
    except OperationalError as exc:
        if isinstance(exc.orig, LockNotAvailable):
            raise CodedConflictError(RETRY, "a statement of these matches is being reconciled; try again") from exc
        raise


def _release_lines(db: Session, lines: Sequence[MatchedLine], statements: dict[int, AccountStatement],
                   reason: str) -> list[dict]:
    """Release the automatic matches of `lines` the way the owner's `unmatch` action does: every active coverage row
    of each line goes stale (`coverage_service.release_line`: a line is released as a whole, so its claim stays
    conserved), each statement that is not retired is flagged `needs_recheck` (only a completed reconcile clears it)
    and its counts are taken again. No scan runs here: the next reconciliation batch (the worker's sweep, or
    `POST /accounts/{id}/statements/{statement_id}/reconcile`) matches those lines again from the ledger and opens a
    case for a line it cannot match. The caller holds the statement rows (`_lock_statements`) and, after them, the
    group and entry rows; a match on a statement it does not hold appeared since its unlocked read → 409 `retry`.
    Returns one item per released coverage row (ids only; `account_id` and `statement_id` address the reconcile
    route), for the answer and the log."""
    if not lines:
        return []
    if not {line.statement_id for line in lines} <= set(statements):
        raise CodedConflictError(RETRY, "the statement matches of these records changed concurrently; try again")
    released = []
    for line in lines:
        coverage_service.release_line(db, statements[line.statement_id], line.line_id, reason=reason)
        released += [{"entry_id": row["entry_id"], "group_id": row["group_id"], "account_id": line.account_id,
                      "statement_id": line.statement_id, "line_id": line.line_id} for row in line.rows]
    for statement_id in sorted({line.statement_id for line in lines}):
        statement = statements[statement_id]
        if not retired.is_retired(db, statement_id):
            statement.needs_recheck = True
        coverage_service._recount(db, statement)  # matched_count follows the released lines
    db.flush()
    return released


def _lock_children(db: Session, parent_ids: Sequence[int]) -> None:
    """The fee / discount children of the locked rows, FOR UPDATE in one statement by ascending id, before the last
    read of the statement matches. A match can land on a child without its parent's row lock: reconcile reaches the
    unmatched child of a record another statement already holds through that record as a carrier and locks the child
    only (`reconciliation_service._carriers`). Waiting here lets that reconcile commit, so the read that follows sees
    its match (released with the others when its statement is held, else 409 `retry`); a reconcile or an action that
    comes later finds the child held and yields (`reconcile_busy`, `action_busy`). Parent first, then child, is the
    order every writer that waits has: an entry edit, a split rewrite and a delete write the children under the
    parent's lock; a child deleted by itself, or held by the reward posting job as an accrual's source, is followed
    by accrual windows and reward rows only, and a reward row is refused here before any lock; reconcile and the
    reconciliation actions never wait on a ledger row. A new child cannot appear meanwhile: its insert needs a key
    share on the locked parent. Taken before the first write, so no dirty-barrier share is held while waiting."""
    ids = sorted(parent_ids)
    if ids:
        db.execute(select(LedgerEntry.id).where(LedgerEntry.parent_entry_id.in_(ids))
                   .order_by(LedgerEntry.id).with_for_update()).all()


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


def _refuse_merge(db: Session, entries: Sequence[LedgerEntry], *, confirmed: bool) -> list[MatchedLine]:
    """The merge refusals in order, on the unlocked read and again on the locked rows: a row already in a group →
    `already_grouped`; a child, a transfer leg or a system kind, a row a schedule posted or a posted period lists,
    several currencies, dates more than MERGE_SPAN_DAYS apart → `not_mergeable`; an imported row before cutover →
    `locked_until_cutover`; last, the statement matches (`_releasable`: `statement_matched`, `matches_unconfirmed`,
    or the automatic matches to release), so the preview is offered only for a merge that would go through. A fee /
    discount child of a member stays with its parent (it carries no `group_id`); a settled or settling row is
    accepted, nothing is rewritten."""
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
    return _releasable(db, [entry.id for entry in entries], None, confirmed=confirmed)


def merge_entries(db: Session, entry_ids: Sequence[int], *, fields: dict | None = None,
                  release_matches: bool = False) -> Merged:
    """POST /splits/merge: put 2 to MAX_SPLIT_MEMBERS existing top-level entries into one new `split` group. Only
    `group_id` is written on them; nothing is repriced, re-dated or deleted. `fields` may carry `name`, `merchant`
    and `description` for the group (the undo of a release passes what the release answered); a key it does not
    carry falls back to the lowest-id member's name / merchant and no description, as `group_entries` does.
    `release_matches` (the owner's confirmation of the 409 `matches_unconfirmed` preview): the automatic statement
    matches of the entries are released in this transaction, before the group is written (`_release_lines`); a
    failure at any step leaves nothing written, since nothing here commits.

    Phases: the unlocked read and its refusals (so no lock is ever taken on a grouped row or a transfer leg without
    its group or its other leg) → with matches to release, their statement rows NOWAIT (`_lock_statements`) → the
    entries FOR UPDATE in one statement by ascending id → their fee / discount children the same way
    (`_lock_children`) → the same refusals on the locked rows (a concurrent merge of one of them then answers
    `already_grouped`, a concurrent owner match `statement_matched`); a row deleted meanwhile is 409 `retry`. The
    matches are read again under the locks: the confirmed call releases the automatic matches that are there then,
    not the previewed list (the answer names them), and refuses when one is no longer automatic. Reconcile and the
    reconciliation actions take the rows they claim NOWAIT, the entries and the children alike, so no match can land
    on a held row between that read and the commit. Raises NotFoundError for an unknown id."""
    ids = sorted(set(entry_ids))
    if len(ids) != len(entry_ids):
        raise ValidationError("entry_ids", "an entry is listed twice")
    if not 2 <= len(ids) <= MAX_SPLIT_MEMBERS:
        raise ValidationError("entry_ids", f"a merge takes 2 to {MAX_SPLIT_MEMBERS} entries")
    found = {entry.id: entry for entry in db.scalars(select(LedgerEntry).where(LedgerEntry.id.in_(ids)))}
    for entry_id in ids:
        if entry_id not in found:
            raise NotFoundError(f"entry {entry_id} not found")
    lines = _refuse_merge(db, [found[entry_id] for entry_id in ids], confirmed=release_matches)
    statements = _lock_statements(db, {line.statement_id for line in lines})
    locked = list(db.scalars(
        select(LedgerEntry).where(LedgerEntry.id.in_(ids)).order_by(LedgerEntry.id)
        .with_for_update().execution_options(populate_existing=True)))
    if [entry.id for entry in locked] != ids:
        raise CodedConflictError(RETRY, "an entry of the merge was deleted concurrently; read the entries again")
    _lock_children(db, ids)
    lines = _refuse_merge(db, locked, confirmed=release_matches)
    released = _release_lines(db, lines, statements, "split:merge")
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
    return Merged(group.id, ids, group.name, group.merchant, group.description, released)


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


def _refuse_release(db: Session, group: EntryGroup, rows: Sequence[LedgerEntry], *,
                    confirmed: bool) -> list[MatchedLine]:
    """The release refusals in order, on the unlocked read and again under the locks: `locked_until_cutover`;
    `group_scheduled`; `not_releasable` (a transfer leg, a system kind or a child among the rows); `invoice_linked`;
    last, the statement matches of the group, its rows and their children (`_releasable`), so the preview is offered
    only for a release that would go through."""
    assert_editable(group)
    for row in rows:
        assert_editable(row)
    _refuse_scheduled_group(db, group.id)
    for row in rows:
        reason = _member_refusal(row)
        if reason is not None:
            detail = f"entry {row.id} ({row.kind})" if reason == "kind" else f"entry {row.id}"
            raise CodedConflictError(NOT_RELEASABLE, f"{reason}: {detail}")
    invoice_id = db.scalar(select(EinvoiceLink.invoice_id).where(EinvoiceLink.group_id == group.id))
    if invoice_id is not None:
        raise CodedConflictError(INVOICE_LINKED, json.dumps(
            {"group_id": group.id, "invoice_id": invoice_id, "how": UNLINK_INVOICE}, ensure_ascii=False))
    return _releasable(db, [row.id for row in rows], group.id, confirmed=confirmed)


def release_group(db: Session, group_id: int, *, release_matches: bool = False) -> Released:
    """POST /splits/{group_id}/release: take every member out of a `split` group and delete the group row. No entry
    is deleted, repriced or re-dated; the group's non-blank name and merchant fill the members' blank ones, as a
    dissolve does for its survivor (a report reads the group's merchant for a member without one). The answer
    carries what `merge_entries` needs to build the group again; the group id and the group's `moze_id` are not
    restored by that, and neither is a released match. `release_matches`: as on `merge_entries`.

    Refused: 404 for a missing group and for any kind but `split` (installments and reward claims are never
    released); 409 `group_scheduled`; 409 `locked_until_cutover`; 409 `not_releasable` when a row of the group is a
    transfer leg, a system kind or a child (a merge could not take such a row back, so the release would not be
    reversible); 409 `invoice_linked` when an e-invoice is linked to the group (the link is ON DELETE CASCADE:
    deleting the group would drop it silently); 409 `statement_matched` / `matches_unconfirmed` for a line matched
    to the group, a member or a member's child (`_releasable`). Phases: unlocked read and refusals → with matches to
    release, their statement rows NOWAIT → the group row FOR UPDATE → its rows FOR UPDATE by ascending id → their
    fee / discount children the same way (`_lock_children`) → every refusal again under the locks; a member set
    that moved since the unlocked read is 409 `retry`. The group lock
    also keeps a new e-invoice link or group match from landing before the commit (both reference the row)."""
    group = db.get(EntryGroup, group_id)
    if group is None:
        raise NotFoundError(f"split {group_id} not found")
    _refuse_scheduled_group(db, group_id)  # before the kind check, as every split route
    if group.kind != "split":
        raise NotFoundError(f"split {group_id} not found")
    unlocked = _group_rows(db, group_id, lock=False)
    seen = [row.id for row in unlocked]
    lines = _refuse_release(db, group, unlocked, confirmed=release_matches)
    statements = _lock_statements(db, {line.statement_id for line in lines})
    group = ews.lock_group(db, group_id)
    if group is None or group.kind != "split":
        raise NotFoundError(f"split {group_id} not found")
    rows = _group_rows(db, group_id, lock=True)
    if [row.id for row in rows] != seen:
        raise CodedConflictError(RETRY, f"split {group_id} changed concurrently; read it again")
    _lock_children(db, seen)
    lines = _refuse_release(db, group, rows, confirmed=release_matches)
    released = _release_lines(db, lines, statements, "split:release")
    name, merchant, description = group.name, group.merchant, group.description
    remergeable = 2 <= len(rows) <= MAX_SPLIT_MEMBERS and _set_refusal(rows) is None
    filled: dict[int, list[str]] = {}
    for field, value in (("name", name), ("merchant", merchant)):
        if ews.is_blank(value):
            continue
        for row in rows:
            if ews.is_blank(getattr(row, field)):
                setattr(row, field, value)
                filled.setdefault(row.id, []).append(field)
    db.flush()
    db.execute(update(LedgerEntry).where(LedgerEntry.group_id == group_id).values(group_id=None)
               .execution_options(synchronize_session=False))
    db.execute(delete(EntryGroup).where(EntryGroup.id == group_id))
    db.expire_all()
    return Released(group_id, seen, name, merchant, description, remergeable,
                    [{"entry_id": entry_id, "fields": fields} for entry_id, fields in sorted(filled.items())], released)
