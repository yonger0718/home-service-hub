"""Card feed review actions: link, bulk-link, ignore, reopen, and admin statement-credit booking.

Link, bulk-link, ignore, and reopen write only to ``feed_transaction`` while holding the per-connection advisory
lock (``connection_sync_lock``) and non-blocking row lock(s) (``SELECT ... FOR UPDATE NOWAIT``). ``book_credit``
(admin scope only) atomically creates a manual ``reward`` ledger entry in the system reward category and links the
row under the same locks, idempotently by ``client_token``.
"""
from __future__ import annotations

import json
import logging
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

import sqlalchemy as sa
from psycopg2.errors import LockNotAvailable
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.models.card_feed import FeedConnectionAccount, FeedTransaction
from app.models.ledger import Account, LedgerEntry
from app.services import entry_write_service as ews
from app.services.errors import CodedConflictError, ConflictError, NotFoundError, ValidationError, violates
from app.services.statements.matching import Q, eligible_kinds

from .locks import connection_sync_lock
from .matcher import (
    _expand_claimed_groups,
    claimed_ledger_entry_ids,
    classify_row_kind,
    date_distance,
    entry_class,
    recompute_review_state_for_row,
    transfer_peer_is_non_card,
)
from .review import load_review_item, load_review_items, serialize_candidate

logger = logging.getLogger(__name__)

MAX_DECISION_NOTE_LEN = 500
MIN_BULK_LINK_PAIRS = 2
MAX_BULK_LINK_PAIRS = 50
EXISTING_CREDIT_WINDOW_DAYS = 7
EXISTING_CREDIT_CODE = "existing_credit"
_CLAIM_INDEX = "ux_feed_transaction_connection_ledger_entry"
_BOOK_TOKEN_INDEX = "ux_feed_transaction_book_credit_token"
_MANUAL_SOURCE = "manual"
_DEFAULT_CREDIT_NAME = "帳單折抵"
_NAME_MAX_LEN = 128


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


def _lock_rows(db: Session, row_ids: list[int]) -> dict[int, FeedTransaction]:
    ordered = sorted(set(row_ids))
    try:
        rows = list(
            db.scalars(
                sa.select(FeedTransaction)
                .where(FeedTransaction.id.in_(ordered))
                .order_by(FeedTransaction.id)
                .with_for_update(nowait=True)
                .execution_options(populate_existing=True)
            )
        )
    except OperationalError as exc:
        if _is_lock_not_available(exc):
            db.rollback()
            raise ConflictError("feed row is busy: another transaction holds a lock on this row") from exc
        raise
    return {row.id: row for row in rows}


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

    if row_kind == "payment":
        if cls != "transfer_in":
            raise ConflictError("wrong kind: payment row can only link to a transfer_in entry")
        if not transfer_peer_is_non_card(db, entry):
            raise ConflictError("wrong kind: payment transfer leg must have a non-card peer leg")
        return "payment"

    if row_kind == "reward":
        if row.amount is not None and row.amount > 0 and cls in eligible_kinds("card", "reward"):
            return "reward"
        raise ConflictError("wrong kind: reward row can only link to a reward entry")

    if row_kind == "refund":
        if cls in eligible_kinds("card", "refund"):
            return "refund"
        if row.amount is not None and row.amount > 0 and cls in eligible_kinds("card", "reward"):
            return "reward"
        raise ConflictError("wrong kind: refund row can only link to a refund or reward entry")

    # Unrecognised positive credit (kind is None, amount > 0): owner may resolve as refund, reward, or non-card payment.
    if row.amount is not None and row.amount > 0:
        if cls in eligible_kinds("card", "refund"):
            return "refund"
        if cls in eligible_kinds("card", "reward"):
            return "reward"
        if cls == "transfer_in":
            if not transfer_peer_is_non_card(db, entry):
                raise ConflictError("wrong kind: payment transfer leg must have a non-card peer leg")
            return "payment"
        raise ConflictError("wrong kind: credit row can only link to a refund, reward, or non-card transfer_in entry")

    raise ConflictError("wrong kind: feed row kind cannot be linked")


