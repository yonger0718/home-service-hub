"""Match staged card feed rows against existing ledger entries (read-only on the ledger).

Design: ``docs/superpowers/specs/2026-12-22-plaid-card-feed-design.md`` (delivery step 2).
Nothing here ever inserts, updates or deletes any ledger or statement table; it writes only matching and review
columns on ``feed_transaction``. Candidate rules mirror and reuse ``app.services.statements.matching`` and
``app.services.statements.merchant`` without modifying any statement code.
"""
from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.models.card_feed import (
    FEED_LINKED_STATES,
    FeedConnection,
    FeedConnectionAccount,
    FeedTransaction,
)
from app.models.ledger import Account, EntryGroup, LedgerEntry
from app.models.schedule import ScheduleDefinition, ScheduleInstance
from app.services.errors import violates
from app.services.statements.matching import (
    Child,
    Entry,
    Group,
    InstanceRef,
    Line,
    Q,
    Representation,
    Rules,
    ZERO,
    _representations,
    eligible_kinds,
    group_readings,
    incomplete_groups,
    statement_context,
)
from app.services.statements.merchant import normalise, tokens

from .connections import ledger_today
from .locks import acquire_card_claim_lock, connection_sync_lock

logger = logging.getLogger(__name__)

_CLAIM_INDEX = "ux_feed_transaction_ledger_entry"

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
REASON_UNPAIRED_PAYMENT = "unpaired_payment"
REASON_CHANGED_AFTER_LINK = "changed_after_link"
REASON_REMOVED_AFTER_LINK = "removed_after_link"

AUTO_OUT_OF_SCOPE_REASON = "before statement_live_from"
HANDOVER_OUT_OF_SCOPE_REASON = "before handover_date"
AUTO_OUT_OF_SCOPE_REASONS = frozenset({AUTO_OUT_OF_SCOPE_REASON, HANDOVER_OUT_OF_SCOPE_REASON})
RESENT_FROM_PREVIOUS_REASON = "resent from previous connection"
AUTO_REVIEW_REASONS = frozenset(
    {
        REASON_AMBIGUOUS,
        REASON_NEAR,
        REASON_UNRECORDED,
        REASON_UNPAIRED_PAYMENT,
        "ambiguous_successor",
        "unreadable",
    }
)

# Must stay aligned with app.services.card_feed.sync without introducing a circular import.
_CHANGED_AFTER_LINK_PREFIX = "the provider changed this row after it was linked"
_REMOVED_AFTER_LINK = "the provider removed this row after it was linked"

_PAYMENT_CATEGORIES = frozenset({"LOAN_PAYMENTS", "TRANSFER_IN"})
_PAYMENT_CATEGORY_DETAILS = frozenset({"LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"})
# Plaid personal_finance_category primary values that positively identify a merchant spend category (so a positive
# credit carrying one of these categories and merchant/description text is a merchant refund, not an unknown payment).
_REFUND_CATEGORIES = frozenset(
    {
        "ENTERTAINMENT",
        "FOOD_AND_DRINK",
        "GENERAL_MERCHANDISE",
        "GENERAL_SERVICES",
        "GOVERNMENT_AND_NON_PROFIT",
        "HOME_IMPROVEMENT",
        "MEDICAL",
        "PERSONAL_CARE",
        "RENT_AND_UTILITIES",
        "TRANSPORTATION",
        "TRAVEL",
    }
)
_REFUND_TEXT_RE = re.compile(r"\b(REFUND|RETURN|REVERSAL|CREDIT\s+ADJUSTMENT|CHARGEBACK)\b")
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
    resent_from_previous: int = 0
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

    Positive credits require positive identification: recognised payments return ``"payment"`` (left staged in step 2),
    positively identified refunds return ``"refund"``, and unrecognised positive credits return ``None`` so the matcher
    routes them to ``review`` instead of claiming a refund entry (design §Payments). Zero-amount rows return None.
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
    if combined and _REFUND_TEXT_RE.search(combined):
        return "refund"
    if provider_category in _REFUND_CATEGORIES and combined:
        return "refund"
    return None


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


def _matches_entry_exact(row: FeedTransaction, row_kind: str, entry: LedgerEntry) -> bool:
    """Exact amount, currency, kind gate and ±3 day date window on a top-level entry (ignores group membership)."""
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


def is_exact_candidate(row: FeedTransaction, row_kind: str, entry: LedgerEntry) -> bool:
    """Standalone exact candidate. Grouped entries are never claimed on their own."""
    if entry.group_id is not None:
        return False
    return _matches_entry_exact(row, row_kind, entry)


def _is_near_amount_and_date(
    row: FeedTransaction,
    target_amount: Decimal,
    dist: int,
    target_texts: tuple[tuple[str | None, str | None], ...],
) -> bool:
    if row.amount == 0 or target_amount == 0 or (row.amount < 0) != (target_amount < 0):
        return False
    if dist > NEAR_WINDOW_DAYS:
        return False
    delta = abs(row.amount - target_amount).quantize(Q)
    # Beyond ±3 days (days 4–7), only an equal amount qualifies; amount and tip tolerances apply only within ±3 days.
    if dist > EXACT_WINDOW_DAYS:
        return delta == ZERO
    tol = max(NEAR_TOLERANCE_ABS, (NEAR_TOLERANCE_PCT * abs(row.amount)).quantize(Q))
    if delta <= tol:
        return True
    smaller = min(abs(row.amount), abs(target_amount))
    if smaller > ZERO and delta <= (TIP_TOLERANCE_PCT * smaller).quantize(Q):
        return any(same_merchant(row.merchant, row.description, merch, name) for merch, name in target_texts)
    return False


def is_near_candidate(row: FeedTransaction, row_kind: str, entry: LedgerEntry) -> bool:
    """Near match (never claims): within ±3 days, amount within max(1.00, 2%) or same merchant text with amounts
    within 25% of each other (tip added after authorisation); at days 4–7, equal amount only."""
    if entry.parent_entry_id is not None:
        return False
    gate = eligible_kinds("card", row_kind)
    if entry_class(entry) not in gate:
        return False
    if entry.currency != row.currency:
        return False
    dist = date_distance(row.posted_date, row.authorized_date, entry.posted_date or entry.entry_date, entry.entry_date)
    return _is_near_amount_and_date(row, entry.amount, dist, ((entry.merchant, entry.name),))


def _near_rank(row: FeedTransaction, entry: LedgerEntry) -> tuple[Decimal, int, Decimal, int]:
    delta = abs(row.amount - entry.amount).quantize(Q)
    dist = date_distance(row.posted_date, row.authorized_date, entry.posted_date or entry.entry_date, entry.entry_date)
    sim = merchant_similarity(row.merchant, row.description, entry.merchant, entry.name)
    return (delta, dist, -sim, entry.id)


def _feed_row_as_line(row: FeedTransaction, row_kind: str) -> Line:
    merchant_raw = " ".join(part for part in (row.merchant, row.description) if part)
    return Line(
        id=row.id,
        event_id=row.id,
        posted_date=row.posted_date,
        txn_date=row.authorized_date,
        flow=Decimal(row.amount),
        foreign_amount=None,
        foreign_currency=None,
        line_kind=row_kind,
        merchant_norm=normalise(merchant_raw),
        installment_seq=None,
        installment_total=None,
    )


