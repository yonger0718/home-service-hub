"""Bring one connection's provider rows into ``feed_transaction``. Staging only: nothing here reads or writes
``ledger_entry``, so a sync cannot wake the reconciliation engine.

A run reads a whole update first (``source.read_changes``), then applies every page and stores the new cursor in
one database transaction. A run that fails leaves the cursor and the staged rows as they were; the next run is the
retry. What the provider sent is kept in ``feed_sync_raw`` either way.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone

import sqlalchemy as sa
from shared_lib.plaid_link.cipher import TokenCipher
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.card_feed import (
    FEED_LINKED_STATES, FeedConnection, FeedConnectionAccount, FeedSyncRaw, FeedSyncRun, FeedTransaction,
)
from app.models.ledger import Account

from .connections import (
    CardFeedError,
    EnvironmentMismatch,
    LOGIN_REQUIRED_CODES,
    MissingToken,
    check_consent_reminders,
)
from .locks import connection_sync_lock
from .matcher import (
    AUTO_OUT_OF_SCOPE_REASON,
    AUTO_OUT_OF_SCOPE_REASONS,
    AUTO_REVIEW_REASONS,
    HANDOVER_OUT_OF_SCOPE_REASON,
    MatchSummary,
    _match_connection_locked,
    logger as matcher_logger,
)
from .source import NOT_READY, Changes, FeedRow, PlaidCardSource, RawPage, read_changes

logger = logging.getLogger(__name__)

WAIT_STEPS = (5, 10, 20, 30, 60, 60, 120, 120, 180)  # seconds between looks while the provider is not ready
HISTORY_COMPLETE = "HISTORICAL_UPDATE_COMPLETE"
UNREADABLE = "unreadable: "
CHANGED_AFTER_LINK = "the provider changed this row after it was linked"
REMOVED_AFTER_LINK = "the provider removed this row after it was linked"
CHANGED_AFTER_DECISION = "the provider changed this row after a decision"
AMBIGUOUS_SUCCESSOR = "two posted rows name the same pending row"
ABANDONED = "abandoned"  # error code of a run whose process stopped before it could say how it ended
DECIDED_STATES = ("ignored", "out_of_scope")
_ID_CHUNK = 500


@dataclass(frozen=True)
class SyncResult:
    connection_id: int
    result: str  # ok | not_ready | error | skipped | already_running | no_enabled_accounts
    reason: str | None = None
    error_code: str | None = None
    run_id: int | None = None
    pages: int = 0
    restarts: int = 0
    rows_added: int = 0
    rows_modified: int = 0
    rows_removed: int = 0
    rows_skipped: int = 0
    rows_unreadable: int = 0
    update_status: str | None = None
    match: MatchSummary | None = None


@dataclass(frozen=True)
class SyncAllResult:
    results: tuple[SyncResult, ...] = ()
    reminders_sent: int = 0

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def ok_count(self) -> int:
        return sum(1 for r in self.results if r.result == "ok")

    @property
    def failed_count(self) -> int:
        return sum(1 for r in self.results if r.result not in ("ok", "already_running"))


@dataclass
class _Counts:
    added: int = 0
    modified: int = 0
    removed: int = 0
    skipped: int = 0
    unreadable: int = 0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _db_error_code(exc: SQLAlchemyError) -> str:
    """The exception class and the server's five-character code; never the statement or its parameters."""
    pgcode = getattr(getattr(exc, "orig", None), "pgcode", None)
    return f"db_error:{type(exc).__name__}{':' + pgcode if pgcode else ''}"[:64]


def _store_raw_pages(db: Session, run_id: int, raw_pages: Iterable[RawPage]) -> None:
    for page in raw_pages:
        db.add(FeedSyncRaw(
            run_id=run_id, seq=page.seq, endpoint=page.endpoint, body=page.text,
            sha256=hashlib.sha256(page.text.encode("utf-8")).hexdigest(),
        ))