def _validate_link_pair(
    db: Session,
    row: FeedTransaction,
    entry_id: int,
    *,
    extra_claimed_by_conn: dict[int, set[int]] | None = None,
) -> tuple[LedgerEntry, str, bool]:
    """Validate one ``(row, entry_id)`` link pair and return ``(entry, resolved_kind, amount_differs)``."""
    if row.state not in ("review", "staged"):
        raise ConflictError(f"wrong state: row is {row.state}; only review or staged rows can be linked")
    if row.removed_at is not None:
        raise ConflictError("wrong state: removed row cannot be linked")
    if row.amount is None or row.currency is None or row.provider_date is None:
        raise ConflictError("wrong state: incomplete row cannot be linked")

    feed_account = db.scalar(
        sa.select(FeedConnectionAccount).where(
            FeedConnectionAccount.connection_id == row.connection_id,
            FeedConnectionAccount.source_account_id == row.provider_account_id,
        )
    )
    if feed_account is None or feed_account.ledger_account_id is None:
        raise ConflictError("wrong account: feed account is not mapped to a ledger account")

    ledger_account = db.get(Account, feed_account.ledger_account_id, populate_existing=True)
    if (
        ledger_account is not None
        and ledger_account.statement_live_from is not None
        and row.posted_date is not None
        and row.posted_date < ledger_account.statement_live_from
    ):
        raise ConflictError("wrong state: row is before statement_live_from")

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

    claimed = claimed_ledger_entry_ids(db, row.connection_id, exclude_row_ids=(row.id,))
    if extra_claimed_by_conn is not None:
        claimed = claimed | extra_claimed_by_conn.get(row.connection_id, set())
    if entry.id in claimed:
        raise ConflictError("entry already claimed by another feed row")

    amount_differs = Decimal(entry.amount).quantize(Q) != Decimal(row.amount).quantize(Q)
    return entry, resolved_kind, amount_differs


def _apply_link_fields(
    row: FeedTransaction,
    *,
    entry_id: int,
    resolved_kind: str,
    now: datetime,
    actor_label: str,
    book_credit_token: str | None = None,
) -> None:
    row.state = "matched"
    row.kind = resolved_kind
    row.ledger_entry_id = entry_id
    row.matched_at = now
    row.decided_at = now
    row.decided_by = actor_label
    row.decision_note = None
    row.review_reason = None
    row.reason = None
    row.change_before = None
    row.book_credit_token = book_credit_token
    # hint_entry_id is deliberately kept as-is.


def link(db: Session, row_id: int, entry_id: int, *, actor: str = "api") -> dict:
    """Link a ``review`` or ``staged`` feed row to an existing ledger entry. Writes nothing to the ledger."""
    connection_id = _lookup_connection_id(db, row_id)
    with connection_sync_lock(db, connection_id) as acquired:
        if not acquired:
            raise ConflictError("connection is busy: sync or action in progress")
        try:
            row = _lock_row(db, row_id)
            entry, resolved_kind, amount_differs = _validate_link_pair(db, row, entry_id)
            now = _utcnow()
            actor_label = _normalise_actor(actor)
            _apply_link_fields(row, entry_id=entry.id, resolved_kind=resolved_kind, now=now, actor_label=actor_label)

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


def _pair_label(idx: int, row_id: int, entry_id: int) -> str:
    return f"pair {idx} (row_id={row_id}, entry_id={entry_id})"


def bulk_link(db: Session, pairs: list[tuple[int, int]], *, actor: str = "api") -> dict:
    """Atomically link 2-50 ``(row_id, entry_id)`` pairs in one transaction under connection and row locks.

    Any validation or lock failure rolls back everything and names the failing pair. Writes nothing to the ledger.
    """
    if len(pairs) < MIN_BULK_LINK_PAIRS or len(pairs) > MAX_BULK_LINK_PAIRS:
        raise ValidationError(
            "pairs", f"pairs must contain between {MIN_BULK_LINK_PAIRS} and {MAX_BULK_LINK_PAIRS} items"
        )

    seen_rows: set[int] = set()
    seen_entries: set[int] = set()
    for idx, (row_id, entry_id) in enumerate(pairs):
        if row_id in seen_rows:
            raise ValidationError("pairs", f"{_pair_label(idx, row_id, entry_id)}: duplicate row_id {row_id}")
        if entry_id in seen_entries:
            raise ValidationError("pairs", f"{_pair_label(idx, row_id, entry_id)}: duplicate entry_id {entry_id}")
        seen_rows.add(row_id)
        seen_entries.add(entry_id)

    row_ids = [row_id for row_id, _ in pairs]
    conn_rows = db.execute(
        sa.select(FeedTransaction.id, FeedTransaction.connection_id).where(FeedTransaction.id.in_(row_ids))
    ).all()
    conn_by_row = {int(rid): int(cid) for rid, cid in conn_rows}
    for idx, (row_id, entry_id) in enumerate(pairs):
        if row_id not in conn_by_row:
            raise NotFoundError(f"{_pair_label(idx, row_id, entry_id)}: feed row {row_id} not found")

    sorted_conns = sorted(set(conn_by_row.values()))
    with ExitStack() as stack:
        for cid in sorted_conns:
            acquired = stack.enter_context(connection_sync_lock(db, cid))
            if not acquired:
                raise ConflictError("connection is busy: sync or action in progress")
        try:
            locked_rows = _lock_rows(db, row_ids)
            extra_claimed_by_conn: dict[int, set[int]] = {}
            planned: list[tuple[FeedTransaction, LedgerEntry, str, bool]] = []

            for idx, (row_id, entry_id) in enumerate(pairs):
                row = locked_rows.get(row_id)
                if row is None:
                    raise NotFoundError(f"{_pair_label(idx, row_id, entry_id)}: feed row {row_id} not found")
                try:
                    entry, resolved_kind, amount_differs = _validate_link_pair(
                        db, row, entry_id, extra_claimed_by_conn=extra_claimed_by_conn
                    )
                except NotFoundError as exc:
                    raise NotFoundError(f"{_pair_label(idx, row_id, entry_id)}: {exc}") from exc
                except ConflictError as exc:
                    raise ConflictError(f"{_pair_label(idx, row_id, entry_id)}: {exc}") from exc
                except ValidationError as exc:
                    raise ValidationError(exc.field, f"{_pair_label(idx, row_id, entry_id)}: {exc.message}") from exc

                batch_claimed = _expand_claimed_groups(db, {entry.id})
                extra_claimed_by_conn.setdefault(row.connection_id, set()).update(batch_claimed)
                planned.append((row, entry, resolved_kind, amount_differs))

            now = _utcnow()
            actor_label = _normalise_actor(actor)
            amount_differs_overrides: dict[int, bool] = {}
            for row, entry, resolved_kind, amount_differs in planned:
                _apply_link_fields(
                    row, entry_id=entry.id, resolved_kind=resolved_kind, now=now, actor_label=actor_label
                )
                amount_differs_overrides[row.id] = amount_differs

            try:
                db.flush()
            except IntegrityError as exc:
                if violates(exc, _CLAIM_INDEX):
                    db.rollback()
                    raise ConflictError("entry already claimed by another feed row") from exc
                raise

            db.commit()
            logger.info(
                "card_feed.action_bulk_link count=%s actor=%s",
                len(planned),
                actor_label,
                extra={"count": len(planned), "actor": actor_label},
            )
            items = load_review_items(db, row_ids, amount_differs_overrides=amount_differs_overrides)
            return {"items": items}
        except Exception:
            db.rollback()
            raise


