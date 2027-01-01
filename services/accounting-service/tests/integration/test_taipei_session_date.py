"""The database session must preserve Taipei calendar dates, including server defaults (#653).

The test Postgres server runs in UTC on purpose: every assertion here passes only because the program sets the
session time zone itself, never because the server is configured for Taipei.
"""
from zoneinfo import ZoneInfo

from alembic import command
from sqlalchemy import event, func, select, text
from sqlalchemy.engine import Engine

from shared_lib.database import create_db_engine, create_taipei_engine

TIME_ZONE_SOURCE = "SELECT setting, source FROM pg_settings WHERE name = 'TimeZone'"


def test_session_calendar_date_and_server_defaults_are_taipei(db_session):
    # Do not SET TimeZone here: a session that does not carry the setting from its connection must fail this test.
    assert db_session.execute(text(TIME_ZONE_SOURCE)).one() == ("Asia/Taipei", "client")
    day, instant = db_session.execute(select(func.current_date(), func.now())).one()
    assert day == instant.astimezone(ZoneInfo("Asia/Taipei")).date()

    # A fixed 00:30 Taipei instant also catches UTC sessions outside the vulnerable hours.
    boundary_day = db_session.scalar(text("SELECT TIMESTAMPTZ '2027-03-31 16:30:00+00'::date"))
    assert boundary_day.isoformat() == "2027-04-01"

    # Exercise the same CURRENT_DATE / now() expressions used by server defaults.
    db_session.execute(text("""
        CREATE TEMP TABLE taipei_calendar_defaults (
            day date DEFAULT CURRENT_DATE,
            created_at timestamptz DEFAULT now()
        ) ON COMMIT DROP
    """))
    default_day, created_at = db_session.execute(text(
        "INSERT INTO taipei_calendar_defaults DEFAULT VALUES RETURNING day, created_at"
    )).one()
    assert default_day == day
    assert default_day == created_at.astimezone(ZoneInfo("Asia/Taipei")).date()


def test_app_engine_factory_sets_the_taipei_session(pg_engine):
    # create_db_engine is what app.database (this service and the portfolio service) builds its engine with.
    engine = create_db_engine(pg_engine.url, pool_config={"connect_args": {"keepalives": 1}})
    try:
        with engine.connect() as conn:
            assert conn.execute(text(TIME_ZONE_SOURCE)).one() == ("Asia/Taipei", "client")
            assert conn.scalar(text("SELECT TIMESTAMPTZ '2027-03-31 16:30:00+00'::date")).isoformat() == "2027-04-01"
    finally:
        engine.dispose()


def test_url_options_are_kept_and_a_url_time_zone_cannot_win(pg_engine):
    # A custom URL (the worker's verify URL may carry options) keeps its other settings; its own TimeZone loses.
    url = pg_engine.url.update_query_dict({"options": "-c TimeZone=UTC -c lock_timeout=1234ms"})
    engine = create_taipei_engine(url, hide_parameters=True)
    try:
        with engine.connect() as conn:
            assert conn.execute(text(TIME_ZONE_SOURCE)).one() == ("Asia/Taipei", "client")
            assert conn.scalar(text("SHOW lock_timeout")) == "1234ms"
    finally:
        engine.dispose()


def test_migration_connections_use_the_taipei_session(database_factory, alembic_config):
    url = database_factory()  # before the listener: the admin engine that creates the database is not under test
    seen = []

    def _record(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute(TIME_ZONE_SOURCE)
            seen.append(cursor.fetchone())
        finally:
            cursor.close()
            dbapi_connection.rollback()

    event.listen(Engine, "connect", _record)
    try:
        command.upgrade(alembic_config(url), "+1")  # alembic/env.py opens the connection
    finally:
        event.remove(Engine, "connect", _record)
    assert seen and set(seen) == {("Asia/Taipei", "client")}
