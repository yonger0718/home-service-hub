"""Review and confirm a broker connection's staged history."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.broker_sync import (
    BrokerConnection,
    BrokerConnectionAccount,
    BrokerResidueAcknowledgement,
    BrokerSourceTransaction,
    BrokerSyncRun,
)
from app.models.portfolio import PositionSide, Transaction
from app.services.portfolio_service import (
    _load_corp_actions_by_symbol,
    _symbol_market_key,
    sanitize_symbol,
)

from .connections import BrokerSyncError, ConnectionBusy
from .history import accounts_without_full_history, is_full_window
from .locks import connection_sync_lock
from .positions import PositionLine, PositionReport, compare_positions
from .residue import ResidueNotPlannable, plan_residue_adjustment

_ACKNOWLEDGED_STEP = Decimal("0.00000001")  # broker_residue_acknowledgement.ledger_quantity is Numeric(24, 8)


class HistoryNotConfirmable(BrokerSyncError):
    """Raised when a connection's history cannot be confirmed complete."""


class ResidueNotAcknowledgeable(HistoryNotConfirmable):
    """Raised when a rounding residue cannot be acknowledged as it is."""


@dataclass(frozen=True)
class ResidueReview:
    line: PositionLine
    plannable: bool                     # one adjustment row can close it
    acknowledged_at: datetime | None    # of the acknowledgement that covers the line's current quantity
    acknowledged_reason: str | None

    @property
    def blocks(self) -> bool:
        return self.plannable or self.acknowledged_at is None


@dataclass(frozen=True)
class HistoryReview:
    connection_id: int
    history_status: str                 # after the call
    confirmed: bool                     # this call set it to complete
    basis_run_id: int | None            # newest ok complete transactions run with a full 24-month window
    earliest_trade_date: date | None
    total_transactions: int | None
    recent_runs: tuple                  # newest five transactions runs: (id, window_start, window_end, rows_seen, earliest_date_seen, result, complete_fetch)
    uncovered_accounts: tuple           # (row id, mask, name) of enabled accounts with no complete 24-month fetch
    staged_by_state: dict[str, int]     # counts of staged transactions by state
    positions: PositionReport
    residues: tuple[ResidueReview, ...]  # one per open residue line of positions
    blockers: tuple[str, ...]           # why it cannot be confirmed; empty when it can


def _acknowledged_quantity(line: PositionLine) -> Decimal:
    """The line's ledger quantity as the acknowledgement table stores it (a split can leave more decimals)."""
    return line.ledger_quantity.quantize(_ACKNOWLEDGED_STEP)


def _review_residues(
    db: Session, connection: BrokerConnection, positions: PositionReport
) -> tuple[ResidueReview, ...]:
    """Whether each open residue can be closed by one adjustment row, and what acknowledgement covers it."""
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

    acknowledgements = {
        (row.symbol, row.ledger_quantity): row  # the newest one wins
        for row in db.query(BrokerResidueAcknowledgement)
        .filter(BrokerResidueAcknowledgement.connection_id == connection.id)
        .order_by(BrokerResidueAcknowledgement.id)
    }

    reviews = []
    for line in lines:
        rows = rows_by_symbol[line.symbol]
        keys = {_symbol_market_key(row) for row in rows}
        plannable = len(keys) == 1
        if plannable:
            try:
                plan_residue_adjustment(rows, actions_by_key.get(keys.pop(), []))
            except ResidueNotPlannable:
                plannable = False
        found = None if plannable else acknowledgements.get((line.symbol, _acknowledged_quantity(line)))
        reviews.append(
            ResidueReview(
                line=line,
                plannable=plannable,
                acknowledged_at=found.created_at if found is not None else None,
                acknowledged_reason=found.reason if found is not None else None,
            )
        )
    return tuple(reviews)


