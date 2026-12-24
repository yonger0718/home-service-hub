"""The card feed command line, with a scripted provider and the test database."""
import io

import pytest
from shared_lib.plaid_link.cipher import TokenCipher, generate_key_file
from sqlalchemy.orm import sessionmaker

from app.cli import card_feed as cli
from app.models import FeedConnection, FeedSyncRun
from tests.card_feed_fakes import ACCESS_TOKEN, FakeFeed, api_error, make_source, page, tx
from tests.integration.test_card_feed_sync import make_connection


@pytest.fixture()
def cipher(tmp_path):
    key = tmp_path / "feed.key"
    generate_key_file(str(key))
    return TokenCipher.from_key_file(str(key))


@pytest.fixture()
def run_cli(pg_engine, db_session, cipher):
    def run(*argv, feed=None, env="sandbox", environ=None, **kwargs):
        out = io.StringIO()
        feed = feed if feed is not None else FakeFeed()
        code = cli.main(
            list(argv), db_factory=sessionmaker(bind=pg_engine, autoflush=False), source=make_source(feed, env),
            cipher=cipher, environ=environ or {}, out=out, **kwargs,
        )
        db_session.expire_all()
        return code, out.getvalue(), feed

    return run


def test_every_command_names_the_database_first(run_cli, pg_engine):
    for argv in (["status"], ["run-scheduled"], ["sync", "--connection", "99"]):
        _code, text, _feed = run_cli(*argv)
        assert text.splitlines()[0].startswith(f"database: {pg_engine.url.database} @ ")


def test_status_shows_connections_accounts_and_counts_but_no_secret_and_no_transaction(run_cli, db_session, cipher):
    assert run_cli("status")[1].splitlines()[1:] == ["scheduled sync: disabled", "no connections"]

    connection = make_connection(db_session, cipher)
    run_cli("sync", "--connection", str(connection.id), feed=FakeFeed(page(
        [tx("tx-1", 5, "2026-03-01"), tx("tx-2", 8, "2026-01-15"), tx("tx-p1", 3, "2026-03-04", pending=True)],
        removed=["tx-2"], cursor="cursor-01")))
    code, text, feed = run_cli("status", environ={"CARD_FEED_SYNC_ENABLED": "1"})

    assert code == 0 and feed.requests == []
    assert "scheduled sync: enabled" in text
    assert f"connection {connection.id}: Vellmoor Card [sandbox] status=active automatic=no history=partial" in text
    assert "provider_history=HISTORICAL_UPDATE_COMPLETE cursor=yes" in text
    assert "Vellmoor Rewards (..0101) credit/credit card enabled=yes ledger_account=" in text
    assert "rows: 3 earliest=2026-01-15 removed=1 states: pending=1 staged=2" in text
    for hidden in (ACCESS_TOKEN, "item-invented", connection.access_token_enc, "cursor-01", "Quillfern", "tx-1"):
        assert hidden not in text


def test_sync_runs_one_connection_and_reports_counts(run_cli, db_session, cipher):
    connection = make_connection(db_session, cipher)
    code, text, _ = run_cli("sync", "--connection", str(connection.id),
                            feed=FakeFeed(page([tx("tx-1", 5, "2026-03-01")], cursor="cursor-01")))
    assert code == 0
    assert text.splitlines()[-1] == (
        f"connection {connection.id}: ok pages=1 added=1 modified=0 removed=0 skipped=0 unreadable=0 "
        "provider_history=HISTORICAL_UPDATE_COMPLETE")

    code, text, _ = run_cli("sync", "--connection", str(connection.id),
                            feed=FakeFeed(api_error("ITEM_LOGIN_REQUIRED", "ITEM_ERROR")))
    assert code == 1 and text.splitlines()[-1].endswith("(ITEM_LOGIN_REQUIRED)") and ACCESS_TOKEN not in text

    code, text, _ = run_cli("sync", "--connection", "99")
    assert code == 2 and text.splitlines()[-1] == "connection 99 not found"


