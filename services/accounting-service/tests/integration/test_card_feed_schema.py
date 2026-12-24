"""The card feed tables: migration up and down, and the rules the database itself keeps."""
import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.models import FeedConnection, FeedConnectionAccount, FeedEnvironmentImmutable, FeedSyncRun, FeedTransaction
from tests.helpers import make_account

FEED_TABLES = {"feed_connection", "feed_connection_account", "feed_sync_run", "feed_sync_raw", "feed_transaction"}
PREVIOUS_HEAD = "c8e3f1a7b4d2"
HEAD = "e6a2c9d4f1b8"
FUNCTION = "fn_feed_connection_environment_immutable"


def _state(url) -> tuple[set[str], str, int]:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            functions = conn.execute(
                text("SELECT count(*) FROM pg_proc WHERE proname = :n"), {"n": FUNCTION}
            ).scalar_one()
        return FEED_TABLES & set(inspect(engine).get_table_names()), version, functions
    finally:
        engine.dispose()


def test_upgrade_downgrade_upgrade(database_factory, alembic_config):
    url = database_factory()
    config = alembic_config(url)
    command.upgrade(config, "head")
    assert _state(url) == (FEED_TABLES, HEAD, 1)

    command.downgrade(config, PREVIOUS_HEAD)
    assert _state(url) == (set(), PREVIOUS_HEAD, 0)

    command.upgrade(config, "head")
    assert _state(url) == (FEED_TABLES, HEAD, 1)


def test_downgrade_is_refused_once_a_connection_exists(database_factory, alembic_config):
    url = database_factory()
    config = alembic_config(url)
    command.upgrade(config, "head")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO feed_connection (label, environment, access_token_enc) "
            "VALUES ('Vellmoor Card', 'sandbox', 'gAAAA-invented-ciphertext')"
        ))
    engine.dispose()

    with pytest.raises(RuntimeError, match="feed_connection holds 1 row") as caught:
        command.downgrade(config, PREVIOUS_HEAD)

    assert "invented-ciphertext" not in str(caught.value)
    assert _state(url) == (FEED_TABLES, HEAD, 1)
    engine = create_engine(url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM feed_connection")).scalar_one() == 1
    engine.dispose()


def _connection(db, **fields) -> FeedConnection:
    connection = FeedConnection(**{"label": "Vellmoor Card", "environment": "sandbox", **fields})
    db.add(connection)
    db.flush()
    return connection


def test_defaults_of_a_new_connection(db_session):
    connection = _connection(db_session)
    db_session.refresh(connection)
    assert (connection.purpose, connection.source, connection.status, connection.automatic) == (
        "credit_card", "plaid", "pending", False)
    assert (connection.history_status, connection.sync_cursor) == ("partial", None)


def test_the_environment_cannot_be_changed(db_session):
    connection = _connection(db_session)
    db_session.commit()

    with pytest.raises(FeedEnvironmentImmutable):
        connection.environment = "production"
    connection.environment = "sandbox"  # writing the same value is not a change

    with pytest.raises(DBAPIError, match="environment is immutable"):
        db_session.execute(text("UPDATE feed_connection SET environment = 'production'"))
    db_session.rollback()
    db_session.execute(text("UPDATE feed_connection SET status = 'active'"))  # other columns are free
    db_session.commit()
    assert db_session.get(FeedConnection, connection.id).environment == "sandbox"


@pytest.mark.parametrize("fields, constraint", [
    ({"environment": "sandbox", "automatic": True}, "ck_feed_connection_automatic_env"),
    ({"environment": "development"}, "ck_feed_connection_environment"),
    ({"status": "ready"}, "ck_feed_connection_status"),
    ({"purpose": "brokerage"}, "ck_feed_connection_purpose"),
    ({"history_status": "done"}, "ck_feed_connection_history_status"),
])
def test_connection_rules(db_session, fields, constraint):
    with pytest.raises(IntegrityError, match=constraint):
        _connection(db_session, **fields)


def test_a_production_connection_can_be_automatic(db_session):
    assert _connection(db_session, environment="production", automatic=True).id is not None


def test_an_account_is_enabled_only_with_a_ledger_account_and_one_feed_per_ledger_account(db_session):
    connection = _connection(db_session)
    card = make_account(db_session, name="Vellmoor Card", currency="USD", is_credit=True)

    def account(source_id, **fields):
        row = FeedConnectionAccount(connection_id=connection.id, source_account_id=source_id, **fields)
        db_session.add(row)
        return row

    account("acct-card-vell-01", ledger_account_id=card.id, enabled=True)
    account("acct-card-vell-02", ledger_account_id=card.id, enabled=False)  # mapped but off: allowed
    db_session.commit()

    for fields, constraint in (
        ({"enabled": True}, "ck_feed_connection_account_mapped"),
        ({"enabled": True, "ledger_account_id": card.id}, "uq_feed_connection_account_ledger_enabled"),
    ):
        account("acct-card-vell-03", **fields)
        with pytest.raises(IntegrityError, match=constraint):
            db_session.flush()
        db_session.rollback()

    db_session.add(FeedConnectionAccount(connection_id=connection.id, source_account_id="acct-card-vell-01"))
    with pytest.raises(IntegrityError, match="uq_feed_connection_account_source_id"):
        db_session.flush()


def _row(connection, run, tx_id="tx-1", **fields) -> FeedTransaction:
    base = {
        "connection_id": connection.id, "provider_transaction_id": tx_id, "provider_account_id": "acct-card-vell-01",
        "pending": False, "state": "staged", "amount": "-5.00", "currency": "USD", "provider_date": "2026-03-01",
        "first_seen_run_id": run.id, "last_seen_run_id": run.id,
    }
    row = {**base, **fields}
    row.setdefault("provider_pending", row["pending"])
    return FeedTransaction(**row)


@pytest.mark.parametrize("fields, constraint", [
    ({"pending": True, "state": "pending", "ledger_entry_id": 7}, "ck_feed_transaction_pending_unlinked"),
    ({"pending": True, "state": "staged"}, "ck_feed_transaction_pending_state"),
    ({"pending": False, "state": "pending"}, "ck_feed_transaction_pending_state"),
    ({"pending": True, "state": "pending", "provider_pending": False}, "ck_feed_transaction_provider_pending"),
    ({"superseded_by": -1}, "ck_feed_transaction_superseded_pending"),
    ({"amount": None}, "ck_feed_transaction_complete"),
    ({"currency": None, "state": "matched"}, "ck_feed_transaction_complete"),
    ({"state": "posted"}, "ck_feed_transaction_state"),
])
def test_transaction_rules(db_session, fields, constraint):
    connection = _connection(db_session)
    run = FeedSyncRun(connection_id=connection.id)
    db_session.add(run)
    db_session.flush()
    db_session.add(_row(connection, run, **fields))
    with pytest.raises(IntegrityError, match=constraint):
        db_session.flush()


def test_a_provider_transaction_is_stored_once_per_connection(db_session):
    first, second = _connection(db_session), _connection(db_session, label="Orrin Card")
    runs = [FeedSyncRun(connection_id=first.id), FeedSyncRun(connection_id=second.id)]
    db_session.add_all(runs)
    db_session.flush()
    db_session.add_all([_row(first, runs[0]), _row(second, runs[1]), _row(first, runs[0], amount=None, state="review")])
    with pytest.raises(IntegrityError, match="uq_feed_transaction_provider_id"):
        db_session.flush()
