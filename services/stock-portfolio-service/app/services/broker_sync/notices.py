"""What the daily job says about its own run, for the alert rules that read the service log.

Two kinds of line, each ``event key=value ...`` in the message text (the log format does not print ``extra``):

- ``broker_sync.sync_failed``: one per automatic connection whose sync did not end with a complete
  transactions fetch and a holdings fetch;
- ``broker_sync.rows_waiting``: one per automatic connection that has rows nobody has dealt with, every day
  while there are any.

The lines carry a connection id, the ledger broker name, a state, an error code and row counts. Never a
symbol, a quantity, an amount, an account id or anything from a token. Nothing here writes, and nothing here
imports the posting module: the daily job stages rows and reports, it does not post.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import Session

from ...models.broker_sync import BrokerConnection, BrokerSourceTransaction
from .sync import SyncResult

# The kinds the ledger takes (the same tuple as ``posting.POSTABLE_KINDS``; a test keeps the two equal).
POSTABLE_KINDS = ("buy", "sell", "deposit")

_UNSAFE = re.compile(r"[^A-Za-z0-9_.:-]")


def _token(value: object) -> str:
    """A value as one log token: no spaces, no quotes, at most 64 characters; ``-`` when there is none."""
    text = _UNSAFE.sub("_", str(value or "").strip())[:64]
    return text or "-"


def _failure(result: SyncResult) -> tuple[str, str | None] | None:
    """(state, error code) when the connection's sync did not do its whole job, else None."""
    if result.result == "already_running":
        return None  # another sync of this connection held the lock: that one reports for itself
    if result.result != "ok":
        return result.result, result.error_code or result.reason
    if not result.complete_fetch:
        return "incomplete", result.error_code
    if result.holdings_result != "ok":
        return f"holdings_{result.holdings_result or 'missing'}", result.holdings_error_code
    return None


def whole_count(results: Iterable[SyncResult]) -> int:
    """Connections whose sync did its whole job (the complement of a failure line, bar ``already_running``)."""
    return sum(1 for result in results if result.result == "ok" and _failure(result) is None)


def failure_lines(db: Session, results: Iterable[SyncResult]) -> list[str]:
    failed = [(result, _failure(result)) for result in results]
    failed = [(result, failure) for result, failure in failed if failure is not None]
    if not failed:
        return []
    brokers = dict(
        db.query(BrokerConnection.id, BrokerConnection.broker)
        .filter(BrokerConnection.id.in_([result.connection_id for result, _ in failed]))
        .all()
    )
    return [
        "broker_sync.sync_failed connection_id=%s broker=%s state=%s error_code=%s"
        % (result.connection_id, _token(brokers.get(result.connection_id)), _token(state), _token(code))
        for result, (state, code) in failed
    ]


def waiting_lines(db: Session, results: Iterable[SyncResult], *, environment: str) -> list[str]:
    """One line per automatic connection of ``environment`` with a count above zero.

    ``waiting``: staged trades and deposits (what a posting report would offer or question);
    ``other``: staged rows of other kinds, and rows a posting left in ``review``;
    ``error``: rows staging could not read; ``posted_changed``: posted rows the source changed afterwards;
    ``new``: rows this run saw for the first time.
    """
    row = BrokerSourceTransaction
    postable = row.kind.in_(POSTABLE_KINDS)

    def count(condition):
        return func.coalesce(func.sum(case((condition, 1), else_=0)), 0)

    counted = (
        db.query(
            BrokerConnection.id,
            BrokerConnection.broker,
            count(and_(row.state == "staged", postable)),
            count(or_(and_(row.state == "staged", ~postable), row.state == "review")),
            count(row.state == "error"),
            count(and_(row.state == "posted", row.reason.isnot(None))),
        )
        .outerjoin(row, row.connection_id == BrokerConnection.id)
        .filter(BrokerConnection.automatic.is_(True), BrokerConnection.environment == environment)
        .group_by(BrokerConnection.id, BrokerConnection.broker)
        .order_by(BrokerConnection.id)
        .all()
    )
    new = {result.connection_id: int(result.rows_new or 0) for result in results}
    lines = []
    for connection_id, broker, waiting, other, error, posted_changed in counted:
        figures = (int(waiting), int(other), int(error), int(posted_changed), new.get(connection_id, 0))
        if any(figures):
            lines.append(
                "broker_sync.rows_waiting connection_id=%s broker=%s waiting=%s other=%s error=%s "
                "posted_changed=%s new=%s" % (connection_id, _token(broker), *figures)
            )
    return lines
