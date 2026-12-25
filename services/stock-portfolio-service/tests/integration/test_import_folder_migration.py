"""Migration o0importfolder on synthetic SQLite: the two tables, their constraints and the plain downgrade."""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.models.import_batch import BrokerImportFolderRun, BrokerImportMailDay

RUN, MAIL_DAY = "broker_import_folder_run", "broker_import_mail_day"


def _load():
    path = Path(__file__).parents[2] / "alembic/versions/o0importfolder_import_folder_runs_and_mail_days.py"
    spec = importlib.util.spec_from_file_location("import_folder_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


@pytest.fixture()
def migrated():
    migration = _load()
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            yield migration, conn
    engine.dispose()


def _insert_run(conn, result):
    conn.execute(sa.text(
        f"INSERT INTO {RUN} (broker, finished_at, result, files_seen, files_posted, files_known, files_skipped, "
        "files_failed) VALUES ('FIRSTRADE', '2026-03-11 12:00:00', :result, 0, 0, 0, 0, 0)"
    ), {"result": result})


def _insert_day(conn):
    conn.execute(sa.text(
        f"INSERT INTO {MAIL_DAY} (broker, day, first_seen_at) VALUES ('FIRSTRADE', '2026-03-02', '2026-03-03 12:00:00')"
    ))


def test_revision_chain():
    migration = _load()
    assert (migration.revision, migration.down_revision) == ("o0importfolder", "n9importbatch")


@pytest.mark.parametrize("model", [BrokerImportFolderRun, BrokerImportMailDay])
def test_upgrade_creates_the_tables_the_models_describe(migrated, model):
    _migration, conn = migrated
    insp, table = sa.inspect(conn), model.__table__

    stored = {c["name"]: (str(c["type"]), c["nullable"]) for c in insp.get_columns(table.name)}
    assert stored == {c.name: (str(c.type), c.nullable) for c in table.columns}
    for kind, found in (
        (sa.CheckConstraint, insp.get_check_constraints(table.name)),
        (sa.UniqueConstraint, insp.get_unique_constraints(table.name)),
    ):
        assert {c["name"] for c in found} == {c.name for c in table.constraints if isinstance(c, kind)}


def test_an_unknown_result_is_refused(migrated):
    _migration, conn = migrated
    _insert_run(conn, "ok")
    with pytest.raises(sa.exc.IntegrityError):
        _insert_run(conn, "latched")


def test_a_day_is_stored_once(migrated):
    _migration, conn = migrated
    _insert_day(conn)
    with pytest.raises(sa.exc.IntegrityError):
        _insert_day(conn)


def test_downgrade_drops_the_tables_with_their_rows_and_the_upgrade_can_run_again(migrated):
    migration, conn = migrated
    _insert_run(conn, "ok")
    _insert_day(conn)
    migration.downgrade()
    assert not {RUN, MAIL_DAY} & set(sa.inspect(conn).get_table_names())
    migration.upgrade()
    assert {RUN, MAIL_DAY} <= set(sa.inspect(conn).get_table_names())
