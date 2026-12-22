"""Migration h3brokersync executes against synthetic SQLite, including downgrade guard and constraints."""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

TABLES = {
    "broker_connection",
    "broker_connection_account",
    "broker_sync_run",
    "broker_sync_raw",
    "broker_source_transaction",
    "broker_source_holding",
}


def _load():
    path = (
        Path(__file__).parents[2]
        / "alembic/versions/h3brokersync_connections_and_staging.py"
    )
    spec = importlib.util.spec_from_file_location("broker_sync_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_revision_chain():
    migration = _load()
    assert (migration.revision, migration.down_revision) == ("h3brokersync", "g2qty8dp")


def test_upgrade_and_empty_downgrade_on_sqlite():
    migration = _load()
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            insp = sa.inspect(conn)
            assert TABLES <= set(insp.get_table_names())

            indexes = {idx["name"]: idx for idx in insp.get_indexes("broker_connection")}
            assert "uq_broker_connection_automatic" in indexes
            assert indexes["uq_broker_connection_automatic"]["unique"]

            # Trigger rejects environment change via raw SQL
            conn.execute(
                sa.text(
                    "INSERT INTO broker_connection (purpose, broker, source, environment, status, automatic, history_status) "
                    "VALUES ('brokerage', 'SCHWAB', 'plaid', 'sandbox', 'pending', 0, 'partial')"
                )
            )
            with pytest.raises(sa.exc.DatabaseError, match="immutable"):
                conn.execute(
                    sa.text(
                        "UPDATE broker_connection SET environment = 'production' WHERE broker = 'SCHWAB'"
                    )
                )

            # CHECK constraint rejects automatic=1 on sandbox
            with pytest.raises(sa.exc.IntegrityError):
                conn.execute(
                    sa.text(
                        "UPDATE broker_connection SET automatic = 1 WHERE broker = 'SCHWAB'"
                    )
                )

            # Clean row so empty downgrade can run
            conn.execute(sa.text("DELETE FROM broker_connection"))

            migration.downgrade()
            insp = sa.inspect(conn)
            assert TABLES.isdisjoint(insp.get_table_names())
    engine.dispose()


def test_downgrade_refuses_when_broker_connection_has_rows():
    migration = _load()
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            conn.execute(
                sa.text(
                    "INSERT INTO broker_connection "
                    "(purpose, broker, source, environment, access_token_enc, status, automatic, history_status) "
                    "VALUES ('brokerage', 'SCHWAB', 'plaid', 'production', 'enc-token-placeholder', 'active', 1, 'partial')"
                )
            )

            with pytest.raises(
                RuntimeError,
                match=r"cannot downgrade h3brokersync: broker_connection holds 1 row\(s\); the stored tokens would be lost",
            ):
                migration.downgrade()

            insp = sa.inspect(conn)
            assert TABLES <= set(insp.get_table_names())
            rows = conn.execute(
                sa.text("SELECT broker, environment, access_token_enc FROM broker_connection")
            ).all()
            assert rows == [("SCHWAB", "production", "enc-token-placeholder")]
    engine.dispose()