def test_sync_can_wait_for_the_provider(run_cli, db_session, cipher):
    connection = make_connection(db_session, cipher)
    naps = []
    code, text, _ = run_cli(
        "sync", "--connection", str(connection.id), "--wait", sleep=naps.append,
        feed=FakeFeed(page(cursor="", status="NOT_READY"), page(cursor="cursor-01", status="INITIAL_UPDATE_COMPLETE")),
    )
    assert code == 0 and naps == [5] and "provider not ready; next look in 5s" in text


def test_sync_refuses_a_connection_of_another_environment(run_cli, db_session, cipher):
    connection = make_connection(db_session, cipher, environment="production")
    code, text, feed = run_cli("sync", "--connection", str(connection.id))
    assert code == 2 and "is a production connection" in text and feed.requests == []


def test_run_scheduled_does_nothing_until_it_is_switched_on(pg_engine, db_session, cipher):
    make_connection(db_session, cipher, environment="production", automatic=True)
    out = io.StringIO()
    # No source, no cipher, no credentials and no key file setting: it must not need any of them.
    code = cli.main(["run-scheduled"], db_factory=sessionmaker(bind=pg_engine), environ={}, out=out)

    assert code == 0 and out.getvalue().splitlines()[-1].startswith("scheduled sync is disabled")
    assert db_session.query(FeedSyncRun).count() == 0


def test_run_scheduled_syncs_the_automatic_connections_when_on(run_cli, db_session, cipher):
    connection = make_connection(db_session, cipher, environment="production", automatic=True)
    manual = make_connection(db_session, cipher, environment="production", label="Manual", accounts=("acct-m-03",))
    on = {"CARD_FEED_SYNC_ENABLED": "true"}
    code, text, feed = run_cli("run-scheduled", env="production", environ=on,
                               feed=FakeFeed(page([tx("tx-1", 5, "2026-03-01")], cursor="cursor-01")))

    assert code == 0 and len(feed.requests) == 1 and text.splitlines()[-1] == "total=1 ok=1 failed=0"
    assert db_session.get(FeedConnection, connection.id).sync_cursor == "cursor-01"
    assert db_session.get(FeedConnection, manual.id).last_sync_at is None

    code, text, _ = run_cli("run-scheduled", env="production", environ=on,
                            feed=FakeFeed(api_error("INTERNAL_SERVER_ERROR", "API_ERROR", 500)))
    assert code == 1 and text.splitlines()[-1] == "total=1 ok=0 failed=1"


def test_missing_settings_are_named_without_a_traceback(pg_engine, db_session, cipher):
    connection = make_connection(db_session, cipher)
    out = io.StringIO()
    code = cli.main(["sync", "--connection", str(connection.id)], db_factory=sessionmaker(bind=pg_engine),
                    environ={"PLAID_ENV": "sandbox"}, out=out)
    last = out.getvalue().splitlines()[-1]
    assert code == 2 and last == "error: missing required environment variable: PLAID_CLIENT_ID"


def test_an_unexpected_error_shows_its_class_and_nothing_else(run_cli, db_session, cipher, monkeypatch, capsys):
    connection = make_connection(db_session, cipher)
    planted = "access-sandbox-9a8b7c6d-planted-token"

    def boom(*_args, **_kwargs):
        raise RuntimeError(f"could not use {planted} for QUILLFERN BOOKS 0042")

    monkeypatch.setattr(cli, "sync_connection", boom)
    code, text, _feed = run_cli("sync", "--connection", str(connection.id))
    captured = capsys.readouterr()

    assert code == 1 and text.splitlines()[-1] == "error: RuntimeError"
    for shown in (text, captured.out, captured.err):
        assert planted not in shown and "QUILLFERN" not in shown and "Traceback" not in shown

    monkeypatch.setattr(cli, "sync_all", boom)
    code, text, _feed = run_cli("run-scheduled", env="production", environ={"CARD_FEED_SYNC_ENABLED": "1"})
    assert code == 1 and text.splitlines()[-1] == "error: RuntimeError" and planted not in text