def book_credit(
    db: Session,
    row_id: int,
    *,
    name: str | None,
    entry_date: date | None,
    client_token: UUID,
    actor: str = "api",
) -> dict:
    """Book a statement credit (``kind='reward'``) for a positive non-payment feed row and link the row to it.

    Idempotent on ``client_token``: repeating with the same token on the already-booked row returns the first result.
    If an unclaimed ``reward`` entry already exists on the same card, currency, and amount within ±7 days, books
    nothing and raises 409 ``existing_credit`` listing those entries so the page can offer to link one instead.
    """
    token_str = str(client_token)
    connection_id = _lookup_connection_id(db, row_id)
    with connection_sync_lock(db, connection_id) as acquired:
        if not acquired:
            raise ConflictError("connection is busy: sync or action in progress")
        try:
            row = _lock_row(db, row_id)

            # Idempotent replay with the same client_token on the same already-booked row.
            if (
                row.book_credit_token is not None
                and row.book_credit_token == token_str
                and row.state == "matched"
                and row.ledger_entry_id is not None
            ):
                item = load_review_item(db, row.id)
                assert item is not None
                return item

            other_with_token = db.scalar(
                sa.select(FeedTransaction.id).where(
                    FeedTransaction.book_credit_token == token_str,
                    FeedTransaction.id != row.id,
                )
            )
            if other_with_token is not None:
                raise ConflictError("client_token already used for another feed row")

            if row.state not in ("review", "staged"):
                raise ConflictError(
                    f"wrong state: row is {row.state}; only review or staged rows can book a credit"
                )
            if row.removed_at is not None:
                raise ConflictError("wrong state: removed row cannot book a credit")
            if row.amount is None or row.currency is None or row.provider_date is None:
                raise ConflictError("wrong state: incomplete row cannot book a credit")

            row_kind = row.kind or classify_row_kind(
                row.amount,
                provider_category=row.provider_category,
                provider_category_detail=row.provider_category_detail,
                merchant=row.merchant,
                description=row.description,
            )
            if row.amount <= 0 or row_kind in ("purchase", "payment"):
                raise ConflictError("wrong kind: only positive non-payment rows can book a statement credit")

            feed_account = db.scalar(
                sa.select(FeedConnectionAccount).where(
                    FeedConnectionAccount.connection_id == row.connection_id,
                    FeedConnectionAccount.source_account_id == row.provider_account_id,
                )
            )
            if feed_account is None or feed_account.ledger_account_id is None:
                raise ConflictError("wrong account: feed account is not mapped to a ledger account")

            ledger_account = db.get(Account, feed_account.ledger_account_id, populate_existing=True)
            if ledger_account is None:
                raise ConflictError("wrong account: mapped ledger account not found")
            if (
                ledger_account.statement_live_from is not None
                and row.posted_date is not None
                and row.posted_date < ledger_account.statement_live_from
            ):
                raise ConflictError("wrong state: row is before statement_live_from")
            if row.currency != ledger_account.currency:
                raise ConflictError("currency mismatch: feed row currency differs from card account currency")

            chosen_date = entry_date or row.authorized_date or row.posted_date or row.provider_date
            assert chosen_date is not None
            posted = row.posted_date or chosen_date
            target_amount = Decimal(row.amount).quantize(Q)

            anchor_dates = [d for d in (chosen_date, row.authorized_date, row.posted_date) if d is not None]
            min_day = min(anchor_dates) - timedelta(days=EXISTING_CREDIT_WINDOW_DAYS)
            max_day = max(anchor_dates) + timedelta(days=EXISTING_CREDIT_WINDOW_DAYS)
            claimed = claimed_ledger_entry_ids(db, row.connection_id, exclude_row_ids=(row.id,))

            existing_candidates = list(
                db.scalars(
                    sa.select(LedgerEntry)
                    .where(
                        LedgerEntry.account_id == ledger_account.id,
                        LedgerEntry.parent_entry_id.is_(None),
                        LedgerEntry.kind == "reward",
                        LedgerEntry.currency == ledger_account.currency,
                        LedgerEntry.amount == target_amount,
                        sa.or_(
                            LedgerEntry.entry_date.between(min_day, max_day),
                            LedgerEntry.posted_date.between(min_day, max_day),
                        ),
                    )
                    .order_by(LedgerEntry.entry_date.desc(), LedgerEntry.id.desc())
                )
            )
            matching_existing: list[LedgerEntry] = []
            for cand in existing_candidates:
                if cand.id in claimed:
                    continue
                cand_posted = cand.posted_date or cand.entry_date
                dist = date_distance(posted, row.authorized_date, cand_posted, cand.entry_date)
                if dist <= EXISTING_CREDIT_WINDOW_DAYS or abs((cand.entry_date - chosen_date).days) <= EXISTING_CREDIT_WINDOW_DAYS:
                    matching_existing.append(cand)

            if matching_existing:
                serialized = [
                    serialize_candidate(cand, row, card_currency=ledger_account.currency)
                    for cand in matching_existing
                ]
                payload = json.dumps(
                    {"entries": serialized},
                    default=lambda v: v.isoformat() if isinstance(v, (date, datetime)) else str(v),
                    ensure_ascii=False,
                )
                raise CodedConflictError(EXISTING_CREDIT_CODE, payload)

            bank_text = (row.merchant or row.description or "").strip()
            resolved_name = (name.strip() if name and name.strip() else (bank_text or _DEFAULT_CREDIT_NAME))[
                :_NAME_MAX_LEN
            ]
            resolved_merchant = bank_text[:_NAME_MAX_LEN] if bank_text else None

            entry = LedgerEntry(
                account_id=ledger_account.id,
                currency=ledger_account.currency,
                kind="reward",
                amount=target_amount,
                entry_date=chosen_date,
                posted_date=posted,
                category_id=ews.system_category_id(db, "reward"),
                name=resolved_name,
                merchant=resolved_merchant,
                source=_MANUAL_SOURCE,
                needs_review=False,
            )
            db.add(entry)
            db.flush()

            now = _utcnow()
            actor_label = _normalise_actor(actor)
            _apply_link_fields(
                row,
                entry_id=entry.id,
                resolved_kind="reward",
                now=now,
                actor_label=actor_label,
                book_credit_token=token_str,
            )

            try:
                db.flush()
            except IntegrityError as exc:
                if violates(exc, _BOOK_TOKEN_INDEX):
                    db.rollback()
                    raise ConflictError("client_token already used for another feed row") from exc
                if violates(exc, _CLAIM_INDEX):
                    db.rollback()
                    raise ConflictError("entry already claimed by another feed row") from exc
                raise

            db.commit()
            logger.info(
                "card_feed.action_book_credit connection_id=%s row_id=%s entry_id=%s actor=%s",
                connection_id,
                row_id,
                entry.id,
                actor_label,
                extra={
                    "connection_id": connection_id,
                    "row_id": row_id,
                    "entry_id": entry.id,
                    "actor": actor_label,
                },
            )
            item = load_review_item(db, row_id, amount_differs=False)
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
            row.change_before = None
            row.book_credit_token = None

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

    Clears link and decision metadata (never deleting any ledger entry) and recomputes ``review_reason`` using the
    matcher's rules without auto-matching the row. Because the match pass only evaluates ``staged`` rows (and
    ``sync._is_decided`` keeps non-unreadable ``review`` rows from being restaged), the reopened row stays in
    ``review`` until a person acts.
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
            row.change_before = None
            row.book_credit_token = None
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