def _child_to_matching(child: LedgerEntry) -> Child:
    return Child(
        id=child.id,
        kind=child.kind,
        flow=Decimal(child.amount),
        currency=child.currency,
        source=child.source,
        original_amount=None if child.original_amount is None else Decimal(child.original_amount),
        original_currency=child.original_currency,
    )


def _entry_to_matching(
    entry: LedgerEntry,
    *,
    children: tuple[Child, ...] = (),
    all_children: tuple[Child, ...] = (),
    instance: InstanceRef | None = None,
    claimable: bool = True,
    transfer_peer_is_card: bool | None = None,
) -> Entry:
    return Entry(
        id=entry.id,
        kind=entry.kind,
        flow=Decimal(entry.amount),
        posted_date=entry.posted_date or entry.entry_date,
        entry_date=entry.entry_date,
        name=entry.name,
        merchant=entry.merchant,
        original_amount=None if entry.original_amount is None else Decimal(entry.original_amount),
        original_currency=entry.original_currency,
        account_id=entry.account_id,
        group_id=entry.group_id,
        parent_entry_id=None,
        is_settlement=bool(entry.is_settlement),
        refunds_entry_id=entry.refunds_entry_id,
        transfer_group_id=None if entry.transfer_group_id is None else str(entry.transfer_group_id),
        transfer_peer_is_card=transfer_peer_is_card,
        children=children,
        all_children=all_children,
        instance=instance,
        in_reverse=False,
        claimable=claimable,
        currency=entry.currency,
        source=entry.source,
    )


def _transfer_peer_is_card_map(db: Session, entries: list[LedgerEntry]) -> dict[int, bool | None]:
    """Map ``entry.id`` -> whether its transfer peer leg belongs to a credit card account (``True``/``False``),
    or ``None`` when the entry has no ``transfer_group_id`` or no top-level peer leg."""
    transfer_ids = {e.transfer_group_id for e in entries if e.transfer_group_id is not None}
    if not transfer_ids:
        return {}
    legs = db.execute(
        sa.select(LedgerEntry.id, LedgerEntry.transfer_group_id, Account.is_credit)
        .join(Account, Account.id == LedgerEntry.account_id)
        .where(
            LedgerEntry.transfer_group_id.in_(transfer_ids),
            LedgerEntry.parent_entry_id.is_(None),
        )
    ).all()
    by_group: dict[object, list[tuple[int, bool]]] = defaultdict(list)
    for leg_id, group_id, is_credit in legs:
        by_group[group_id].append((leg_id, bool(is_credit)))
    out: dict[int, bool | None] = {}
    for entry in entries:
        if entry.transfer_group_id is None:
            out[entry.id] = None
            continue
        peers = [credit for leg_id, credit in by_group.get(entry.transfer_group_id, ()) if leg_id != entry.id]
        out[entry.id] = None if not peers else any(peers)
    return out


def transfer_peer_is_non_card(db: Session, entry: LedgerEntry) -> bool:
    """True iff ``entry`` has a top-level transfer peer leg in the same ``transfer_group_id`` on a non-card account."""
    if entry.transfer_group_id is None:
        return False
    return _transfer_peer_is_card_map(db, [entry]).get(entry.id) is False


def _exact_payment_candidates(
    row: FeedTransaction,
    claimable_for_row: list[Entry],
    claimed: set[int],
) -> list[Entry]:
    """Unclaimed standalone ``transfer_in`` legs on the mapped card account whose peer leg is NOT a card:
    exact amount, same currency, date distance within ±3 days."""
    if row.amount is None or row.currency is None or row.posted_date is None:
        return []
    target = Decimal(row.amount).quantize(Q)
    out: list[Entry] = []
    for entry in claimable_for_row:
        if entry.id in claimed:
            continue
        if entry.parent_entry_id is not None or entry.group_id is not None:
            continue
        if entry.is_settlement or entry.kind != "transfer_in":
            continue
        if entry.transfer_peer_is_card is not False:
            continue
        if entry.currency != row.currency:
            continue
        if entry.flow.quantize(Q) != target:
            continue
        dist = date_distance(row.posted_date, row.authorized_date, entry.posted_date, entry.entry_date)
        if dist <= EXACT_WINDOW_DAYS:
            out.append(entry)
    return out


def _load_instances(db: Session, entry_ids: list[int]) -> dict[int, InstanceRef]:
    """Entry id -> posted schedule instance listing it (mirrors ``reconciliation_service._instances``)."""
    out: dict[int, InstanceRef] = {}
    wanted = set(entry_ids)
    for start in range(0, len(entry_ids), 200):
        chunk = entry_ids[start : start + 200]
        rows = db.execute(
            sa.select(
                ScheduleInstance.posted_entry_ids,
                ScheduleInstance.definition_id,
                ScheduleInstance.seq,
                ScheduleDefinition.times,
                ScheduleDefinition.kind,
            )
            .join(ScheduleDefinition, ScheduleDefinition.id == ScheduleInstance.definition_id)
            .where(sa.or_(*(ScheduleInstance.posted_entry_ids.contains([i]) for i in chunk)))
            .order_by(ScheduleInstance.id)
        )
        for posted, definition_id, seq, times, definition_kind in rows:
            for entry_id in posted or []:
                if isinstance(entry_id, int) and entry_id in wanted:
                    out.setdefault(entry_id, InstanceRef(definition_id, seq, times, definition_kind))
    return out


def _expand_claimed_groups(db: Session, claimed: set[int]) -> set[int]:
    """If an active linked row claims an anchor member of a group, treat every member (and child) of that group as
    claimed so no later feed row can claim the group again or treat its other members as unclaimed."""
    if not claimed:
        return claimed
    group_ids = list(
        db.scalars(
            sa.select(LedgerEntry.group_id)
            .where(LedgerEntry.id.in_(claimed), LedgerEntry.group_id.isnot(None))
            .distinct()
        )
    )
    if not group_ids:
        return claimed
    member_ids = list(
        db.scalars(
            sa.select(LedgerEntry.id).where(
                LedgerEntry.group_id.in_(group_ids),
                LedgerEntry.parent_entry_id.is_(None),
            )
        )
    )
    claimed.update(member_ids)
    if member_ids:
        child_ids = list(
            db.scalars(sa.select(LedgerEntry.id).where(LedgerEntry.parent_entry_id.in_(member_ids)))
        )
        claimed.update(child_ids)
    return claimed


def _entry_belongs_to_card_clause(ledger_account_id: int) -> sa.ColumnElement[bool]:
    """SQL predicate: ``LedgerEntry`` belongs to ``ledger_account_id`` — either directly, or via any top-level
    member (or a child of such a member) of its entry group on ``ledger_account_id``."""
    group_member = aliased(LedgerEntry)
    child_parent = aliased(LedgerEntry)
    group_child = aliased(LedgerEntry)
    member_on_card = (
        sa.select(group_member.id)
        .where(
            group_member.group_id == LedgerEntry.group_id,
            group_member.parent_entry_id.is_(None),
            group_member.account_id == ledger_account_id,
        )
        .correlate(LedgerEntry)
        .exists()
    )
    child_on_card = (
        sa.select(group_child.id)
        .join(child_parent, child_parent.id == group_child.parent_entry_id)
        .where(
            child_parent.group_id == LedgerEntry.group_id,
            child_parent.parent_entry_id.is_(None),
            group_child.account_id == ledger_account_id,
        )
        .correlate(LedgerEntry)
        .exists()
    )
    return sa.or_(
        LedgerEntry.account_id == ledger_account_id,
        sa.and_(
            LedgerEntry.group_id.isnot(None),
            sa.or_(member_on_card, child_on_card),
        ),
    )


