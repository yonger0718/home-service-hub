"""What a connection's fetch runs say about how much history each account has."""

from __future__ import annotations

import json

from sqlalchemy.orm import Session

from app.models.broker_sync import BrokerSyncRun

FULL_WINDOW_DAYS = 730  # the source keeps about 24 months; nothing older can be fetched


def run_requested_account(run: BrokerSyncRun, source_account_id: str) -> bool:
    """Whether a run asked the source for this account at all."""
    try:
        requested = json.loads(run.requested_accounts or "[]")
    except ValueError:
        return False
    return isinstance(requested, list) and source_account_id in requested


def is_full_window(run: BrokerSyncRun) -> bool:
    """Whether a run asked for the whole 24 months."""
    if run.window_start is None or run.window_end is None:
        return False
    return (run.window_end - run.window_start).days >= FULL_WINDOW_DAYS


def account_history_covered(db: Session, connection_id: int, source_account_id: str) -> bool:
    """Whether the staged history of one account is complete as far as the runs can tell.

    True only when a complete fetch of the whole 24 months asked for the account AND every
    complete fetch since then asked for it too. An account that was never part of a full fetch
    (it was enabled later) is not covered; neither is one that was left out of a complete fetch
    after its full one (it was disabled for a while): the days it was not asked for are a hole
    that a recent-window fetch does not fill.
    """
    runs = (
        db.query(BrokerSyncRun)
        .filter(
            BrokerSyncRun.connection_id == connection_id,
            BrokerSyncRun.kind == "transactions",
            BrokerSyncRun.result == "ok",
            BrokerSyncRun.complete_fetch.is_(True),
        )
        .order_by(BrokerSyncRun.id.desc())
        .all()
    )
    for run in runs:
        if not run_requested_account(run, source_account_id):
            return False
        if is_full_window(run):
            return True
    return False


def accounts_without_full_history(
    db: Session, connection_id: int, source_account_ids: list[str]
) -> list[str]:
    return [
        account_id
        for account_id in source_account_ids
        if not account_history_covered(db, connection_id, account_id)
    ]