def review_history(db: Session, connection: BrokerConnection) -> HistoryReview:
    """Build a read-only review of whether a connection's history can be confirmed complete."""
    complete_tx_runs = (
        db.query(BrokerSyncRun)
        .filter(
            BrokerSyncRun.connection_id == connection.id,
            BrokerSyncRun.kind == "transactions",
            BrokerSyncRun.result == "ok",
            BrokerSyncRun.complete_fetch.is_(True),
        )
        .order_by(BrokerSyncRun.id.desc())
        .all()
    )
    basis_run = next((run for run in complete_tx_runs if is_full_window(run)), None)
    basis_run_id = basis_run.id if basis_run is not None else None

    recent_rows = (
        db.query(BrokerSyncRun)
        .filter(
            BrokerSyncRun.connection_id == connection.id,
            BrokerSyncRun.kind == "transactions",
        )
        .order_by(BrokerSyncRun.id.desc())
        .limit(5)
        .all()
    )
    recent_runs = tuple(
        (
            r.id,
            r.window_start,
            r.window_end,
            r.rows_seen,
            r.earliest_date_seen,
            r.result,
            r.complete_fetch,
        )
        for r in recent_rows
    )

    enabled_accounts = (
        db.query(BrokerConnectionAccount)
        .filter(
            BrokerConnectionAccount.connection_id == connection.id,
            BrokerConnectionAccount.enabled.is_(True),
        )
        .order_by(BrokerConnectionAccount.id.asc())
        .all()
    )
    uncovered_ids = set(
        accounts_without_full_history(
            db,
            connection.id,
            [acc.source_account_id for acc in enabled_accounts],
        )
    )
    uncovered_accounts = tuple(
        (acc.id, acc.mask or "-", acc.name or "-")
        for acc in enabled_accounts
        if acc.source_account_id in uncovered_ids
    )

    state_rows = (
        db.query(BrokerSourceTransaction.state, func.count(BrokerSourceTransaction.id))
        .filter(BrokerSourceTransaction.connection_id == connection.id)
        .group_by(BrokerSourceTransaction.state)
        .all()
    )
    staged_by_state = {str(state): int(count) for state, count in state_rows}

    positions = compare_positions(db, connection)

    blockers: list[str] = []
    if connection.status != "active":
        blockers.append(f"connection is not active (status={connection.status})")
    if not enabled_accounts:
        blockers.append("no account is enabled")
    if uncovered_accounts:
        row_ids = ", ".join(str(row_id) for row_id, _, _ in uncovered_accounts)
        blockers.append(f"accounts with no complete 24-month fetch: {row_ids}; run sync first")
    if basis_run_id is None:
        blockers.append("no complete 24-month fetch yet")
    if positions.problem:
        blockers.append(positions.problem)
    residues = _review_residues(db, connection, positions)
    to_adjust = sum(1 for residue in residues if residue.plannable)
    if to_adjust:
        blockers.append(
            f"open rounding residue for {to_adjust} symbol(s); it has to be closed with an adjustment"
        )
    to_acknowledge = sum(1 for residue in residues if residue.blocks and not residue.plannable)
    if to_acknowledge:
        blockers.append(
            f"open rounding residue for {to_acknowledge} symbol(s) that one adjustment row cannot close; "
            "each symbol has to be acknowledged on its own"
        )

    earliest_trade_date = (
        connection.earliest_trade_date
        if connection.earliest_trade_date is not None
        else (basis_run.earliest_date_seen if basis_run is not None else None)
    )
    total_transactions = (
        connection.total_transactions
        if connection.total_transactions is not None
        else (basis_run.rows_seen if basis_run is not None else None)
    )

    return HistoryReview(
        connection_id=connection.id,
        history_status=connection.history_status,
        confirmed=False,
        basis_run_id=basis_run_id,
        earliest_trade_date=earliest_trade_date,
        total_transactions=total_transactions,
        recent_runs=recent_runs,
        uncovered_accounts=uncovered_accounts,
        staged_by_state=staged_by_state,
        positions=positions,
        residues=residues,
        blockers=tuple(blockers),
    )


def confirm_history(
    db: Session,
    connection: BrokerConnection,
    *,
    confirm_run_id: int,
    now: datetime | None = None,
) -> HistoryReview:
    """Confirm a connection's history as complete against the latest full 24-month run."""
    with connection_sync_lock(db, connection.id) as acquired:
        if not acquired:
            raise ConnectionBusy(
                f"a sync of connection {connection.id} is running; "
                "confirm history when it has finished"
            )
        db.refresh(connection)
        review = review_history(db, connection)
        if connection.history_status == "complete":
            return review
        if review.basis_run_id is not None and confirm_run_id != review.basis_run_id:
            raise HistoryNotConfirmable(
                f"the latest complete 24-month fetch is run {review.basis_run_id}, "
                f"not {confirm_run_id}; read the report again"
            )
        if review.blockers:
            raise HistoryNotConfirmable("; ".join(review.blockers))

        connection.history_status = "complete"
        connection.history_confirmed_at = now if now is not None else datetime.now(timezone.utc)
        db.commit()
        return replace(
            review,
            history_status=connection.history_status,
            confirmed=True,
        )


def acknowledge_residue(
    db: Session,
    connection: BrokerConnection,
    *,
    symbol: str,
    reason: str,
    now: datetime | None = None,
) -> ResidueReview:
    """Record that the owner leaves one symbol's residue open because no single adjustment row can close it.

    Adds one acknowledgement row; the ledger and the connection stay as they are.
    """
    reason = reason.strip()
    if not reason:
        raise ResidueNotAcknowledgeable("a reason is required")
    with connection_sync_lock(db, connection.id) as acquired:
        if not acquired:
            raise ConnectionBusy(
                f"a sync of connection {connection.id} is running; "
                "acknowledge the residue when it has finished"
            )
        db.refresh(connection)
        positions = compare_positions(db, connection)
        if positions.problem:
            raise ResidueNotAcknowledgeable(positions.problem)
        wanted = symbol.strip().upper()
        residue = next(
            (r for r in _review_residues(db, connection, positions) if r.line.symbol == wanted), None
        )
        if residue is None:
            raise ResidueNotAcknowledgeable("that symbol has no open rounding residue")
        if residue.plannable:
            raise ResidueNotAcknowledgeable(
                "one adjustment row can close that residue; it cannot be acknowledged"
            )
        if residue.acknowledged_at is not None:
            raise ResidueNotAcknowledgeable("that residue is already acknowledged at its current quantity")

        acknowledged_at = now if now is not None else datetime.now(timezone.utc)
        db.add(
            BrokerResidueAcknowledgement(
                connection_id=connection.id,
                symbol=residue.line.symbol,
                ledger_quantity=_acknowledged_quantity(residue.line),
                holdings_run_id=positions.holdings_run_id,
                reason=reason,
                created_at=acknowledged_at,
            )
        )
        db.commit()
        return replace(residue, acknowledged_at=acknowledged_at, acknowledged_reason=reason)