def claimed_ledger_entry_ids(
    db: Session,
    ledger_account_id: int,
    *,
    exclude_row_ids: Collection[int] = (),
) -> set[int]:
    """Return every ledger entry id currently claimed on ``ledger_account_id`` across any feed row, expanding
    group claims.

    Claims are derived from the claimed ledger entry's own ``account_id`` — or from any top-level member (or
    child of a member) of its entry group being on ``ledger_account_id`` — rather than from which feed accounts
    are currently mapped to ``ledger_account_id``, so existing claims remain visible whatever the mapping history
    and across multi-account split groups whose stored ``ledger_entry_id`` lives on another account. When an
    active linked feed row claims any member of an entry group, every member of that group and its children are
    treated as claimed.
    """
    query = (
        sa.select(FeedTransaction.ledger_entry_id)
        .join(LedgerEntry, LedgerEntry.id == FeedTransaction.ledger_entry_id)
        .where(
            FeedTransaction.ledger_entry_id.isnot(None),
            FeedTransaction.state.in_(FEED_LINKED_STATES),
            _entry_belongs_to_card_clause(ledger_account_id),
        )
    )
    if exclude_row_ids:
        query = query.where(FeedTransaction.id.notin_(exclude_row_ids))
    direct = {int(entry_id) for entry_id in db.scalars(query).all()}
    return _expand_claimed_groups(db, direct)


def _load_previous_overlap(
    db: Session,
    ledger_account_id: int,
    connection_id: int,
    source_account_id: str,
    handover_date: date,
) -> tuple[date | None, Counter[tuple[date, Decimal, str | None]]]:
    """Return ``(last_old_row_date, available_counts)`` for overlap detection on a re-mapped card.

    The overlap window is closed: ``[handover_date, last_old_row_date]`` where ``last_old_row_date`` is the
    latest known date (``provider_date``, else ``authorized_date``) among non-pending (``pending=false`` and
    ``provider_pending=false``), non-removed, genuine (not ``resent_from_previous`` or ``out_of_scope``) rows of
    any previous connection mapped to ``ledger_account_id``. ``available_counts`` counts each such genuine
    previous row's ``(known_date, amount, currency)`` once across generations, minus any non-removed,
    non-pending ``resent_from_previous`` rows already recorded on the current connection in that window.
    """
    prev_accounts = db.execute(
        sa.select(FeedConnectionAccount.connection_id, FeedConnectionAccount.source_account_id).where(
            FeedConnectionAccount.ledger_account_id == ledger_account_id,
            FeedConnectionAccount.connection_id != connection_id,
        )
    ).all()
    if not prev_accounts:
        return None, Counter()

    prev_pair_filter = sa.or_(
        *(
            sa.and_(
                FeedTransaction.connection_id == prev_conn_id,
                FeedTransaction.provider_account_id == prev_source_id,
            )
            for prev_conn_id, prev_source_id in prev_accounts
        )
    )
    known_date_col = sa.func.coalesce(
        FeedTransaction.provider_date,
        FeedTransaction.authorized_date,
    )
    prev_genuine_filters = (
        prev_pair_filter,
        FeedTransaction.pending.is_(False),
        FeedTransaction.provider_pending.is_(False),
        FeedTransaction.removed_at.is_(None),
        FeedTransaction.state.notin_(("resent_from_previous", "out_of_scope")),
    )
    last_old_date = db.scalar(
        sa.select(sa.func.max(known_date_col)).where(
            *prev_genuine_filters,
            known_date_col.isnot(None),
        )
    )
    if last_old_date is None or last_old_date < handover_date:
        return last_old_date, Counter()

    old_rows = db.execute(
        sa.select(
            known_date_col,
            FeedTransaction.amount,
            FeedTransaction.currency,
        ).where(
            *prev_genuine_filters,
            known_date_col.between(handover_date, last_old_date),
            FeedTransaction.amount.isnot(None),
            FeedTransaction.currency.isnot(None),
        )
    ).all()
    available: Counter[tuple[date, Decimal, str | None]] = Counter(
        (row_date, Decimal(amount).quantize(Q), currency)
        for row_date, amount, currency in old_rows
    )

    already_resent = db.execute(
        sa.select(
            known_date_col,
            FeedTransaction.amount,
            FeedTransaction.currency,
        ).where(
            FeedTransaction.connection_id == connection_id,
            FeedTransaction.provider_account_id == source_account_id,
            FeedTransaction.state == "resent_from_previous",
            FeedTransaction.pending.is_(False),
            FeedTransaction.provider_pending.is_(False),
            FeedTransaction.removed_at.is_(None),
            known_date_col.between(handover_date, last_old_date),
            FeedTransaction.amount.isnot(None),
            FeedTransaction.currency.isnot(None),
        )
    ).all()
    for row_date, amount, currency in already_resent:
        key = (row_date, Decimal(amount).quantize(Q), currency)
        if available[key] > 0:
            available[key] -= 1

    return last_old_date, available


