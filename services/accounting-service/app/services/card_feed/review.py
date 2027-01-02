"""Read-only queries for the card feed review list (steps 2 & 3). Never writes to any table."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models.card_feed import FeedConnection, FeedConnectionAccount, FeedTransaction
from app.models.ledger import Account, LedgerEntry
from app.services import ledger_service

DEFAULT_REVIEW_WINDOW_DAYS = 90
_Q = Decimal("0.0001")


def serialize_review_item(
    tx: FeedTransaction,
    *,
    feed_account_name: str | None,
    account_mask: str | None,
    mapped_ledger_id: int | None,
    ledger_account_name: str | None,
    connection_label: str | None,
    linked_entry_amount: Decimal | None = None,
    amount_differs: bool | None = None,
) -> dict:
    if amount_differs is None:
        amount_differs = bool(
            tx.ledger_entry_id is not None
            and linked_entry_amount is not None
            and tx.amount is not None
            and Decimal(linked_entry_amount).quantize(_Q) != Decimal(tx.amount).quantize(_Q)
        )
    return {
        "id": tx.id,
        "connection_id": tx.connection_id,
        "ledger_account_id": mapped_ledger_id,
        "account_label": ledger_account_name or feed_account_name or connection_label or "-",
        "account_mask": account_mask,
        "state": tx.state,
        "posted_date": tx.posted_date,
        "authorized_date": tx.authorized_date,
        "amount": tx.amount,
        "currency": tx.currency,
        "merchant": tx.merchant,
        "description": tx.description,
        "kind": tx.kind,
        "reason": tx.review_reason,
        "hint_entry_id": tx.hint_entry_id,
        "removed": tx.removed_at is not None,
        "ledger_entry_id": tx.ledger_entry_id,
        "matched_at": tx.matched_at,
        "decided_at": tx.decided_at,
        "decided_by": tx.decided_by,
        "decision_note": tx.decision_note,
        "amount_differs": amount_differs,
    }


def load_review_item(db: Session, row_id: int, *, amount_differs: bool | None = None) -> dict | None:
    """Load and serialize one ``feed_transaction`` row by id using the review list schema."""
    join_cond = sa.and_(
        FeedConnectionAccount.connection_id == FeedTransaction.connection_id,
        FeedConnectionAccount.source_account_id == FeedTransaction.provider_account_id,
    )
    row = db.execute(
        sa.select(
            FeedTransaction,
            FeedConnectionAccount.name.label("feed_account_name"),
            FeedConnectionAccount.mask.label("account_mask"),
            FeedConnectionAccount.ledger_account_id.label("ledger_account_id"),
            Account.name.label("ledger_account_name"),
            FeedConnection.label.label("connection_label"),
            LedgerEntry.amount.label("linked_entry_amount"),
        )
        .select_from(FeedTransaction)
        .outerjoin(FeedConnectionAccount, join_cond)
        .outerjoin(Account, Account.id == FeedConnectionAccount.ledger_account_id)
        .outerjoin(FeedConnection, FeedConnection.id == FeedTransaction.connection_id)
        .outerjoin(LedgerEntry, LedgerEntry.id == FeedTransaction.ledger_entry_id)
        .where(FeedTransaction.id == row_id)
    ).one_or_none()
    if row is None:
        return None
    (
        tx,
        feed_account_name,
        account_mask,
        mapped_ledger_id,
        ledger_account_name,
        connection_label,
        linked_entry_amount,
    ) = row
    return serialize_review_item(
        tx,
        feed_account_name=feed_account_name,
        account_mask=account_mask,
        mapped_ledger_id=mapped_ledger_id,
        ledger_account_name=ledger_account_name,
        connection_label=connection_label,
        linked_entry_amount=linked_entry_amount,
        amount_differs=amount_differs,
    )


def _state_counts(
    db: Session,
    *,
    connection_id: int | None = None,
    ledger_account_id: int | None = None,
) -> dict[str, int]:
    stmt = sa.select(FeedTransaction.state, FeedTransaction.kind, sa.func.count(FeedTransaction.id)).where(
        sa.or_(
            FeedTransaction.state != "resent_from_previous",
            FeedTransaction.removed_at.is_(None),
        )
    )
    if ledger_account_id is not None:
        stmt = stmt.join(
            FeedConnectionAccount,
            sa.and_(
                FeedConnectionAccount.connection_id == FeedTransaction.connection_id,
                FeedConnectionAccount.source_account_id == FeedTransaction.provider_account_id,
            ),
        ).where(FeedConnectionAccount.ledger_account_id == ledger_account_id)
    if connection_id is not None:
        stmt = stmt.where(FeedTransaction.connection_id == connection_id)
    stmt = stmt.group_by(FeedTransaction.state, FeedTransaction.kind)

    counts: dict[str, int] = {
        "pending": 0,
        "staged": 0,
        "staged_payments": 0,
        "matched": 0,
        "created": 0,
        "review": 0,
        "ignored": 0,
        "out_of_scope": 0,
        "resent_from_previous": 0,
    }
    for state, kind, count in db.execute(stmt).all():
        n = int(count)
        if state == "staged" and kind == "payment":
            counts["staged_payments"] += n
        elif state in counts:
            counts[state] += n
    return counts


def list_review_items(
    db: Session,
    *,
    state: str = "review",
    limit: int = 50,
    offset: int = 0,
    include_all: bool = False,
    reason: str | None = None,
    connection_id: int | None = None,
    ledger_account_id: int | None = None,
    today: date | None = None,
) -> dict:
    """List ``feed_transaction`` rows (newest first), with per-state counts.

    ``state`` defaults to ``"review"``; ``"ignored"`` lists ignored rows and ``"matched"`` lists rows linked by a
    person (``decided_at IS NOT NULL``). Default window is the last 90 days by posted date; pass ``include_all=True``
    to include older items. ``out_of_scope`` rows and rows before ``statement_live_from`` are never listed.
    """
    day = today or ledger_service._today()

    known_date = sa.func.coalesce(
        FeedTransaction.posted_date,
        FeedTransaction.provider_date,
        FeedTransaction.authorized_date,
    )

    filters = [
        FeedTransaction.state == state,
        # Apply statement_live_from and handover_date to every dated row, including include_all=True.
        sa.or_(
            Account.statement_live_from.is_(None),
            known_date.is_(None),
            known_date >= Account.statement_live_from,
        ),
        sa.or_(
            FeedConnectionAccount.handover_date.is_(None),
            known_date.is_(None),
            known_date >= FeedConnectionAccount.handover_date,
        ),
    ]
    if state == "matched":
        filters.append(FeedTransaction.decided_at.isnot(None))
    if connection_id is not None:
        filters.append(FeedTransaction.connection_id == connection_id)
    if ledger_account_id is not None:
        filters.append(FeedConnectionAccount.ledger_account_id == ledger_account_id)
    if reason is not None:
        filters.append(FeedTransaction.review_reason == reason)
    if not include_all:
        cutoff = day - timedelta(days=DEFAULT_REVIEW_WINDOW_DAYS)
        filters.append(
            sa.or_(
                known_date >= cutoff,
                sa.and_(
                    known_date.is_(None),
                    sa.cast(FeedTransaction.created_at, sa.Date) >= cutoff,
                ),
            )
        )

    join_cond = sa.and_(
        FeedConnectionAccount.connection_id == FeedTransaction.connection_id,
        FeedConnectionAccount.source_account_id == FeedTransaction.provider_account_id,
    )

    total = int(
        db.execute(
            sa.select(sa.func.count(FeedTransaction.id))
            .select_from(FeedTransaction)
            .outerjoin(FeedConnectionAccount, join_cond)
            .outerjoin(Account, Account.id == FeedConnectionAccount.ledger_account_id)
            .where(*filters)
        ).scalar_one()
    )

    rows = db.execute(
        sa.select(
            FeedTransaction,
            FeedConnectionAccount.name.label("feed_account_name"),
            FeedConnectionAccount.mask.label("account_mask"),
            FeedConnectionAccount.ledger_account_id.label("ledger_account_id"),
            Account.name.label("ledger_account_name"),
            FeedConnection.label.label("connection_label"),
            LedgerEntry.amount.label("linked_entry_amount"),
        )
        .select_from(FeedTransaction)
        .outerjoin(FeedConnectionAccount, join_cond)
        .outerjoin(Account, Account.id == FeedConnectionAccount.ledger_account_id)
        .outerjoin(FeedConnection, FeedConnection.id == FeedTransaction.connection_id)
        .outerjoin(LedgerEntry, LedgerEntry.id == FeedTransaction.ledger_entry_id)
        .where(*filters)
        .order_by(FeedTransaction.posted_date.desc().nullslast(), FeedTransaction.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    items = [
        serialize_review_item(
            tx,
            feed_account_name=feed_account_name,
            account_mask=account_mask,
            mapped_ledger_id=mapped_ledger_id,
            ledger_account_name=ledger_account_name,
            connection_label=connection_label,
            linked_entry_amount=linked_entry_amount,
        )
        for (
            tx,
            feed_account_name,
            account_mask,
            mapped_ledger_id,
            ledger_account_name,
            connection_label,
            linked_entry_amount,
        ) in rows
    ]

    counts = _state_counts(db, connection_id=connection_id, ledger_account_id=ledger_account_id)
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "counts": counts,
    }
