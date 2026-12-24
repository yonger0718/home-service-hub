"""Close a rounding residue at a broker that has no connection, on the owner's own statement of the holding.

``confirm-residue`` takes "the source holds none" from a holdings fetch. A broker whose trades come in as files has
no such fetch, so here the owner states the holding (for now: only that it is 0), the day that statement is
about and the reason. The rest is what ``confirm-residue`` does: a report first, one adjustment row planned by
``residue.plan_residue_adjustment``, a confirmation value, the ledger table lock, and everything in one
transaction. The statement is recorded with the id of the row it led to (``BrokerDeclaredHolding``, add-only).

A broker that broker sync feeds is refused: its residues are judged against the source's holdings.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from hashlib import sha256

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.broker_sync import BrokerDeclaredHolding
from app.models.portfolio import Broker, PositionSide, Transaction, TransactionType
from app.services.portfolio_service import (
    _factor_for_trade,
    _load_corp_actions_by_symbol,
    _resolve_sort_trade_date,
    _symbol_market_key,
    sanitize_symbol,
)

from . import upload_guard
from .connections import BrokerSyncError
from .locks import LedgerBusy, broker_way_in_lock
from .positions import is_equal_position
from .posting import (
    RealizedChange, RealizedFigures, _columns_text, _realized_changes, _realized_events, _realized_figures,
)
from .residue import (
    ResidueNotPlannable,
    ResiduePlan,
    adjustment_values,
    build_adjustment_row,
    ledger_digest,
    number_text,
    plan_residue_adjustment,
)
from .residue_confirm import (
    ResidueNotConfirmable,
    _confirmed_text,
    _validate_stored_ledger,
    lock_ledger_and_read_again,
)
from .sync import ledger_today
from .tolerances import FOUR_DECIMAL_HALF_STEP

logger = logging.getLogger(__name__)

_CONFIRMATION_LENGTH = 12
_ZERO = Decimal("0")
_BROKERS = frozenset(broker.value for broker in Broker)
_NOTHING_TO_ADJUST = "the ledger holds the declared quantity already"


class HoldingNotDeclarable(BrokerSyncError):
    """Raised when a declared holding cannot be written; nothing was written."""


class BrokerBusy(BrokerSyncError):
    """Raised when a file of the broker is on its way into the ledger, or the broker is being switched to sync."""


@dataclass(frozen=True)
class Declaration:
    """What the owner states. ``confirmed_on`` is the day the statement is about."""

    broker: str
    symbol: str
    quantity: Decimal
    confirmed_on: date
    reason: str
    confirmed_by: str = "owner"

    def normalized(self) -> Declaration:
        return replace(
            self,
            broker=upload_guard.name(self.broker),
            symbol=sanitize_symbol(self.symbol or "").upper(),
            quantity=Decimal(self.quantity),
            reason=(self.reason or "").strip(),
            confirmed_by=(self.confirmed_by or "").strip(),
        )


@dataclass(frozen=True)
class DeclaredHoldingReport:
    declaration: Declaration
    market: str | None = None
    ledger_rows: int = 0
    last_trade_on: date | None = None
    ledger_quantity: Decimal | None = None     # this broker's LONG rows, split-adjusted, before the adjustment
    bound: Decimal | None = None               # how far rounding can have taken it from the real holding
    plan: ResiduePlan | None = None
    problem: str | None = None                 # why nothing can be written
    nothing_to_adjust: bool = False
    confirmation: str | None = None
    after_quantity: Decimal | None = None
    realized_before: RealizedFigures | None = None
    realized_after: RealizedFigures | None = None
    realized_changes: tuple[RealizedChange, ...] = ()
    adjustment_id: int | None = None           # set by the write only
    record_id: int | None = None


def rows_seen_digest(rows: Sequence[Transaction]) -> str:
    """Every stored column, the derived day-trade flag included, of every ledger row the report read (the
    broker's rows of the symbol, both sides). Only the two timestamps (``created_at``, ``updated_at``) are left
    out: they say when a row was touched, not what it is, and a value set back gives the same digest again."""
    parts = [_columns_text(row) for row in sorted(rows, key=lambda row: row.id)]
    return sha256("\n".join(parts).encode("utf-8")).hexdigest()


def confirmation_value(
    declaration: Declaration, market: str, plan: ResiduePlan, planned_on: str, rows_seen: str
) -> str:
    """What the owner repeats to have exactly this statement recorded and exactly this row written.

    It covers the statement (broker, symbol, market, quantity, day, reason, by whom), every column of the row,
    ``planned_on`` (the digest of what the planner read: the symbol's rows and corporate actions), and
    ``rows_seen`` (every stored column but the two timestamps, of the broker's rows of the symbol), so a price,
    fee, rate or flag changed after the report asks for the report to be read again.
    """
    stated = {
        "broker": declaration.broker,
        "symbol": declaration.symbol,
        "market": market,
        "declared_quantity": number_text(declaration.quantity),
        "confirmed_on": declaration.confirmed_on.isoformat(),
        "reason": declaration.reason,
        "confirmed_by": declaration.confirmed_by,
    }
    row = {name: _confirmed_text(value) for name, value in adjustment_values(plan).items()}
    text = json.dumps(["declared_holding", planned_on, rows_seen, stated, row], sort_keys=True)
    return sha256(text.encode("utf-8")).hexdigest()[:_CONFIRMATION_LENGTH]


def _position(rows: Sequence[Transaction], actions: list) -> Decimal:
    return sum(
        (
            (1 if row.type == TransactionType.BUY else -1)
            * Decimal(row.quantity)
            * _factor_for_trade(actions, row.trade_date)
            for row in rows
        ),
        _ZERO,
    )


def _bound(rows: Sequence[Transaction], actions: list) -> Decimal:
    """The rounding bound of ``positions.compare_positions`` for rows that all came in at four decimals."""
    counted = (row for row in rows if not row.adjustment_kind)
    return sum((FOUR_DECIMAL_HALF_STEP * _factor_for_trade(actions, row.trade_date) for row in counted), _ZERO)


def _symbol_rows(db: Session, declaration: Declaration) -> list[Transaction]:
    return [
        row
        for row in db.query(Transaction).filter(Transaction.broker == declaration.broker).order_by(Transaction.id)
        if sanitize_symbol(row.symbol).upper() == declaration.symbol
    ]


def _statement_problem(declaration: Declaration) -> str | None:
    if declaration.broker not in _BROKERS:
        return "that is not a ledger broker"
    if not declaration.symbol:
        return "a symbol is needed"
    if declaration.quantity != 0:
        return "only a holding of 0 can be declared"
    if not declaration.reason:
        return "a reason is needed"
    if not declaration.confirmed_by:
        return "who confirmed it is needed"
    return None


def _run(db: Session, declared: Declaration, *, confirm: str | None, today: date) -> DeclaredHoldingReport:
    """Plan, write and measure. ``confirm`` None: a report, rolled back by the caller. Otherwise the checked
    write, left for the caller to commit; every refusal is raised."""
    declaration = declared.normalized()
    report = DeclaredHoldingReport(declaration=declaration)

    def stop(problem: str, **known) -> DeclaredHoldingReport:
        if confirm is not None:
            raise HoldingNotDeclarable(f"{problem}; nothing was written")
        return replace(report, problem=problem, **known)

    problem = _statement_problem(declaration)
    if problem:
        return stop(problem)
    # No allow-list here: the one for file uploads does not make the owner's statement outrank the source's.
    for refusal in upload_guard.refusals(db, [declaration.broker], environ={}):
        return stop(
            f"{refusal.broker} comes in through broker sync (connection {refusal.connection_id}); "
            f"its residues are closed with confirm-residue --connection {refusal.connection_id}"
        )

    every_row = _symbol_rows(db, declaration)
    if not every_row:
        return stop("the ledger has no row of that symbol at that broker")
    keys = {_symbol_market_key(row) for row in every_row}
    if len(keys) > 1:
        return stop("its rows are not all of one market and symbol", ledger_rows=len(every_row))
    [key] = keys
    last_trade_on = max(_resolve_sort_trade_date(row.trade_date).date() for row in every_row)
    known = dict(market=key[1], ledger_rows=len(every_row), last_trade_on=last_trade_on)
    if declaration.confirmed_on < last_trade_on:
        return stop("the confirmation date is earlier than the symbol's last trade at that broker", **known)
    if declaration.confirmed_on > today:
        return stop("the confirmation date is in the future", **known)

    rows = [row for row in every_row if (row.position_side or PositionSide.LONG) == PositionSide.LONG]
    actions = list(_load_corp_actions_by_symbol(db).get(key, []))
    before = _position(rows, actions)
    bound = _bound(rows, actions)
    known.update(ledger_quantity=before, bound=bound)
    if is_equal_position(before, declaration.quantity):
        if confirm is not None:
            raise HoldingNotDeclarable(f"{_NOTHING_TO_ADJUST}; nothing was written")
        return replace(report, nothing_to_adjust=True, **known)
    if abs(before - declaration.quantity) > bound:
        return stop(
            "the ledger differs from the declared quantity by more than rounding explains; "
            "a missing trade is not closed with an adjustment",
            **known,
        )
    try:
        plan = plan_residue_adjustment(rows, actions)
    except ResidueNotPlannable as exc:
        return stop(f"no single adjustment row can close it: {exc}", **known)
    if plan is None:
        return stop("it is less than one storage step in the share units of the anchor's day", **known)
    if not is_equal_position(before + plan.position_change, declaration.quantity):
        # The quantity is rounded in the anchor's shares; a later split multiplies what that leaves.
        return stop("one adjustment row would not bring it to the declared quantity", **known)

    digest = ledger_digest(rows, actions)
    confirmation = confirmation_value(declaration, key[1], plan, digest, rows_seen_digest(every_row))
    if confirm is not None and confirm.strip().lower() != confirmation:
        raise HoldingNotDeclarable(
            "the confirmation value does not match the statement and the row planned now; read the report again"
        )

    events_before = _realized_events(db)
    adjustment = build_adjustment_row(plan)
    db.add(adjustment)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()  # the database's message carries the row's values
        return stop("the database refuses the row (that closing may have an adjustment already)", **known)
    record = BrokerDeclaredHolding(
        broker=declaration.broker,
        symbol=declaration.symbol,
        market=key[1],
        declared_quantity=declaration.quantity,
        confirmed_on=declaration.confirmed_on,
        reason=declaration.reason,
        confirmed_by=declaration.confirmed_by,
        ledger_quantity=before,
        ledger_digest=digest,
        confirmation=confirmation,
        adjustment_transaction_id=adjustment.id,
    )
    db.add(record)
    db.flush()
    try:
        _validate_stored_ledger(db, declaration.broker, key)
    except ResidueNotConfirmable as exc:
        db.rollback()
        return stop(str(exc).removesuffix("; nothing was written"), **known)
    db.expire_all()
    after_rows = [
        row for row in _symbol_rows(db, declaration)
        if (row.position_side or PositionSide.LONG) == PositionSide.LONG
    ]
    after = _position(after_rows, actions)
    if not is_equal_position(after, declaration.quantity):
        db.rollback()
        return stop("the adjustment would not bring the ledger to the declared quantity", **known)
    events_after = _realized_events(db)

    return replace(
        report,
        plan=plan,
        confirmation=confirmation,
        after_quantity=after,
        realized_before=_realized_figures(events_before, declaration.broker),
        realized_after=_realized_figures(events_after, declaration.broker),
        realized_changes=_realized_changes(events_before, events_after),
        adjustment_id=adjustment.id if confirm is not None else None,
        record_id=record.id if confirm is not None else None,
        **known,
    )


def review_declared_holding(
    db: Session, declaration: Declaration, *, today: date | None = None
) -> DeclaredHoldingReport:
    """Read-only: the row ``declare_holding`` would write and what the ledger would then hold. Nothing stays written.

    The call owns the session's transaction: whatever was pending in it is rolled back, before and after.
    """
    db.rollback()
    try:
        return _run(db, declaration, confirm=None, today=today or ledger_today())
    finally:
        db.rollback()


def declare_holding(
    db: Session, declaration: Declaration, *, confirm: str, today: date | None = None
) -> DeclaredHoldingReport:
    """Write the adjustment row the report showed and record the statement: both, or nothing.

    The broker's way-in lock is held exclusively, so no file of that broker is on its way into the ledger and no
    connection of it becomes automatic meanwhile; the ledger tables are locked as for ``confirm-residue``.

    The call owns the session's transaction: whatever was pending in it is rolled back first.
    """
    broker = upload_guard.name(declaration.broker)
    with broker_way_in_lock(db, broker, exclusive=True) as acquired:
        if not acquired:
            raise BrokerBusy(
                f"a file of {broker} is being imported, or {broker} is being switched to broker sync, right now; "
                "nothing was written, try again when it is done"
            )
        db.rollback()  # also expires every row read before the lock was taken
        try:
            lock_ledger_and_read_again(db)
            report = _run(db, declaration, confirm=confirm or "", today=today or ledger_today())
            db.commit()
        except LedgerBusy as exc:
            db.rollback()
            raise HoldingNotDeclarable(f"{exc}; nothing was written") from None
        except BaseException:
            db.rollback()
            raise
        logger.info(
            "declared holding %s recorded for broker %s: rounding adjustment stored as ledger row %s",
            report.record_id, broker, report.adjustment_id,
        )
        return report
