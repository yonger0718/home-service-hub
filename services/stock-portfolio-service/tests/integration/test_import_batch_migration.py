"""Migration n9importbatch on synthetic SQLite: the tables, their constraints and the downgrade guard."""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.models.import_batch import BrokerImportBatch, BrokerImportBatchItem

BATCH = "broker_import_batch"
ITEM = "broker_import_batch_item"


def _load():
    path = Path(__file__).parents[2] / "alembic/versions/n9importbatch_broker_import_batch.py"
    spec = importlib.util.spec_from_file_location("import_batch_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _insert(conn, table=BATCH, **over):
    values = {
        "broker": "FIRSTRADE", "state": "waiting", "file_sha256": "0" * 64, "file_size": 3, "file_bytes": b"abc",
        "held_from": "2026-03-10", "rows_new": 0, "rows_duplicate": 0, "rows_held": 0, "rows_flagged": 0,
        "rows_error": 0, "preview_rows": "[]", "preview_digest": "0" * 64, "warnings": "[]",
        "previewed_at": "2026-03-11 12:00:00", **over,
    } if table == BATCH else {"batch_id": 1, "row_number": 1, "ledger_transaction_id": 5, "row_digest": "0" * 64, **over}
    names = ", ".join(values)
    conn.execute(sa.text(f"INSERT INTO {table} ({names}) VALUES ({', '.join(':' + n for n in values)})"), values)


@pytest.fixture()
def migrated():
    migration = _load()
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            yield migration, conn
    engine.dispose()


def test_revision_chain():
    migration = _load()
    assert (migration.revision, migration.down_revision) == ("n9importbatch", "m8declhold")


@pytest.mark.parametrize("model", [BrokerImportBatch, BrokerImportBatchItem])
def test_upgrade_creates_the_tables_the_models_describe(migrated, model):
    _migration, conn = migrated
    insp, table = sa.inspect(conn), model.__table__

    stored = {c["name"]: (str(c["type"]), c["nullable"]) for c in insp.get_columns(table.name)}
    assert stored == {c.name: (str(c.type), c.nullable) for c in table.columns}
    assert {c["name"] for c in insp.get_check_constraints(table.name)} == {
        c.name for c in table.constraints if isinstance(c, sa.CheckConstraint)
    }
    assert {(i["name"], tuple(i["column_names"]), bool(i["unique"])) for i in insp.get_indexes(table.name)} == {
        (i.name, tuple(c.name for c in i.columns), bool(i.unique)) for i in table.indexes
    }


def test_a_file_is_open_once_and_may_come_again_after_a_rejection_or_an_undo(migrated):
    _migration, conn = migrated
    _insert(conn, state="rejected")
    _insert(conn, state="undone")
    _insert(conn, state="confirmed")
    with pytest.raises(sa.exc.IntegrityError):
        _insert(conn, state="waiting")


@pytest.mark.parametrize("over", [{"state": "open"}, {"file_bytes": None}])
def test_an_unknown_state_or_a_waiting_batch_without_its_file_is_refused(migrated, over):
    _migration, conn = migrated
    with pytest.raises(sa.exc.IntegrityError):
        _insert(conn, **over)


@pytest.mark.parametrize("over", [{"ledger_transaction_id": None}, {"ledger_cash_flow_id": 6}])
def test_an_item_names_exactly_one_ledger_row(migrated, over):
    _migration, conn = migrated
    _insert(conn)
    _insert(conn, ITEM)
    with pytest.raises(sa.exc.IntegrityError):
        _insert(conn, ITEM, row_number=2, **over)


def test_downgrade_refuses_while_a_batch_exists(migrated):
    migration, conn = migrated
    _insert(conn, state="rejected", file_bytes=None)
    with pytest.raises(RuntimeError, match=rf"cannot downgrade n9importbatch: {BATCH} holds 1 row\(s\)"):
        migration.downgrade()
    assert conn.execute(sa.text(f"SELECT count(*) FROM {BATCH}")).scalar_one() == 1


def test_downgrade_drops_the_empty_tables_and_the_upgrade_can_run_again(migrated):
    migration, conn = migrated
    migration.downgrade()
    assert not {BATCH, ITEM} & set(sa.inspect(conn).get_table_names())
    migration.upgrade()
    assert {BATCH, ITEM} <= set(sa.inspect(conn).get_table_names())
