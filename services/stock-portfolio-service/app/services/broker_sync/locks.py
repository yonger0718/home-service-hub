"""One piece of work per broker connection at a time, a short lock on the ledger table for one write, and one way
into the ledger per broker."""

from __future__ import annotations

import threading
import zlib
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

# First key of the two-key advisory lock; the second key is the connection id.
_PG_LOCK_NAMESPACE = 0x32726B73

# First key of the per-broker lock; the second key is a checksum of the ledger broker name.
_PG_BROKER_NAMESPACE = 0x32726B62

_LEDGER_LOCK_TIMEOUT = "5s"
_PG_BUSY = {"55P03", "40P01"}  # lock_not_available, deadlock_detected

_LOCAL_LOCKS_GUARD = threading.Lock()
_LOCAL_LOCKS: dict[int, threading.Lock] = {}
# Per broker, inside this process (tests): the number of shared holders, or -1 while held exclusively.
_LOCAL_WAY_IN: dict[str, int] = {}


class LedgerBusy(RuntimeError):
    """Something else is writing to the ledger table; the caller has to roll its transaction back."""


def lock_ledger_for_write(db: Session, *, cash_flows: bool = False) -> None:
    """Keep every other writer out of ``transactions`` and ``corporate_actions`` until this session's transaction ends.

    Both tables are what an adjustment is planned from: a trade or a split committed in between would change it.
    ``cash_flows`` adds ``broker_cash_flows``, for a write that books cash too.

    PostgreSQL: SHARE ROW EXCLUSIVE lets readers through and waits for writers, five seconds at most. Under READ
    COMMITTED every statement after it sees what those writers committed. Objects the session loaded before keep
    their old values until they are expired.

    Other databases (tests): nothing.
    """
    if db.get_bind().dialect.name != "postgresql":
        return
    try:
        db.execute(sa.text(f"SET LOCAL lock_timeout = '{_LEDGER_LOCK_TIMEOUT}'"))
        tables = "transactions, corporate_actions" + (", broker_cash_flows" if cash_flows else "")
        db.execute(sa.text(f"LOCK TABLE {tables} IN SHARE ROW EXCLUSIVE MODE"))
    except DBAPIError as exc:
        code = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
        if code not in _PG_BUSY:
            raise
        raise LedgerBusy("the ledger is being written by something else") from None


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


def _broker_key(broker: str) -> int:
    """The broker name as a signed 32-bit key."""
    value = zlib.crc32(broker.strip().upper().encode())
    return value - (1 << 32) if value >= (1 << 31) else value


@contextmanager
def broker_way_in_lock(db: Session, broker: str, *, exclusive: bool) -> Iterator[bool]:
    """The lock that keeps a file import and the switch to broker sync apart; yields whether it was taken.

    A file import holds it shared from before its check until its last commit (several imports of one broker may
    run side by side). Making a connection the broker's automatic source needs it exclusively, so that switch
    cannot happen while a file of that broker is on its way into the ledger, and no file passes the check while
    the switch is being made. Never waits.

    PostgreSQL: a session-level advisory lock on a database connection of its own, with the same care as
    ``connection_sync_lock``. Other databases (tests): a counter inside this process.
    """
    name = broker.strip().upper()
    bind = db.get_bind()
    engine = bind.engine if hasattr(bind, "engine") else bind
    dialect_name = getattr(getattr(engine, "dialect", None), "name", None)

    if dialect_name != "postgresql":
        with _LOCAL_LOCKS_GUARD:
            held = _LOCAL_WAY_IN.get(name, 0)
            acquired = held == 0 if exclusive else held >= 0
            if acquired:
                _LOCAL_WAY_IN[name] = -1 if exclusive else held + 1
        if not acquired:
            yield False
            return
        try:
            yield True
        finally:
            with _LOCAL_LOCKS_GUARD:
                left = 0 if exclusive else _LOCAL_WAY_IN[name] - 1
                if left:
                    _LOCAL_WAY_IN[name] = left
                else:
                    _LOCAL_WAY_IN.pop(name, None)
        return

    suffix = "" if exclusive else "_shared"
    keys = {"k1": _PG_BROKER_NAMESPACE, "k2": _broker_key(name)}
    conn = engine.connect()
    try:
        acquired = bool(conn.execute(sa.text(f"SELECT pg_try_advisory_lock{suffix}(:k1, :k2)"), keys).scalar())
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
            conn.execute(sa.text(f"SELECT pg_advisory_unlock{suffix}(:k1, :k2)"), keys)
            conn.commit()
            conn.close()
        except Exception:  # noqa: BLE001 - whatever went wrong, the lock must not outlive the block
            _discard(conn)
