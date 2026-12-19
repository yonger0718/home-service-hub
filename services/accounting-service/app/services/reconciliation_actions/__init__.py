"""Reconciliation action registry (R1c): `ACTIONS` maps an action name to its implementation (filled by each action
module: Task 4 `match`/`unmatch`, later tasks the rest) and `allowed(case)` answers which registered actions a case
offers — by kind (`KIND_ACTIONS`, the spec's table), narrowed by the case context (`CONDITIONS`), only while the
case is open or proposed. The engine lives in `engine.py` (not imported here, so action modules can import the
package without a cycle)."""
from __future__ import annotations

from typing import Callable

from sqlalchemy.orm import object_session

from app.models import AccountStatement, LedgerEntry, ReconciliationCase, StatementLine
from app.services import reconciliation_service as rec
from app.services import reward_engine
from app.services.coverage_service import participating_accounts
from app.services.reconciliation_hints import PEER_HINT, STAND_IN_DELETED_HINT  # noqa: F401  (re-exported)
from app.services.statements.matching import GROUP_HINT  # noqa: F401  (re-exported)

from .base import Action

ACTIONS: dict[str, Action] = {}

OPEN_STATUSES = ("open", "proposed")
COVERAGE_ACTIONS = frozenset({"match", "unmatch"})  # allowed on historical statements (ruling 8)

# The order is the order `allowed` lists them in.
KIND_ACTIONS: dict[str, tuple[str, ...]] = {
    # pair_transfer on a needs_peer line (R6c)
    # accept_early_reward on a reward_early line (reward engine plan P5)
    # group_entries on a group_candidates hint (group-entries spec §2)
    "line_unmatched": ("group_entries", "match", "create_entry", "create_system_entry", "backfill_entry",
                       "pair_transfer", "create_refund", "link_installment_plan", "split_entry", "accept_early_reward",
                       "dismiss"),
    # adjust_amount on a listed entry candidate (2026-10-24); adjust_transfer on a listed transfer leg (R6c)
    "ambiguous": ("match", "adjust_amount", "adjust_transfer", "book_settlement", "book_dividend", "dismiss"),
    "amount_delta": ("match", "adjust_amount", "adjust_transfer", "attach_fee", "split_entry", "dismiss"),
    "entry_unmatched": ("defer_next_period", "move_account", "replace_stand_in", "dismiss"),
    "balance_gap": ("balance_adjustment_asof", "anchor_opening", "dismiss"),
    "duplicate_claim": ("unmatch", "dismiss"),
    "recheck": ("match", "unmatch", "dismiss"),
    "parse_review": ("dismiss",),  # resolved by a new revision; the owner may only dismiss it
    "statement_conflict": ("resolve_conflict",),  # ruling 34: a dismissed conflict would leave conflict_open set
    # R7 (portfolio integration §4.4): the candidates carry fingerprints, not entry ids — no `match` (M5)
    "settlement": ("book_settlement", "dismiss"),
    # dividends R7: the candidates are receipts; `match` stays for an owner entry of the deposit
    "dividend": ("book_dividend", "match", "dismiss"),
}


def _context(case: ReconciliationCase) -> dict:
    return case.context or {}


SYSTEM_LINE_KINDS = frozenset({"fee", "interest", "reward"})


def _line_kind(case: ReconciliationCase) -> str | None:
    db = object_session(case)
    if db is None or case.line_id is None:
        return None
    line = db.get(StatementLine, case.line_id)
    return None if line is None else line.line_kind


def _refund_line(case: ReconciliationCase) -> bool:  # card and bank refund lines alike
    return _line_kind(case) == "refund"


def _system_line(case: ReconciliationCase) -> bool:  # a bank-only hint, or any fee/interest/reward line
    return _context(case).get("hint") == "bank_only" or _line_kind(case) in SYSTEM_LINE_KINDS


def _names_an_entry(case: ReconciliationCase) -> bool:  # ruling 19: split on line_unmatched needs a named entry
    if _context(case).get("hint") == GROUP_HINT:  # its candidates are entry sets (`entry_ids`): no single entry
        return False
    return bool(case.candidates) or _context(case).get("entry_id") is not None


