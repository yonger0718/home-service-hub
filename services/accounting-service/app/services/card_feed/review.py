"""Read-only queries for the card feed review list and ledger candidate search. Never writes to any table."""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Collection
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models.card_feed import FeedConnection, FeedConnectionAccount, FeedTransaction
from app.models.ledger import Account, LedgerEntry
from app.services import ledger_service
from app.services.errors import NotFoundError, ValidationError
from app.services.statements.merchant import normalise

from .matcher import (
    EXACT_WINDOW_DAYS,
    NEAR_WINDOW_DAYS,
    _matches_entry_exact,
    _near_rank,
    _transfer_peer_is_card_map,
    claimed_ledger_entry_ids,
    claimed_ledger_entry_ids_by_connection,
    classify_row_kind,
    date_distance,
    is_near_candidate,
)

DEFAULT_REVIEW_WINDOW_DAYS = 90
DEFAULT_SEARCH_WINDOW_DAYS = 14
EXPENSE_SEARCH_LOOKBACK_DAYS = 90
MAX_CANDIDATES_PER_ITEM = 5
MAX_SEARCH_RESULTS = 50

_Q = Decimal("0.0001")
_ZERO = Decimal("0")
_LINK_CHANGE_REASONS = frozenset({"changed_after_link", "removed_after_link"})

_WAS_PAREN_RE = re.compile(r"\((was\s+[^)]+)\)\s*$")
_WAS_FALLBACK_RE = re.compile(r"(was\s+.+)$")
_WAS_STRUCTURED_RE = re.compile(
    r"^was\s+(?P<amount>-?\d+(?:\.\d+)?)\s+(?P<currency>[A-Za-z]{3,8})\s+on\s+(?P<posted>\d{4}-\d{2}-\d{2})"
    r"(?:,\s*authorized\s+(?P<auth>\d{4}-\d{2}-\d{2}))?$"
)


def bank_date_of(tx: FeedTransaction) -> date | None:
    """Preferred bank date for display, diffs, identical-row grouping and search windows."""
    return tx.authorized_date or tx.posted_date or tx.provider_date


def _effective_row_kind(tx: FeedTransaction) -> str | None:
    return tx.kind or classify_row_kind(
        tx.amount,
        provider_category=tx.provider_category,
        provider_category_detail=tx.provider_category_detail,
        merchant=tx.merchant,
        description=tx.description,
    )


def add_actions_for(tx: FeedTransaction) -> list[str]:
    """Tell the review UI which creation actions apply to a review row without guessing refund vs credit."""
    if tx.state != "review" or tx.removed_at is not None or tx.amount is None or tx.amount == 0:
        return []
    kind = _effective_row_kind(tx)
    if kind == "purchase" or (kind is None and tx.amount < 0):
        return ["entry"]
    if kind == "refund":
        return ["refund", "credit"]
    if kind == "reward":
        return ["credit"]
    if kind == "payment":
        return []
    if kind is None and tx.amount > 0:
        return ["refund", "credit"]
    return []


def match_source_of(tx: FeedTransaction) -> str | None:
    """Derive ``auto`` vs ``manual`` for matched rows from existing decision metadata (no extra column)."""
    if tx.state != "matched":
        return None
    return "manual" if (tx.decided_at is not None or tx.decided_by is not None) else "auto"


def parse_change_before(tx: FeedTransaction) -> tuple[dict | None, str | None]:
    """Return ``(change_before_dict, change_before_text)`` from stored JSONB or legacy ``(was ...)`` reason text."""
    if tx.change_before is not None:
        raw = tx.change_before
        try:
            amount_val = None if raw.get("amount") is None else Decimal(str(raw["amount"]))
            posted_val = None if raw.get("posted_date") is None else date.fromisoformat(str(raw["posted_date"]))
            auth_val = None if raw.get("authorized_date") is None else date.fromisoformat(str(raw["authorized_date"]))
            return (
                {
                    "amount": amount_val,
                    "currency": raw.get("currency"),
                    "posted_date": posted_val,
                    "authorized_date": auth_val,
                },
                None,
            )
        except (ValueError, InvalidOperation, TypeError):
            pass

    reason_text = tx.reason or ""
    if not reason_text or tx.review_reason != "changed_after_link":
        return None, None

    match = _WAS_PAREN_RE.search(reason_text)
    if match is not None:
        was_text = match.group(1).strip()
    elif tx.review_reason == "changed_after_link":
        fallback = _WAS_FALLBACK_RE.search(reason_text)
        was_text = fallback.group(1).rstrip(")").strip() if fallback is not None else None
    else:
        was_text = None

    if not was_text:
        return None, None

    structured = _WAS_STRUCTURED_RE.match(was_text)
    if structured is not None:
        try:
            return (
                {
                    "amount": Decimal(structured.group("amount")),
                    "currency": structured.group("currency").upper(),
                    "posted_date": date.fromisoformat(structured.group("posted")),
                    "authorized_date": (
                        date.fromisoformat(structured.group("auth")) if structured.group("auth") else None
                    ),
                },
                None,
            )
        except (ValueError, InvalidOperation):
            return None, was_text
    return None, was_text