def _load_account_population(
    db: Session,
    ledger_account: Account,
    min_date: date,
    max_date: date,
) -> tuple[list[LedgerEntry], list[Entry], list[Entry], dict[int, Group]]:
    """Load candidate entries, children, and full ungated group structure for ``statements.matching`` helpers."""
    raw_entries = (
        db.query(LedgerEntry)
        .filter(
            LedgerEntry.account_id == ledger_account.id,
            LedgerEntry.parent_entry_id.is_(None),
            LedgerEntry.kind != "balance_adjustment",
            sa.or_(
                LedgerEntry.posted_date.between(min_date, max_date),
                LedgerEntry.entry_date.between(min_date, max_date),
            ),
        )
        .order_by(LedgerEntry.id)
        .all()
    )
    group_ids = sorted({e.group_id for e in raw_entries if e.group_id is not None})
    groups: dict[int, Group] = {}
    group_member_orms: list[LedgerEntry] = []
    if group_ids:
        group_member_orms = (
            db.query(LedgerEntry)
            .filter(
                LedgerEntry.group_id.in_(group_ids),
                LedgerEntry.parent_entry_id.is_(None),
            )
            .order_by(LedgerEntry.id)
            .all()
        )
        members_by_group: dict[int, list[int]] = defaultdict(list)
        for mem in group_member_orms:
            if mem.group_id is not None:
                members_by_group[mem.group_id].append(mem.id)
        for grp in db.scalars(sa.select(EntryGroup).where(EntryGroup.id.in_(group_ids))):
            groups[grp.id] = Group(grp.id, grp.kind, tuple(members_by_group[grp.id]))

    all_parent_ids = sorted({e.id for e in raw_entries} | {e.id for e in group_member_orms})
    all_children_by_parent: dict[int, list[Child]] = defaultdict(list)
    claimable_children_by_parent: dict[int, list[Child]] = defaultdict(list)
    if all_parent_ids:
        child_orms = (
            db.query(LedgerEntry)
            .filter(LedgerEntry.parent_entry_id.in_(all_parent_ids))
            .order_by(LedgerEntry.id)
            .all()
        )
        for child in child_orms:
            view = _child_to_matching(child)
            all_children_by_parent[child.parent_entry_id].append(view)
            if child.account_id == ledger_account.id and child.currency == ledger_account.currency:
                claimable_children_by_parent[child.parent_entry_id].append(view)

    instances = _load_instances(db, all_parent_ids) if all_parent_ids else {}
    peer_is_card = _transfer_peer_is_card_map(db, raw_entries)
    claimable_entries = [
        _entry_to_matching(
            e,
            children=tuple(claimable_children_by_parent.get(e.id, ())),
            all_children=tuple(all_children_by_parent.get(e.id, ())),
            instance=instances.get(e.id),
            claimable=True,
            transfer_peer_is_card=peer_is_card.get(e.id),
        )
        for e in raw_entries
    ]
    loaded_ids = {e.id for e in claimable_entries}
    structural_entries = list(claimable_entries)
    for mem in group_member_orms:
        if mem.id in loaded_ids or mem.id in instances:
            continue
        kids = tuple(all_children_by_parent.get(mem.id, ()))
        structural_entries.append(
            _entry_to_matching(mem, children=kids, all_children=kids, instance=None, claimable=False)
        )
    return raw_entries, claimable_entries, structural_entries, groups


def _evaluate_representations(
    row: FeedTransaction,
    row_kind: str,
    line: Line,
    claimable_for_row: list[Entry],
    orm_by_id: dict[int, LedgerEntry],
    groups: dict[int, Group],
    claimed: set[int],
    rules: Rules,
    ctx,
    group_readings_complete: dict[int, bool],
) -> tuple[list[Representation], list[int], bool]:
    """Build exact representations via ``statements.matching._representations`` with group safety rules:

    - Grouped entries are never claimed on their own (``apart=frozenset()`` and lone-member reps are filtered out).
    - A split group may be claimed only through its complete whole-group representation covering every member in
      ``group.member_ids`` when ``statement_context`` marks the group printed whole and its readings are complete.
    - Anything uncertain (incomplete readings, subset reading, lone member) is collected in ``uncertain_hints``
      and never claimed.
    """
    entry_by_id = {e.id: e for e in claimable_for_row}
    raw_reps = _representations(
        "card",
        line,
        claimable_for_row,
        groups,
        {},
        claimed,
        rules,
        ctx.aside,
        apart=frozenset(),
    )
    valid_reps: list[Representation] = []
    uncertain_hints: list[int] = []

    for rep in raw_reps:
        if rep.kind in ("standalone", "principal_children"):
            principal = entry_by_id.get(rep.rows[0].entry_id)
            if principal is None:
                continue
            if principal.group_id is not None:
                # Lone-member representation on a grouped entry (e.g. refund member of a split): never claim.
                uncertain_hints.append(principal.id)
                continue
            valid_reps.append(rep)
        elif rep.kind in ("group", "group_children"):
            group_id = rep.rows[0].group_id
            grp = groups.get(group_id) if group_id is not None else None
            if grp is None or grp.kind != "split":
                uncertain_hints.append(rep.rows[0].entry_id)
                continue
            member_ids_in_rep = {r.entry_id for r in rep.rows if r.role == "member"}
            is_whole = member_ids_in_rep == set(grp.member_ids)
            is_certain = (
                is_whole
                and grp.id in ctx.whole
                and group_readings_complete.get(grp.id, False)
            )
            if is_certain:
                valid_reps.append(rep)
            else:
                uncertain_hints.append(rep.rows[0].entry_id)
        elif rep.kind == "child":
            # Feed matching never claims child rows directly.
            continue

    truncated = bool(
        valid_reps and incomplete_groups("card", line, list(ctx.structural), groups, set(), ctx.aside)
    )
    if truncated:
        uncertain_hints.insert(0, valid_reps[0].rows[0].entry_id)

    # If a standalone exact match competes with an unclaimed group member whose group is NOT printed whole,
    # treat the match as uncertain rather than silently picking the standalone entry.
    if len(valid_reps) == 1 and valid_reps[0].kind in ("standalone", "principal_children"):
        for entry in claimable_for_row:
            if (
                entry.id not in claimed
                and entry.group_id is not None
                and entry.group_id not in ctx.whole
                and _matches_entry_exact(row, row_kind, orm_by_id[entry.id])
            ):
                uncertain_hints.append(entry.id)
                break

    return valid_reps, uncertain_hints, truncated


def _uncertain_structural_group_hint(
    row: FeedTransaction,
    row_kind: str,
    claimable_ids: set[int],
    groups: dict[int, Group],
    structural_by_id: dict[int, Entry],
    claimed: set[int],
) -> int | None:
    """Detect when a purchase row matches the whole total of a partial/cross-account/non-split group that cannot be
    claimed whole on this card account, returning the lowest-id unclaimed member on this card as a review hint."""
    if "expense" not in eligible_kinds("card", row_kind):
        return None
    for grp in groups.values():
        members = [structural_by_id.get(mid) for mid in grp.member_ids]
        if any(mem is None or mem.id in claimed for mem in members):
            continue
        card_member_ids = [mem.id for mem in members if mem.id in claimable_ids]
        if not card_member_ids:
            continue
        # Only groups that are NOT fully claimable split groups on this card (those are handled by _representations).
        if grp.kind == "split" and len(card_member_ids) == len(members):
            continue
        if any(mem.currency != row.currency for mem in members):
            continue
        total = sum((mem.flow for mem in members), ZERO).quantize(Q)
        if total != row.amount.quantize(Q):
            continue
        dist = min(
            date_distance(row.posted_date, row.authorized_date, mem.posted_date, mem.entry_date)
            for mem in members
        )
        if dist <= EXACT_WINDOW_DAYS:
            return card_member_ids[0]
    return None


def _group_member_exact_hint(
    row: FeedTransaction,
    row_kind: str,
    raw_entries: list[LedgerEntry],
    claimed: set[int],
) -> int | None:
    """Find an unclaimed grouped entry matching ``row`` exactly; never claimed, used to open review with a hint."""
    matches = [
        e
        for e in raw_entries
        if e.id not in claimed and e.group_id is not None and _matches_entry_exact(row, row_kind, e)
    ]
    if not matches:
        return None
    best = min(
        matches,
        key=lambda e: (
            date_distance(row.posted_date, row.authorized_date, e.posted_date or e.entry_date, e.entry_date),
            -merchant_similarity(row.merchant, row.description, e.merchant, e.name),
            e.id,
        ),
    )
    return best.id