def _no_peer_hint(case: ReconciliationCase) -> bool:  # R6b: a transfer/payment line gets no single-leg entry
    return _context(case).get("hint") != PEER_HINT


def backfill_eligibility(case: ReconciliationCase) -> str | None:
    """R6b.1 owner column: no hint (or the owner-deleted hint), no candidates, a line kind the map books."""
    from app.services.reconciliation_actions.ledger_actions import backfill_kind  # local: ledger_actions imports this module
    ctx = _context(case)
    if ctx.get("hint") not in (None, STAND_IN_DELETED_HINT) or case.candidates:
        return None
    db = object_session(case)
    statement = None if db is None else db.get(AccountStatement, case.statement_id)
    kind = _line_kind(case)
    return None if statement is None or kind is None else backfill_kind(statement.kind, kind)


def _bank_statement(case: ReconciliationCase) -> bool:
    db = object_session(case)
    statement = None if db is None else db.get(AccountStatement, case.statement_id)
    return statement is not None and statement.kind == "bank"


def _single_account_gap(case: ReconciliationCase) -> bool:
    """`balance_adjustment_asof` books on the statement's account: only when the gap holds that account alone (a bank
    gap, or a card with no co-branded account in the statement's currency; otherwise the residual may sit on either)."""
    db = object_session(case)
    statement = None if db is None else db.get(AccountStatement, case.statement_id)
    return statement is not None and rec.gap_accounts(
        db, statement, participating_accounts(db, statement.account_id)) == [statement.account_id]


def _anchored(case: ReconciliationCase) -> bool:
    from app.services.reconciliation_actions import structural_actions  # local: it imports this package
    db = object_session(case)
    statement = None if db is None else db.get(AccountStatement, case.statement_id)
    return statement is not None and structural_actions.anchor_applied(db, statement.account_id)


def _transfer_leg(case: ReconciliationCase, entry_id) -> bool:
    db = object_session(case)
    entry = None if db is None or entry_id is None else db.get(LedgerEntry, entry_id)
    return entry is not None and entry.transfer_group_id is not None


def _designates_transfer_leg(case: ReconciliationCase) -> bool:  # R6c: any hint (transfer_delta, near, date_drift)
    named = _context(case).get("entry_id")
    return _transfer_leg(case, case.entry_id if named is None else named)


def _lists_transfer_leg(case: ReconciliationCase) -> bool:
    return any(_transfer_leg(case, c.get("entry_id")) for c in case.candidates or ())


# `ambiguous` cases of the settlement and dividend families list broker rows / receipts, not ledger entries
NON_ENTRY_AMBIGUOUS_HINTS = frozenset({"settlement_ambiguous", "dividend_ambiguous"})


def _lists_entries(case: ReconciliationCase) -> bool:
    """`adjust_amount` on an ambiguity rewrites a listed entry candidate. #266: a settlement or dividend ambiguity
    has none. #514: neither has one whose candidates are all groups (the action takes a group on `amount_delta` only)."""
    if _context(case).get("hint") in NON_ENTRY_AMBIGUOUS_HINTS:
        return False
    return any(c.get("entry_id") is not None for c in case.candidates or ())


# Reward engine plan P5: a `reward_early` line offers these and nothing else (not create_entry). #295 (owner
# 2026-11-06): `create_system_entry` (the inbox's 記成另一筆回饋) books the line as a promo credit of its own; it would
# count the reward twice if the line was in fact the early payout, which the case note warns about
REWARD_EARLY_ACTIONS = frozenset({"accept_early_reward", "create_system_entry", "dismiss"})


def _reward_early(case: ReconciliationCase) -> bool:
    return case.kind == "line_unmatched" and _context(case).get("hint") == reward_engine.EARLY_HINT