def _raw_identical_key(mapped_ledger_id: int | None, tx: FeedTransaction) -> str | None:
    if mapped_ledger_id is None or tx.amount is None or tx.removed_at is not None:
        return None
    bdate = bank_date_of(tx)
    if bdate is None:
        return None
    merchant_norm = normalise(tx.merchant or tx.description or "")
    if not merchant_norm:
        return None
    amt = Decimal(tx.amount).quantize(_Q)
    payload = f"{mapped_ledger_id}|{bdate.isoformat()}|{amt:.4f}|{merchant_norm}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def refunded_totals_for(db: Session, expense_ids: Collection[int]) -> dict[int, Decimal]:
    """Batch-load sum of refund amounts per original expense id in one query."""
    wanted = sorted({int(eid) for eid in expense_ids})
    if not wanted:
        return {}
    rows = db.execute(
        sa.select(LedgerEntry.refunds_entry_id, sa.func.coalesce(sa.func.sum(LedgerEntry.amount), 0))
        .where(LedgerEntry.refunds_entry_id.in_(wanted), LedgerEntry.kind == "refund")
        .group_by(LedgerEntry.refunds_entry_id)
    ).all()
    return {int(eid): Decimal(total) for eid, total in rows if eid is not None}


def serialize_candidate(
    entry: LedgerEntry,
    tx: FeedTransaction,
    *,
    refunded_by_entry: dict[int, Decimal] | None = None,
    card_currency: str | None = None,
) -> dict:
    """Serialize a ``LedgerEntry`` as a review candidate / linked entry relative to ``tx``."""
    bdate = bank_date_of(tx)
    day_diff = None if bdate is None else (entry.entry_date - bdate).days
    currency = card_currency or entry.currency
    amount = Decimal(entry.amount)
    if tx.amount is not None and (tx.currency is None or tx.currency == entry.currency):
        amount_diff: Decimal | None = (amount - Decimal(tx.amount)).quantize(_Q)
    else:
        amount_diff = None
    if entry.kind == "expense":
        already_refunded = (refunded_by_entry or {}).get(entry.id, _ZERO)
        refundable_amount: Decimal | None = (abs(amount) - already_refunded).quantize(_Q)
    else:
        refundable_amount = None
    return {
        "entry_id": entry.id,
        "entry_date": entry.entry_date,
        "posted_date": entry.posted_date or entry.entry_date,
        "name": entry.name,
        "merchant": entry.merchant,
        "amount": amount,
        "currency": currency,
        "original_amount": entry.original_amount,
        "original_currency": entry.original_currency,
        "kind": entry.kind,
        "refundable_amount": refundable_amount,
        "day_diff": day_diff,
        "amount_diff": amount_diff,
    }


def _candidate_kinds_for(tx: FeedTransaction) -> tuple[str, ...]:
    row_kind = _effective_row_kind(tx)
    if row_kind == "purchase":
        return ("purchase",)
    if row_kind == "payment":
        return ("payment",)
    if row_kind == "refund":
        return ("refund", "reward")
    if row_kind == "reward":
        return ("reward",)
    if row_kind is None and tx.amount is not None and tx.amount > 0:
        return ("refund", "reward", "payment")
    return ()


def _match_entry_for_kind(
    tx: FeedTransaction,
    kind: str,
    entry: LedgerEntry,
    *,
    peer_is_card: dict[int, bool | None],
) -> tuple[bool, bool]:
    if kind == "payment":
        if (
            entry.parent_entry_id is not None
            or entry.group_id is not None
            or entry.is_settlement
            or entry.kind != "transfer_in"
            or peer_is_card.get(entry.id) is not False
            or entry.currency != tx.currency
            or Decimal(entry.amount).quantize(_Q) != Decimal(tx.amount).quantize(_Q)
        ):
            return False, False
        dist = date_distance(
            tx.posted_date, tx.authorized_date, entry.posted_date or entry.entry_date, entry.entry_date
        )
        return (dist <= EXACT_WINDOW_DAYS), False
    if _matches_entry_exact(tx, kind, entry):
        return True, False
    if is_near_candidate(tx, kind, entry):
        return False, True
    return False, False


