"""Two imports of one Firstrade file at the same moment, on a real Postgres: its rows are written once, and the
stored dividend totals move once. Two files at the same moment: both are written and neither move is lost.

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
from app.models.portfolio import BrokerCashFlow, Dividend, PositionSide, Transaction, TransactionType
from app.models.portfolio_snapshot import PortfolioSnapshot
from app.services import firstrade_import_check, import_service, networth_backfill_service, portfolio_snapshot_service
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


def _dry_run(engine, raw) -> str:
    with Session(engine) as db:
        value = firstrade_import_check.run(db, raw, dry_run=True, confirmation="").block["confirmation"]
        db.rollback()
    return value


def _two_at_once(engine, monkeypatch, first_file, second_file) -> tuple[bool, dict[str, str]]:
    """Two imports at the same moment, each a file with the value of its dry run. The first is paused after its
    check, with the lock held and nothing written yet; the second is started and watched for in ``pg_locks``
    before the first goes on. Returns whether the second was seen waiting for the ledger lock, and how each
    ended."""
    first_is_writing, go_on = threading.Event(), threading.Event()
    write = firstrade_import_check._write

    def paused_write(db, rows):
        if not first_is_writing.is_set():
            first_is_writing.set()
            assert go_on.wait(timeout=WAIT_SECONDS + 5)
        return write(db, rows)

    monkeypatch.setattr(firstrade_import_check, "_write", paused_write)
    results: dict[str, str] = {}

    def run(name, raw, value):
        with Session(engine) as db:
            try:
                firstrade_import_check.run(db, raw, dry_run=False, confirmation=value)
                results[name] = "written"
            except firstrade_import_check.ImportRefused as refused:
                results[name] = refused.code

    first = threading.Thread(target=run, args=("first", *first_file))
    second = threading.Thread(target=run, args=("second", *second_file))
    waiting = False
    first.start()
    try:
        assert first_is_writing.wait(timeout=WAIT_SECONDS)
        second.start()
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
    return waiting, results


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
    value = _dry_run(engine, raw)

    waiting, results = _two_at_once(engine, monkeypatch, (raw, value), (raw, value))

    assert waiting, "the second import did not wait for the ledger lock"
    assert results == {"first": "written", "second": "preview_changed"}
    with Session(engine) as db:
        assert (db.query(Transaction).count(), db.query(BrokerCashFlow).count()) == (2, 1)


SNAPSHOT_DAYS = [date(2026, 2, 23), date(2026, 2, 24), date(2026, 2, 25), date(2026, 2, 26), date(2026, 2, 27)]


def _held_with_an_estimate(db, symbol, *, ex, amount):
    """Ten shares at Firstrade since January and an estimated dividend of the symbol, at 30."""
    db.add(Transaction(
        symbol=symbol, market="US", name="Invented Test Corp", type=TransactionType.BUY,
        position_side=PositionSide.LONG, quantity=Decimal("10"), price=Decimal("11.00"), currency="USD",
        fx_rate_to_twd=Decimal("30"), fee=Decimal("0"), tax=Decimal("0"),
        trade_date=datetime(2026, 1, 7, tzinfo=timezone.utc), broker="FIRSTRADE",
    ))
    when = datetime(ex.year, ex.month, ex.day, tzinfo=timezone.utc)
    db.add(Dividend(
        symbol=symbol, market="US", amount=Decimal(amount), currency="USD", fx_rate_to_twd=Decimal("30"),
        ex_dividend_date=when, received_date=when, fee=Decimal("0"), tax=Decimal("0"), source="yfinance",
    ))


def _snapshots_as_replayed(db) -> list[Decimal]:
    """Fresh snapshot rows on ``SNAPSHOT_DAYS`` whose dividend total is the figure a replay writes; returns it."""
    db.query(PortfolioSnapshot).delete()
    for day in SNAPSHOT_DAYS:
        db.merge(FXRate(currency="USD", date=day, rate_to_twd=Decimal("30"), source="test"))
        db.add(PortfolioSnapshot(
            date=day, total_market_value=Decimal("5000"), total_cost=Decimal("4000"),
            total_unrealized_pnl=Decimal("1000"), total_dividends=Decimal("0"), total_realized_pnl=Decimal("0"),
            total_cash_twd=Decimal("0"), futures_equity_twd=Decimal("0"), portfolio_xirr=None,
        ))
    db.flush()
    portfolio_snapshot_service.refresh_dividends_of_existing_rows(db, SNAPSHOT_DAYS[0])
    db.commit()
    return _stored_totals(db)


def _stored_totals(db) -> list[Decimal]:
    return [total for (total,) in db.query(PortfolioSnapshot.total_dividends).order_by(PortfolioSnapshot.date)]


def _replay_figures(db) -> list[Decimal]:
    flows = portfolio_snapshot_service.dividend_flows(db)
    return [networth_backfill_service.dividends_counted_to(flows, day) for day in SNAPSHOT_DAYS]


def _paid_line(symbol, day, amount, tax):
    name = f"{symbol} Invented Test Corp"
    return dividend(day, amount=amount, tax=tax, symbol=symbol, note=dividend_note(tax=tax, name=name))


def test_two_imports_of_one_file_at_once_move_the_stored_dividend_totals_once(engine, monkeypatch):
    """The file brings the broker's row of an estimated dividend. Whichever import writes it moves the stored
    totals; the other is refused and moves nothing, so the totals moved once and are what a replay writes."""
    monkeypatch.setattr(firstrade_import_check, "_now", lambda: NOW)
    monkeypatch.setattr(import_service, "_fetch_fx_history", lambda *a: pytest.fail("a rate source was asked"))
    raw = csv(_paid_line("AAAT", "2026/2/26", "8.00", "2.40000"))
    with Session(engine) as db:
        _held_with_an_estimate(db, "AAAT", ex=date(2026, 2, 24), amount="8.00")
        before = _snapshots_as_replayed(db)
    value = _dry_run(engine, raw)

    waiting, results = _two_at_once(engine, monkeypatch, (raw, value), (raw, value))

    assert waiting, "the second import did not wait for the ledger lock"
    assert results == {"first": "written", "second": "preview_changed"}
    with Session(engine) as db:
        after = _stored_totals(db)
        # The estimate's 240 leaves on the ex-date, (8.00 - 2.40) at 30 arrives on the broker's day: once.
        assert [new - old for new, old in zip(after, before)] == [0, -240, -240, -72, -72]
        assert after == _replay_figures(db)


def test_two_imports_of_two_files_at_once_both_move_the_stored_dividend_totals(engine, monkeypatch):
    """Two files, each with the broker's row of another estimated dividend. The second import waits for the
    first, reads what the totals count after it, and moves the stored totals by its own rows: neither move is
    lost, and the totals are what a replay writes."""
    monkeypatch.setattr(firstrade_import_check, "_now", lambda: NOW)
    monkeypatch.setattr(import_service, "_fetch_fx_history", lambda *a: pytest.fail("a rate source was asked"))
    one = csv(_paid_line("BBBT", "2026/2/26", "6.00", "1.80000"))
    other = csv(_paid_line("CCCT", "2026/2/27", "4.00", "1.20000"))
    with Session(engine) as db:
        _held_with_an_estimate(db, "BBBT", ex=date(2026, 2, 24), amount="6.00")
        _held_with_an_estimate(db, "CCCT", ex=date(2026, 2, 25), amount="4.00")
        before = _snapshots_as_replayed(db)
    values = _dry_run(engine, one), _dry_run(engine, other)

    waiting, results = _two_at_once(engine, monkeypatch, (one, values[0]), (other, values[1]))

    assert waiting, "the second import did not wait for the ledger lock"
    assert results == {"first": "written", "second": "written"}
    with Session(engine) as db:
        after = _stored_totals(db)
        # BBBT: -180 on the 24th, +126 on the 26th. CCCT: -120 on the 25th, +84 on the 27th.
        assert [new - old for new, old in zip(after, before)] == [0, -180, -300, -174, -90]
        assert after == _replay_figures(db)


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
