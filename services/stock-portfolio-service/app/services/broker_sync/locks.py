"""One piece of work per broker connection at a time."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from sqlalchemy.orm import Session

# First key of the two-key advisory lock; the second key is the connection id.
_PG_LOCK_NAMESPACE = 0x32726B73

_LOCAL_LOCKS_GUARD = threading.Lock()
_LOCAL_LOCKS: dict[int, threading.Lock] = {}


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

    PostgreSQL: a session-level advisory lock on a database connection of its own, held until
    the block ends. Commits on the working session and that session going back to the pool do
    not touch it; if the process dies the server releases it. Whenever it is not certain that
    the lock was released (the unlock failed, or the answer to the lock request never arrived)
    the database connection is thrown away, never returned to the pool.

    Other databases (tests): a lock inside this process only.
    """
    bind = db.get_bind()
    engine = bind.engine if hasattr(bind, "engine") else bind
    dialect_name = getattr(getattr(engine, "dialect", None), "name", None)

    if dialect_name != "postgresql":
        with _LOCAL_LOCKS_GUARD:
            lock = _LOCAL_LOCKS.setdefault(connection_id, threading.Lock())
        if not lock.acquire(blocking=False):
            yield False
            return
        try:
            yield True
        finally:
            lock.release()
        return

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