def _log_login_required(db: Session, connection: FeedConnection, error_code: str) -> None:
    """The one warning for the alert path; not repeated until a run has applied again. The right to send it is
    claimed in the database with one conditional update, so two jobs at the same moment send one warning."""
    db.flush()
    claimed = db.execute(
        sa.update(FeedConnection)
        .where(FeedConnection.id == connection.id, FeedConnection.login_alerted_at.is_(None))
        .values(login_alerted_at=_utcnow())
        .execution_options(synchronize_session=False)
    )
    db.commit()
    db.refresh(connection)
    if claimed.rowcount == 1:
        logger.warning(
            "card_feed.login_required connection_id=%s error_code=%s", connection.id, error_code,
            extra={"connection_id": connection.id, "error_code": error_code},
        )


def _existing_rows(db: Session, connection_id: int, ids: Iterable[str]) -> dict[str, FeedTransaction]:
    wanted = sorted({i for i in ids if i})
    found: dict[str, FeedTransaction] = {}
    for start in range(0, len(wanted), _ID_CHUNK):
        chunk = wanted[start:start + _ID_CHUNK]
        for row in db.query(FeedTransaction).filter(
            FeedTransaction.connection_id == connection_id, FeedTransaction.provider_transaction_id.in_(chunk)
        ):
            found[row.provider_transaction_id] = row
    return found


def _known_date(row: FeedRow) -> date | None:
    return row.provider_date if row.provider_date is not None else row.authorized_date


def _cutoff_reason(
    known: date,
    live_from: date | None = None,
    handover_date: date | None = None,
) -> str | None:
    if live_from is not None and known < live_from:
        return AUTO_OUT_OF_SCOPE_REASON
    if handover_date is not None and known < handover_date:
        return HANDOVER_OUT_OF_SCOPE_REASON
    return None


def _fresh_state(
    row: FeedRow,
    live_from: date | None = None,
    handover_date: date | None = None,
) -> tuple[str, str | None, str | None]:
    """State, human reason and structured review_reason of a row nothing has been decided about yet.

    ``statement_live_from`` and ``handover_date`` are applied before anything reaches review for every posted row
    with a known date, including unreadable or malformed rows.
    """
    if row.pending:
        return "pending", None, None
    known = _known_date(row)
    if known is not None:
        cutoff_reason = _cutoff_reason(known, live_from, handover_date)
        if cutoff_reason is not None:
            return "out_of_scope", cutoff_reason, None
    if row.bad_fields:
        return "review", UNREADABLE + ", ".join(row.bad_fields), "unreadable"
    return "staged", None, None


def _write_fields(stored: FeedTransaction, row: FeedRow) -> None:
    # What the provider says, kept apart from `pending` / `state`: a linked or decided row never goes back to
    # state `pending`, but it must not count as a posted successor while the provider calls it pending.
    stored.provider_pending = row.pending
    if not row.pending:
        # Only a row the provider calls pending has a successor. One that is posted under its own id again is
        # nobody's predecessor any more, whatever became of the row that had taken its place.
        stored.superseded_by = None
    stored.provider_account_id = row.provider_account_id
    stored.pending_transaction_id = row.pending_transaction_id
    stored.authorized_date = row.authorized_date
    stored.provider_date = row.provider_date
    stored.posted_date = None if row.pending else row.provider_date
    stored.amount = row.amount
    stored.currency = row.currency
    stored.merchant = row.merchant
    stored.description = row.description
    stored.provider_category = row.category
    stored.provider_category_detail = row.category_detail


def _is_linked(stored: FeedTransaction) -> bool:
    return stored.state in FEED_LINKED_STATES or stored.ledger_entry_id is not None


def _is_auto_out_of_scope(stored: FeedTransaction) -> bool:
    """Automatic ``statement_live_from`` or ``handover_date`` cutoff decision (distinct from owner ``out_of_scope``)."""
    return stored.state == "out_of_scope" and stored.reason in AUTO_OUT_OF_SCOPE_REASONS


def _is_auto_review(stored: FeedTransaction) -> bool:
    """Automatic sync/matcher review state (distinct from owner decisions and changed/removed linked rows)."""
    return stored.state == "review" and stored.review_reason in AUTO_REVIEW_REASONS


