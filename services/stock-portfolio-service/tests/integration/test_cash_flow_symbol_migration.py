"""Migration n9cashsym on synthetic SQLite: the column, the rows it finds and the downgrade. That the graph has
one head and a fresh database reaches it is checked in ``test_receipt_migration``."""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.models.portfolio import BrokerCashFlow

VERSIONS = Path(__file__).parents[2] / "alembic/versions"
BEFORE = {"id", "broker", "note"}


def _load():
    spec = importlib.util.spec_from_file_location(
        "cash_flow_symbol_migration", VERSIONS / "n9cashsym_broker_cash_flow_symbol.py"
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _columns(conn):
    return {column["name"]: column for column in sa.inspect(conn).get_columns("broker_cash_flows")}


@pytest.fixture()
def migrated():
    """The table before the migration, one row in it, then the upgrade."""
    migration = _load()
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(
            sa.text("CREATE TABLE broker_cash_flows (id INTEGER PRIMARY KEY, broker VARCHAR NOT NULL, note VARCHAR)")
        )
        conn.execute(sa.text("INSERT INTO broker_cash_flows (broker, note) VALUES ('FIRSTRADE', 'invented')"))
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            yield migration, conn
    engine.dispose()


def test_revision_chain():
    migration = _load()
    assert (migration.revision, migration.down_revision) == ("n9cashsym", "m8declhold")


def test_upgrade_adds_a_nullable_column_that_matches_the_model(migrated):
    _migration, conn = migrated
    column, model = _columns(conn)["symbol"], BrokerCashFlow.__table__.c.symbol
    assert column["nullable"] and model.nullable
    assert column["type"].length == model.type.length == 32
    assert column["default"] is None and model.server_default is None
    assert conn.execute(sa.text("SELECT broker, note, symbol FROM broker_cash_flows")).all() == [
        ("FIRSTRADE", "invented", None)
    ]


def test_a_writer_that_does_not_know_the_column_still_writes(migrated):
    """The release before this one names its columns and leaves this one out."""
    _migration, conn = migrated
    conn.execute(sa.text("INSERT INTO broker_cash_flows (broker, note) VALUES ('FIRSTRADE', 'old writer')"))
    assert conn.execute(sa.text("SELECT symbol FROM broker_cash_flows ORDER BY id")).scalars().all() == [None, None]


def test_downgrade_drops_the_column_and_keeps_the_rows(migrated):
    migration, conn = migrated
    conn.execute(sa.text("UPDATE broker_cash_flows SET symbol = 'ZZZT'"))
    migration.downgrade()
    assert set(_columns(conn)) == BEFORE
    assert conn.execute(sa.text("SELECT broker, note FROM broker_cash_flows")).all() == [("FIRSTRADE", "invented")]