def _select_candidates_for_row(
    tx: FeedTransaction,
    *,
    mapped_ledger_id: int | None,
    entries_on_card: list[LedgerEntry],
    claimed_ids: set[int],
    peer_is_card: dict[int, bool | None],
    hint_entries_by_id: dict[int, LedgerEntry],
    split_totals: dict[int, Decimal],
) -> list[LedgerEntry]:
    if (
        tx.state != "review"
        or mapped_ledger_id is None
        or tx.amount is None
        or tx.currency is None
        or tx.posted_date is None
    ):
        return []
    kinds = _candidate_kinds_for(tx)
    if not kinds:
        return []

    tx_amt = Decimal(tx.amount)
    ranked: list[tuple[tuple[int, Decimal, int, Decimal, int], LedgerEntry]] = []
    seen_ids: set[int] = set()

    def _rank_key(entry: LedgerEntry, is_exact: bool) -> tuple[int, Decimal, int, Decimal, int]:
        delta, dist, neg_sim, eid = _near_rank(tx, entry)
        if entry.group_id is not None and entry.group_id in split_totals:
            group_delta = abs(tx_amt - split_totals[entry.group_id]).quantize(_Q)
            if group_delta < delta:
                delta = group_delta
        return (0 if is_exact else 1, delta, dist, neg_sim, eid)

    for entry in entries_on_card:
        if entry.id in claimed_ids or entry.parent_entry_id is not None:
            continue
        is_exact = False
        is_near = False
        for kind in kinds:
            exact, near = _match_entry_for_kind(tx, kind, entry, peer_is_card=peer_is_card)
            if exact:
                is_exact = True
                break
            if near:
                is_near = True
        if is_exact or is_near:
            ranked.append((_rank_key(entry, is_exact), entry))
            seen_ids.add(entry.id)

    # Preserve matcher's hint_entry_id (for example, a split-group anchor whose own amount is part of a whole group)
    # whenever it belongs to this card, is top-level, and is not claimed.
    if tx.hint_entry_id is not None and tx.hint_entry_id not in seen_ids and tx.hint_entry_id not in claimed_ids:
        hint = hint_entries_by_id.get(tx.hint_entry_id)
        if (
            hint is not None
            and hint.parent_entry_id is None
            and hint.account_id == mapped_ledger_id
            and hint.currency == tx.currency
        ):
            is_exact = bool(
                hint.group_id is not None
                and hint.group_id in split_totals
                and split_totals[hint.group_id].quantize(_Q) == tx_amt.quantize(_Q)
            )
            ranked.append((_rank_key(hint, is_exact), hint))

    ranked.sort(key=lambda item: item[0])
    return [entry for _, entry in ranked[:MAX_CANDIDATES_PER_ITEM]]


def _classify_review_group(
    tx: FeedTransaction,
    candidates: list[LedgerEntry],
    *,
    hint_entries_by_id: dict[int, LedgerEntry],
    split_totals: dict[int, Decimal],
) -> str:
    if tx.review_reason == "ambiguous":
        return "ambiguous"
    if tx.review_reason == "unrecorded":
        return "unrecorded"
    if tx.review_reason == "near":
        best = candidates[0] if candidates else (
            hint_entries_by_id.get(tx.hint_entry_id) if tx.hint_entry_id is not None else None
        )
        if best is None or tx.amount is None:
            return "other"
        tx_amt = Decimal(tx.amount).quantize(_Q)
        equal_amt = Decimal(best.amount).quantize(_Q) == tx_amt
        if not equal_amt and best.group_id is not None and best.group_id in split_totals:
            equal_amt = split_totals[best.group_id].quantize(_Q) == tx_amt
        return "date_close" if equal_amt else "amount_close"
    return "other"


def _batch_load_candidate_pool(
    db: Session,
    review_rows: list[tuple[FeedTransaction, int | None]],
    *,
    claimed_cache: dict[int, set[int]] | None = None,
) -> tuple[
    dict[int, set[int]],
    dict[int, list[LedgerEntry]],
    dict[int, bool | None],
    dict[int, LedgerEntry],
    dict[int, Decimal],
]:
    """Load claimed ids, candidate entries, transfer peers, hint entries, and split totals in O(1) queries."""
    conn_ids = {tx.connection_id for tx, _ in review_rows}
    if claimed_cache is None:
        claimed_by_conn = claimed_ledger_entry_ids_by_connection(db, conn_ids)
    else:
        missing_conns = conn_ids - set(claimed_cache)
        if missing_conns:
            claimed_cache.update(claimed_ledger_entry_ids_by_connection(db, missing_conns))
        claimed_by_conn = claimed_cache

    ranges_by_account: dict[int, list[date]] = {}
    hint_ids: set[int] = set()
    for tx, mapped_ledger_id in review_rows:
        if tx.hint_entry_id is not None:
            hint_ids.add(tx.hint_entry_id)
        if (
            mapped_ledger_id is None
            or tx.amount is None
            or tx.currency is None
            or tx.posted_date is None
        ):
            continue
        lo = min(tx.posted_date, tx.authorized_date or tx.posted_date) - timedelta(days=NEAR_WINDOW_DAYS)
        hi = max(tx.posted_date, tx.authorized_date or tx.posted_date) + timedelta(days=NEAR_WINDOW_DAYS)
        bounds = ranges_by_account.get(mapped_ledger_id)
        if bounds is None:
            ranges_by_account[mapped_ledger_id] = [lo, hi]
        else:
            if lo < bounds[0]:
                bounds[0] = lo
            if hi > bounds[1]:
                bounds[1] = hi

    entries_by_account: dict[int, list[LedgerEntry]] = defaultdict(list)
    all_entries_by_id: dict[int, LedgerEntry] = {}
    if ranges_by_account:
        account_conds = [
            sa.and_(
                LedgerEntry.account_id == acc_id,
                sa.or_(
                    LedgerEntry.posted_date.between(bounds[0], bounds[1]),
                    LedgerEntry.entry_date.between(bounds[0], bounds[1]),
                ),
            )
            for acc_id, bounds in sorted(ranges_by_account.items())
        ]
        loaded_entries = list(
            db.scalars(
                sa.select(LedgerEntry)
                .where(
                    LedgerEntry.parent_entry_id.is_(None),
                    LedgerEntry.kind != "balance_adjustment",
                    sa.or_(*account_conds),
                )
                .order_by(LedgerEntry.id)
            )
        )
        for entry in loaded_entries:
            entries_by_account[entry.account_id].append(entry)
            all_entries_by_id[entry.id] = entry

    missing_hint_ids = sorted(hint_ids - set(all_entries_by_id))
    if missing_hint_ids:
        for entry in db.scalars(sa.select(LedgerEntry).where(LedgerEntry.id.in_(missing_hint_ids))):
            all_entries_by_id[entry.id] = entry

    transfer_entries = [
        e for e in all_entries_by_id.values() if e.kind == "transfer_in" and e.transfer_group_id is not None
    ]
    peer_is_card = _transfer_peer_is_card_map(db, transfer_entries) if transfer_entries else {}

    group_ids = sorted({e.group_id for e in all_entries_by_id.values() if e.group_id is not None})
    split_totals: dict[int, Decimal] = {}
    if group_ids:
        rows = db.execute(
            sa.select(LedgerEntry.group_id, sa.func.coalesce(sa.func.sum(LedgerEntry.amount), 0))
            .where(LedgerEntry.group_id.in_(group_ids), LedgerEntry.parent_entry_id.is_(None))
            .group_by(LedgerEntry.group_id)
        ).all()
        split_totals = {int(gid): Decimal(total) for gid, total in rows if gid is not None}

    return claimed_by_conn, entries_by_account, peer_is_card, all_entries_by_id, split_totals


