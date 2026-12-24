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
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone

import sqlalchemy as sa
from shared_lib.plaid_link.cipher import TokenCipher
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.card_feed import (
    FEED_LINKED_STATES, FeedConnection, FeedConnectionAccount, FeedSyncRaw, FeedSyncRun, FeedTransaction,
)

from .locks import connection_sync_lock
from .source import NOT_READY, Changes, FeedRow, PlaidCardSource, RawPage, read_changes

logger = logging.getLogger(__name__)

WAIT_STEPS = (5, 10, 20, 30, 60, 60, 120, 120, 180)  # seconds between looks while the provider is not ready
LOGIN_REQUIRED_CODES = frozenset(
    {"ITEM_LOGIN_REQUIRED", "ITEM_LOCKED", "USER_SETUP_REQUIRED", "INVALID_CREDENTIALS", "USER_PERMISSION_REVOKED"}
)
HISTORY_COMPLETE = "HISTORICAL_UPDATE_COMPLETE"
UNREADABLE = "unreadable: "
CHANGED_AFTER_LINK = "the provider changed this row after it was linked"
REMOVED_AFTER_LINK = "the provider removed this row after it was linked"
_ID_CHUNK = 500


class CardFeedError(Exception):
    """Base class of the card feed's own refusals. Its text never holds a token, an item id or a row's content."""


class EnvironmentMismatch(CardFeedError):
    """The connection belongs to another provider environment than the client in use."""


class MissingToken(CardFeedError):
    """The connection has no stored access token."""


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


@dataclass(frozen=True)
class SyncAllResult:
    results: tuple[SyncResult, ...] = ()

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


def _fresh_state(row: FeedRow) -> tuple[str, str | None]:
    """State and reason of a row nothing has been decided about yet."""
    if row.pending:
        return "pending", None
    if row.bad_fields:
        return "review", UNREADABLE + ", ".join(row.bad_fields)
    return "staged", None


def _write_fields(stored: FeedTransaction, row: FeedRow) -> None:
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


def _update_row(stored: FeedTransaction, row: FeedRow) -> None:
    if _is_linked(stored):
        # The ledger entry is never changed or deleted because the provider changed its mind: the owner looks.
        changed = (
            row.pending
            or bool(row.bad_fields)
            or row.amount != stored.amount
            or row.currency != stored.currency
            or row.provider_date != stored.provider_date
            or row.provider_account_id != stored.provider_account_id
        )
        was = f"{stored.amount} {stored.currency} on {stored.provider_date}"  # what the ledger entry was tied to
        _write_fields(stored, row)
        stored.posted_date = stored.provider_date  # a linked row stays a posted row, whatever the provider now says
        if changed and stored.state != "review":
            stored.state, stored.reason = "review", f"{CHANGED_AFTER_LINK} (was {was})"
        return

    _write_fields(stored, row)
    stored.pending = row.pending
    undecided = stored.state in ("pending", "staged") or (
        stored.state == "review" and (stored.reason or "").startswith(UNREADABLE)
    )
    if row.pending or row.bad_fields or undecided:
        # A row a person or a later step decided about (ignored, out of scope, review) keeps that decision unless
        # the provider made it pending again or sent something that cannot be read.
        stored.state, stored.reason = _fresh_state(row)


def _apply(
    db: Session, connection: FeedConnection, run: FeedSyncRun, changes: Changes, enabled: set[str], now: datetime
) -> _Counts:
    """Every row of the update into ``feed_transaction``. The caller commits or rolls back the whole of it."""
    counts = _Counts()
    upserts: list[FeedRow] = [*changes.added, *changes.modified]  # in the provider's order: the last word wins
    stored = _existing_rows(
        db, connection.id,
        [r.provider_transaction_id for r in upserts] + [r.provider_transaction_id for r in changes.removed],
    )
    touched: dict[str, FeedTransaction] = {}
    created: set[str] = set()

    for row in upserts:
        key = row.provider_transaction_id
        current = stored.get(key)
        if current is None:
            if row.provider_account_id not in enabled:
                counts.skipped += 1
                continue
            state, reason = _fresh_state(row)
            current = FeedTransaction(
                connection_id=connection.id, provider_transaction_id=key, pending=row.pending, state=state,
                reason=reason, first_seen_run_id=run.id, last_seen_run_id=run.id,
            )
            _write_fields(current, row)
            db.add(current)
            stored[key] = current
            created.add(key)
            counts.added += 1
        else:
            if key not in created and key not in touched:
                counts.modified += 1
            _update_row(current, row)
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
        touched[current.provider_transaction_id] = current
        counts.removed += 1

    db.flush()
    _link_successors(db, connection.id, touched.values())
    return counts


def _link_successors(db: Session, connection_id: int, touched: Iterable[FeedTransaction]) -> None:
    """Mark each pending row with the posted row that took its place, whichever of the two arrived first, in
    this run or an earlier one."""
    touched = list(touched)
    pending_ids = {row.pending_transaction_id for row in touched if not row.pending and row.pending_transaction_id}
    pending_ids |= {row.provider_transaction_id for row in touched if row.pending}
    if not pending_ids:
        return
    pending_rows = {
        pid: row for pid, row in _existing_rows(db, connection_id, pending_ids).items() if row.pending
    }
    if not pending_rows:
        return
    wanted = sorted(pending_rows)
    for start in range(0, len(wanted), _ID_CHUNK):
        successors = db.query(FeedTransaction).filter(
            FeedTransaction.connection_id == connection_id,
            FeedTransaction.pending.is_(False),
            FeedTransaction.pending_transaction_id.in_(wanted[start:start + _ID_CHUNK]),
        ).order_by(FeedTransaction.id)
        for successor in successors:
            pending_row = pending_rows[successor.pending_transaction_id]
            if pending_row.superseded_by is None:
                pending_row.superseded_by = successor.id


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
        if connection.status != "active":
            return SyncResult(connection_id=connection_id, result="skipped", reason=f"status={connection.status}")
        if require_automatic and not connection.automatic:
            return SyncResult(connection_id=connection_id, result="skipped", reason="not_automatic")

        enabled = {
            account.source_account_id
            for account in db.query(FeedConnectionAccount).filter(
                FeedConnectionAccount.connection_id == connection_id, FeedConnectionAccount.enabled.is_(True)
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
        db.commit()
        run_id = run.id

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
            return finished("ok", changes, counts)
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


def sync_all(db: Session, source: PlaidCardSource, cipher: TokenCipher) -> SyncAllResult:
    """The scheduled job: every active automatic connection of the client's own environment, one after another.
    One connection failing never stops the next. Writes one count-only line per failure and one for the run."""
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
            result = sync_connection(db, source, cipher, connection, require_automatic=True)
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
    summary = SyncAllResult(results=tuple(results))
    logger.info(
        "card_feed.finished total=%s ok=%s failed=%s", summary.total, summary.ok_count, summary.failed_count,
        extra={"total": summary.total, "ok": summary.ok_count, "failed": summary.failed_count},
    )
    return summary
