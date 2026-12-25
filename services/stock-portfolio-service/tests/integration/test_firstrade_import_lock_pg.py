"""Two imports of one Firstrade file at the same moment, on a real Postgres: its rows are written once.

Runs only when ``FIRSTRADE_PG_TEST_URL`` names a throwaway Postgres server. The module creates its own database
there (schema built with ``create_all``) and drops it afterwards; the URL's own database is never touched, and the
root ``.env`` and ``app.database.engine`` are never used. Both imports carry the value of the same dry run. The
ledger write lock lets one check and write at a time: the second is seen waiting in ``pg_locks`` while the first is
paused, then finds the rows and is refused.
"""
from __future__ import annotations

import os
import secrets
import threading
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.database import Base
from app.models.fx_rate import FXRate
from app.models.portfolio import BrokerCashFlow, Transaction
from app.services import firstrade_import_check, import_service
from tests.firstrade_files import buy, csv, deposit

PG_URL = os.environ.get("FIRSTRADE_PG_TEST_URL")

pytestmark = pytest.mark.skipif(not PG_URL, reason="FIRSTRADE_PG_TEST_URL not set (throwaway Postgres only)")

NOW = datetime(2026, 3, 11, 15, 0, tzinfo=timezone.utc)
WAIT_SECONDS = 3  # below the five seconds an import waits for the ledger lock
# Server-side bounds so a stray lock or a stuck statement fails the run instead of hanging it.
_BOUNDS = {"options": "-c lock_timeout=30s -c statement_timeout=60s"}
_DB_ROUTING_KEYS = ("dbname", "database", "service")


@pytest.fixture(scope="module")
def engine():
    """A database this module creates on the URL's server and drops afterwards."""
    name = f"firstrade_lock_test_{secrets.token_hex(8)}"
    admin = create_engine(PG_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool, connect_args=_BOUNDS)
    url = make_url(PG_URL)
    query = {key: value for key, value in url.query.items() if key not in _DB_ROUTING_KEYS}
    created, engine = False, None
    try:
        with admin.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{name}"'))
        created = True
        engine = create_engine(url.set(database=name, query=query), connect_args={**_BOUNDS, "dbname": name})
        with engine.connect() as connection:
            assert connection.execute(text("select current_database()")).scalar() == name
        Base.metadata.create_all(engine)
        yield engine
    finally:
        if engine is not None:
            engine.dispose()
        if created:
            with admin.connect() as connection:
                connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def test_two_imports_at_once_write_the_rows_once(engine, monkeypatch):
    """The first import is paused after its check, with the lock held and nothing written yet. The second must be
    seen waiting for the ledger lock before the first goes on: without the lock it would check the same ledger,
    find the same value and write too."""
    monkeypatch.setattr(firstrade_import_check, "_now", lambda: NOW)
    monkeypatch.setattr(import_service, "_fetch_fx_history", lambda *a: pytest.fail("a rate source was asked"))
    raw = csv(buy(), buy(day="2026/3/3", symbol="YYYT"), deposit(day="2026/3/4"))
    with Session(engine) as db:
        for n in range(10):
            db.add(FXRate(currency="USD", date=date(2026, 2, 25) + timedelta(days=n), rate_to_twd=Decimal("30"), source="test"))
        db.commit()
        value = firstrade_import_check.run(db, raw, dry_run=True, confirmation="").block["confirmation"]
        db.rollback()

    first_is_writing, go_on = threading.Event(), threading.Event()
    write = firstrade_import_check._write

    def paused_write(db, rows):
        if not first_is_writing.is_set():
            first_is_writing.set()
            assert go_on.wait(timeout=WAIT_SECONDS + 5)
        return write(db, rows)

    monkeypatch.setattr(firstrade_import_check, "_write", paused_write)
    results: dict[str, str] = {}

    def run(name):
        with Session(engine) as db:
            try:
                firstrade_import_check.run(db, raw, dry_run=False, confirmation=value)
                results[name] = "written"
            except firstrade_import_check.ImportRefused as refused:
                results[name] = refused.code

    first = threading.Thread(target=run, args=("first",))
    second = threading.Thread(target=run, args=("second",))
    first.start()
    try:
        assert first_is_writing.wait(timeout=WAIT_SECONDS)
        second.start()
        waiting = False
        deadline = time.monotonic() + WAIT_SECONDS
        with engine.connect() as watch:
            while not waiting and time.monotonic() < deadline:
                waiting = bool(watch.execute(text(
                    "select count(*) from pg_locks where locktype = 'relation' and not granted "
                    "and relation = 'transactions'::regclass "
                    "and database = (select oid from pg_database where datname = current_database())"
                )).scalar())
                watch.rollback()
                time.sleep(0.05)
    finally:
        go_on.set()
        first.join(timeout=60)
        if second.is_alive() or second.ident is not None:
            second.join(timeout=60)

    assert waiting, "the second import did not wait for the ledger lock"
    assert results == {"first": "written", "second": "preview_changed"}
    with Session(engine) as db:
        assert (db.query(Transaction).count(), db.query(BrokerCashFlow).count()) == (2, 1)