def _identical_keys_for_rows(
    db: Session,
    rows: list[tuple[FeedTransaction, int | None]],
) -> dict[int, str | None]:
    """Compute ``identical_key`` for each review row in ``rows`` in at most one DB query."""
    review_rows = [(tx, acc_id) for tx, acc_id in rows if tx.state == "review"]
    raw_by_row_id: dict[int, str] = {}
    ledger_ids: set[int] = set()
    amounts: set[Decimal] = set()
    for tx, acc_id in review_rows:
        key = _raw_identical_key(acc_id, tx)
        if key is not None and acc_id is not None and tx.amount is not None:
            raw_by_row_id[tx.id] = key
            ledger_ids.add(acc_id)
            amounts.add(tx.amount)

    if not raw_by_row_id:
        return {tx.id: None for tx, _ in rows}

    join_cond = sa.and_(
        FeedConnectionAccount.connection_id == FeedTransaction.connection_id,
        FeedConnectionAccount.source_account_id == FeedTransaction.provider_account_id,
    )
    known_date = sa.func.coalesce(
        FeedTransaction.posted_date,
        FeedTransaction.provider_date,
        FeedTransaction.authorized_date,
    )
    peer_rows = db.execute(
        sa.select(FeedTransaction, FeedConnectionAccount.ledger_account_id)
        .select_from(FeedTransaction)
        .join(FeedConnectionAccount, join_cond)
        .outerjoin(Account, Account.id == FeedConnectionAccount.ledger_account_id)
        .where(
            FeedTransaction.state == "review",
            FeedTransaction.removed_at.is_(None),
            FeedConnectionAccount.ledger_account_id.in_(sorted(ledger_ids)),
            FeedTransaction.amount.in_(sorted(amounts)),
            sa.or_(
                Account.statement_live_from.is_(None),
                known_date.is_(None),
                known_date >= Account.statement_live_from,
            ),
        )
    ).all()

    key_counts: Counter[str] = Counter()
    for peer_tx, peer_ledger_id in peer_rows:
        key = _raw_identical_key(peer_ledger_id, peer_tx)
        if key is not None:
            key_counts[key] += 1

    out: dict[int, str | None] = {}
    for tx, _ in rows:
        key = raw_by_row_id.get(tx.id)
        out[tx.id] = key if (key is not None and key_counts[key] >= 2) else None
    return out


def serialize_review_item(
    tx: FeedTransaction,
    *,
    feed_account_name: str | None,
    account_mask: str | None,
    mapped_ledger_id: int | None,
    ledger_account_name: str | None,
    connection_label: str | None,
    ledger_account_currency: str | None = None,
    linked_entry_amount: Decimal | None = None,
    amount_differs: bool | None = None,
    group: str | None = None,
    candidates: list[dict] | None = None,
    linked_entry: dict | None = None,
    identical_key: str | None = None,
) -> dict:
    if amount_differs is None:
        amount_differs = bool(
            tx.ledger_entry_id is not None
            and linked_entry_amount is not None
            and tx.amount is not None
            and Decimal(linked_entry_amount).quantize(_Q) != Decimal(tx.amount).quantize(_Q)
        )
    currency_mismatch = bool(
        ledger_account_currency is not None
        and tx.currency is not None
        and tx.currency != ledger_account_currency
    )
    change_before, change_before_text = parse_change_before(tx)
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
        "currency_mismatch": currency_mismatch,
        "merchant": tx.merchant,
        "description": tx.description,
        "kind": tx.kind,
        "reason": tx.review_reason,
        "group": group,
        "hint_entry_id": tx.hint_entry_id,
        "removed": tx.removed_at is not None,
        "ledger_entry_id": tx.ledger_entry_id,
        "matched_at": tx.matched_at,
        "decided_at": tx.decided_at,
        "decided_by": tx.decided_by,
        "decision_note": tx.decision_note,
        "amount_differs": amount_differs,
        "candidates": candidates if candidates is not None else [],
        "linked_entry": linked_entry,
        "match_source": match_source_of(tx),
        "identical_key": identical_key,
        "change_before": change_before,
        "change_before_text": change_before_text,
        "add_actions": add_actions_for(tx),
    }


