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

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from psycopg2.errors import LockNotAvailable
from sqlalchemy import delete, exists, or_, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, aliased

from app.models import (
    Account, AccountStatement, EinvoiceLink, EntryGroup, LedgerEntry, ReconciliationAction, SettlementBooking,
    StatementCoverage, StatementLine,
)
from app.schemas.writes import MAX_SPLIT_MEMBERS
from app.services import coverage_service, schedule_entry_hooks, settings_service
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
    SETTLEMENT_MATCHED,
    STATEMENT_MATCHED,
    CodedConflictError,
    CodedValidationError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.services.reconciliation_actions.base import NotRevertable, schedule_rows
from app.services.statements import matching, retired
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
FEED_LINE = (
    "These matches belong to the securities settlements and dividends the system books from the portfolio feed. "
    "reason settlement_line / dividend_line: without its match the next reconciliation run reads the feed for that "
    "line and may book it by itself, beside the records it was matched to. reason dividend_twin: without its match "
    "the record would be taken for the owner's own record of a dividend the system booked, and that booking would "
    "be deleted. Neither route releases such a match."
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


def _reads_as_group(db: Session, lines: Sequence[MatchedLine], statements: dict[int, AccountStatement],
                    printed: dict[int, StatementLine], merging: Sequence[LedgerEntry]) -> set[int]:
    """The matched lines of a merge that the next run will not match to their single record again, by line id.

    The matcher lets a member of a split group take a line alone only when the statement does not print the group
    whole (`matching.apart_members`, `_representations`), and a group is printed whole as soon as one line of the
    statement is the group's total or within the near tolerance of it (`matching.printed_whole`,
    `_prints_reading`: the same sign, at most max(`near_tolerance_abs`, `near_tolerance_pct` of the total) away,
    within the drift window of the nearest member). The group itself takes a line only at exactly its total. So a
    record matched to its own line, merged with records that add little to it, makes that very line print the new
    group whole: the line is no longer the record's, and it is not the group's either.

    Read with the matcher's own functions over the entries being merged: a statement is whole when one of its
    released lines prints their total; flagged are then that statement's lines matched to these entries themselves
    (not to a fee / discount child, which keeps its own path), except a fee, interest, reward or refund line (a
    member always stands alone for those, `matching._lone_member`) and a line that is exactly the total (the group
    may take it). One-sided: other lines of the statement, its neighbours' lines and fee children are not read, so
    false does not promise a match."""
    from app.services import reconciliation_service as rec  # local: its action modules import this module

    members = tuple(rec.entry_view(entry) for entry in merging)
    total = sum((member.flow for member in members), matching.ZERO).quantize(matching.Q)
    reading = matching.Reading(total, None, None, members)
    currencies = {entry.currency for entry in merging}
    merged_ids = {entry.id for entry in merging}
    stored = settings_service.reconciliation_rules(db)
    seen = {line.line_id: rec._as_line(printed[line.line_id]) for line in lines}
    whole = set()
    for line in lines:
        statement = statements[line.statement_id]
        if currencies == {statement.currency} and matching._prints_reading(
                seen[line.line_id], reading, rec.rules_for(stored, statement.period_end)):
            whole.add(statement.id)
    return {line.line_id for line in lines
            if line.statement_id in whole and {row["entry_id"] for row in line.rows} <= merged_ids
            and seen[line.line_id].line_kind not in matching.LONE_MEMBER_LINE_KINDS
            and not matching._same(seen[line.line_id].flow, total)}


def confirm_code(op: str, target: int | Sequence[int], lines: Sequence[MatchedLine],
                 would_fill: Sequence[dict] = ()) -> str:
    """The confirmation code of one preview: the SHA-256 (64 lowercase hex characters) of the canonical JSON of
    what a confirmed call would do. `op` and `target` (`merge` and the ascending entry ids, `release` and the group
    id), so the code of one merge or release confirms no other; every coverage row that would be released
    (statement, line, entry, group; 0 for an absent id; sorted); and `would_fill` (a release's, since its dialog
    shows it; empty for a merge). The amounts, dates and flags of the preview are not in it: they describe the
    rows, they do not choose them. It carries no secret and grants nothing: the routes are the owner's already,
    and anyone who can read the preview can compute it. It only ties the confirmation to the list that was shown."""
    rows = sorted([line.statement_id, line.line_id, row["entry_id"] or 0, row["group_id"] or 0]
                  for line in lines for row in line.rows)
    fill = sorted([item["entry_id"], sorted(item["fields"])] for item in would_fill)
    canonical = json.dumps({"v": 1, "op": op, "target": target, "rows": rows, "fill": fill},
                           separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _preview(db: Session, lines: Sequence[MatchedLine], code: str, would_fill: Sequence[dict] = (),
             merging: Sequence[LedgerEntry] = (), *, changed: bool = False) -> dict:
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
    record or none.

    What the release does to the statement, for the owner's dialog: `statement_status` is the statement's status
    now, and the release does not change it (`reconciled` = confirmed; the release only flags `needs_recheck` and
    lowers `matched_count`, and the next run may open a case); `confirmed_statements` counts the different
    confirmed statements. `outside_period`: a record of the match was posted outside the statement's period. The
    balance gap is the one figure of a statement that reads coverage (`reconciliation_service.held_balance`: a row
    posted after the period end counts for the statement that covers it, and a row a later statement covers does
    not count for the earlier one), so until such a line is matched again the gap of this statement or of the one
    before it can differ at their next reconcile; a match inside the period leaves every gap as it is.
    `would_fill`: the members a release would fill (`_would_fill`; always empty for a merge). `reads_as_group`
    (`merging`: the entries of a merge; always false for a release): the next run will read the line as the merged
    group printed as one line and not match it to its record again (`_reads_as_group`); on a live statement the
    line then opens as unmatched and the records as in the ledger only. `confirm_token`: `code`, the
    `confirm_code` of exactly these rows, which the confirming call sends back. Each of `rows` says what its record
    is: `child` is `fee` or `discount` for a fee / discount child of a record (a ledger row with a parent), else
    null (a record of its own, or a row of the group alone); it describes the row and is not in the code.
    `changed`: this answers a
    confirming call whose code was missing or was not this one (the list may then be empty: nothing is in the way
    any more). Reads only; a statement or a line that is gone since the matches were read is 409 `retry`."""
    statements = {row.id: row for row in db.scalars(
        select(AccountStatement).where(AccountStatement.id.in_({line.statement_id for line in lines})))
    } if lines else {}
    printed = {row.id: row for row in db.scalars(
        select(StatementLine).where(StatementLine.id.in_({line.line_id for line in lines})))} if lines else {}
    if any(line.statement_id not in statements or line.line_id not in printed for line in lines):
        raise CodedConflictError(RETRY, "the statement matches of these records changed concurrently; try again")
    grouped = _reads_as_group(db, lines, statements, printed, merging) if merging else set()
    matched = sorted({row["entry_id"] for line in lines for row in line.rows if row["entry_id"] is not None})
    found = db.execute(select(LedgerEntry.id, LedgerEntry.posted_date, LedgerEntry.parent_entry_id, LedgerEntry.kind)
                       .where(LedgerEntry.id.in_(matched))).all() if matched else []
    posted = {row.id: row.posted_date for row in found}
    children = {row.id: row.kind for row in found
                if row.parent_entry_id is not None and row.kind in ews.CHILD_DEFAULT_NAMES}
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
        days = [posted[item["entry_id"]] for item in line.rows if item["entry_id"] in posted]
        matches.append({
            "statement_id": statement.id, "account_id": statement.account_id,
            "statement_date": (statement.closing_date or statement.period_end).isoformat(),
            "statement_status": statement.status,
            "line_id": row.id, "line_date": row.posted_date.isoformat(), "amount": str(row.flow_amount),
            "currency": statement.currency, "group_level": line.group_level,
            "back_to_inbox": back, "no_group_hint": back and not offered,
            "outside_period": any(day < statement.period_start or day > statement.period_end for day in days),
            "reads_as_group": row.id in grouped,
            "rows": [{"entry_id": item["entry_id"], "group_id": item["group_id"],
                      "child": children.get(item["entry_id"])} for item in line.rows],
        })
    confirmed = {match["statement_id"] for match in matches if match["statement_status"] == "reconciled"}
    return {"count": len(matches), "matches": matches, "rematch_may_differ": True,
            "back_to_inbox": sum(1 for match in matches if match["back_to_inbox"]),
            "no_group_hint": sum(1 for match in matches if match["no_group_hint"]),
            "confirmed_statements": len(confirmed),
            "outside_period": sum(1 for match in matches if match["outside_period"]),
            "reads_as_group": sum(1 for match in matches if match["reads_as_group"]),
            "would_fill": list(would_fill), "confirm": CONFIRM, "confirm_token": code, "changed": changed}


def _feed_lines(db: Session, lines: Sequence[MatchedLine]) -> dict[int, str]:
    """Line id → `settlement_line` / `dividend_line` for the matched lines the system books by itself from the
    portfolio feed: a settlement or dividend line (`matching.is_settlement_line`, `is_dividend_line`, under the
    rules of the statement's period, as reconcile classifies them) of a bank statement whose account has a
    `settlement_source` (`trade_settlement_service.applies`, `dividend_service.applies`), live or historical."""
    from app.services import reconciliation_service as rec  # local: its action modules import this module

    statements = {row.id: row for row in db.scalars(select(AccountStatement).where(
        AccountStatement.id.in_({line.statement_id for line in lines}), AccountStatement.kind == "bank"))}
    sourced = {row.id for row in db.scalars(select(Account).where(
        Account.id.in_({row.account_id for row in statements.values()}))) if row.settlement_source} \
        if statements else set()
    wanted = [line for line in lines
              if line.statement_id in statements and statements[line.statement_id].account_id in sourced]
    if not wanted:
        return {}
    printed = {row.id: row for row in db.scalars(
        select(StatementLine).where(StatementLine.id.in_({line.line_id for line in wanted})))}
    stored = settings_service.reconciliation_rules(db)
    out: dict[int, str] = {}
    for line in wanted:
        row = printed.get(line.line_id)
        if row is None:
            continue
        rules = rec.rules_for(stored, statements[line.statement_id].period_end)
        seen = rec._as_line(row)
        if matching.is_settlement_line(seen, rules):
            out[line.line_id] = "settlement_line"
        elif matching.is_dividend_line(seen, rules):
            out[line.line_id] = "dividend_line"
    return out


def _dividend_twins(db: Session, lines: Sequence[MatchedLine]) -> set[int]:
    """The matched entries that, without their match, the next run would take for the owner's own record of a
    dividend the system booked, and so delete that booking (`dividend_service.retire_twins_for_statement`: an
    unclaimed top-level income entry, not the system's, of the booked entry's amount on its account, dated within
    `settlement.twin_window_days` of it; `trade_settlement_service.find_twins`). A matched entry is not such a
    twin while the booking's own entry is matched too, which is what a release of the match would change. The
    other retirements are not moved by a release: a settlement pair's twin is a transfer leg (never a member), and
    the auto-pay twin search reads neither matches nor groups."""
    from app.services import dividend_service  # local: both import the action modules, which import this module
    from app.services import trade_settlement_service as tss

    ids = sorted({row["entry_id"] for line in lines for row in line.rows if row["entry_id"] is not None})
    owners = db.execute(
        select(LedgerEntry.id, LedgerEntry.account_id, LedgerEntry.amount, LedgerEntry.entry_date)
        .where(LedgerEntry.id.in_(ids), LedgerEntry.kind == "income", LedgerEntry.parent_entry_id.is_(None),
               LedgerEntry.source != ews.STATEMENT_SOURCE)).all() if ids else []
    if not owners:
        return set()
    window = timedelta(days=tss.twin_window_days(db))
    booked = aliased(LedgerEntry)
    out = set()
    for owner in owners:
        twin = db.scalar(
            select(SettlementBooking.id).join(booked, booked.id == SettlementBooking.in_entry_id)
            .where(SettlementBooking.kind == dividend_service.KIND, SettlementBooking.status == "booked",
                   SettlementBooking.account_id == owner.account_id, booked.source == ews.STATEMENT_SOURCE,
                   booked.amount == owner.amount,
                   booked.entry_date.between(owner.entry_date - window, owner.entry_date + window)).limit(1))
        if twin is not None:
            out.add(owner.id)
    return out


def _releasable(db: Session, entry_ids: Sequence[int], group_id: int | None) -> list[MatchedLine]:
    """The matched lines a merge or a release has to release first, or a refusal. Changing `group_id` makes a match
    stale at the next sweep, so no match is left to go silently:

    - a line the owner or the policy matched (any row not `automatic`) → 409 `statement_matched`: JSON with those
      rows (`matches`: entry, group, account, statement, line, action), `also_automatic` (how many other lines an
      automatic match holds) and `how`. Nothing is released, whether confirmed or not;
    - an automatic match on a line the system books from the portfolio feed (`_feed_lines`) → 409
      `settlement_matched`: JSON with those rows and `reason`. Without its match the next run would read the feed
      for the line and could book the settlement or the dividend by itself: the owner-twin guard of those bookings
      knows a group whose members add up to the line, not the same records apart. The same code, `reason`
      `dividend_twin`, for a matched entry that without its match would retire a booked dividend
      (`_dividend_twins`). Nothing is released, whether confirmed or not;
    - only automatic matches → the lines: `_confirm` decides whether the call may release them, `_release_lines`
      does it, the release preview lists them."""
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
    feed, twins = _feed_lines(db, lines), _dividend_twins(db, lines)
    if feed or twins:
        matches = [{"entry_id": row["entry_id"], "group_id": row["group_id"], "account_id": line.account_id,
                    "statement_id": line.statement_id, "line_id": line.line_id,
                    "reason": feed.get(line.line_id, "dividend_twin")}
                   for line in lines for row in line.rows if line.line_id in feed or row["entry_id"] in twins]
        raise CodedConflictError(SETTLEMENT_MATCHED, json.dumps({"matches": matches, "how": FEED_LINE},
                                                                ensure_ascii=False))
    return lines


def _confirm(db: Session, lines: Sequence[MatchedLine], op: str, target: int | Sequence[int], *, confirmed: bool,
             token: str | None, would_fill: Sequence[dict] = (), merging: Sequence[LedgerEntry] = ()) -> None:
    """Whether this call may release `lines` (automatic matches only: `_releasable` came first), on the unlocked
    read and again on the last read under the locks. It may when it is confirmed and `token` is the `confirm_code`
    of exactly what it would release now, so only the list the owner saw is ever released; a call without the
    confirmation may go on when there is nothing to release. Everything else is 409 `matches_unconfirmed` with the
    preview of the list as it is now and its code: no confirmation and matches in the way (`changed` false); or a
    confirming call whose code is missing, not a code at all, another operation's, or no longer the code of this
    list because a match appeared, went or was replaced or (release) `would_fill` moved (`changed` true, also when
    the list is empty by now). Nothing has been written when this raises: it runs before the first write."""
    code = confirm_code(op, target, lines, would_fill)
    if confirmed and token == code:
        return
    if lines or confirmed:
        raise CodedConflictError(MATCHES_UNCONFIRMED, json.dumps(
            _preview(db, lines, code, would_fill, merging, changed=confirmed), ensure_ascii=False))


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


def _refuse_merge(db: Session, entries: Sequence[LedgerEntry]) -> list[MatchedLine]:
    """The merge refusals in order, on the unlocked read and again on the locked rows: a row already in a group →
    `already_grouped`; a child, a transfer leg or a system kind, a row a schedule posted or a posted period lists,
    several currencies, dates more than MERGE_SPAN_DAYS apart → `not_mergeable`; an imported row before cutover →
    `locked_until_cutover`; last, the statement matches (`_releasable`: `statement_matched`, `settlement_matched`,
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
    return _releasable(db, [entry.id for entry in entries], None)


def merge_entries(db: Session, entry_ids: Sequence[int], *, fields: dict | None = None,
                  release_matches: bool = False, confirm_token: str | None = None) -> Merged:
    """POST /splits/merge: put 2 to MAX_SPLIT_MEMBERS existing top-level entries into one new `split` group. Only
    `group_id` is written on them; nothing is repriced, re-dated or deleted. `fields` may carry `name`, `merchant`
    and `description` for the group (the undo of a release passes what the release answered); a key it does not
    carry falls back to the lowest-id member's name / merchant and no description, as `group_entries` does.
    `release_matches` with `confirm_token` (the owner's confirmation of the 409 `matches_unconfirmed` preview and
    the code that preview carried): the automatic statement matches of the entries are released in this
    transaction, before the group is written (`_release_lines`); a failure at any step leaves nothing written,
    since nothing here commits.

    Phases: the unlocked read and its refusals (so no lock is ever taken on a grouped row or a transfer leg without
    its group or its other leg) → with matches to release, their statement rows NOWAIT (`_lock_statements`) → the
    entries FOR UPDATE in one statement by ascending id → their fee / discount children the same way
    (`_lock_children`) → the same refusals on the locked rows (a concurrent merge of one of them then answers
    `already_grouped`, a concurrent owner match `statement_matched`); a row deleted meanwhile is 409 `retry`. The
    matches are read again under the locks and the code is compared with that read (`_confirm`): the confirmed call
    releases exactly the previewed list or nothing; a match that appeared, went or was replaced since the preview
    answers `matches_unconfirmed` again with the list as it is. Reconcile and the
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
    asked = {"confirmed": release_matches, "token": confirm_token}
    entries = [found[entry_id] for entry_id in ids]
    lines = _refuse_merge(db, entries)
    _confirm(db, lines, "merge", ids, merging=entries, **asked)
    statements = _lock_statements(db, {line.statement_id for line in lines})
    locked = list(db.scalars(
        select(LedgerEntry).where(LedgerEntry.id.in_(ids)).order_by(LedgerEntry.id)
        .with_for_update().execution_options(populate_existing=True)))
    if [entry.id for entry in locked] != ids:
        raise CodedConflictError(RETRY, "an entry of the merge was deleted concurrently; read the entries again")
    _lock_children(db, ids)
    lines = _refuse_merge(db, locked)
    _confirm(db, lines, "merge", ids, merging=locked, **asked)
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


def _refuse_release(db: Session, group: EntryGroup, rows: Sequence[LedgerEntry]) -> list[MatchedLine]:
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
    return _releasable(db, [row.id for row in rows], group.id)


def _would_fill(group: EntryGroup, rows: Sequence[LedgerEntry]) -> list[dict]:
    """The members a release writes a name or a merchant on, `{"entry_id", "fields"}` by ascending id: `name` where
    the member's own is blank (None or spaces) and the group's is not, `merchant` the same way. The one rule the
    preview, the unconfirmed answer and the release itself read."""
    filled: dict[int, list[str]] = {}
    for field in ("name", "merchant"):
        if ews.is_blank(getattr(group, field)):
            continue
        for row in rows:
            if ews.is_blank(getattr(row, field)):
                filled.setdefault(row.id, []).append(field)
    return [{"entry_id": entry_id, "fields": fields} for entry_id, fields in sorted(filled.items())]


def _split_group(db: Session, group_id: int) -> EntryGroup:
    """The group of a release or of its preview, read without a lock: 404 for a missing group and for any kind but
    `split`; 409 `group_scheduled` before the kind check, as every split route."""
    group = db.get(EntryGroup, group_id)
    if group is None:
        raise NotFoundError(f"split {group_id} not found")
    _refuse_scheduled_group(db, group_id)
    if group.kind != "split":
        raise NotFoundError(f"split {group_id} not found")
    return group


def _remergeable(rows: Sequence[LedgerEntry]) -> bool:
    return 2 <= len(rows) <= MAX_SPLIT_MEMBERS and _set_refusal(rows) is None


def _one_snapshot(db: Session) -> None:
    """Make every read of this session's transaction see one committed state: REPEATABLE READ, READ ONLY, asked
    for before the transaction begins (`Session.connection`; SQLAlchemy puts the connection's own settings back
    when it returns to the pool). PostgreSQL then takes one snapshot at the first statement and answers every later
    statement of the transaction from it, where READ COMMITTED takes a new one per statement; a transaction that
    only reads is never made to wait or fail by it. The level is read back: a session whose transaction had already
    begun cannot be switched, and a preview that could be a mix of two states is refused (409 `retry`) instead."""
    if not db.in_transaction():
        db.connection(execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True})
    if db.scalar(text("select current_setting('transaction_isolation')")) != "repeatable read":
        raise CodedConflictError(RETRY, "the preview could not be read as one snapshot; ask again")


def preview_release(db: Session, group_id: int) -> dict:
    """GET /splits/{group_id}/release-preview: what `release_group` would do, read without a lock and without a
    write, for the owner's confirm dialog. The same refusals in the same order as the release's unlocked read (404,
    `group_scheduled`, `locked_until_cutover`, `not_releasable`, `invoice_linked`, `statement_matched`,
    `settlement_matched`); automatic matches are not a refusal here: they are `matches`, the body a 409
    `matches_unconfirmed` of the release carries (with the same `confirm_token`), else None. `would_fill`:
    `_would_fill`. Everything is read in one snapshot (`_one_snapshot`), so the answer is the group, its members
    and their matches as they were at one moment: a change that commits while this reads is not in it, in whole.
    The release decides again under its locks, and releases matches only when its code is the code of what is
    there then (`_confirm`); with no change in between it answers `filled` equal to `would_fill` and releases
    exactly the previewed matches."""
    _one_snapshot(db)
    group = _split_group(db, group_id)
    rows = _group_rows(db, group_id, lock=False)
    lines = _refuse_release(db, group, rows)
    fill = _would_fill(group, rows)
    code = confirm_code("release", group_id, lines, fill)
    return {"group_id": group_id, "name": group.name, "merchant": group.merchant, "description": group.description,
            "member_ids": [row.id for row in rows], "remergeable": _remergeable(rows), "would_fill": fill,
            "matches": _preview(db, lines, code, fill) if lines else None}


def release_group(db: Session, group_id: int, *, release_matches: bool = False,
                  confirm_token: str | None = None) -> Released:
    """POST /splits/{group_id}/release: take every member out of a `split` group and delete the group row. No entry
    is deleted, repriced or re-dated; the group's non-blank name and merchant fill the members' blank ones, as a
    dissolve does for its survivor (a report reads the group's merchant for a member without one). The answer
    carries what `merge_entries` needs to build the group again; the group id and the group's `moze_id` are not
    restored by that, and neither is a released match. `release_matches` and `confirm_token`: as on
    `merge_entries`; the code of a release also covers `would_fill`.

    Refused: 404 for a missing group and for any kind but `split` (installments and reward claims are never
    released); 409 `group_scheduled`; 409 `locked_until_cutover`; 409 `not_releasable` when a row of the group is a
    transfer leg, a system kind or a child (a merge could not take such a row back, so the release would not be
    reversible); 409 `invoice_linked` when an e-invoice is linked to the group (the link is ON DELETE CASCADE:
    deleting the group would drop it silently); 409 `statement_matched` / `settlement_matched` /
    `matches_unconfirmed` for a line matched
    to the group, a member or a member's child (`_releasable`). Phases: unlocked read and refusals → with matches to
    release, their statement rows NOWAIT → the group row FOR UPDATE → its rows FOR UPDATE by ascending id → their
    fee / discount children the same way (`_lock_children`) → every refusal again under the locks; a member set
    that moved since the unlocked read is 409 `retry`. The group lock
    also keeps a new e-invoice link or group match from landing before the commit (both reference the row)."""
    group = _split_group(db, group_id)
    unlocked = _group_rows(db, group_id, lock=False)
    seen = [row.id for row in unlocked]
    asked = {"confirmed": release_matches, "token": confirm_token}
    lines = _refuse_release(db, group, unlocked)
    _confirm(db, lines, "release", group_id, would_fill=_would_fill(group, unlocked), **asked)
    statements = _lock_statements(db, {line.statement_id for line in lines})
    group = ews.lock_group(db, group_id)
    if group is None or group.kind != "split":
        raise NotFoundError(f"split {group_id} not found")
    rows = _group_rows(db, group_id, lock=True)
    if [row.id for row in rows] != seen:
        raise CodedConflictError(RETRY, f"split {group_id} changed concurrently; read it again")
    _lock_children(db, seen)
    lines = _refuse_release(db, group, rows)
    filled = _would_fill(group, rows)
    _confirm(db, lines, "release", group_id, would_fill=filled, **asked)
    released = _release_lines(db, lines, statements, "split:release")
    name, merchant, description = group.name, group.merchant, group.description
    remergeable = _remergeable(rows)
    members = {row.id: row for row in rows}
    for item in filled:
        for field in item["fields"]:
            setattr(members[item["entry_id"]], field, getattr(group, field))
    db.flush()
    db.execute(update(LedgerEntry).where(LedgerEntry.group_id == group_id).values(group_id=None)
               .execution_options(synchronize_session=False))
    db.execute(delete(EntryGroup).where(EntryGroup.id == group_id))
    db.expire_all()
    return Released(group_id, seen, name, merchant, description, remergeable, filled, released)
