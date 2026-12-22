"""Review and confirm a broker connection's staged history."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timezone

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.broker_sync import (
    BrokerConnection,
    BrokerConnectionAccount,
    BrokerSourceTransaction,
    BrokerSyncRun,
)

from .connections import BrokerSyncError, ConnectionBusy
from .history import accounts_without_full_history, is_full_window
from .locks import connection_sync_lock
from .positions import PositionReport, compare_positions


class HistoryNotConfirmable(BrokerSyncError):
    """Raised when a connection's history cannot be confirmed complete."""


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
    blockers: tuple[str, ...]           # why it cannot be confirmed; empty when it can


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
    open_residues = positions.open_residues()
    if open_residues:
        blockers.append(
            f"open rounding residue for {len(open_residues)} symbol(s); it has to be confirmed first"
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