def _hydrate_rows(
    db: Session,
    rows: list[tuple],
    *,
    claimed_cache: dict[int, set[int]] | None = None,
    amount_differs_overrides: dict[int, bool] | None = None,
) -> list[dict]:
    """Batch-hydrate candidates, groups, linked entries, refundable amounts, and identical keys in O(1) queries."""
    if not rows:
        return []

    review_pairs: list[tuple[FeedTransaction, int | None]] = []
    linked_ids_needed: set[int] = set()
    for (
        tx,
        _feed_account_name,
        _account_mask,
        mapped_ledger_id,
        _ledger_account_name,
        _ledger_account_currency,
        _connection_label,
        linked_entry_obj,
    ) in rows:
        if tx.state == "review":
            review_pairs.append((tx, mapped_ledger_id))
            if tx.review_reason in _LINK_CHANGE_REASONS:
                tied_id = tx.ledger_entry_id if tx.ledger_entry_id is not None else tx.hint_entry_id
                if tied_id is not None:
                    linked_ids_needed.add(tied_id)
        elif tx.state == "matched" and tx.ledger_entry_id is not None and linked_entry_obj is None:
            linked_ids_needed.add(tx.ledger_entry_id)

    candidates_by_row: dict[int, list[LedgerEntry]] = {}
    group_by_row: dict[int, str | None] = {}
    hint_entries_by_id: dict[int, LedgerEntry] = {}

    if review_pairs:
        claimed_by_conn, entries_by_account, peer_is_card, hint_entries_by_id, split_totals = (
            _batch_load_candidate_pool(db, review_pairs, claimed_cache=claimed_cache)
        )
        for tx, mapped_ledger_id in review_pairs:
            cands = _select_candidates_for_row(
                tx,
                mapped_ledger_id=mapped_ledger_id,
                entries_on_card=entries_by_account.get(mapped_ledger_id, []) if mapped_ledger_id is not None else [],
                claimed_ids=claimed_by_conn.get(tx.connection_id, set()),
                peer_is_card=peer_is_card,
                hint_entries_by_id=hint_entries_by_id,
                split_totals=split_totals,
            )
            candidates_by_row[tx.id] = cands
            group_by_row[tx.id] = _classify_review_group(
                tx, cands, hint_entries_by_id=hint_entries_by_id, split_totals=split_totals
            )

    # Batch-load any linked entries not already joined or in hint_entries_by_id.
    linked_entries_by_id: dict[int, LedgerEntry] = dict(hint_entries_by_id)
    for row in rows:
        linked_obj = row[7]
        if linked_obj is not None:
            linked_entries_by_id[linked_obj.id] = linked_obj
    missing_linked = sorted(linked_ids_needed - set(linked_entries_by_id))
    if missing_linked:
        for entry in db.scalars(sa.select(LedgerEntry).where(LedgerEntry.id.in_(missing_linked))):
            linked_entries_by_id[entry.id] = entry

    # Batch-load refunded totals for all expense entries shown as candidates or linked_entry.
    expense_ids: set[int] = set()
    for cands in candidates_by_row.values():
        for entry in cands:
            if entry.kind == "expense":
                expense_ids.add(entry.id)
    for entry in linked_entries_by_id.values():
        if entry.kind == "expense":
            expense_ids.add(entry.id)
    refunded_by_entry = refunded_totals_for(db, expense_ids)

    identical_by_row = _identical_keys_for_rows(db, [(row[0], row[3]) for row in rows])

    items: list[dict] = []
    for (
        tx,
        feed_account_name,
        account_mask,
        mapped_ledger_id,
        ledger_account_name,
        ledger_account_currency,
        connection_label,
        linked_entry_obj,
    ) in rows:
        cands_serialized = [
            serialize_candidate(
                entry,
                tx,
                refunded_by_entry=refunded_by_entry,
                card_currency=ledger_account_currency,
            )
            for entry in candidates_by_row.get(tx.id, ())
        ]

        linked_serialized: dict | None = None
        if tx.state == "matched" and tx.ledger_entry_id is not None:
            entry_obj = linked_entry_obj or linked_entries_by_id.get(tx.ledger_entry_id)
            if entry_obj is not None:
                linked_serialized = serialize_candidate(
                    entry_obj,
                    tx,
                    refunded_by_entry=refunded_by_entry,
                    card_currency=ledger_account_currency,
                )
        elif tx.state == "review" and tx.review_reason in _LINK_CHANGE_REASONS:
            tied_id = tx.ledger_entry_id if tx.ledger_entry_id is not None else tx.hint_entry_id
            entry_obj = linked_entries_by_id.get(tied_id) if tied_id is not None else None
            if entry_obj is not None:
                linked_serialized = serialize_candidate(
                    entry_obj,
                    tx,
                    refunded_by_entry=refunded_by_entry,
                    card_currency=ledger_account_currency,
                )

        linked_amt = linked_entry_obj.amount if linked_entry_obj is not None else None
        override = None if amount_differs_overrides is None else amount_differs_overrides.get(tx.id)
        items.append(
            serialize_review_item(
                tx,
                feed_account_name=feed_account_name,
                account_mask=account_mask,
                mapped_ledger_id=mapped_ledger_id,
                ledger_account_name=ledger_account_name,
                connection_label=connection_label,
                ledger_account_currency=ledger_account_currency,
                linked_entry_amount=linked_amt,
                amount_differs=override,
                group=group_by_row.get(tx.id),
                candidates=cands_serialized,
                linked_entry=linked_serialized,
                identical_key=identical_by_row.get(tx.id),
            )
        )
    return items


