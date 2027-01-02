"""Card feed review actions: link to an existing ledger entry, ignore with a reason, and reopen.

Step 3 (first version): NO path here writes, updates, or deletes any ledger or statement row. Every action writes
only to ``feed_transaction`` in a single transaction while holding both the per-connection advisory lock
(``connection_sync_lock``) and a non-blocking row lock (``SELECT ... FOR UPDATE NOWAIT``) on the target feed row,
so an action and a sync/match pass cannot interleave and a held row lock fails promptly instead of blocking.
``link`` also acquires the shared per-card transaction advisory lock (``acquire_card_claim_lock``) before reading
claims so concurrent claims across connections mapped to the same card (including split-group members) are
serialised.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from decimal import Decimal

import sqlalchemy as sa
from psycopg2.errors import LockNotAvailable
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.models.card_feed import FeedConnectionAccount, FeedTransaction
from app.models.ledger import Account, LedgerEntry
from app.services.errors import ConflictError, NotFoundError, ValidationError, violates
from app.services.statements.matching import Q, eligible_kinds

from .locks import acquire_card_claim_lock, connection_sync_lock
from .matcher import (
    claimed_ledger_entry_ids,
    classify_row_kind,
    entry_class,
    recompute_review_state_for_row,
    transfer_peer_is_non_card,
)
from .review import load_review_item

logger = logging.getLogger(__name__)

MAX_DECISION_NOTE_LEN = 500
_CLAIM_INDEX = "ux_feed_transaction_ledger_entry"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _normalise_actor(actor: str | None) -> str:
    cleaned = (actor or "").strip()
    return (cleaned or "api")[:64]


def _lookup_connection_id(db: Session, row_id: int) -> int:
    connection_id = db.scalar(sa.select(FeedTransaction.connection_id).where(FeedTransaction.id == row_id))
    if connection_id is None:
        raise NotFoundError(f"feed row {row_id} not found")
    return int(connection_id)


def _is_lock_not_available(exc: OperationalError) -> bool:
    orig = exc.orig
    return isinstance(orig, LockNotAvailable) or getattr(orig, "pgcode", None) == "55P03"


def _lock_row(db: Session, row_id: int) -> FeedTransaction:
    try:
        row = db.scalar(
            sa.select(FeedTransaction)
            .where(FeedTransaction.id == row_id)
            .with_for_update(nowait=True)
            .execution_options(populate_existing=True)
        )
    except OperationalError as exc:
        if _is_lock_not_available(exc):
            db.rollback()
            raise ConflictError("feed row is busy: another transaction holds a lock on this row") from exc
        raise
    if row is None:
        raise NotFoundError(f"feed row {row_id} not found")
    return row


def _validate_link_kind(db: Session, row: FeedTransaction, entry: LedgerEntry) -> str:
    """Validate that ``entry``'s kind is compatible with ``row`` and return the resolved row kind."""
    row_kind = row.kind or classify_row_kind(
        row.amount,
        provider_category=row.provider_category,
        provider_category_detail=row.provider_category_detail,
        merchant=row.merchant,
        description=row.description,
    )
    cls = entry_class(entry)

    if row_kind == "purchase":
        if cls not in eligible_kinds("card", "purchase"):
            raise ConflictError("wrong kind: purchase row can only link to an expense or receivable entry")
        return "purchase"

    if row_kind == "refund":
        if cls not in eligible_kinds("card", "refund"):
            raise ConflictError("wrong kind: refund row can only link to a refund entry")
        return "refund"

    if row_kind == "payment":
        if cls != "transfer_in":
            raise ConflictError("wrong kind: payment row can only link to a transfer_in entry")
        if not transfer_peer_is_non_card(db, entry):
            raise ConflictError("wrong kind: payment transfer leg must have a non-card peer leg")
        return "payment"

    # Unrecognised positive credit (kind is None, amount > 0): owner may resolve as refund or non-card payment.
    if row.amount is not None and row.amount > 0:
        if cls == "refund":
            return "refund"
        if cls == "transfer_in":
            if not transfer_peer_is_non_card(db, entry):
                raise ConflictError("wrong kind: payment transfer leg must have a non-card peer leg")
            return "payment"
        raise ConflictError("wrong kind: credit row can only link to a refund or non-card transfer_in entry")

    raise ConflictError("wrong kind: feed row kind cannot be linked")


