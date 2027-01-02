"""Advisory locks for card feed syncing and per-card ledger claim serialisation."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from sqlalchemy.orm import Session

# First key of the two-key advisory lock ("feed"); the second key is the connection id.
_PG_LOCK_NAMESPACE = 0x66656564
# First key of the per-card claim advisory lock ("fecl"); the second key is the ledger account id.
_PG_CARD_CLAIM_LOCK_NAMESPACE = 0x6665636C


def acquire_card_claim_lock(db: Session, ledger_account_id: int) -> None:
    """Take a transaction-level advisory lock keyed on ``ledger_account_id``.

    Serialises claim reads and writes (automatic matching and manual ``link``) across every connection mapped
    to the same ledger card account, preventing cross-connection double claims of the same entry or of two
    members of one split group. Held on ``db``'s current transaction and released automatically on ``commit()``
    or ``rollback()``.

    Fixed lock order (deadlock-free):
    1. ``connection_sync_lock(db, connection_id)`` (non-blocking ``pg_try_advisory_lock``)
    2. Target ``feed_transaction`` row lock (``FOR UPDATE NOWAIT`` in manual ``link``, non-blocking)
    3. ``acquire_card_claim_lock(db, ledger_account_id)`` in ascending ``ledger_account_id`` order.
    """
    db.execute(
        sa.text("SELECT pg_advisory_xact_lock(:k1, :k2)"),
        {"k1": _PG_CARD_CLAIM_LOCK_NAMESPACE, "k2": int(ledger_account_id)},
    )


def _discard(conn) -> None:  # noqa: ANN001 - a SQLAlchemy Connection
    """Drop a database connection for good, so it can never go back to the pool holding a lock."""
    try:
        conn.invalidate()
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001 - nothing more can be done with it
            pass


@contextmanager
def connection_sync_lock(db: Session, connection_id: int) -> Iterator[bool]:
    """Take the per-connection lock without waiting; yields whether it was taken.

    A session-level advisory lock on a database connection of its own, held until the block ends. Commits and
    rollbacks on the working session do not touch it; if the process dies the server releases it. Whenever it is
    not certain that the lock was released (the unlock failed, or the answer to the lock request never arrived)
    the database connection is thrown away, never returned to the pool.
    """
    bind = db.get_bind()
    engine = bind.engine if hasattr(bind, "engine") else bind
    keys = {"k1": _PG_LOCK_NAMESPACE, "k2": connection_id}
    conn = engine.connect()
    try:
        acquired = bool(conn.execute(sa.text("SELECT pg_try_advisory_lock(:k1, :k2)"), keys).scalar())
        conn.commit()
    except BaseException:
        # The server may have granted the lock although the answer was lost.
        _discard(conn)
        raise
    if not acquired:
        conn.close()
        yield False
        return
    try:
        yield True
    finally:
        try:
            conn.execute(sa.text("SELECT pg_advisory_unlock(:k1, :k2)"), keys)
            conn.commit()
            conn.close()
        except Exception:  # noqa: BLE001 - whatever went wrong, the lock must not outlive the block
            _discard(conn)