def _row_select_query():
    join_cond = sa.and_(
        FeedConnectionAccount.connection_id == FeedTransaction.connection_id,
        FeedConnectionAccount.source_account_id == FeedTransaction.provider_account_id,
    )
    return (
        sa.select(
            FeedTransaction,
            FeedConnectionAccount.name.label("feed_account_name"),
            FeedConnectionAccount.mask.label("account_mask"),
            FeedConnectionAccount.ledger_account_id.label("ledger_account_id"),
            Account.name.label("ledger_account_name"),
            Account.currency.label("ledger_account_currency"),
            FeedConnection.label.label("connection_label"),
            LedgerEntry,
        )
        .select_from(FeedTransaction)
        .outerjoin(FeedConnectionAccount, join_cond)
        .outerjoin(Account, Account.id == FeedConnectionAccount.ledger_account_id)
        .outerjoin(FeedConnection, FeedConnection.id == FeedTransaction.connection_id)
        .outerjoin(LedgerEntry, LedgerEntry.id == FeedTransaction.ledger_entry_id)
    )


def load_review_items(
    db: Session,
    row_ids: list[int],
    *,
    amount_differs_overrides: dict[int, bool] | None = None,
) -> list[dict]:
    """Batch-load and serialize several ``feed_transaction`` rows in the order of ``row_ids``."""
    if not row_ids:
        return []
    rows = db.execute(_row_select_query().where(FeedTransaction.id.in_(row_ids))).all()
    by_id = {row[0].id: row for row in rows}
    ordered = [by_id[rid] for rid in row_ids if rid in by_id]
    return _hydrate_rows(db, ordered, amount_differs_overrides=amount_differs_overrides)


def load_review_item(db: Session, row_id: int, *, amount_differs: bool | None = None) -> dict | None:
    """Load and serialize one ``feed_transaction`` row by id using the review list schema."""
    overrides = None if amount_differs is None else {row_id: amount_differs}
    items = load_review_items(db, [row_id], amount_differs_overrides=overrides)
    return items[0] if items else None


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