def link(db: Session, row_id: int, entry_id: int, *, actor: str = "api") -> dict:
    """Link a ``review`` or ``staged`` feed row to an existing ledger entry. Writes nothing to the ledger."""
    connection_id = _lookup_connection_id(db, row_id)
    with connection_sync_lock(db, connection_id) as acquired:
        if not acquired:
            raise ConflictError("connection is busy: sync or action in progress")
        try:
            row = _lock_row(db, row_id)
            if row.state not in ("review", "staged"):
                raise ConflictError(f"wrong state: row is {row.state}; only review or staged rows can be linked")
            if row.removed_at is not None:
                raise ConflictError("wrong state: removed row cannot be linked")
            if row.provider_pending:
                raise ConflictError("wrong state: pending row cannot be linked")

            feed_account = db.scalar(
                sa.select(FeedConnectionAccount).where(
                    FeedConnectionAccount.connection_id == row.connection_id,
                    FeedConnectionAccount.source_account_id == row.provider_account_id,
                )
            )
            if feed_account is None or feed_account.ledger_account_id is None:
                raise ConflictError("wrong account: feed account is not mapped to a ledger account")

            ledger_account = db.get(Account, feed_account.ledger_account_id, populate_existing=True)
            known_date = row.provider_date if row.provider_date is not None else row.authorized_date
            if (
                ledger_account is not None
                and ledger_account.statement_live_from is not None
                and known_date is not None
                and known_date < ledger_account.statement_live_from
            ):
                raise ConflictError("wrong state: row is before statement_live_from")
            if (
                feed_account.handover_date is not None
                and known_date is not None
                and known_date < feed_account.handover_date
            ):
                raise ConflictError("wrong state: row is before handover_date")
            if row.amount is None or row.currency is None or row.provider_date is None:
                raise ConflictError("wrong state: incomplete row cannot be linked")

            entry = db.get(LedgerEntry, entry_id, populate_existing=True)
            if entry is None:
                raise NotFoundError(f"ledger entry {entry_id} not found")
            if entry.parent_entry_id is not None:
                raise ConflictError("wrong kind: child ledger entries cannot be linked directly")
            if entry.account_id != feed_account.ledger_account_id:
                raise ConflictError("wrong account: entry is not on the mapped card account")
            if entry.currency != row.currency:
                raise ConflictError("currency mismatch: entry currency differs from feed row")

            resolved_kind = _validate_link_kind(db, row, entry)

            acquire_card_claim_lock(db, feed_account.ledger_account_id)
            if entry.id in claimed_ledger_entry_ids(
                db, feed_account.ledger_account_id, exclude_row_ids=(row.id,)
            ):
                raise ConflictError("entry already claimed by another feed row")

            amount_differs = Decimal(entry.amount).quantize(Q) != Decimal(row.amount).quantize(Q)
            now = _utcnow()
            actor_label = _normalise_actor(actor)

            row.state = "matched"
            row.kind = resolved_kind
            row.ledger_entry_id = entry.id
            row.matched_at = now
            row.decided_at = now
            row.decided_by = actor_label
            row.decision_note = None
            row.review_reason = None
            row.reason = None
            # hint_entry_id is deliberately kept as-is.

            try:
                db.flush()
            except IntegrityError as exc:
                if violates(exc, _CLAIM_INDEX):
                    db.rollback()
                    raise ConflictError("entry already claimed by another feed row") from exc
                raise

            db.commit()
            logger.info(
                "card_feed.action_link connection_id=%s row_id=%s entry_id=%s actor=%s amount_differs=%s",
                connection_id,
                row_id,
                entry.id,
                actor_label,
                amount_differs,
                extra={
                    "connection_id": connection_id,
                    "row_id": row_id,
                    "entry_id": entry.id,
                    "actor": actor_label,
                    "amount_differs": amount_differs,
                },
            )
            item = load_review_item(db, row_id, amount_differs=amount_differs)
            assert item is not None
            return item
        except Exception:
            db.rollback()
            raise