def _acceptable_early(case: ReconciliationCase) -> bool:
    """`accept_early_reward`: a `reward_early` line printed inside the statement period (the action's 409
    `line_outside_period` stays as the race guard)."""
    if not _reward_early(case):
        return False
    db = object_session(case)
    statement = None if db is None else db.get(AccountStatement, case.statement_id)
    line = None if db is None or case.line_id is None else db.get(StatementLine, case.line_id)
    return statement is not None and line is not None \
        and statement.period_start <= line.posted_date <= statement.period_end


def _no_carried_rows(case: ReconciliationCase) -> bool:
    """Reward engine spec 7.8: a card gap naming engine rows the bank credits one cycle late offers `dismiss` only
    (an adjustment or an anchor would book the reward a second time)."""
    return not _context(case).get("carried_accrual_ids")


CONDITIONS: dict[tuple[str, str], Callable[[ReconciliationCase], bool]] = {
    ("line_unmatched", "create_entry"): _no_peer_hint,
    ("line_unmatched", "create_system_entry"): _system_line,
    ("line_unmatched", "backfill_entry"): lambda case: backfill_eligibility(case) is not None,
    ("line_unmatched", "create_refund"): _refund_line,
    ("line_unmatched", "link_installment_plan"): lambda case: _context(case).get("hint") == "installment_unmapped",
    ("line_unmatched", "split_entry"): _names_an_entry,
    ("line_unmatched", "group_entries"): lambda case: _context(case).get("hint") == GROUP_HINT,
    ("line_unmatched", "pair_transfer"): lambda case: _context(case).get("hint") == PEER_HINT and not case.candidates,
    ("line_unmatched", "accept_early_reward"): _acceptable_early,
    ("balance_gap", "balance_adjustment_asof"): lambda case: _no_carried_rows(case) and _single_account_gap(case),
    ("balance_gap", "anchor_opening"):
        lambda case: _no_carried_rows(case) and _bank_statement(case) and not _anchored(case),
    ("amount_delta", "attach_fee"): lambda case: _context(case).get("fee_matches") is True,
    ("amount_delta", "adjust_transfer"): _designates_transfer_leg,
    ("ambiguous", "adjust_transfer"): _lists_transfer_leg,
    ("ambiguous", "adjust_amount"): _lists_entries,
    ("ambiguous", "book_settlement"): lambda case: _context(case).get("hint") == "settlement_ambiguous",
    # a `source_drift` case names a claimed line: the owner reverts and re-reconciles, nothing is booked on it
    ("settlement", "book_settlement"): lambda case: _context(case).get("hint") is None,
    # dividends R4: on an ambiguity, the owner override picks one receipt (the action refuses any other actor)
    ("ambiguous", "book_dividend"): lambda case: _context(case).get("hint") == "dividend_ambiguous",
    ("dividend", "book_dividend"): lambda case: _context(case).get("hint") is None,
    # an auto-pay leg's hint carries no backfill action (auto-pay spec §4.5): the owner deletes the pair instead
    ("entry_unmatched", "replace_stand_in"):
        lambda case: _context(case).get("hint") in ("shadowed_by_stand_in", "orphaned_stand_in")
        and _context(case).get("backfill_action_id") is not None,
}


def register(action: Action) -> Action:
    ACTIONS[action.name] = action
    return action


def allowed(case: ReconciliationCase) -> list[str]:
    """Registered actions the case offers now: [] unless open/proposed; by kind, narrowed by context (a
    `reward_early` line: `REWARD_EARLY_ACTIONS` only)."""
    if case.status not in OPEN_STATUSES:
        return []
    early = _reward_early(case)
    out = []
    for name in KIND_ACTIONS.get(case.kind, ()):
        action = ACTIONS.get(name)
        if action is None or case.kind not in action.case_kinds or (early and name not in REWARD_EARLY_ACTIONS):
            continue
        condition = CONDITIONS.get((case.kind, name))
        if condition is None or condition(case):
            out.append(name)
    return out


# register every action module
from . import (  # noqa: E402,F401
    case_actions, coverage_actions, ledger_actions, settlement_actions, structural_actions, transfer_actions,
)