def _review_base_filters(
    *,
    day: date,
    include_all: bool,
    reason: str | None,
    connection_id: int | None,
    ledger_account_id: int | None,
) -> list:
    known_date = sa.func.coalesce(
        FeedTransaction.posted_date,
        FeedTransaction.provider_date,
        FeedTransaction.authorized_date,
    )
    filters = [
        FeedTransaction.state == "review",
        sa.or_(
            Account.statement_live_from.is_(None),
            known_date.is_(None),
            known_date >= Account.statement_live_from,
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
    return filters


def _compute_group_counts(
    db: Session,
    review_filters: list,
    *,
    claimed_cache: dict[int, set[int]],
) -> tuple[dict[str, int], list[int], list[int], list[int]]:
    """Compute cross-page ``group_counts`` and near-row id buckets in a fixed number of queries.

    Returns ``(group_counts, date_close_ids, amount_close_ids, near_other_ids)``.
    """
    join_cond = sa.and_(
        FeedConnectionAccount.connection_id == FeedTransaction.connection_id,
        FeedConnectionAccount.source_account_id == FeedTransaction.provider_account_id,
    )
    reason_rows = db.execute(
        sa.select(FeedTransaction.review_reason, sa.func.count(FeedTransaction.id))
        .select_from(FeedTransaction)
        .outerjoin(FeedConnectionAccount, join_cond)
        .outerjoin(Account, Account.id == FeedConnectionAccount.ledger_account_id)
        .where(*review_filters)
        .group_by(FeedTransaction.review_reason)
    ).all()

    group_counts: dict[str, int] = {
        "date_close": 0,
        "amount_close": 0,
        "ambiguous": 0,
        "unrecorded": 0,
        "other": 0,
    }
    near_total = 0
    for rev_reason, count in reason_rows:
        n = int(count)
        if rev_reason == "ambiguous":
            group_counts["ambiguous"] += n
        elif rev_reason == "unrecorded":
            group_counts["unrecorded"] += n
        elif rev_reason == "near":
            near_total += n
        else:
            group_counts["other"] += n

    date_close_ids: list[int] = []
    amount_close_ids: list[int] = []
    near_other_ids: list[int] = []

    if near_total > 0:
        near_rows = db.execute(
            sa.select(FeedTransaction, FeedConnectionAccount.ledger_account_id)
            .select_from(FeedTransaction)
            .outerjoin(FeedConnectionAccount, join_cond)
            .outerjoin(Account, Account.id == FeedConnectionAccount.ledger_account_id)
            .where(*review_filters, FeedTransaction.review_reason == "near")
        ).all()
        near_pairs = [(tx, acc_id) for tx, acc_id in near_rows]
        claimed_by_conn, entries_by_account, peer_is_card, hint_entries_by_id, split_totals = (
            _batch_load_candidate_pool(db, near_pairs, claimed_cache=claimed_cache)
        )
        for tx, mapped_ledger_id in near_pairs:
            cands = _select_candidates_for_row(
                tx,
                mapped_ledger_id=mapped_ledger_id,
                entries_on_card=entries_by_account.get(mapped_ledger_id, []) if mapped_ledger_id is not None else [],
                claimed_ids=claimed_by_conn.get(tx.connection_id, set()),
                peer_is_card=peer_is_card,
                hint_entries_by_id=hint_entries_by_id,
                split_totals=split_totals,
            )
            grp = _classify_review_group(
                tx, cands, hint_entries_by_id=hint_entries_by_id, split_totals=split_totals
            )
            group_counts[grp] += 1
            if grp == "date_close":
                date_close_ids.append(tx.id)
            elif grp == "amount_close":
                amount_close_ids.append(tx.id)
            else:
                near_other_ids.append(tx.id)

    return group_counts, date_close_ids, amount_close_ids, near_other_ids


def list_review_items(
    db: Session,
    *,
    state: str = "review",
    limit: int = 50,
    offset: int = 0,
    include_all: bool = False,
    reason: str | None = None,
    group: str | None = None,
    match_source: str | None = None,
    connection_id: int | None = None,
    ledger_account_id: int | None = None,
    today: date | None = None,
) -> dict:
    """List ``feed_transaction`` rows (newest first), with per-state counts, group counts, and batch-loaded
    candidates / linked entries.

    ``state`` defaults to ``"review"``; ``"ignored"`` lists ignored rows and ``"matched"`` lists both auto- and
    manually-matched rows (filterable via ``match_source=auto|manual``). Default window is the last 90 days by
    posted date; pass ``include_all=True`` to include older items. ``out_of_scope`` rows and rows before
    ``statement_live_from`` are never listed.
    """
    day = today or ledger_service._today()
    claimed_cache: dict[int, set[int]] = {}

    review_filters = _review_base_filters(
        day=day,
        include_all=include_all,
        reason=reason if state == "review" else None,
        connection_id=connection_id,
        ledger_account_id=ledger_account_id,
    )
    group_counts, date_close_ids, amount_close_ids, near_other_ids = _compute_group_counts(
        db, review_filters, claimed_cache=claimed_cache
    )

    known_date = sa.func.coalesce(
        FeedTransaction.posted_date,
        FeedTransaction.provider_date,
        FeedTransaction.authorized_date,
    )

    filters = [
        FeedTransaction.state == state,
        # Apply statement_live_from to every dated row, including include_all=True.
        sa.or_(
            Account.statement_live_from.is_(None),
            known_date.is_(None),
            known_date >= Account.statement_live_from,
        ),
    ]
    if state == "matched":
        if match_source == "manual":
            filters.append(sa.or_(FeedTransaction.decided_at.isnot(None), FeedTransaction.decided_by.isnot(None)))
        elif match_source == "auto":
            filters.append(sa.and_(FeedTransaction.decided_at.is_(None), FeedTransaction.decided_by.is_(None)))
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

    if state == "review" and group is not None:
        if group == "date_close":
            filters.append(FeedTransaction.id.in_(date_close_ids) if date_close_ids else sa.false())
        elif group == "amount_close":
            filters.append(FeedTransaction.id.in_(amount_close_ids) if amount_close_ids else sa.false())
        elif group == "ambiguous":
            filters.append(FeedTransaction.review_reason == "ambiguous")
        elif group == "unrecorded":
            filters.append(FeedTransaction.review_reason == "unrecorded")
        elif group == "other":
            other_cond = sa.or_(
                FeedTransaction.review_reason.is_(None),
                FeedTransaction.review_reason.notin_(("near", "ambiguous", "unrecorded")),
            )
            if near_other_ids:
                other_cond = sa.or_(other_cond, FeedTransaction.id.in_(near_other_ids))
            filters.append(other_cond)

    join_cond = sa.and_(
        FeedConnectionAccount.connection_id == FeedTransaction.connection_id,
        FeedConnectionAccount.source_account_id == FeedTransaction.provider_account_id,
    )

    if state == "review":
        total = group_counts[group] if group is not None else sum(group_counts.values())
    else:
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
        _row_select_query()
        .where(*filters)
        .order_by(FeedTransaction.posted_date.desc().nullslast(), FeedTransaction.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    items = _hydrate_rows(db, rows, claimed_cache=claimed_cache)
    counts = _state_counts(db, connection_id=connection_id, ledger_account_id=ledger_account_id)
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "counts": counts,
        "group_counts": group_counts,
    }


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_review_candidates(
    db: Session,
    row_id: int,
    *,
    q: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    all_dates: bool = False,
    amount_min: Decimal | None = None,
    amount_max: Decimal | None = None,
    kind: str | None = None,
    limit: int = MAX_SEARCH_RESULTS,
) -> list[dict]:
    """Search top-level ledger entries on the row's card account for manual linking or refund target picking."""
    if amount_min is not None and amount_max is not None and amount_min > amount_max:
        raise ValidationError("amount_min", "amount_min must not exceed amount_max")
    if date_from is not None and date_to is not None and date_from > date_to:
        raise ValidationError("date_from", "date_from must not exceed date_to")

    join_cond = sa.and_(
        FeedConnectionAccount.connection_id == FeedTransaction.connection_id,
        FeedConnectionAccount.source_account_id == FeedTransaction.provider_account_id,
    )
    row = db.execute(
        sa.select(
            FeedTransaction,
            FeedConnectionAccount.ledger_account_id,
            Account.currency,
        )
        .select_from(FeedTransaction)
        .outerjoin(FeedConnectionAccount, join_cond)
        .outerjoin(Account, Account.id == FeedConnectionAccount.ledger_account_id)
        .where(FeedTransaction.id == row_id)
    ).one_or_none()
    if row is None:
        raise NotFoundError(f"feed row {row_id} not found")

    tx, mapped_ledger_id, card_currency = row
    if mapped_ledger_id is None:
        return []

    filters = [
        LedgerEntry.account_id == mapped_ledger_id,
        LedgerEntry.parent_entry_id.is_(None),
        LedgerEntry.kind != "balance_adjustment",
    ]
    if kind is not None:
        filters.append(LedgerEntry.kind == kind)

    # Linking searches exclude entries already claimed by feed rows on this connection.
    # For a positive (refund/credit) row searching `kind=expense`, the UI is picking the original purchase to
    # refund (which is normally already claimed by its own purchase feed row), so keep claimed expenses visible.
    picking_refund_original = kind == "expense" and tx.amount is not None and tx.amount > 0
    if not picking_refund_original:
        claimed = claimed_ledger_entry_ids(db, tx.connection_id, exclude_row_ids=(tx.id,))
        if claimed:
            filters.append(LedgerEntry.id.notin_(sorted(claimed)))

    if q is not None:
        trimmed = q.strip()
        if trimmed:
            pattern = f"%{_escape_like(trimmed)}%"
            filters.append(
                sa.or_(
                    LedgerEntry.name.ilike(pattern, escape="\\"),
                    LedgerEntry.merchant.ilike(pattern, escape="\\"),
                )
            )

    if not all_dates:
        effective_from = date_from
        effective_to = date_to
        bdate = bank_date_of(tx)
        if effective_from is None and effective_to is None and bdate is not None:
            if kind == "expense":
                effective_from = bdate - timedelta(days=EXPENSE_SEARCH_LOOKBACK_DAYS)
                effective_to = bdate
            else:
                effective_from = bdate - timedelta(days=DEFAULT_SEARCH_WINDOW_DAYS)
                effective_to = bdate + timedelta(days=DEFAULT_SEARCH_WINDOW_DAYS)
        if effective_from is not None and effective_to is not None:
            filters.append(
                sa.or_(
                    LedgerEntry.entry_date.between(effective_from, effective_to),
                    LedgerEntry.posted_date.between(effective_from, effective_to),
                )
            )
        elif effective_from is not None:
            filters.append(
                sa.or_(LedgerEntry.entry_date >= effective_from, LedgerEntry.posted_date >= effective_from)
            )
        elif effective_to is not None:
            filters.append(
                sa.or_(LedgerEntry.entry_date <= effective_to, LedgerEntry.posted_date <= effective_to)
            )

    if amount_min is not None:
        filters.append(LedgerEntry.amount >= amount_min)
    if amount_max is not None:
        filters.append(LedgerEntry.amount <= amount_max)

    clamped_limit = max(1, min(limit, MAX_SEARCH_RESULTS))
    entries = list(
        db.scalars(
            sa.select(LedgerEntry)
            .where(*filters)
            .order_by(LedgerEntry.entry_date.desc(), LedgerEntry.id.desc())
            .limit(clamped_limit)
        )
    )
    refunded_by_entry = refunded_totals_for(db, [e.id for e in entries if e.kind == "expense"])
    return [
        serialize_candidate(
            entry,
            tx,
            refunded_by_entry=refunded_by_entry,
            card_currency=card_currency,
        )
        for entry in entries
    ]
