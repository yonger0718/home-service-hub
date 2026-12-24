"""Migration m8declhold on synthetic SQLite: the table, its constraints and the downgrade guard."""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.models.broker_sync import BrokerDeclaredHolding

TABLE = "broker_declared_holding"


def _load():
    path = Path(__file__).parents[2] / "alembic/versions/m8declhold_broker_declared_holding.py"
    spec = importlib.util.spec_from_file_location("declared_holding_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _insert(conn, **over):
    values = {
        "broker": "FIRSTRADE", "symbol": "ZZZT", "market": "US", "declared_quantity": 0,
        "confirmed_on": "2026-03-15", "reason": "invented reason", "confirmed_by": "owner",
        "ledger_quantity": -0.0001, "ledger_digest": "0" * 64, "confirmation": "0" * 12,
        "adjustment_transaction_id": 7, **over,
    }
    names = ", ".join(values)
    conn.execute(sa.text(f"INSERT INTO {TABLE} ({names}) VALUES ({', '.join(':' + name for name in values)})"), values)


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
    assert (migration.revision, migration.down_revision) == ("m8declhold", "l7postbatch")


def test_upgrade_creates_the_table_the_model_describes(migrated):
    _migration, conn = migrated
    insp = sa.inspect(conn)
    model = BrokerDeclaredHolding.__table__

    stored = {c["name"]: (str(c["type"]), c["nullable"]) for c in insp.get_columns(TABLE)}
    assert stored == {c.name: (str(c.type), c.nullable) for c in model.columns}
    # The adjustment row is named by id only: the record must not keep a ledger row from being removed.
    assert insp.get_foreign_keys(TABLE) == [] and not model.foreign_keys
    assert {c["name"] for c in insp.get_check_constraints(TABLE)} == {
        c.name for c in model.constraints if isinstance(c, sa.CheckConstraint)
    }


@pytest.mark.parametrize("column", ["reason", "confirmed_by"])
@pytest.mark.parametrize("value", [None, "", "   "])
def test_the_constraints_refuse_a_missing_or_blank_reason_or_name(migrated, column, value):
    _migration, conn = migrated
    _insert(conn)
    with pytest.raises(sa.exc.IntegrityError):
        _insert(conn, **{column: value})


@pytest.mark.parametrize(
    "column",
    ["broker", "symbol", "market", "declared_quantity", "confirmed_on", "ledger_quantity", "ledger_digest",
     "confirmation", "adjustment_transaction_id"],
)
def test_no_part_of_a_statement_may_be_missing(migrated, column):
    _migration, conn = migrated
    with pytest.raises(sa.exc.IntegrityError, match=column):
        _insert(conn, **{column: None})


def test_downgrade_refuses_while_a_statement_exists(migrated):
    migration, conn = migrated
    _insert(conn)
    with pytest.raises(RuntimeError, match=rf"cannot downgrade m8declhold: {TABLE} holds 1 row\(s\)"):
        migration.downgrade()
    assert conn.execute(sa.text(f"SELECT reason FROM {TABLE}")).scalars().all() == ["invented reason"]


def test_downgrade_drops_the_empty_table_and_the_upgrade_can_run_again(migrated):
    migration, conn = migrated
    migration.downgrade()
    assert sa.inspect(conn).get_table_names() == []
    migration.upgrade()
    assert sa.inspect(conn).get_table_names() == [TABLE]


def test_the_model_carries_the_same_constraints(db_session):
    for column in ("reason", "confirmed_by"):
        with pytest.raises(sa.exc.IntegrityError, match=f"ck_broker_declared_holding_{column}"):
            _insert(db_session, **{column: "  "})
        db_session.rollback()