def _is_decided(stored: FeedTransaction) -> bool:
    """A person, or a later step on a person's word, said what this unlinked row is: ignored, out of scope, or to
    be looked at for a reason other than "could not be read"."""
    if stored.state in DECIDED_STATES:
        return True
    return stored.state == "review" and not (stored.reason or "").startswith(UNREADABLE)


def _update_row(
    stored: FeedTransaction,
    row: FeedRow,
    live_from: date | None = None,
    handover_date: date | None = None,
) -> None:
    if _is_linked(stored):
        # The ledger entry is never changed or deleted because the provider changed its mind: the owner looks.
        # Either date may be the one the match rests on, so a change of either counts.
        changed = (
            row.pending
            or bool(row.bad_fields)
            or row.amount != stored.amount
            or row.currency != stored.currency
            or row.provider_date != stored.provider_date
            or row.authorized_date != stored.authorized_date
            or row.provider_account_id != stored.provider_account_id
        )
        # What the ledger entry was tied to.
        was = f"{stored.amount} {stored.currency} on {stored.provider_date}"
        if stored.authorized_date is not None:
            was += f", authorized {stored.authorized_date}"
        _write_fields(stored, row)
        stored.posted_date = stored.provider_date  # a linked row stays a posted row, whatever the provider now says
        if changed and stored.state != "review":
            stored.state, stored.reason = "review", f"{CHANGED_AFTER_LINK} (was {was})"
            stored.review_reason = "changed_after_link"
        return

    if _is_auto_out_of_scope(stored):
        # Re-evaluate automatic out_of_scope decisions when a provider correction moves the row across cutoff dates.
        _write_fields(stored, row)
        stored.pending = row.pending
        stored.state, stored.reason, stored.review_reason = _fresh_state(row, live_from, handover_date)
        stored.hint_entry_id = None
        return

    if stored.state == "resent_from_previous":
        # Re-evaluate automatic resent_from_previous rows whenever any matching key changes, the row was
        # previously removed, or its date now falls before the cutoff; an unchanged re-sync stays idempotent.
        known = _known_date(row)
        cutoff_reason = _cutoff_reason(known, live_from, handover_date) if known is not None else None
        key_changed = (
            row.pending
            or bool(row.bad_fields)
            or stored.removed_at is not None
            or row.amount != stored.amount
            or row.currency != stored.currency
            or row.provider_date != stored.provider_date
            or row.provider_account_id != stored.provider_account_id
            or cutoff_reason is not None
        )
        _write_fields(stored, row)
        if key_changed:
            stored.pending = row.pending
            stored.state, stored.reason, stored.review_reason = _fresh_state(row, live_from, handover_date)
            stored.hint_entry_id = None
            stored.kind = None
        return

    known = _known_date(row)
    cutoff_reason = _cutoff_reason(known, live_from, handover_date) if known is not None else None
    if not row.pending and cutoff_reason is not None and _is_auto_review(stored):
        # Automatic review item whose corrected date moved before statement_live_from / handover_date moves out_of_scope.
        _write_fields(stored, row)
        stored.pending = False
        stored.state, stored.reason, stored.review_reason = "out_of_scope", cutoff_reason, None
        stored.hint_entry_id = None
        return

    if _is_decided(stored):
        # A sync never restages a decided row. A change the decision still fits (a readable posted row) leaves it
        # alone; one it cannot survive (pending again, or unreadable) hands the row to the owner with the decision
        # in the reason, and it stays there however the provider sends it afterwards. It is not marked pending:
        # state `pending` is the only state of a pending row, and this one waits for a person.
        earlier_note = stored.reason or stored.decision_note
        earlier = stored.state + (f": {earlier_note}" if earlier_note else "")
        already_waiting = stored.state == "review" and (stored.reason or "").startswith(CHANGED_AFTER_DECISION)
        _write_fields(stored, row)
        if (row.pending or row.bad_fields) and not already_waiting:
            now = [*(["pending again"] if row.pending else []),
                   *([UNREADABLE + ", ".join(row.bad_fields)] if row.bad_fields else [])]
            stored.state, stored.reason = "review", f"{CHANGED_AFTER_DECISION} (was {earlier}); now {', '.join(now)}"
            stored.review_reason = "changed_after_decision"
        return

    # Nothing was decided yet (pending, staged, or waiting only because it could not be read): the row is what the
    # provider says it is.
    _write_fields(stored, row)
    stored.pending = row.pending
    stored.state, stored.reason, stored.review_reason = _fresh_state(row, live_from, handover_date)
    stored.hint_entry_id = None