def _near_whole_group_candidates(
    row: FeedTransaction,
    row_kind: str,
    claimable_for_row: list[Entry],
    groups: dict[int, Group],
    claimed: set[int],
) -> list[tuple[tuple[Decimal, int, Decimal, int], int]]:
    """Near candidates against unclaimed whole split groups on this card (never claims)."""
    if "expense" not in eligible_kinds("card", row_kind):
        return []
    by_id = {e.id: e for e in claimable_for_row}
    found: list[tuple[tuple[Decimal, int, Decimal, int], int]] = []
    for grp in groups.values():
        if grp.kind != "split":
            continue
        members = [by_id.get(mid) for mid in grp.member_ids]
        if any(mem is None or mem.id in claimed or mem.instance is not None for mem in members):
            continue
        total = sum((mem.flow for mem in members), ZERO).quantize(Q)
        dist = min(
            date_distance(row.posted_date, row.authorized_date, mem.posted_date, mem.entry_date)
            for mem in members
        )
        texts = tuple((mem.merchant, mem.name) for mem in members)
        if not _is_near_amount_and_date(row, total, dist, texts):
            continue
        delta = abs(row.amount - total).quantize(Q)
        sim = max((merchant_similarity(row.merchant, row.description, m, n) for m, n in texts), default=ZERO)
        anchor_id = members[0].id
        found.append(((delta, dist, -sim, anchor_id), anchor_id))
    return found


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
        .order_by(FeedConnectionAccount.ledger_account_id, FeedConnectionAccount.id)
    ).all()
    return [(feed_account, ledger_account) for feed_account, ledger_account in rows]


def _try_claim_row(
    db: Session,
    row: FeedTransaction,
    entry_id: int,
    matched_at: datetime,
    *,
    dry_run: bool,
) -> bool:
    """Assign a match claim to ``row``, isolating claim-index races inside a savepoint.

    Flushes prior dirty rows into the outer transaction first so rolling back the savepoint on a losing
    ``ux_feed_transaction_ledger_entry`` race skips only this row (leaving it ``staged`` for the next run /
    review) without rolling back the rest of the batch.
    """
    if dry_run:
        row.state = "matched"
        row.ledger_entry_id = entry_id
        row.matched_at = matched_at
        row.reason = None
        row.review_reason = None
        row.hint_entry_id = None
        return True

    db.flush()
    try:
        with db.begin_nested():
            row.state = "matched"
            row.ledger_entry_id = entry_id
            row.matched_at = matched_at
            row.reason = None
            row.review_reason = None
            row.hint_entry_id = None
            db.flush()
        return True
    except IntegrityError as exc:
        if violates(exc, _CLAIM_INDEX):
            row.state = "staged"
            row.ledger_entry_id = None
            row.matched_at = None
            row.reason = None
            row.review_reason = None
            row.hint_entry_id = None
            logger.warning(
                "card_feed.match_claim_race_lost connection_id=%s row_id=%s",
                row.connection_id,
                row.id,
                extra={"connection_id": row.connection_id, "row_id": row.id},
            )
            return False
        raise


