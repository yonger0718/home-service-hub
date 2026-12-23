"""Migration l7postbatch on synthetic SQLite: the batch table and one nullable column, and back while no batch exists."""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.models.broker_sync import BrokerPostingBatch, BrokerSourceTransaction


def _load():
    path = Path(__file__).parents[2] / "alembic/versions/l7postbatch_broker_posting_batch.py"
    spec = importlib.util.spec_from_file_location("posting_batch_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _columns(conn, table):
    return {c["name"]: (str(c["type"]), c["nullable"]) for c in sa.inspect(conn).get_columns(table)}


@pytest.fixture()
def before():
    """The tables the migration touches or refers to, as they are before it, with one invented staged row."""
    migration = _load()
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE broker_connection (id INTEGER PRIMARY KEY)"))
        conn.execute(sa.text("CREATE TABLE broker_sync_run (id INTEGER PRIMARY KEY)"))
        conn.execute(sa.text("CREATE TABLE broker_source_transaction (id INTEGER PRIMARY KEY, symbol VARCHAR(32))"))
        conn.execute(sa.text("INSERT INTO broker_connection (id) VALUES (1)"))
        conn.execute(sa.text("INSERT INTO broker_sync_run (id) VALUES (1), (2)"))
        conn.execute(sa.text("INSERT INTO broker_source_transaction (id, symbol) VALUES (1, 'ZZZT')"))
        with Operations.context(MigrationContext.configure(conn)):
            yield migration, conn
    engine.dispose()


def test_revision_chain():
    migration = _load()
    assert (migration.revision, migration.down_revision) == ("l7postbatch", "k6sectype")


def test_upgrade_creates_what_the_models_describe_and_leaves_rows_alone(before):
    migration, conn = before
    migration.upgrade()

    described = {
        column.name: (str(column.type), column.nullable) for column in BrokerPostingBatch.__table__.columns
    }
    assert _columns(conn, "broker_posting_batch") == described
    foreign = {
        (key["constrained_columns"][0], key["referred_table"])
        for key in sa.inspect(conn).get_foreign_keys("broker_posting_batch")
    }
    assert foreign == {
        ("connection_id", "broker_connection"),
        ("transactions_run_id", "broker_sync_run"),
        ("holdings_run_id", "broker_sync_run"),
    }
    for name in ("posting_batch_id", "posted_digest"):
        column = BrokerSourceTransaction.__table__.columns[name]
        assert _columns(conn, "broker_source_transaction")[name] == (str(column.type), True)
        assert column.nullable is True and column.server_default is None
    # the row that was there keeps its values and belongs to no batch
    assert conn.execute(
        sa.text("SELECT id, symbol, posting_batch_id, posted_digest FROM broker_source_transaction")
    ).all() == [(1, "ZZZT", None, None)]
    assert conn.execute(sa.text("SELECT count(*) FROM broker_posting_batch")).scalar_one() == 0


def test_downgrade_without_a_batch_removes_both_and_the_upgrade_can_run_again(before):
    migration, conn = before
    migration.upgrade()

    migration.downgrade()

    assert "broker_posting_batch" not in sa.inspect(conn).get_table_names()
    assert set(_columns(conn, "broker_source_transaction")) == {"id", "symbol"}
    assert conn.execute(sa.text("SELECT id, symbol FROM broker_source_transaction")).all() == [(1, "ZZZT")]
    migration.upgrade()
    assert conn.execute(sa.text("SELECT posting_batch_id FROM broker_source_transaction")).scalars().all() == [None]


@pytest.mark.parametrize("undone", [False, True])
def test_downgrade_is_refused_once_a_batch_exists_even_an_undone_one(before, undone):
    migration, conn = before
    migration.upgrade()
    conn.execute(sa.text(
        "INSERT INTO broker_posting_batch "
        "(connection_id, transactions_run_id, holdings_run_id, confirmation, rows_posted, undone_at) "
        "VALUES (1, 1, 2, 'aaaaaaaaaaaa', 3, :undone)"
    ), {"undone": "2026-12-23 00:00:00" if undone else None})

    with pytest.raises(RuntimeError, match="holds 1 batch"):
        migration.downgrade()

    assert "broker_posting_batch" in sa.inspect(conn).get_table_names()
    assert {"posting_batch_id", "posted_digest"} <= set(_columns(conn, "broker_source_transaction"))