def ignore(db: Session, row_id: int, reason: str, *, actor: str = "api") -> dict:
    """Ignore a ``review`` feed row with a required non-empty reason (1-500 chars after trim)."""
    note = (reason or "").strip()
    if not note:
        raise ValidationError("reason", "reason must not be empty")
    if len(note) > MAX_DECISION_NOTE_LEN:
        raise ValidationError("reason", f"reason must be at most {MAX_DECISION_NOTE_LEN} characters")

    connection_id = _lookup_connection_id(db, row_id)
    with connection_sync_lock(db, connection_id) as acquired:
        if not acquired:
            raise ConflictError("connection is busy: sync or action in progress")
        try:
            row = _lock_row(db, row_id)
            if row.state != "review":
                raise ConflictError(f"wrong state: row is {row.state}; only review rows can be ignored")
            if row.amount is None or row.currency is None or row.provider_date is None:
                raise ConflictError("wrong state: incomplete row cannot be ignored")

            now = _utcnow()
            actor_label = _normalise_actor(actor)

            row.state = "ignored"
            row.decision_note = note
            row.decided_at = now
            row.decided_by = actor_label
            row.review_reason = None
            row.reason = None
            row.ledger_entry_id = None
            row.matched_at = None

            db.flush()
            db.commit()
            logger.info(
                "card_feed.action_ignore connection_id=%s row_id=%s actor=%s",
                connection_id,
                row_id,
                actor_label,
                extra={"connection_id": connection_id, "row_id": row_id, "actor": actor_label},
            )
            item = load_review_item(db, row_id, amount_differs=False)
            assert item is not None
            return item
        except Exception:
            db.rollback()
            raise


def reopen(db: Session, row_id: int, *, actor: str = "api", today: date | None = None) -> dict:
    """Reopen a ``matched`` or ``ignored`` feed row back to ``review``.

    Clears link and decision metadata and recomputes ``review_reason`` using the matcher's rules without
    auto-matching the row. Because the match pass only evaluates ``staged`` rows (and ``sync._is_decided`` keeps
    non-unreadable ``review`` rows from being restaged), the reopened row stays in ``review`` until a person acts.
    """
    connection_id = _lookup_connection_id(db, row_id)
    with connection_sync_lock(db, connection_id) as acquired:
        if not acquired:
            raise ConflictError("connection is busy: sync or action in progress")
        try:
            row = _lock_row(db, row_id)
            if row.state not in ("matched", "ignored"):
                raise ConflictError(f"wrong state: row is {row.state}; only matched or ignored rows can be reopened")

            actor_label = _normalise_actor(actor)

            row.state = "review"
            row.ledger_entry_id = None
            row.matched_at = None
            row.decided_at = None
            row.decided_by = None
            row.decision_note = None
            row.review_reason = None
            row.reason = None
            db.flush()

            review_reason, reason_text, hint_entry_id = recompute_review_state_for_row(db, row, today=today)
            row.review_reason = review_reason
            row.reason = reason_text
            row.hint_entry_id = hint_entry_id

            db.flush()
            db.commit()
            logger.info(
                "card_feed.action_reopen connection_id=%s row_id=%s actor=%s review_reason=%s",
                connection_id,
                row_id,
                actor_label,
                review_reason,
                extra={
                    "connection_id": connection_id,
                    "row_id": row_id,
                    "actor": actor_label,
                    "review_reason": review_reason,
                },
            )
            item = load_review_item(db, row_id, amount_differs=False)
            assert item is not None
            return item
        except Exception:
            db.rollback()
            raise
