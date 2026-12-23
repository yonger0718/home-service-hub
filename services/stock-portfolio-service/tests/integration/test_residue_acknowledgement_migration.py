"""Migration j5residueack on synthetic SQLite: the table, its constraint and the downgrade guard."""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.models.broker_sync import BrokerResidueAcknowledgement

TABLE = "broker_residue_acknowledgement"


def _load():
    path = Path(__file__).parents[2] / "alembic/versions/j5residueack_broker_residue_acknowledgement.py"
    spec = importlib.util.spec_from_file_location("residue_acknowledgement_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _insert(conn, reason, digest="0" * 64):
    conn.execute(
        sa.text(
            f"INSERT INTO {TABLE} (connection_id, symbol, ledger_quantity, ledger_digest, holdings_run_id, reason) "
            "VALUES (1, 'ZZZT', 0.00003, :digest, 1, :reason)"
        ),
        {"digest": digest, "reason": reason},
    )


@pytest.fixture()
def migrated():
    migration = _load()
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE broker_connection (id INTEGER PRIMARY KEY)"))
        conn.execute(sa.text("CREATE TABLE broker_sync_run (id INTEGER PRIMARY KEY)"))
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            yield migration, conn
    engine.dispose()


def test_revision_chain():
    migration = _load()
    assert (migration.revision, migration.down_revision) == ("j5residueack", "i4adjkind")


def test_upgrade_creates_the_table_the_model_describes(migrated):
    _migration, conn = migrated
    insp = sa.inspect(conn)
    model = BrokerResidueAcknowledgement.__table__

    stored = {c["name"]: (str(c["type"]), c["nullable"]) for c in insp.get_columns(TABLE)}
    assert stored == {c.name: (str(c.type), c.nullable) for c in model.columns}
    keys = {
        (fk["constrained_columns"][0], fk["referred_table"], fk["options"].get("ondelete"))
        for fk in insp.get_foreign_keys(TABLE)
    }
    assert keys == {(fk.parent.name, fk.column.table.name, fk.ondelete) for fk in model.foreign_keys}
    assert keys == {("connection_id", "broker_connection", None), ("holdings_run_id", "broker_sync_run", None)}


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_the_constraint_refuses_a_missing_or_blank_reason(migrated, reason):
    _migration, conn = migrated
    _insert(conn, "invented reason")
    with pytest.raises(sa.exc.IntegrityError):
        _insert(conn, reason)


def test_an_acknowledgement_without_a_ledger_digest_is_refused(migrated):
    _migration, conn = migrated
    with pytest.raises(sa.exc.IntegrityError, match="ledger_digest"):
        _insert(conn, "invented reason", digest=None)


def test_downgrade_refuses_while_an_acknowledgement_exists(migrated):
    migration, conn = migrated
    _insert(conn, "invented reason")
    with pytest.raises(RuntimeError, match=rf"cannot downgrade j5residueack: {TABLE} holds 1 row\(s\)"):
        migration.downgrade()
    assert conn.execute(sa.text(f"SELECT reason FROM {TABLE}")).scalars().all() == ["invented reason"]


def test_downgrade_drops_the_empty_table_only(migrated):
    migration, conn = migrated
    migration.downgrade()
    assert set(sa.inspect(conn).get_table_names()) == {"broker_connection", "broker_sync_run"}


def test_the_model_carries_the_same_constraint(db_session):
    with pytest.raises(sa.exc.IntegrityError, match="ck_broker_residue_acknowledgement_reason"):
        _insert(db_session, "  ")
    db_session.rollback()
