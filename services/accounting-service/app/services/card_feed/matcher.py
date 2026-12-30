"""Match staged card feed rows against existing ledger entries (read-only on the ledger).

Design: ``docs/superpowers/specs/2026-12-22-plaid-card-feed-design.md`` (delivery step 2).
Nothing here ever inserts, updates or deletes any ledger or statement table; it writes only matching and review
columns on ``feed_transaction``. Candidate rules mirror and reuse ``app.services.statements.matching`` and
``app.services.statements.merchant`` without modifying any statement code.
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models.card_feed import (
    FEED_LINKED_STATES,
    FeedConnection,
    FeedConnectionAccount,
    FeedTransaction,
)
from app.models.ledger import Account, LedgerEntry
from app.services.statements.matching import Q, ZERO, eligible_kinds
from app.services.statements.merchant import normalise, tokens

from .connections import ledger_today
from .locks import connection_sync_lock

logger = logging.getLogger(__name__)

EXACT_WINDOW_DAYS = 3
NEAR_WINDOW_DAYS = 7
GRACE_PERIOD_DAYS = 7
NEAR_TOLERANCE_ABS = Decimal("1.00")
NEAR_TOLERANCE_PCT = Decimal("0.02")
TIP_TOLERANCE_PCT = Decimal("0.25")
MERCHANT_SIMILARITY_FLOOR = Decimal("0.5")

REASON_AMBIGUOUS = "ambiguous"
REASON_NEAR = "near"
REASON_UNRECORDED = "unrecorded"
REASON_CHANGED_AFTER_LINK = "changed_after_link"
REASON_REMOVED_AFTER_LINK = "removed_after_link"

# Must stay aligned with app.services.card_feed.sync without introducing a circular import.
_CHANGED_AFTER_LINK_PREFIX = "the provider changed this row after it was linked"
_REMOVED_AFTER_LINK = "the provider removed this row after it was linked"

_PAYMENT_CATEGORIES = frozenset({"LOAN_PAYMENTS", "TRANSFER_IN"})
_PAYMENT_CATEGORY_DETAILS = frozenset({"LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"})
_REFUND_TEXT_RE = re.compile(r"\b(REFUND|RETURN|REVERSAL|CREDIT\s+ADJUSTMENT)\b")
_PAYMENT_TEXT_RE = re.compile(
    r"\b("
    r"PAYMENT\s+RECEIVED|"
    r"PAYMENT\s+THANK\s+YOU|"
    r"AUTOPAY|AUTO\s+PAY|"
    r"ONLINE\s+PAYMENT|"
    r"MOBILE\s+PAYMENT|"
    r"AUTOMATIC\s+PAYMENT|"
    r"ELECTRONIC\s+PAYMENT|"
    r"CREDIT\s+CARD\s+PAYMENT|"
    r"BILL\s+PAYMENT|"
    r"CARD\s+PAYMENT|"
    r"DIRECT\s+DEBIT\s+PAYMENT|"
    r"ACH\s+PAYMENT|"
    r"EPAYMENT"
    r")\b"
)


@dataclass(frozen=True)
class MatchSummary:
    """Count-only summary of one matching run. Never holds merchant names, amounts, tokens or provider ids."""

    connection_id: int
    status: str = "ok"  # ok | dry_run | already_running
    matched: int = 0
    staged: int = 0
    staged_payments: int = 0
    out_of_scope: int = 0
    review: int = 0
    links_dropped: int = 0
    review_by_reason: tuple[tuple[str, int], ...] = field(default_factory=tuple)

    def review_count(self, reason: str) -> int:
        for key, value in self.review_by_reason:
            if key == reason:
                return value
        return 0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def classify_row_kind(
    amount: Decimal | None,
    *,
    provider_category: str | None = None,
    provider_category_detail: str | None = None,
    merchant: str | None = None,
    description: str | None = None,
) -> str | None:
    """Classify a posted feed row in ledger sign: ``purchase`` (< 0), ``payment`` (> 0 card payment), or ``refund`` (> 0).

    Payments are left staged in step 2 and paired in step 3. A zero-amount row returns None.
    """
    if amount is None or amount == 0:
        return None
    if amount < 0:
        return "purchase"
    if provider_category_detail in _PAYMENT_CATEGORY_DETAILS or provider_category in _PAYMENT_CATEGORIES:
        return "payment"
    parts = [norm for raw in (merchant, description) if raw and (norm := normalise(raw))]
    combined = " ".join(parts)
    if combined and not _REFUND_TEXT_RE.search(combined):
        if _PAYMENT_TEXT_RE.search(combined) or any(part == "PAYMENT" for part in parts):
            return "payment"
    return "refund"


def entry_class(entry: LedgerEntry) -> str:
    """Mirror ``statements.matching._entry_class`` so collections/repayments never pass purchase/refund gates."""
    if entry.is_settlement:
        return "settlement_in" if entry.amount > 0 else "settlement_out"
    return entry.kind


def date_distance(
    posted_date: date,
    authorized_date: date | None,
    entry_posted_date: date,
    entry_date: date,
) -> int:
    """Smaller of posted-to-posted and authorized-to-entry distance in days (mirrors statement matching)."""
    dist = abs((posted_date - entry_posted_date).days)
    if authorized_date is not None:
        dist = min(dist, abs((authorized_date - entry_date).days))
    return dist


def merchant_similarity(
    row_merchant: str | None,
    row_description: str | None,
    entry_merchant: str | None,
    entry_name: str | None,
) -> Decimal:
    """Best Jaccard token overlap across merchant/description and entry merchant/name (ranks/hints only)."""
    row_sets = [toks for raw in (row_merchant, row_description) if raw and (toks := tokens(normalise(raw)))]
    entry_sets = [toks for raw in (entry_merchant, entry_name) if raw and (toks := tokens(normalise(raw)))]
    if not row_sets or not entry_sets:
        return ZERO
    best = ZERO
    for row_toks in row_sets:
        for entry_toks in entry_sets:
            inter = len(row_toks & entry_toks)
            if inter:
                score = (Decimal(inter) / Decimal(len(row_toks | entry_toks))).quantize(Q)
                if score > best:
                    best = score
    return best


def same_merchant(
    row_merchant: str | None,
    row_description: str | None,
    entry_merchant: str | None,
    entry_name: str | None,
) -> bool:
    return merchant_similarity(row_merchant, row_description, entry_merchant, entry_name) >= MERCHANT_SIMILARITY_FLOOR


def is_exact_candidate(row: FeedTransaction, row_kind: str, entry: LedgerEntry) -> bool:
    if entry.parent_entry_id is not None:
        return False
    gate = eligible_kinds("card", row_kind)
    if entry_class(entry) not in gate:
        return False
    if entry.currency != row.currency:
        return False
    if entry.amount.quantize(Q) != row.amount.quantize(Q):
        return False
    dist = date_distance(row.posted_date, row.authorized_date, entry.posted_date or entry.entry_date, entry.entry_date)
    return dist <= EXACT_WINDOW_DAYS


def is_near_candidate(row: FeedTransaction, row_kind: str, entry: LedgerEntry) -> bool:
    """Near match within ±7 days: amount within max(1.00, 2%) (includes exact amount at 4–7 days), or same merchant
    text with amounts within 25% of each other (tip added after authorisation). Never claims."""
    if entry.parent_entry_id is not None:
        return False
    gate = eligible_kinds("card", row_kind)
    if entry_class(entry) not in gate:
        return False
    if entry.currency != row.currency:
        return False
    if row.amount == 0 or entry.amount == 0 or (row.amount < 0) != (entry.amount < 0):
        return False
    dist = date_distance(row.posted_date, row.authorized_date, entry.posted_date or entry.entry_date, entry.entry_date)
    if dist > NEAR_WINDOW_DAYS:
        return False
    delta = abs(row.amount - entry.amount).quantize(Q)
    tol = max(NEAR_TOLERANCE_ABS, (NEAR_TOLERANCE_PCT * abs(row.amount)).quantize(Q))
    if delta <= tol:
        return True
    smaller = min(abs(row.amount), abs(entry.amount))
    if smaller > ZERO and delta <= (TIP_TOLERANCE_PCT * smaller).quantize(Q):
        return same_merchant(row.merchant, row.description, entry.merchant, entry.name)
    return False


def _near_rank(row: FeedTransaction, entry: LedgerEntry) -> tuple[Decimal, int, Decimal, int]:
    delta = abs(row.amount - entry.amount).quantize(Q)
    dist = date_distance(row.posted_date, row.authorized_date, entry.posted_date or entry.entry_date, entry.entry_date)
    sim = merchant_similarity(row.merchant, row.description, entry.merchant, entry.name)
    return (delta, dist, -sim, entry.id)


def _eligible_accounts(db: Session, connection_id: int) -> list[tuple[FeedConnectionAccount, Account]]:
    """Enabled credit provider accounts mapped to a credit ledger account that has ``statement_live_from`` set."""
    rows = db.execute(
        sa.select(FeedConnectionAccount, Account)
        .join(Account, Account.id == FeedConnectionAccount.ledger_account_id)
        .where(
            FeedConnectionAccount.connection_id == connection_id,
            FeedConnectionAccount.enabled.is_(True),
            FeedConnectionAccount.type == "credit",
            FeedConnectionAccount.ledger_account_id.isnot(None),
            Account.is_credit.is_(True),
            Account.statement_live_from.isnot(None),
        )
        .order_by(FeedConnectionAccount.id)
    ).all()
    return [(feed_account, ledger_account) for feed_account, ledger_account in rows]


def _drop_invalidated_matches(
    db: Session,
    connection_id: int,
    eligible_source_ids: set[str],
    *,
    dry_run: bool,
) -> tuple[int, set[int], list[FeedTransaction], Counter[str]]:
    """Drop links on previously ``matched`` rows that the provider modified or removed.

    Only rows with ``matched_at IS NOT NULL`` are touched here so feed-``created`` rows (PR 3) keep their owner
    review link intact. Modified readable posted rows on an eligible account go back to ``staged`` to be re-matched
    in this pass; removed rows keep their ``removed_at`` flag and stay in ``review`` (``removed_after_link``).
    """
    invalidated = (
        db.query(FeedTransaction)
        .filter(
            FeedTransaction.connection_id == connection_id,
            FeedTransaction.ledger_entry_id.isnot(None),
            FeedTransaction.matched_at.isnot(None),
            sa.or_(
                FeedTransaction.removed_at.isnot(None),
                sa.and_(
                    FeedTransaction.state == "review",
                    sa.or_(
                        FeedTransaction.review_reason.in_((REASON_CHANGED_AFTER_LINK, REASON_REMOVED_AFTER_LINK)),
                        FeedTransaction.reason.like(f"{_CHANGED_AFTER_LINK_PREFIX}%"),
                        FeedTransaction.reason == _REMOVED_AFTER_LINK,
                    ),
                ),
            ),
        )
        .order_by(FeedTransaction.id)
        .all()
    )

    dropped_count = 0
    dropped_row_ids: set[int] = set()
    restaged: list[FeedTransaction] = []
    review_counts: Counter[str] = Counter()

    for row in invalidated:
        old_entry_id = row.ledger_entry_id
        cause = REASON_REMOVED_AFTER_LINK if row.removed_at is not None else REASON_CHANGED_AFTER_LINK
        dropped_count += 1
        dropped_row_ids.add(row.id)
        if not dry_run:
            logger.warning(
                "card_feed.match_link_dropped connection_id=%s row_id=%s cause=%s",
                connection_id,
                row.id,
                cause,
                extra={"connection_id": connection_id, "row_id": row.id, "cause": cause},
            )

        row.ledger_entry_id = None
        row.matched_at = None

        if row.removed_at is not None:
            row.state = "review"
            row.review_reason = REASON_REMOVED_AFTER_LINK
            row.reason = _REMOVED_AFTER_LINK
            row.hint_entry_id = old_entry_id
            review_counts[REASON_REMOVED_AFTER_LINK] += 1
            continue

        readable_posted = (
            not row.pending
            and not row.provider_pending
            and row.amount is not None
            and row.currency is not None
            and row.posted_date is not None
            and row.provider_account_id in eligible_source_ids
        )
        if readable_posted:
            row.state = "staged"
            row.reason = None
            row.review_reason = None
            row.hint_entry_id = None
            restaged.append(row)
        else:
            row.state = "review"
            row.review_reason = REASON_CHANGED_AFTER_LINK
            row.hint_entry_id = old_entry_id
            review_counts[REASON_CHANGED_AFTER_LINK] += 1

    return dropped_count, dropped_row_ids, restaged, review_counts


def _match_connection_locked(
    db: Session,
    connection: FeedConnection,
    *,
    dry_run: bool = False,
    today: date | None = None,
) -> MatchSummary:
    """Run matching for one connection while the caller holds ``connection_sync_lock``."""
    if dry_run:
        with db.no_autoflush:
            return _run_match_pass(db, connection, dry_run=True, today=today)
    return _run_match_pass(db, connection, dry_run=False, today=today)


def _run_match_pass(
    db: Session,
    connection: FeedConnection,
    *,
    dry_run: bool,
    today: date | None,
) -> MatchSummary:
    day = today or ledger_today()
    now = _utcnow()
    accounts = _eligible_accounts(db, connection.id)
    eligible_source_ids = {feed_account.source_account_id for feed_account, _ in accounts}

    links_dropped, dropped_row_ids, restaged, review_by_reason = _drop_invalidated_matches(
        db, connection.id, eligible_source_ids, dry_run=dry_run
    )
    if not dry_run and dropped_row_ids:
        # Clear dropped claims before any new claims flush into the partial unique index.
        db.flush()
    restaged_by_account: dict[str, list[FeedTransaction]] = {}
    for row in restaged:
        restaged_by_account.setdefault(row.provider_account_id, []).append(row)

    # Ledger entries already claimed by another active linked row on this connection.
    claimed_query = sa.select(FeedTransaction.ledger_entry_id).where(
        FeedTransaction.connection_id == connection.id,
        FeedTransaction.ledger_entry_id.isnot(None),
        FeedTransaction.state.in_(FEED_LINKED_STATES),
    )
    if dropped_row_ids:
        claimed_query = claimed_query.where(FeedTransaction.id.notin_(dropped_row_ids))
    claimed: set[int] = {entry_id for (entry_id,) in db.execute(claimed_query).all()}

    matched_count = 0
    staged_count = 0
    staged_payment_count = 0
    out_of_scope_count = 0

    for feed_account, ledger_account in accounts:
        live_from = ledger_account.statement_live_from
        assert live_from is not None

        db_staged = (
            db.query(FeedTransaction)
            .filter(
                FeedTransaction.connection_id == connection.id,
                FeedTransaction.provider_account_id == feed_account.source_account_id,
                FeedTransaction.state == "staged",
                FeedTransaction.pending.is_(False),
                FeedTransaction.provider_pending.is_(False),
                FeedTransaction.removed_at.is_(None),
                FeedTransaction.amount.isnot(None),
                FeedTransaction.currency.isnot(None),
                FeedTransaction.posted_date.isnot(None),
            )
            .order_by(FeedTransaction.posted_date, FeedTransaction.id)
            .all()
        )
        seen_ids = {row.id for row in db_staged}
        candidates_to_match = list(db_staged)
        for extra in restaged_by_account.get(feed_account.source_account_id, ()):
            if extra.id not in seen_ids:
                candidates_to_match.append(extra)
                seen_ids.add(extra.id)
        candidates_to_match.sort(key=lambda r: (r.posted_date, r.id))

        in_scope: list[tuple[FeedTransaction, str]] = []
        for row in candidates_to_match:
            row_kind = classify_row_kind(
                row.amount,
                provider_category=row.provider_category,
                provider_category_detail=row.provider_category_detail,
                merchant=row.merchant,
                description=row.description,
            )
            row.kind = row_kind

            if row.posted_date < live_from:
                row.state = "out_of_scope"
                row.reason = None
                row.review_reason = None
                row.hint_entry_id = None
                out_of_scope_count += 1
                continue

            if row_kind == "payment":
                row.state = "staged"
                row.reason = None
                row.review_reason = None
                row.hint_entry_id = None
                staged_payment_count += 1
                continue

            if row_kind is None:
                row.state = "staged"
                staged_count += 1
                continue

            in_scope.append((row, row_kind))

        if not in_scope:
            continue

        min_date = min(min(r.posted_date, r.authorized_date or r.posted_date) for r, _ in in_scope) - timedelta(
            days=NEAR_WINDOW_DAYS
        )
        max_date = max(max(r.posted_date, r.authorized_date or r.posted_date) for r, _ in in_scope) + timedelta(
            days=NEAR_WINDOW_DAYS
        )
        entries = (
            db.query(LedgerEntry)
            .filter(
                LedgerEntry.account_id == ledger_account.id,
                LedgerEntry.parent_entry_id.is_(None),
                LedgerEntry.is_settlement.is_(False),
                LedgerEntry.kind.in_(("expense", "receivable", "refund")),
                sa.or_(
                    LedgerEntry.posted_date.between(min_date, max_date),
                    LedgerEntry.entry_date.between(min_date, max_date),
                ),
            )
            .order_by(LedgerEntry.id)
            .all()
        )

        for row, row_kind in in_scope:
            exact = [e for e in entries if e.id not in claimed and is_exact_candidate(row, row_kind, e)]
            if len(exact) == 1:
                chosen = exact[0]
                row.state = "matched"
                row.ledger_entry_id = chosen.id
                row.matched_at = now
                row.reason = None
                row.review_reason = None
                row.hint_entry_id = None
                claimed.add(chosen.id)
                matched_count += 1
                continue

            if len(exact) >= 2:
                row.state = "review"
                row.review_reason = REASON_AMBIGUOUS
                row.reason = f"{len(exact)} matching ledger entries"
                row.ledger_entry_id = None
                row.matched_at = None
                row.hint_entry_id = None
                review_by_reason[REASON_AMBIGUOUS] += 1
                continue

            near = [e for e in entries if e.id not in claimed and is_near_candidate(row, row_kind, e)]
            if near:
                best = min(near, key=lambda e: _near_rank(row, e))
                row.state = "review"
                row.review_reason = REASON_NEAR
                row.reason = "near matching ledger entry"
                row.ledger_entry_id = None
                row.matched_at = None
                row.hint_entry_id = best.id
                review_by_reason[REASON_NEAR] += 1
                continue

            # Nothing exact and nothing similar: wait out the 7-day grace period before opening a review item.
            if (day - row.posted_date).days >= GRACE_PERIOD_DAYS:
                row.state = "review"
                row.review_reason = REASON_UNRECORDED
                row.reason = "no matching ledger entry after grace period"
                row.ledger_entry_id = None
                row.matched_at = None
                row.hint_entry_id = None
                review_by_reason[REASON_UNRECORDED] += 1
            else:
                row.state = "staged"
                row.reason = None
                row.review_reason = None
                row.hint_entry_id = None
                staged_count += 1

    review_total = sum(review_by_reason.values())
    summary = MatchSummary(
        connection_id=connection.id,
        status="dry_run" if dry_run else "ok",
        matched=matched_count,
        staged=staged_count,
        staged_payments=staged_payment_count,
        out_of_scope=out_of_scope_count,
        review=review_total,
        links_dropped=links_dropped,
        review_by_reason=tuple(sorted(review_by_reason.items())),
    )

    if dry_run:
        db.rollback()
    else:
        db.commit()
    return summary


def match_connection(
    db: Session,
    connection: FeedConnection,
    *,
    dry_run: bool = False,
    today: date | None = None,
) -> MatchSummary:
    """Match staged feed rows for ``connection`` under the connection sync lock.

    ``dry_run=True`` computes every transition and rolls back without committing any change.
    """
    connection_id = connection.id
    with connection_sync_lock(db, connection_id) as acquired:
        if not acquired:
            return MatchSummary(connection_id=connection_id, status="already_running")
        try:
            db.refresh(connection)
            return _match_connection_locked(db, connection, dry_run=dry_run, today=today)
        except Exception:
            db.rollback()
            raise
