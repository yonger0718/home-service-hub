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
from dataclasses import replace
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
from app.services.cash_flow_service import cash_flow_fingerprint
from tests.firstrade_files import buy, csv, deposit, dividend, dividend_note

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


def test_an_import_fills_an_empty_symbol_and_nothing_else_of_the_row(engine, monkeypatch):
    """The fill on a real Postgres: the row is found by its fingerprint under the lock, its symbol is set, every
    other column stays, and the value of that dry run cannot be used a second time. A row with the same fields
    under no fingerprint is left alone."""
    monkeypatch.setattr(firstrade_import_check, "_now", lambda: NOW)
    monkeypatch.setattr(import_service, "_fetch_fx_history", lambda *a: pytest.fail("a rate source was asked"))
    day, raw = date(2026, 3, 5), csv(dividend("2026/3/5"))
    columns = [column for column in BrokerCashFlow.__table__.columns if column.name != "symbol"]

    def rows(db):
        return sorted(map(repr, db.execute(BrokerCashFlow.__table__.select().with_only_columns(*columns)).all()))

    with Session(engine) as db:
        db.merge(FXRate(currency="USD", date=day, rate_to_twd=Decimal("30"), source="test"))
        # The dividend and its tax under the fingerprints the file gives, and a deposit of the same day entered by
        # hand, without a fingerprint.
        for type_, amount, note, own in (
            ("dividend_cash", "10.00", dividend_note(), True),
            ("fee", "-3.00", "TAX WITHHELD ON: " + dividend_note(), True),
            ("deposit", "10.00", dividend_note(), False),
        ):
            db.add(BrokerCashFlow(
                broker="FIRSTRADE", date=day, type=type_, amount=Decimal(amount), currency="USD",
                fx_rate_to_twd=Decimal("30"), note=note,
                import_fingerprint=cash_flow_fingerprint(
                    broker="FIRSTRADE", date_=day, type_=type_, amount=Decimal(amount), currency="USD", note=note,
                ) if own else None,
            ))
        db.commit()
        before = rows(db)
        dry = firstrade_import_check.run(db, raw, dry_run=True, confirmation="").block
        db.rollback()
        assert dry["symbol_fill"] == {"fill": 2, "differ": 0, "not_identified": 0}
        assert {symbol for (symbol,) in db.query(BrokerCashFlow.symbol).filter(BrokerCashFlow.date == day)} == {None}

        # The statement's own conditions, on this database: a row that is not as the check read it is not touched.
        fills = firstrade_import_check.check(db, raw, held_from=firstrade_import_check.held_from_day(NOW)).symbol_fills
        assert [fill.stored.type for fill in fills] == ["dividend_cash", "fee"]
        for fill in fills:
            for other in (
                {"note": "another description"}, {"amount": fill.stored.amount + 1}, {"day": date(2026, 3, 4)},
                {"type": "interest"}, {"currency": "EUR"}, {"fingerprint": "0000" + "c" * 60},
                # to the letter: another case, nothing for a description, an empty text for no symbol
                {"currency": "usd"}, {"note": None}, {"symbol": ""},
            ):
                with pytest.raises(firstrade_import_check.ImportRefused):
                    firstrade_import_check._fill_symbols(db, [replace(fill, stored=replace(fill.stored, **other))])
                db.rollback()
        assert {symbol for (symbol,) in db.query(BrokerCashFlow.symbol).filter(BrokerCashFlow.date == day)} == {None}
        db.rollback()

        written = firstrade_import_check.run(db, raw, dry_run=False, confirmation=dry["confirmation"])
        assert written.block["symbol_fill"]["filled"] == 2 and written.result.created == 0

    with Session(engine) as db:
        symbols = dict(db.query(BrokerCashFlow.type, BrokerCashFlow.symbol).filter(BrokerCashFlow.date == day))
        assert symbols == {"dividend_cash": "ZZZT", "fee": "ZZZT", "deposit": None}
        assert rows(db) == before
        with pytest.raises(firstrade_import_check.ImportRefused) as refused:
            firstrade_import_check.run(db, raw, dry_run=False, confirmation=dry["confirmation"])
        assert refused.value.code == "preview_changed"


def test_an_amount_finer_than_the_column_is_matched_as_the_ledger_stores_it(engine, monkeypatch):
    """Postgres rounds an amount to the four decimals of the column when it stores it. The row is read back at
    four decimals, so the fill finds it; and two lines that differ only past the fourth decimal stand for that one
    row, which neither fills, without the import being refused."""
    monkeypatch.setattr(firstrade_import_check, "_now", lambda: NOW)
    monkeypatch.setattr(import_service, "_fetch_fx_history", lambda *a: pytest.fail("a rate source was asked"))
    day = date(2026, 3, 6)
    one = dividend("2026/3/6", amount="10.00004", tax=None)

    def run(db, raw):
        dry = firstrade_import_check.run(db, raw, dry_run=True, confirmation="").block
        db.rollback()
        return dry, firstrade_import_check.run(db, raw, dry_run=False, confirmation=dry["confirmation"])

    def emptied(db):
        db.query(BrokerCashFlow).filter(BrokerCashFlow.date == day).update({BrokerCashFlow.symbol: None})
        db.commit()

    with Session(engine) as db:
        db.merge(FXRate(currency="USD", date=day, rate_to_twd=Decimal("30"), source="test"))
        db.commit()
        assert run(db, csv(one))[1].result.created == 1
    with Session(engine) as db:
        assert db.query(BrokerCashFlow.amount, BrokerCashFlow.symbol).filter(BrokerCashFlow.date == day).all() == [
            (Decimal("10.0000"), "ZZZT")
        ]
        emptied(db)
        dry, written = run(db, csv(one))
        assert dry["symbol_fill"] == {"fill": 1, "differ": 0, "not_identified": 0}
        assert written.block["symbol_fill"]["filled"] == 1
    with Session(engine) as db:
        emptied(db)
        dry, written = run(db, csv(one, dividend("2026/3/6", amount="10.00001", tax=None)))
        assert dry["counts"]["duplicate"] == 2
        assert dry["symbol_fill"] == {"fill": 0, "differ": 0, "not_identified": 2}
        assert (written.result.created, written.block["symbol_fill"]["filled"]) == (0, 0)
    with Session(engine) as db:
        assert db.query(BrokerCashFlow.symbol).filter(BrokerCashFlow.date == day).all() == [(None,)]
