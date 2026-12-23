"""Report a connection's rounding residues, write the one adjustment row the owner confirmed, or remove it.

Nothing is written without a report first: the write takes the confirmation value the report printed for
exactly one symbol, and only on a production connection.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from hashlib import sha256
from typing import Sequence

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.broker_sync import BrokerConnection
from app.models.corporate_action import CorporateAction
from app.models.portfolio import PositionSide, Transaction
from app.services.portfolio_service import (
    _load_adjusted_transactions,
    _load_corp_actions_by_symbol,
    _resolve_sort_trade_date,
    _symbol_market_key,
    _validate_symbol_ledger,
    sanitize_symbol,
)

from .connections import BrokerSyncError, ConnectionBusy
from .locks import LedgerBusy, connection_sync_lock, lock_ledger_for_write
from .positions import PositionLine, PositionReport, compare_positions, is_equal_position
from .residue import (
    ResidueNotPlannable,
    ResiduePlan,
    adjustment_values,
    build_adjustment_row,
    ledger_digest,
    number_text,
    plan_residue_adjustment,
)
from .tolerances import QUANTITY_EQUAL

logger = logging.getLogger(__name__)

_CONFIRMATION_LENGTH = 12


class ResidueNotConfirmable(BrokerSyncError):
    """Raised when a rounding residue cannot be closed with an adjustment row; nothing was written."""


class AdjustmentNotRemovable(BrokerSyncError):
    """Raised when an adjustment row cannot be removed; nothing was deleted."""


@dataclass(frozen=True)
class ResidueProposal:
    line: PositionLine
    plan: ResiduePlan | None    # None: no single adjustment row can close it
    problem: str | None         # why there is no plan
    ledger_digest: str          # of the stored rows and corporate actions the plan was made from

    @property
    def confirmation(self) -> str | None:
        return confirmation_value(self.plan, self.ledger_digest) if self.plan is not None else None


@dataclass(frozen=True)
class ResidueReport:
    positions: PositionReport
    residues: tuple[ResidueProposal, ...]   # one per open residue line of positions
    write_problem: str | None               # why this connection may not write to the ledger


def _confirmed_text(value: object) -> str | None:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return _resolve_sort_trade_date(value).isoformat()
    if isinstance(value, Decimal):
        return number_text(value)
    return value if value is None else str(value)


def confirmation_value(plan: ResiduePlan, planned_on: str) -> str:
    """What the owner repeats to have exactly this row written, on exactly the ledger it was planned on.

    It covers every column of the row, also those copied from the anchor (name, currency, exchange rate), and
    ``planned_on``, the digest of the symbol's rows and corporate actions.
    """
    row = {name: _confirmed_text(value) for name, value in adjustment_values(plan).items()}
    text = json.dumps([planned_on, row], sort_keys=True)
    return sha256(text.encode("utf-8")).hexdigest()[:_CONFIRMATION_LENGTH]


def propose_adjustments(
    db: Session, connection: BrokerConnection, positions: PositionReport
) -> tuple[ResidueProposal, ...]:
    """For each open residue of ``positions``: the one adjustment row that closes it, or why there is none."""
    lines = positions.open_residues()
    if not lines:
        return ()

    rows_by_symbol: dict[str, list[Transaction]] = {}
    for row in db.query(Transaction).filter(
        Transaction.broker == connection.broker,
        Transaction.position_side == PositionSide.LONG,
    ):
        rows_by_symbol.setdefault(sanitize_symbol(row.symbol).upper(), []).append(row)
    actions_by_key = _load_corp_actions_by_symbol(db)

    proposals = []
    for line in lines:
        rows = rows_by_symbol[line.symbol]
        keys = {_symbol_market_key(row) for row in rows}
        actions = [action for key in keys for action in actions_by_key.get(key, [])]
        plan = problem = None
        if len(keys) > 1:
            problem = "its rows are not all of one market and symbol"
        else:
            try:
                plan = plan_residue_adjustment(rows, actions)
                if plan is None:
                    problem = "it is less than one storage step in the share units of the anchor's day"
                elif not is_equal_position(line.ledger_quantity + plan.position_change, line.source_quantity):
                    # The quantity is rounded in the anchor's shares; a later split multiplies what that leaves.
                    plan, problem = None, "one adjustment row would not bring it to zero"
            except ResidueNotPlannable as exc:
                problem = str(exc)
        proposals.append(
            ResidueProposal(line=line, plan=plan, problem=problem, ledger_digest=ledger_digest(rows, actions))
        )
    return tuple(proposals)


def lock_ledger_and_read_again(db: Session) -> None:
    """Lock the ledger tables for this transaction; what the session loaded from them before is read again.

    Everything read after this call is one state of the ledger: no trade and no corporate action can be
    committed in between. Raises ``LedgerBusy`` when the lock cannot be had.
    """
    lock_ledger_for_write(db)
    for loaded in list(db.identity_map.values()):
        if isinstance(loaded, (Transaction, CorporateAction)) and not db.is_modified(loaded):
            db.expire(loaded)


def _write_problem(connection: BrokerConnection) -> str | None:
    if connection.environment != "production":
        return f"only a production connection may write to the ledger (environment={connection.environment})"
    if connection.status != "active":
        return f"connection is not active (status={connection.status})"
    return None


def review_residues(db: Session, connection: BrokerConnection) -> ResidueReport:
    """Read-only: every open residue with the row that would close it."""
    positions = compare_positions(db, connection)
    return ResidueReport(
        positions=positions,
        residues=propose_adjustments(db, connection, positions),
        write_problem=_write_problem(connection),
    )


def _validate_stored_ledger(db: Session, broker: str, key: tuple[str, str]) -> None:
    """Walk one broker's stored rows of one (symbol, market), both sides, through the ledger guard.

    Unlike in ``_validate_transaction_ledger`` the brokers are not pooled: another one's shares must not hide an
    oversell here, nor its oversold rows keep a valid adjustment out. Quantities are split-adjusted, also unlike
    there: a position sold after a split would otherwise look oversold. What an odd ratio leaves below zero, under
    one storage step, is tolerated.
    """
    entries = [
        {
            "sort_trade_date": _resolve_sort_trade_date(row.trade_date),
            "sort_id": row.id,
            "type": row.type,
            "position_side": row.position_side or PositionSide.LONG,
            "quantity": row.quantity,
        }
        for row in _load_adjusted_transactions(db)
        if row.broker == broker and _symbol_market_key(row) == key
    ]
    try:
        _validate_symbol_ledger(key[0], entries, long_tolerance=QUANTITY_EQUAL)
    except ValueError:
        # The guard's message carries the symbol and quantities.
        raise ResidueNotConfirmable(
            "this broker's ledger of that symbol would still sell or cover more than is open; "
            "nothing was written"
        ) from None


def write_adjustment_with_rows(
    db: Session,
    connection: BrokerConnection,
    *,
    symbol: str,
    rows: Sequence[Transaction] = (),
    confirm: str | None,
) -> Transaction:
    """Flush ``rows`` and the adjustment row their symbol then needs; the caller holds the lock and commits.

    The ledger table is locked against other writers first and stays so until the caller commits or rolls back.
    Ledger rows and corporate actions the session loaded before are read again under that lock.

    ``rows`` are unsaved LONG ledger rows of the connection's broker and of ``symbol``, with the source's own
    quantities. They are flushed first and the adjustment is planned from the stored rows, theirs included, so
    the plan has the anchor's id. ``confirm`` is the owner's confirmation value; None only when the caller
    obtained the owner's confirmation in another way (the value depends on an id ``rows`` do not have yet).

    On any failure the session's whole transaction is rolled back, so no part of it can be committed later.
    """
    try:
        lock_ledger_and_read_again(db)
        problem = _write_problem(connection)
        if problem:
            raise ResidueNotConfirmable(problem)
        wanted = symbol.strip().upper()
        for row in rows:
            if (
                row.id is not None
                or row.broker != connection.broker
                or sanitize_symbol(row.symbol).upper() != wanted
                or (row.position_side or PositionSide.LONG) != PositionSide.LONG
            ):
                raise ValueError("rows must be new long rows of the connection's broker and of that symbol")
        db.add_all(rows)
        db.flush()
        for row in rows:
            db.refresh(row)  # plan from what the columns hold
        exact_ids = frozenset(row.id for row in rows)

        positions = compare_positions(db, connection, exact_ids=exact_ids)
        if positions.problem:
            raise ResidueNotConfirmable(positions.problem)
        if positions.uncomparable:
            # "The source holds none" is what makes a left-over a residue, and one of these may be this symbol.
            raise ResidueNotConfirmable(
                f"{positions.uncomparable} source holding(s) could not be read; "
                "the source may still hold that symbol, so nothing is written"
            )
        if positions.type_unknown:
            raise ResidueNotConfirmable(
                f"{positions.type_unknown} source holding(s) have no security type yet; "
                "run sync first, nothing is written"
            )
        proposal = next(
            (p for p in propose_adjustments(db, connection, positions) if p.line.symbol == wanted), None
        )
        if proposal is None:
            raise ResidueNotConfirmable("that symbol has no open rounding residue")
        if proposal.plan is None:
            raise ResidueNotConfirmable(f"no single adjustment row can close that residue: {proposal.problem}")
        if confirm is not None and confirm.strip().lower() != proposal.confirmation:
            raise ResidueNotConfirmable(
                "the confirmation value does not match the row planned now; read the report again"
            )

        adjustment = build_adjustment_row(proposal.plan)
        db.add(adjustment)
        db.flush()
        _validate_stored_ledger(db, connection.broker, _symbol_market_key(adjustment))
        after = compare_positions(db, connection, exact_ids=exact_ids)
        if any(line.symbol == wanted and line.kind != "equal" for line in after.lines):
            raise ResidueNotConfirmable("the adjustment would not close the residue; nothing was written")
        return adjustment
    except LedgerBusy as exc:
        db.rollback()
        raise ResidueNotConfirmable(f"{exc}; nothing was written") from None
    except IntegrityError:
        db.rollback()
        # The database's message carries the row's values.
        raise ResidueNotConfirmable(
            "the database refused the row (that closing may have an adjustment already); nothing was written"
        ) from None
    except BaseException:
        db.rollback()
        raise


def confirm_residue(
    db: Session,
    connection: BrokerConnection,
    *,
    symbol: str,
    confirm: str,
    now: datetime | None = None,
) -> Transaction:
    """Write the adjustment row the report showed for ``symbol``; returns the stored row.

    The call owns the session's transaction: whatever was pending in it is rolled back first. ``now`` is
    stored as the row's creation time; left out, the database sets it.
    """
    with connection_sync_lock(db, connection.id) as acquired:
        if not acquired:
            raise ConnectionBusy(
                f"a sync of connection {connection.id} is running; "
                "confirm the residue when it has finished"
            )
        db.rollback()  # also expires every row read before the lock was taken
        db.refresh(connection)
        row = write_adjustment_with_rows(db, connection, symbol=symbol, confirm=confirm or "")
        if now is not None:
            row.created_at = now
        try:
            db.commit()
        except BaseException:
            db.rollback()
            raise
        logger.info("connection %s: rounding adjustment stored as ledger row %s", connection.id, row.id)
        return row


def removal_value(row: Transaction) -> str:
    """What the owner repeats to have exactly this adjustment row deleted."""
    values = ("remove", row.id, row.import_fingerprint, row.type, row.quantity, row.trade_date)
    text = json.dumps([_confirmed_text(value) for value in values])
    return sha256(text.encode("utf-8")).hexdigest()[:_CONFIRMATION_LENGTH]


def review_removal(db: Session, connection: BrokerConnection, *, row_id: int) -> Transaction:
    """Read-only: the adjustment row ``remove_adjustment`` would delete, or why it would not."""
    problem = _write_problem(connection)
    if problem:
        raise AdjustmentNotRemovable(problem)
    row = db.get(Transaction, row_id)
    if row is None or row.adjustment_kind is None or row.broker != connection.broker:
        raise AdjustmentNotRemovable("that is not the id of an adjustment row of this connection's broker")
    return row


def remove_adjustment(db: Session, connection: BrokerConnection, *, row_id: int, confirm: str) -> bool:
    """Delete the one adjustment row the report showed. Returns whether the history went back to ``partial``.

    The ledger is not validated afterwards: it returns to what it was before the adjustment, so the residue is
    open again, and a sell the adjustment covered is oversold again. A history that was confirmed ``complete``
    rested on that residue being closed: in the same transaction it becomes ``partial`` again, and only the
    owner confirms it again. Nothing else of the connection changes.

    The call owns the session's transaction: whatever was pending in it is rolled back first.
    """
    with connection_sync_lock(db, connection.id) as acquired:
        if not acquired:
            raise ConnectionBusy(
                f"a sync of connection {connection.id} is running; "
                "remove the adjustment when it has finished"
            )
        db.rollback()  # also expires every row read before the lock was taken
        try:
            db.refresh(connection)
            lock_ledger_for_write(db)
            row = review_removal(db, connection, row_id=row_id)
            if (confirm or "").strip().lower() != removal_value(row):
                raise AdjustmentNotRemovable(
                    "the confirmation value does not match that row; read the report again"
                )
            db.delete(row)
            reopened = connection.history_status == "complete"
            if reopened:
                connection.history_status = "partial"
            db.commit()
        except LedgerBusy as exc:
            db.rollback()
            raise AdjustmentNotRemovable(f"{exc}; nothing was deleted") from None
        except BaseException:
            db.rollback()
            raise
        logger.info(
            "connection %s: rounding adjustment, ledger row %s, removed%s",
            connection.id, row_id, "; history is partial again" if reopened else "",
        )
        return reopened
