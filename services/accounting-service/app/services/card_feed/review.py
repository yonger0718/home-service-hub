"""Read-only queries for the card feed review list (step 2). Never writes to any table."""
from __future__ import annotations

from datetime import date, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models.card_feed import FeedConnection, FeedConnectionAccount, FeedTransaction
from app.models.ledger import Account
from app.services import ledger_service

DEFAULT_REVIEW_WINDOW_DAYS = 90


def _state_counts(
    db: Session,
    *,
    connection_id: int | None = None,
    ledger_account_id: int | None = None,
) -> dict[str, int]:
    stmt = sa.select(FeedTransaction.state, FeedTransaction.kind, sa.func.count(FeedTransaction.id))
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
    limit: int = 50,
    offset: int = 0,
    include_all: bool = False,
    reason: str | None = None,
    connection_id: int | None = None,
    ledger_account_id: int | None = None,
    today: date | None = None,
) -> dict:
    """List ``feed_transaction`` rows in state ``review`` (newest first), with per-state counts.

    Default window is the last 90 days by posted date; pass ``include_all=True`` to include older review items.
    ``out_of_scope`` rows are never listed.
    """
    day = today or ledger_service._today()

    known_date = sa.func.coalesce(
        FeedTransaction.posted_date,
        FeedTransaction.provider_date,
        FeedTransaction.authorized_date,
    )

    filters = [
        FeedTransaction.state == "review",
        # Apply statement_live_from defensively even for include_all=True (never hides changed/removed linked rows).
        sa.or_(
            Account.statement_live_from.is_(None),
            known_date.is_(None),
            known_date >= Account.statement_live_from,
            FeedTransaction.review_reason.in_(
                ("changed_after_link", "removed_after_link", "changed_after_decision")
            ),
        ),
    ]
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
        )
        .select_from(FeedTransaction)
        .outerjoin(FeedConnectionAccount, join_cond)
        .outerjoin(Account, Account.id == FeedConnectionAccount.ledger_account_id)
        .outerjoin(FeedConnection, FeedConnection.id == FeedTransaction.connection_id)
        .where(*filters)
        .order_by(FeedTransaction.posted_date.desc().nullslast(), FeedTransaction.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    items = [
        {
            "id": tx.id,
            "connection_id": tx.connection_id,
            "ledger_account_id": mapped_ledger_id,
            "account_label": ledger_account_name or feed_account_name or connection_label or "-",
            "account_mask": account_mask,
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
        }
        for tx, feed_account_name, account_mask, mapped_ledger_id, ledger_account_name, connection_label in rows
    ]

    counts = _state_counts(db, connection_id=connection_id, ledger_account_id=ledger_account_id)
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "counts": counts,
    }
