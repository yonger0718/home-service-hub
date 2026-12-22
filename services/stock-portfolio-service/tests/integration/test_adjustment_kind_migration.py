"""Migration i4adjkind on synthetic SQLite: the column, its constraint and the downgrade guard."""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.models.portfolio import Transaction


def _load():
    path = Path(__file__).parents[2] / "alembic/versions/i4adjkind_transaction_adjustment_kind.py"
    spec = importlib.util.spec_from_file_location("adjustment_kind_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _columns(conn):
    return {column["name"]: column for column in sa.inspect(conn).get_columns("transactions")}


def _insert(conn, kind):
    conn.execute(
        sa.text("INSERT INTO transactions (symbol, quantity, adjustment_kind) VALUES ('ZZZT', 1, :kind)"),
        {"kind": kind},
    )


@pytest.fixture()
def migrated():
    """The table before the migration, one ordinary row in it, then the upgrade."""
    migration = _load()
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE transactions (id INTEGER PRIMARY KEY, symbol VARCHAR NOT NULL, "
                "quantity NUMERIC(24, 8) NOT NULL)"
            )
        )
        conn.execute(sa.text("INSERT INTO transactions (symbol, quantity) VALUES ('ZZZT', 2)"))
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            yield migration, conn
    engine.dispose()


def test_revision_chain():
    migration = _load()
    assert (migration.revision, migration.down_revision) == ("i4adjkind", "h3brokersync")


def test_upgrade_adds_a_nullable_column_that_matches_the_model(migrated):
    _migration, conn = migrated
    column = _columns(conn)["adjustment_kind"]
    model = Transaction.__table__.c.adjustment_kind
    assert column["nullable"] and model.nullable
    assert column["type"].length == model.type.length == 24
    assert conn.execute(sa.text("SELECT adjustment_kind FROM transactions")).scalars().all() == [None]


def test_the_constraint_allows_only_null_and_the_known_kind(migrated):
    _migration, conn = migrated
    _insert(conn, None)
    _insert(conn, "rounding_residue")
    with pytest.raises(sa.exc.IntegrityError, match="ck_transactions_adjustment_kind"):
        _insert(conn, "something_else")


def test_downgrade_refuses_while_an_adjustment_exists(migrated):
    migration, conn = migrated
    _insert(conn, "rounding_residue")
    with pytest.raises(RuntimeError, match=r"cannot downgrade i4adjkind: transactions holds 1 adjustment row\(s\)"):
        migration.downgrade()
    assert "adjustment_kind" in _columns(conn)
    kinds = conn.execute(sa.text("SELECT adjustment_kind FROM transactions ORDER BY id")).scalars().all()
    assert kinds == [None, "rounding_residue"]


def test_downgrade_drops_the_column_when_no_row_is_marked(migrated):
    migration, conn = migrated
    migration.downgrade()
    assert set(_columns(conn)) == {"id", "symbol", "quantity"}
    assert conn.execute(sa.text("SELECT count(*) FROM transactions")).scalar_one() == 1


def test_the_model_carries_the_same_constraint(db_session):
    db_session.execute(
        sa.text(
            "INSERT INTO transactions (symbol, type, quantity, price, adjustment_kind) "
            "VALUES ('ZZZT', 'BUY', 1, 0, 'rounding_residue')"
        )
    )
    with pytest.raises(sa.exc.IntegrityError, match="ck_transactions_adjustment_kind"):
        db_session.execute(
            sa.text(
                "INSERT INTO transactions (symbol, type, quantity, price, adjustment_kind) "
                "VALUES ('ZZZT', 'BUY', 1, 0, 'something_else')"
            )
        )
    db_session.rollback()
