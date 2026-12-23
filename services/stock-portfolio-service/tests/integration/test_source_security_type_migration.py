"""Migration k6sectype on synthetic SQLite: one nullable column on each staging table, and back."""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.models.broker_sync import BrokerSourceHolding, BrokerSourceTransaction

TABLES = ("broker_source_transaction", "broker_source_holding")


def _load():
    path = Path(__file__).parents[2] / "alembic/versions/k6sectype_broker_source_security_type.py"
    spec = importlib.util.spec_from_file_location("source_security_type_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _columns(conn, table):
    return {c["name"]: (str(c["type"]), c["nullable"], c["default"]) for c in sa.inspect(conn).get_columns(table)}


@pytest.fixture()
def before():
    """The two tables as they are before the migration, each holding one invented row."""
    migration = _load()
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        for table in TABLES:
            conn.execute(sa.text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, symbol VARCHAR(32))"))
            conn.execute(sa.text(f"INSERT INTO {table} (id, symbol) VALUES (1, 'ZZZT')"))
        with Operations.context(MigrationContext.configure(conn)):
            yield migration, conn
    engine.dispose()


def test_revision_chain():
    migration = _load()
    assert (migration.revision, migration.down_revision) == ("k6sectype", "j5residueack")
    assert migration.TABLES == TABLES


def test_upgrade_adds_the_column_the_models_describe_and_leaves_rows_alone(before):
    migration, conn = before
    migration.upgrade()

    for table, model in zip(TABLES, (BrokerSourceTransaction, BrokerSourceHolding)):
        described = model.__table__.columns["security_type"]
        assert _columns(conn, table)["security_type"] == (str(described.type), True, None)
        assert described.nullable is True and described.server_default is None
        # the row that was there keeps its values and has no type: nothing is made up for it
        assert conn.execute(sa.text(f"SELECT id, symbol, security_type FROM {table}")).all() == [(1, "ZZZT", None)]


def test_downgrade_drops_only_that_column_and_the_upgrade_can_run_again(before):
    migration, conn = before
    migration.upgrade()
    conn.execute(sa.text("UPDATE broker_source_holding SET security_type = 'etf'"))

    migration.downgrade()
    for table in TABLES:
        assert set(_columns(conn, table)) == {"id", "symbol"}
        assert conn.execute(sa.text(f"SELECT id, symbol FROM {table}")).all() == [(1, "ZZZT")]

    migration.upgrade()
    for table in TABLES:
        assert conn.execute(sa.text(f"SELECT security_type FROM {table}")).scalars().all() == [None]