def _apply(
    db: Session, connection: FeedConnection, run: FeedSyncRun, changes: Changes, enabled: set[str], now: datetime
) -> _Counts:
    """Every row of the update into ``feed_transaction``. The caller commits or rolls back the whole of it."""
    counts = _Counts()
    # Second line of defence: re-read account state in this write transaction before inserting any rows.
    account_rows = (
        db.execute(
            sa.select(FeedConnectionAccount)
            .where(FeedConnectionAccount.connection_id == connection.id)
            .order_by(FeedConnectionAccount.id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    accounts_by_source_id = {row.source_account_id: row for row in account_rows}
    ledger_ids = sorted({row.ledger_account_id for row in account_rows if row.ledger_account_id is not None})
    live_from_by_ledger_id: dict[int, date | None] = {}
    if ledger_ids:
        live_from_by_ledger_id = dict(
            db.execute(sa.select(Account.id, Account.statement_live_from).where(Account.id.in_(ledger_ids))).all()
        )
    live_from_by_source_id: dict[str, date | None] = {
        row.source_account_id: live_from_by_ledger_id.get(row.ledger_account_id)
        for row in account_rows
        if row.ledger_account_id is not None
    }
    handover_by_source_id: dict[str, date | None] = {
        row.source_account_id: row.handover_date
        for row in account_rows
    }
    live_enabled = {
        row.source_account_id
        for row in account_rows
        if row.enabled and row.type == "credit"
    }
    effective_enabled = enabled & live_enabled
    recheck_skipped: dict[str, int] = defaultdict(int)

    upserts: list[FeedRow] = [*changes.added, *changes.modified]  # in the provider's order: the last word wins
    stored = _existing_rows(
        db, connection.id,
        [r.provider_transaction_id for r in upserts] + [r.provider_transaction_id for r in changes.removed],
    )
    touched: dict[str, FeedTransaction] = {}
    created: set[str] = set()
    earlier_refs: set[str] = set()  # pending rows a touched row named before this update

    for row in upserts:
        key = row.provider_transaction_id
        current = stored.get(key)
        live_from = live_from_by_source_id.get(row.provider_account_id)
        handover_date = handover_by_source_id.get(row.provider_account_id)
        if current is None:
            if row.provider_account_id not in effective_enabled:
                if row.provider_account_id in enabled:
                    recheck_skipped[row.provider_account_id] += 1
                counts.skipped += 1
                continue
            state, reason, review_reason = _fresh_state(row, live_from, handover_date)
            current = FeedTransaction(
                connection_id=connection.id, provider_transaction_id=key, pending=row.pending, state=state,
                provider_pending=row.pending,
                reason=reason, review_reason=review_reason, first_seen_run_id=run.id, last_seen_run_id=run.id,
            )
            _write_fields(current, row)
            db.add(current)
            stored[key] = current
            created.add(key)
            counts.added += 1
        else:
            if key not in created and key not in touched:
                counts.modified += 1
            if current.pending_transaction_id:
                earlier_refs.add(current.pending_transaction_id)
            _update_row(current, row, live_from, handover_date)
            current.removed_at = None  # the provider lists it again
            current.last_seen_run_id = run.id
        touched[key] = current
        if row.bad_fields:
            counts.unreadable += 1

    for gone in changes.removed:
        current = stored.get(gone.provider_transaction_id)
        if current is None or current.removed_at is not None:
            continue
        current.removed_at = now
        current.last_seen_run_id = run.id
        if _is_linked(current):
            current.state, current.reason = "review", REMOVED_AFTER_LINK
            current.review_reason = "removed_after_link"
        touched[current.provider_transaction_id] = current
        counts.removed += 1

    db.flush()
    _link_successors(db, connection.id, touched.values(), earlier_refs)
    for source_id, skipped_count in sorted(recheck_skipped.items()):
        account = accounts_by_source_id.get(source_id)
        account_id = account.id if account is not None else None
        acc_enabled = account.enabled if account is not None else False
        acc_type = (account.type or "-") if account is not None else "missing"
        logger.warning(
            "card_feed.sync_account_skipped connection_id=%s account_id=%s enabled=%s type=%s rows_skipped=%s",
            connection.id,
            account_id,
            acc_enabled,
            acc_type,
            skipped_count,
            extra={
                "connection_id": connection.id,
                "account_id": account_id,
                "enabled": acc_enabled,
                "type": acc_type,
                "rows_skipped": skipped_count,
            },
        )
    return counts


def _link_successors(
    db: Session, connection_id: int, touched: Iterable[FeedTransaction], earlier_refs: Iterable[str] = ()
) -> None:
    """Set ``superseded_by`` of every pending row this update can have changed the answer for, from what is stored
    now: the one live posted row that names it, whichever of the two arrived first.

    Live: a row the provider does not call pending (``provider_pending``, not the row's state) and not removed.
    No such row, or more than one, leaves the pointer empty; with more than one the rows still waiting for nothing
    (``staged``) go to the owner, because picking one would be a guess. Rows that are linked or decided are left
    as they are. A row the provider stops calling pending loses its pointer where its fields are written.
    """
    touched = list(touched)
    db.flush()  # the queries below must see this update
    named = {row.pending_transaction_id for row in touched if row.pending_transaction_id}
    named |= set(earlier_refs)
    named |= {row.provider_transaction_id for row in touched if row.provider_pending}
    affected = {
        row.id: row for row in _existing_rows(db, connection_id, named).values() if row.provider_pending
    }
    touched_ids = sorted(row.id for row in touched)
    for start in range(0, len(touched_ids), _ID_CHUNK):
        for row in db.query(FeedTransaction).filter(
            FeedTransaction.connection_id == connection_id,
            FeedTransaction.provider_pending.is_(True),
            FeedTransaction.superseded_by.in_(touched_ids[start:start + _ID_CHUNK]),
        ):
            affected[row.id] = row
    if not affected:
        return

    by_provider_id = {row.provider_transaction_id: row for row in affected.values()}
    live: dict[str, list[FeedTransaction]] = defaultdict(list)
    wanted = sorted(by_provider_id)
    for start in range(0, len(wanted), _ID_CHUNK):
        successors = db.query(FeedTransaction).filter(
            FeedTransaction.connection_id == connection_id,
            FeedTransaction.provider_pending.is_(False),
            FeedTransaction.removed_at.is_(None),
            FeedTransaction.pending_transaction_id.in_(wanted[start:start + _ID_CHUNK]),
        ).order_by(FeedTransaction.id)
        for successor in successors:
            live[successor.pending_transaction_id].append(successor)

    for provider_id, pending_row in by_provider_id.items():
        successors = live.get(provider_id, [])
        pending_row.superseded_by = successors[0].id if len(successors) == 1 else None
        if len(successors) > 1:
            for successor in successors:
                if successor.state == "staged":
                    successor.state, successor.reason = "review", AMBIGUOUS_SUCCESSOR
                    successor.review_reason = "ambiguous_successor"


def _finish_after_rollback(db: Session, run_id: int, connection_id: int, error_code: str) -> None:
    try:
        run = db.get(FeedSyncRun, run_id)
        if run is not None:
            run.result, run.error_code, run.finished_at = "error", error_code[:64], _utcnow()
        connection = db.get(FeedConnection, connection_id)
        if connection is not None:
            connection.last_error_code = error_code[:64]
        db.commit()
    except SQLAlchemyError:
        db.rollback()


def sync_connection(
    db: Session,
    source: PlaidCardSource,
    cipher: TokenCipher,
    connection: FeedConnection,
    *,
    wait: bool = False,
    require_automatic: bool = False,
    sleep: Callable[[float], None] = time.sleep,
    on_wait: Callable[[int, int], None] | None = None,
    today: date | None = None,
) -> SyncResult:
    """One run for one connection. ``wait``: while the provider says it is not ready, look again (``WAIT_STEPS``)."""
    if connection.environment != source.env:
        raise EnvironmentMismatch(
            f"connection {connection.id} is a {connection.environment} connection; the client in use is {source.env}"
        )
    connection_id = connection.id

    with connection_sync_lock(db, connection_id) as acquired:
        if not acquired:
            return SyncResult(connection_id=connection_id, result="already_running")

        db.refresh(connection)  # the run that just finished may have changed it
        # Holding the lock, no run of this connection is under way: one without an end was left by a process that
        # stopped, and nothing else would ever close it.
        left_open = db.execute(
            sa.update(FeedSyncRun)
            .where(FeedSyncRun.connection_id == connection_id, FeedSyncRun.finished_at.is_(None))
            .values(result="error", error_code=ABANDONED, finished_at=_utcnow())
            .execution_options(synchronize_session=False)
        )
        if left_open.rowcount:
            db.commit()
        if connection.status != "active":
            return SyncResult(connection_id=connection_id, result="skipped", reason=f"status={connection.status}")
        if require_automatic and not connection.automatic:
            return SyncResult(connection_id=connection_id, result="skipped", reason="not_automatic")

        enabled = {
            account.source_account_id
            for account in db.query(FeedConnectionAccount).filter(
                FeedConnectionAccount.connection_id == connection_id,
                FeedConnectionAccount.enabled.is_(True),
                FeedConnectionAccount.type == "credit",
            )
        }
        if not enabled:
            return SyncResult(connection_id=connection_id, result="no_enabled_accounts")
        if not connection.access_token_enc:
            raise MissingToken(f"connection {connection_id} has no stored access token")
        access_token = cipher.decrypt(connection.access_token_enc)

        start_cursor = connection.sync_cursor
        run = FeedSyncRun(
            connection_id=connection_id, started_at=_utcnow(), start_cursor=start_cursor,
            requested_accounts=json.dumps(sorted(enabled)),
        )
        db.add(run)
        db.flush()
        run_id = run.id  # from the flush: reading it after the commit would need the database once more
        db.commit()

        def finished(result: str, changes: Changes, counts: _Counts | None = None, **more) -> SyncResult:
            counts = counts or _Counts()
            return SyncResult(
                connection_id=connection_id, result=result, run_id=run_id, pages=changes.pages,
                restarts=changes.restarts, rows_added=counts.added, rows_modified=counts.modified,
                rows_removed=counts.removed, rows_skipped=counts.skipped, rows_unreadable=counts.unreadable,
                update_status=changes.update_status, **more,
            )

        try:
            changes = read_changes(source, access_token, start_cursor)
            seq = len(changes.raw_pages)
            if wait and changes.complete and changes.update_status == NOT_READY:
                for step, seconds in enumerate(WAIT_STEPS, start=1):
                    if on_wait is not None:
                        on_wait(step, seconds)
                    sleep(seconds)
                    again = read_changes(source, access_token, start_cursor)
                    changes = replace(
                        again,
                        raw_pages=changes.raw_pages + tuple(
                            RawPage(seq=seq + i, endpoint=p.endpoint, text=p.text)
                            for i, p in enumerate(again.raw_pages)
                        ),
                        pages=changes.pages + again.pages,
                        restarts=changes.restarts + again.restarts,
                    )
                    seq = len(changes.raw_pages)
                    if not (changes.complete and changes.update_status == NOT_READY):
                        break

            # What the provider sent is kept even when nothing of it is applied.
            _store_raw_pages(db, run_id, changes.raw_pages)
            run.pages, run.restarts, run.update_status = changes.pages, changes.restarts, changes.update_status
            db.commit()

            if not changes.complete:
                code = (changes.error_code or "incomplete")[:64]
                run.result, run.error_code, run.finished_at = "error", code, _utcnow()
                connection.last_error_code = code
                if code in LOGIN_REQUIRED_CODES:
                    connection.status = "login_required"
                    _log_login_required(db, connection, code)
                db.commit()
                return finished("error", changes, error_code=code)

            if changes.update_status == NOT_READY:
                # A wait state: the provider has not pulled anything yet. The cursor stays where it is.
                run.result, run.error_code, run.finished_at = "not_ready", NOT_READY, _utcnow()
                db.commit()
                return finished("not_ready", changes, error_code=NOT_READY)

            now = _utcnow()
            counts = _apply(db, connection, run, changes, enabled, now)
            if changes.next_cursor:
                connection.sync_cursor = changes.next_cursor
            connection.update_status = changes.update_status
            if changes.update_status == HISTORY_COMPLETE and connection.history_ready_at is None:
                connection.history_ready_at = now
            connection.last_sync_at = now
            connection.last_error_code = None
            connection.login_alerted_at = None
            run.end_cursor = changes.next_cursor
            run.rows_added, run.rows_modified, run.rows_removed = counts.added, counts.modified, counts.removed
            run.rows_skipped, run.rows_unreadable = counts.skipped, counts.unreadable
            run.result, run.error_code, run.finished_at = "ok", None, now
            db.commit()  # the rows of every page and the new cursor together, or none of it

            # Matching runs in a separate transaction under the same connection lock.
            match_summary: MatchSummary | None = None
            try:
                match_summary = _match_connection_locked(db, connection, dry_run=False, today=today)
            except Exception as exc:  # noqa: BLE001 - sync already committed; match failure must not mask it
                db.rollback()
                matcher_logger.error(
                    "card_feed.match_error connection_id=%s error=%s",
                    connection_id,
                    type(exc).__name__,
                    extra={"connection_id": connection_id, "error": type(exc).__name__},
                )
            return finished("ok", changes, counts, match=match_summary)
        except SQLAlchemyError as exc:
            db.rollback()
            code = _db_error_code(exc)
            logger.error(
                "card_feed.db_error connection_id=%s code=%s", connection_id, code,
                extra={"connection_id": connection_id, "error_code": code},
            )
            _finish_after_rollback(db, run_id, connection_id, code)
            return SyncResult(connection_id=connection_id, result="error", error_code=code, run_id=run_id)
        except Exception as exc:
            db.rollback()
            _finish_after_rollback(db, run_id, connection_id, type(exc).__name__)
            raise


def sync_all(
    db: Session,
    source: PlaidCardSource,
    cipher: TokenCipher,
    *,
    today: date | None = None,
) -> SyncAllResult:
    """The scheduled job: check consent reminders for active connections, then sync every active automatic
    connection of the client's own environment, one after another. One connection failing never stops the next.
    Writes one count-only line per failure and one for the run."""
    reminders = check_consent_reminders(db, environment=source.env, today=today)
    connections = (
        db.query(FeedConnection)
        .filter(
            FeedConnection.status == "active",
            FeedConnection.automatic.is_(True),
            FeedConnection.environment == source.env,
        )
        .order_by(FeedConnection.id)
        .all()
    )
    results: list[SyncResult] = []
    for connection in connections:
        connection_id = connection.id
        try:
            result = sync_connection(db, source, cipher, connection, require_automatic=True, today=today)
        except Exception as exc:  # noqa: BLE001 - one connection must not stop the others
            db.rollback()
            result = SyncResult(connection_id=connection_id, result="error", error_code=type(exc).__name__)
        results.append(result)
        if result.result not in ("ok", "already_running"):
            logger.warning(
                "card_feed.sync_failed connection_id=%s state=%s error_code=%s",
                connection_id, result.result, result.error_code or result.reason or "-",
                extra={"connection_id": connection_id, "state": result.result},
            )
    summary = SyncAllResult(results=tuple(results), reminders_sent=reminders)
    logger.info(
        "card_feed.finished total=%s ok=%s failed=%s", summary.total, summary.ok_count, summary.failed_count,
        extra={"total": summary.total, "ok": summary.ok_count, "failed": summary.failed_count},
    )
    return summary