def _drop_invalidated_matches(
    db: Session,
    connection_id: int,
    *,
    dry_run: bool,
) -> tuple[int, set[int], Counter[str]]:
    """Drop links on previously ``matched`` rows that the provider modified or removed.

    Only rows with ``matched_at IS NOT NULL`` are touched here so feed-``created`` rows (PR 3) keep their owner
    review link intact. Both modified and removed linked rows stay in ``review`` (``changed_after_link`` or
    ``removed_after_link``) with the previous ``ledger_entry_id`` preserved as ``hint_entry_id``; they are never
    automatically rematched (design §Pending and posted).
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
        row.decided_at = None
        row.decided_by = None
        row.state = "review"
        row.hint_entry_id = old_entry_id

        if row.removed_at is not None:
            row.review_reason = REASON_REMOVED_AFTER_LINK
            row.reason = _REMOVED_AFTER_LINK
            review_counts[REASON_REMOVED_AFTER_LINK] += 1
        else:
            row.review_reason = REASON_CHANGED_AFTER_LINK
            if not row.reason:
                row.reason = _CHANGED_AFTER_LINK_PREFIX
            review_counts[REASON_CHANGED_AFTER_LINK] += 1

    # Also invalidate active `matched` rows whose linked ledger entry disappeared or no longer satisfies the link
    # invariants (unrelated account/group, wrong currency/kind, missing/card peer for a payment, or drifted
    # amount/date for an auto-matched payment). Manual links (`decided_at IS NOT NULL`) are allowed to differ in
    # amount or date.
    active_matched_query = (
        db.query(FeedTransaction)
        .filter(
            FeedTransaction.connection_id == connection_id,
            FeedTransaction.state == "matched",
            FeedTransaction.ledger_entry_id.isnot(None),
            FeedTransaction.matched_at.isnot(None),
        )
        .order_by(FeedTransaction.id)
    )
    if dropped_row_ids:
        active_matched_query = active_matched_query.filter(FeedTransaction.id.notin_(dropped_row_ids))
    active_matched = active_matched_query.all()

    if active_matched:
        linked_ids = sorted({row.ledger_entry_id for row in active_matched if row.ledger_entry_id is not None})
        entries_by_id = {
            e.id: e
            for e in db.query(LedgerEntry).filter(LedgerEntry.id.in_(linked_ids)).all()
        }
        mapped_ledger_by_source = dict(
            db.execute(
                sa.select(FeedConnectionAccount.source_account_id, FeedConnectionAccount.ledger_account_id).where(
                    FeedConnectionAccount.connection_id == connection_id
                )
            ).all()
        )
        entries_by_expected_account: dict[int, set[int]] = defaultdict(set)
        for row in active_matched:
            expected_account_id = mapped_ledger_by_source.get(row.provider_account_id)
            if expected_account_id is not None and row.ledger_entry_id is not None:
                entries_by_expected_account[expected_account_id].add(row.ledger_entry_id)
        valid_entry_accounts: set[tuple[int, int]] = set()
        for expected_account_id, entry_ids in entries_by_expected_account.items():
            matched_ids = db.scalars(
                sa.select(LedgerEntry.id).where(
                    LedgerEntry.id.in_(sorted(entry_ids)),
                    _entry_belongs_to_card_clause(expected_account_id),
                )
            ).all()
            for entry_id in matched_ids:
                valid_entry_accounts.add((int(entry_id), expected_account_id))
        peer_is_card = _transfer_peer_is_card_map(
            db, [e for e in entries_by_id.values() if e.kind == "transfer_in"]
        )

        for row in active_matched:
            entry = entries_by_id.get(row.ledger_entry_id)
            expected_account_id = mapped_ledger_by_source.get(row.provider_account_id)
            row_kind = row.kind or classify_row_kind(
                row.amount,
                provider_category=row.provider_category,
                provider_category_detail=row.provider_category_detail,
                merchant=row.merchant,
                description=row.description,
            )
            invalid = False
            if entry is None or entry.parent_entry_id is not None:
                invalid = True
            elif expected_account_id is not None and (entry.id, expected_account_id) not in valid_entry_accounts:
                invalid = True
            elif row.currency is not None and entry.currency != row.currency:
                invalid = True
            elif row_kind == "payment":
                if entry_class(entry) != "transfer_in" or peer_is_card.get(entry.id) is not False:
                    invalid = True
                elif row.decided_at is None:
                    if (
                        entry.group_id is not None
                        or row.amount is None
                        or row.posted_date is None
                        or entry.amount.quantize(Q) != Decimal(row.amount).quantize(Q)
                        or date_distance(
                            row.posted_date,
                            row.authorized_date,
                            entry.posted_date or entry.entry_date,
                            entry.entry_date,
                        )
                        > EXACT_WINDOW_DAYS
                    ):
                        invalid = True
            elif row_kind in ("purchase", "refund"):
                if entry_class(entry) not in eligible_kinds("card", row_kind):
                    invalid = True

            if not invalid:
                continue

            old_entry_id = row.ledger_entry_id
            dropped_count += 1
            dropped_row_ids.add(row.id)
            if not dry_run:
                logger.warning(
                    "card_feed.match_link_dropped connection_id=%s row_id=%s cause=%s",
                    connection_id,
                    row.id,
                    REASON_CHANGED_AFTER_LINK,
                    extra={"connection_id": connection_id, "row_id": row.id, "cause": REASON_CHANGED_AFTER_LINK},
                )
            row.ledger_entry_id = None
            row.matched_at = None
            row.decided_at = None
            row.decided_by = None
            row.state = "review"
            row.hint_entry_id = old_entry_id
            row.review_reason = REASON_CHANGED_AFTER_LINK
            row.reason = "linked ledger entry was removed or changed"
            review_counts[REASON_CHANGED_AFTER_LINK] += 1

    return dropped_count, dropped_row_ids, review_counts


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

    links_dropped, dropped_row_ids, review_by_reason = _drop_invalidated_matches(
        db, connection.id, dry_run=dry_run
    )
    if not dry_run and dropped_row_ids:
        # Clear dropped claims before any new claims flush into the partial unique index.
        db.flush()

    matched_count = 0
    staged_count = 0
    staged_payment_count = 0
    out_of_scope_count = 0
    resent_from_previous_count = 0

    for feed_account, ledger_account in accounts:
        live_from = ledger_account.statement_live_from
        assert live_from is not None
        handover_date = feed_account.handover_date
        effective_cutoff = max(live_from, handover_date) if handover_date is not None else live_from

        if not dry_run:
            # Serialise claim reads/writes per card across connections before reading claims.
            acquire_card_claim_lock(db, ledger_account.id)

        # Ledger entries already claimed by any active linked row on any connection mapped to this card.
        claimed: set[int] = claimed_ledger_entry_ids(
            db, ledger_account.id, exclude_row_ids=dropped_row_ids
        )

        known_date_col = sa.func.coalesce(
            FeedTransaction.posted_date,
            FeedTransaction.provider_date,
            FeedTransaction.authorized_date,
        )

        # Scope any dated automatic review or resent rows that fall before statement_live_from or handover_date.
        pre_live_auto_review = (
            db.query(FeedTransaction)
            .filter(
                FeedTransaction.connection_id == connection.id,
                FeedTransaction.provider_account_id == feed_account.source_account_id,
                sa.or_(
                    sa.and_(
                        FeedTransaction.state == "review",
                        FeedTransaction.review_reason.in_(AUTO_REVIEW_REASONS),
                    ),
                    FeedTransaction.state == "resent_from_previous",
                ),
                FeedTransaction.ledger_entry_id.is_(None),
                FeedTransaction.removed_at.is_(None),
                known_date_col < effective_cutoff,
            )
            .order_by(FeedTransaction.id)
            .all()
        )
        for row in pre_live_auto_review:
            row_known = row.posted_date or row.provider_date or row.authorized_date
            row.state = "out_of_scope"
            row.reason = (
                AUTO_OUT_OF_SCOPE_REASON
                if (row_known is not None and row_known < live_from)
                else HANDOVER_OUT_OF_SCOPE_REASON
            )
            row.review_reason = None
            row.hint_entry_id = None
            out_of_scope_count += 1

        # Re-evaluate automatic out_of_scope rows if their known date is now on/after the effective cutoff
        # (never overrides an owner's out_of_scope decision).
        re_scoped = (
            db.query(FeedTransaction)
            .filter(
                FeedTransaction.connection_id == connection.id,
                FeedTransaction.provider_account_id == feed_account.source_account_id,
                FeedTransaction.state == "out_of_scope",
                FeedTransaction.reason.in_(AUTO_OUT_OF_SCOPE_REASONS),
                FeedTransaction.pending.is_(False),
                FeedTransaction.provider_pending.is_(False),
                FeedTransaction.removed_at.is_(None),
                known_date_col >= effective_cutoff,
            )
            .order_by(FeedTransaction.id)
            .all()
        )
        restaged_in_scope: list[FeedTransaction] = []
        for row in re_scoped:
            if row.amount is not None and row.currency is not None and row.posted_date is not None:
                row.state = "staged"
                row.reason = None
                row.review_reason = None
                row.hint_entry_id = None
                restaged_in_scope.append(row)
            else:
                row.state = "review"
                row.review_reason = "unreadable"
                row.reason = "unreadable"
                row.hint_entry_id = None
                review_by_reason["unreadable"] += 1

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
        for extra in restaged_in_scope:
            if extra.id not in seen_ids:
                candidates_to_match.append(extra)
                seen_ids.add(extra.id)
        candidates_to_match.sort(key=lambda r: (r.posted_date, r.id))

        last_old_date: date | None = None
        overlap_available: Counter[tuple[date, Decimal, str | None]] = Counter()
        if handover_date is not None:
            last_old_date, overlap_available = _load_previous_overlap(
                db,
                ledger_account.id,
                connection.id,
                feed_account.source_account_id,
                handover_date,
            )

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

            if row.posted_date < effective_cutoff:
                row.state = "out_of_scope"
                row.reason = (
                    AUTO_OUT_OF_SCOPE_REASON
                    if row.posted_date < live_from
                    else HANDOVER_OUT_OF_SCOPE_REASON
                )
                row.review_reason = None
                row.hint_entry_id = None
                out_of_scope_count += 1
                continue

            if (
                handover_date is not None
                and last_old_date is not None
                and handover_date <= row.posted_date <= last_old_date
            ):
                overlap_key = (row.posted_date, Decimal(row.amount).quantize(Q), row.currency)
                if overlap_available[overlap_key] > 0:
                    overlap_available[overlap_key] -= 1
                    row.state = "resent_from_previous"
                    row.reason = RESENT_FROM_PREVIOUS_REASON
                    row.review_reason = None
                    row.ledger_entry_id = None
                    row.matched_at = None
                    row.hint_entry_id = None
                    resent_from_previous_count += 1
                    continue

            if row_kind is None:
                if row.amount > 0:
                    row.state = "review"
                    row.review_reason = REASON_AMBIGUOUS
                    row.reason = "unrecognised credit: could be payment or refund"
                    row.ledger_entry_id = None
                    row.matched_at = None
                    row.hint_entry_id = None
                    review_by_reason[REASON_AMBIGUOUS] += 1
                else:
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
        raw_entries, claimable_entries, structural_entries, groups = _load_account_population(
            db, ledger_account, min_date, max_date
        )
        orm_by_id = {e.id: e for e in raw_entries}
        structural_by_id = {e.id: e for e in structural_entries}

        payment_rows = [(row, row_kind) for row, row_kind in in_scope if row_kind == "payment"]
        spend_rows = [(row, row_kind) for row, row_kind in in_scope if row_kind != "payment"]

        # Payment matching: exact unclaimed transfer_in leg on this card whose peer leg is not a card, within ±3 days.
        # 1 candidate -> matched; >1 -> review (ambiguous); 0 -> staged until 7-day grace period, then review (unpaired_payment).
        for row, _row_kind in payment_rows:
            claimable_for_row = [e for e in claimable_entries if e.currency == row.currency]
            cands = _exact_payment_candidates(row, claimable_for_row, claimed)
            if len(cands) == 1:
                chosen = cands[0]
                if _try_claim_row(db, row, chosen.id, now, dry_run=dry_run):
                    claimed.add(chosen.id)
                    matched_count += 1
                else:
                    claimed.add(chosen.id)
                    staged_payment_count += 1
            elif len(cands) >= 2:
                row.state = "review"
                row.review_reason = REASON_AMBIGUOUS
                row.reason = f"{len(cands)} matching payment transfer legs"
                row.ledger_entry_id = None
                row.matched_at = None
                row.hint_entry_id = None
                review_by_reason[REASON_AMBIGUOUS] += 1
            elif (day - row.posted_date).days >= GRACE_PERIOD_DAYS:
                row.state = "review"
                row.review_reason = REASON_UNPAIRED_PAYMENT
                row.reason = "no matching payment transfer after grace period"
                row.ledger_entry_id = None
                row.matched_at = None
                row.hint_entry_id = None
                review_by_reason[REASON_UNPAIRED_PAYMENT] += 1
            else:
                row.state = "staged"
                row.reason = None
                row.review_reason = None
                row.hint_entry_id = None
                staged_payment_count += 1

        if not spend_rows:
            continue

        in_scope_lines = [(row, row_kind, _feed_row_as_line(row, row_kind)) for row, row_kind in spend_rows]
        rules = Rules(
            period_end=day,
            exact_window_days=EXACT_WINDOW_DAYS,
            near_window_days=EXACT_WINDOW_DAYS,
            near_tolerance_abs=NEAR_TOLERANCE_ABS,
            near_tolerance_pct=NEAR_TOLERANCE_PCT,
            drift_window_days=NEAR_WINDOW_DAYS,
        )
        all_lines = [line for _, _, line in in_scope_lines]
        ctx = statement_context(
            "card",
            all_lines,
            all_lines,
            structural_entries,
            groups,
            rules,
            ledger_account.currency,
        )
        group_readings_complete = {
            grp.id: group_readings(grp, structural_by_id, ctx.aside_all, ctx.aside_children, ledger_account.currency)[1]
            for grp in groups.values()
            if grp.kind == "split"
        }

        # Phase 1: exact claims (standalone entries and certain whole-group representations) before routing
        # member-only / uncertain / near rows so a whole-group charge claims the group regardless of row order.
        # Check uncertain structural group totals before committing any claim, and record members consumed by
        # phase-1 whole-group claims so member-only review evidence survives into phase 2.
        remaining: list[tuple[FeedTransaction, str, Line]] = []
        phase1_group_claimed: set[int] = set()
        for row, row_kind, line in in_scope_lines:
            claimable_for_row = [e for e in claimable_entries if e.currency == row.currency]
            claimable_ids_for_row = {e.id for e in claimable_for_row}
            if (
                _uncertain_structural_group_hint(
                    row, row_kind, claimable_ids_for_row, groups, structural_by_id, claimed
                )
                is not None
            ):
                remaining.append((row, row_kind, line))
                continue
            valid_reps, uncertain_hints, truncated = _evaluate_representations(
                row,
                row_kind,
                line,
                claimable_for_row,
                orm_by_id,
                groups,
                claimed,
                rules,
                ctx,
                group_readings_complete,
            )
            if len(valid_reps) == 1 and not uncertain_hints and not truncated:
                chosen = valid_reps[0]
                chosen_ids = {r.entry_id for r in chosen.rows}
                if _try_claim_row(db, row, chosen.rows[0].entry_id, now, dry_run=dry_run):
                    claimed.update(chosen_ids)
                    if chosen.kind in ("group", "group_children"):
                        phase1_group_claimed.update(chosen_ids)
                    matched_count += 1
                else:
                    claimed.update(chosen_ids)
                    staged_count += 1
                continue
            remaining.append((row, row_kind, line))

        # Phase 2: ambiguous, uncertain group / member-only, near, and grace-period handling.
        claimed_before_whole = claimed - phase1_group_claimed
        for row, row_kind, line in remaining:
            claimable_for_row = [e for e in claimable_entries if e.currency == row.currency]
            claimable_ids_for_row = {e.id for e in claimable_for_row}
            structural_hint = _uncertain_structural_group_hint(
                row, row_kind, claimable_ids_for_row, groups, structural_by_id, claimed
            )
            if structural_hint is not None:
                row.state = "review"
                row.review_reason = REASON_AMBIGUOUS
                row.reason = "uncertain group representation"
                row.ledger_entry_id = None
                row.matched_at = None
                row.hint_entry_id = structural_hint
                review_by_reason[REASON_AMBIGUOUS] += 1
                continue

            valid_reps, uncertain_hints, truncated = _evaluate_representations(
                row,
                row_kind,
                line,
                claimable_for_row,
                orm_by_id,
                groups,
                claimed,
                rules,
                ctx,
                group_readings_complete,
            )
            if len(valid_reps) >= 2 or (valid_reps and (truncated or uncertain_hints)):
                row.state = "review"
                row.review_reason = REASON_AMBIGUOUS
                row.reason = (
                    "uncertain group representation"
                    if (truncated or uncertain_hints)
                    else f"{len(valid_reps)} matching ledger entries"
                )
                row.ledger_entry_id = None
                row.matched_at = None
                row.hint_entry_id = uncertain_hints[0] if (uncertain_hints and len(valid_reps) <= 1) else None
                review_by_reason[REASON_AMBIGUOUS] += 1
                continue

            if not valid_reps and not uncertain_hints and phase1_group_claimed:
                _, pre_whole_uncertain_hints, _ = _evaluate_representations(
                    row,
                    row_kind,
                    line,
                    claimable_for_row,
                    orm_by_id,
                    groups,
                    claimed_before_whole,
                    rules,
                    ctx,
                    group_readings_complete,
                )
                uncertain_hints = pre_whole_uncertain_hints

            if uncertain_hints:
                row.state = "review"
                row.review_reason = REASON_AMBIGUOUS
                row.reason = "uncertain group representation"
                row.ledger_entry_id = None
                row.matched_at = None
                row.hint_entry_id = uncertain_hints[0]
                review_by_reason[REASON_AMBIGUOUS] += 1
                continue

            member_hint = _group_member_exact_hint(row, row_kind, raw_entries, claimed)
            if member_hint is None and phase1_group_claimed:
                member_hint = _group_member_exact_hint(row, row_kind, raw_entries, claimed_before_whole)
            if member_hint is not None:
                row.state = "review"
                row.review_reason = REASON_AMBIGUOUS
                row.reason = "matches member of entry group"
                row.ledger_entry_id = None
                row.matched_at = None
                row.hint_entry_id = member_hint
                review_by_reason[REASON_AMBIGUOUS] += 1
                continue

            near_candidates: list[tuple[tuple[Decimal, int, Decimal, int], int]] = [
                (_near_rank(row, e), e.id)
                for e in raw_entries
                if e.id not in claimed and is_near_candidate(row, row_kind, e)
            ]
            near_candidates.extend(
                _near_whole_group_candidates(row, row_kind, claimable_for_row, groups, claimed)
            )
            if near_candidates:
                _, best_id = min(near_candidates, key=lambda item: item[0])
                row.state = "review"
                row.review_reason = REASON_NEAR
                row.reason = "near matching ledger entry"
                row.ledger_entry_id = None
                row.matched_at = None
                row.hint_entry_id = best_id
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
        resent_from_previous=resent_from_previous_count,
        review=review_total,
        links_dropped=links_dropped,
        review_by_reason=tuple(sorted(review_by_reason.items())),
    )

    if dry_run:
        db.rollback()
    else:
        db.commit()
    return summary


def recompute_review_state_for_row(
    db: Session,
    row: FeedTransaction,
    *,
    today: date | None = None,
) -> tuple[str | None, str | None, int | None]:
    """Recompute ``(review_reason, reason, hint_entry_id)`` for one reopened row without auto-matching it.

    Caller holds the connection sync lock and row lock, and has already cleared ``row.ledger_entry_id``.
    Never claims a ledger entry and never writes to any ledger table; if no exact or near candidate is found,
    returns ``unpaired_payment`` for payments or ``unrecorded`` for purchases/refunds regardless of grace period.
    """
    if row.removed_at is not None:
        return REASON_REMOVED_AFTER_LINK, _REMOVED_AFTER_LINK, row.hint_entry_id
    if row.amount is None or row.currency is None or row.posted_date is None:
        # Note: reason deliberately does not start with "unreadable: " so sync._is_decided keeps it in review.
        return "unreadable", "reopened: missing amount, currency, or posted date", None

    row_kind = classify_row_kind(
        row.amount,
        provider_category=row.provider_category,
        provider_category_detail=row.provider_category_detail,
        merchant=row.merchant,
        description=row.description,
    )
    row.kind = row_kind
    if row_kind is None:
        if row.amount > 0:
            return REASON_AMBIGUOUS, "unrecognised credit: could be payment or refund", None
        return REASON_UNRECORDED, "reopened for review", None

    mapped = db.execute(
        sa.select(FeedConnectionAccount, Account)
        .join(Account, Account.id == FeedConnectionAccount.ledger_account_id)
        .where(
            FeedConnectionAccount.connection_id == row.connection_id,
            FeedConnectionAccount.source_account_id == row.provider_account_id,
            FeedConnectionAccount.ledger_account_id.isnot(None),
        )
    ).one_or_none()
    if mapped is None:
        if row_kind == "payment":
            return REASON_UNPAIRED_PAYMENT, "reopened: account not mapped", None
        return REASON_UNRECORDED, "reopened: account not mapped", None

    _feed_account, ledger_account = mapped
    day = today or ledger_today()

    claimed = claimed_ledger_entry_ids(db, ledger_account.id, exclude_row_ids=(row.id,))

    anchor_min = min(row.posted_date, row.authorized_date or row.posted_date) - timedelta(days=NEAR_WINDOW_DAYS)
    anchor_max = max(row.posted_date, row.authorized_date or row.posted_date) + timedelta(days=NEAR_WINDOW_DAYS)
    raw_entries, claimable_entries, structural_entries, groups = _load_account_population(
        db, ledger_account, anchor_min, anchor_max
    )
    claimable_for_row = [e for e in claimable_entries if e.currency == row.currency]

    if row_kind == "payment":
        cands = _exact_payment_candidates(row, claimable_for_row, claimed)
        if len(cands) == 1:
            # Never auto-match on reopen: leave in review with the candidate as a hint.
            return REASON_AMBIGUOUS, "reopened for review", cands[0].id
        if len(cands) >= 2:
            return REASON_AMBIGUOUS, f"{len(cands)} matching payment transfer legs", None
        return REASON_UNPAIRED_PAYMENT, "no matching payment transfer", None

    orm_by_id = {e.id: e for e in raw_entries}
    structural_by_id = {e.id: e for e in structural_entries}
    claimable_ids_for_row = {e.id for e in claimable_for_row}
    line = _feed_row_as_line(row, row_kind)
    rules = Rules(
        period_end=day,
        exact_window_days=EXACT_WINDOW_DAYS,
        near_window_days=EXACT_WINDOW_DAYS,
        near_tolerance_abs=NEAR_TOLERANCE_ABS,
        near_tolerance_pct=NEAR_TOLERANCE_PCT,
        drift_window_days=NEAR_WINDOW_DAYS,
    )
    ctx = statement_context("card", [line], [line], structural_entries, groups, rules, ledger_account.currency)
    group_readings_complete = {
        grp.id: group_readings(grp, structural_by_id, ctx.aside_all, ctx.aside_children, ledger_account.currency)[1]
        for grp in groups.values()
        if grp.kind == "split"
    }

    structural_hint = _uncertain_structural_group_hint(
        row, row_kind, claimable_ids_for_row, groups, structural_by_id, claimed
    )
    if structural_hint is not None:
        return REASON_AMBIGUOUS, "uncertain group representation", structural_hint

    valid_reps, uncertain_hints, truncated = _evaluate_representations(
        row,
        row_kind,
        line,
        claimable_for_row,
        orm_by_id,
        groups,
        claimed,
        rules,
        ctx,
        group_readings_complete,
    )
    if len(valid_reps) == 1 and not uncertain_hints and not truncated:
        # Never auto-match on reopen: leave in review with the exact candidate as a hint.
        return REASON_AMBIGUOUS, "reopened for review", valid_reps[0].rows[0].entry_id
    if len(valid_reps) >= 2 or (valid_reps and (truncated or uncertain_hints)):
        hint = uncertain_hints[0] if (uncertain_hints and len(valid_reps) <= 1) else None
        reason_txt = (
            "uncertain group representation"
            if (truncated or uncertain_hints)
            else f"{len(valid_reps)} matching ledger entries"
        )
        return REASON_AMBIGUOUS, reason_txt, hint
    if uncertain_hints:
        return REASON_AMBIGUOUS, "uncertain group representation", uncertain_hints[0]

    member_hint = _group_member_exact_hint(row, row_kind, raw_entries, claimed)
    if member_hint is not None:
        return REASON_AMBIGUOUS, "matches member of entry group", member_hint

    near_candidates: list[tuple[tuple[Decimal, int, Decimal, int], int]] = [
        (_near_rank(row, e), e.id)
        for e in raw_entries
        if e.id not in claimed and is_near_candidate(row, row_kind, e)
    ]
    near_candidates.extend(_near_whole_group_candidates(row, row_kind, claimable_for_row, groups, claimed))
    if near_candidates:
        _, best_id = min(near_candidates, key=lambda item: item[0])
        return REASON_NEAR, "near matching ledger entry", best_id

    return REASON_UNRECORDED, "no matching ledger entry", None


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
