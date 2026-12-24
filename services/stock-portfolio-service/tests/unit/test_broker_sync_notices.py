"""The lines the daily job writes for the alert rules: counts and codes, never row content."""

from __future__ import annotations

import logging
import subprocess
import sys
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.models.broker_sync import BrokerConnection, BrokerSourceTransaction, BrokerSyncRun
from app.services import scheduler as sched
from app.services.broker_sync import notices, posting
from app.services.broker_sync.sync import SyncAllResult, SyncResult

SERVICE_ROOT = Path(__file__).parents[2]


def _connection(db, broker="SCHWAB", *, automatic=True, environment="production", status="active") -> BrokerConnection:
    conn = BrokerConnection(
        purpose="brokerage", broker=broker, environment=environment, status=status, automatic=automatic,
    )
    db.add(conn)
    db.commit()
    return conn


def _rows(db, conn, *specs) -> None:
    """Each spec: (state, kind) or (state, kind, reason)."""
    run = BrokerSyncRun(connection_id=conn.id, kind="transactions", result="ok", complete_fetch=True)
    db.add(run)
    db.flush()
    for index, spec in enumerate(specs):
        state, kind, reason = (*spec, None)[:3]
        db.add(BrokerSourceTransaction(
            connection_id=conn.id, source_transaction_id=f"src-invented-{conn.id}-{run.id}-{index}",
            source_account_id="acct-invented-9", source_type=kind, kind=kind, symbol="ZZZT",
            quantity=Decimal("7"), price=Decimal("12.5"), amount=Decimal("87.5"), currency="USD",
            posting_date=date(2025, 12, 9), first_seen_run_id=run.id, last_seen_run_id=run.id,
            state=state, reason=reason, raw_json="{}" if state == "error" else None,
        ))
    db.commit()


def _ok(connection_id, **kwargs) -> SyncResult:
    return SyncResult(connection_id=connection_id, result="ok", complete_fetch=True, holdings_result="ok", **kwargs)


def test_the_postable_kinds_are_the_posting_modules():
    assert notices.POSTABLE_KINDS == posting.POSTABLE_KINDS


def test_a_whole_sync_writes_no_failure_line(db_session):
    conn = _connection(db_session)

    assert notices.failure_lines(db_session, [_ok(conn.id)]) == []


def test_a_sync_another_process_is_running_is_not_a_failure(db_session):
    conn = _connection(db_session)

    assert notices.failure_lines(db_session, [SyncResult(connection_id=conn.id, result="already_running")]) == []


@pytest.mark.parametrize(
    "result, tail",
    [
        (dict(result="error", error_code="INSTITUTION_DOWN"), "state=error error_code=INSTITUTION_DOWN"),
        (dict(result="error"), "state=error error_code=-"),
        (dict(result="not_ready", error_code="PRODUCT_NOT_READY"), "state=not_ready error_code=PRODUCT_NOT_READY"),
        (dict(result="no_enabled_accounts"), "state=no_enabled_accounts error_code=-"),
        (dict(result="skipped", reason="status=unverified"), "state=skipped error_code=status_unverified"),
        (dict(result="ok", complete_fetch=False, holdings_result="ok"), "state=incomplete error_code=-"),
        (
            dict(result="ok", complete_fetch=True, holdings_result="error", holdings_error_code="TimeoutError"),
            "state=holdings_error error_code=TimeoutError",
        ),
        (dict(result="ok", complete_fetch=True), "state=holdings_missing error_code=-"),
    ],
)
def test_anything_short_of_a_whole_sync_is_one_failure_line(db_session, result, tail):
    conn = _connection(db_session)

    lines = notices.failure_lines(db_session, [SyncResult(connection_id=conn.id, **result)])

    assert lines == [f"broker_sync.sync_failed connection_id={conn.id} broker=SCHWAB {tail}"]


def test_an_error_code_is_one_plain_token(db_session):
    conn = _connection(db_session)
    code = 'bad "code" with spaces\nand=more ' + "x" * 80

    (line,) = notices.failure_lines(db_session, [SyncResult(connection_id=conn.id, result="error", error_code=code)])

    token = line.rsplit("error_code=", 1)[1]
    assert len(token) == 64 and token.startswith("bad__code__with_spaces_and_more_x")
    assert "\n" not in line and '"' not in line


def test_no_rows_and_nothing_new_means_no_waiting_line(db_session):
    conn = _connection(db_session)
    _rows(db_session, conn, ("posted", "buy"), ("ignored", "fee"), ("matched_existing", "sell"))

    assert notices.waiting_lines(db_session, [_ok(conn.id)], environment="production") == []


def test_the_waiting_line_counts_rows_by_what_they_wait_for(db_session):
    conn = _connection(db_session)
    _rows(
        db_session, conn,
        ("staged", "buy"), ("staged", "sell"), ("staged", "deposit"),       # waiting 3
        ("staged", "dividend"), ("review", "buy", "looks like a ledger row"),  # other 2
        ("error", "buy", "quantity is not a number"),                       # error 1
        ("posted", "buy", "source changed"), ("posted", "sell"),            # posted_changed 1
    )

    lines = notices.waiting_lines(db_session, [_ok(conn.id, rows_new=4)], environment="production")

    assert lines == [
        f"broker_sync.rows_waiting connection_id={conn.id} broker=SCHWAB waiting=3 other=2 error=1 "
        "posted_changed=1 new=4"
    ]


def test_rows_seen_for_the_first_time_are_reported_once_even_when_nothing_else_waits(db_session):
    conn = _connection(db_session)

    assert notices.waiting_lines(db_session, [_ok(conn.id, rows_new=2)], environment="production") == [
        f"broker_sync.rows_waiting connection_id={conn.id} broker=SCHWAB waiting=0 other=0 error=0 "
        "posted_changed=0 new=2"
    ]
    assert notices.waiting_lines(db_session, [_ok(conn.id)], environment="production") == []


def test_waiting_rows_are_reported_also_when_the_sync_failed_or_did_not_run(db_session):
    conn = _connection(db_session)
    _rows(db_session, conn, ("staged", "buy"))
    expected = [
        f"broker_sync.rows_waiting connection_id={conn.id} broker=SCHWAB waiting=1 other=0 error=0 "
        "posted_changed=0 new=0"
    ]

    failed = [SyncResult(connection_id=conn.id, result="error", error_code="X")]
    assert notices.waiting_lines(db_session, failed, environment="production") == expected
    assert notices.waiting_lines(db_session, [], environment="production") == expected


def test_only_automatic_connections_of_the_jobs_environment_are_reported(db_session):
    automatic = _connection(db_session)
    manual = _connection(db_session, broker="IB", automatic=False)
    sandbox = _connection(db_session, broker="FIRSTRADE", automatic=False, environment="sandbox")
    for conn in (automatic, manual, sandbox):
        _rows(db_session, conn, ("staged", "buy"))

    production = notices.waiting_lines(db_session, [], environment="production")
    assert [line.split()[1] for line in production] == [f"connection_id={automatic.id}"]
    assert notices.waiting_lines(db_session, [], environment="sandbox") == []


def test_one_line_per_connection_in_id_order(db_session):
    first = _connection(db_session, broker="SCHWAB")
    second = _connection(db_session, broker="IB")
    _rows(db_session, second, ("staged", "buy"))
    _rows(db_session, first, ("error", "buy", "no currency"))

    lines = notices.waiting_lines(db_session, [], environment="production")

    assert [line.split()[1:3] for line in lines] == [
        [f"connection_id={first.id}", "broker=SCHWAB"], [f"connection_id={second.id}", "broker=IB"],
    ]


def test_the_lines_hold_nothing_from_a_row(db_session):
    conn = _connection(db_session)
    _rows(db_session, conn, ("staged", "buy"), ("error", "buy", "quantity is not a number"))

    text = " ".join(
        notices.waiting_lines(db_session, [_ok(conn.id, rows_new=1)], environment="production")
        + notices.failure_lines(db_session, [SyncResult(connection_id=conn.id, result="error", error_code="X")])
    )

    for secret in ("ZZZT", "87.5", "12.5", "acct-invented", "src-invented", "not a number"):
        assert secret not in text


# --- the scheduled job ------------------------------------------------------------------------------------


def _factory(db):
    @contextmanager
    def factory():
        yield db

    return factory


def _job(monkeypatch, db, summary: SyncAllResult, *, env="production"):
    source = MagicMock()
    source.env = env
    monkeypatch.setattr("app.services.broker_sync.settings.build_cipher", lambda: MagicMock())
    monkeypatch.setattr("app.services.broker_sync.settings.build_client", lambda: MagicMock())
    monkeypatch.setattr("app.services.broker_sync.plaid_source.PlaidSource", lambda client: source)
    monkeypatch.setattr("app.services.broker_sync.sync.sync_all", lambda *a, **kw: summary)
    return sched.run_broker_sync(_factory(db))


def test_the_job_logs_a_failure_line_a_waiting_line_and_the_finished_line(db_session, monkeypatch, caplog):
    conn = _connection(db_session)
    other = _connection(db_session, broker="IB")
    _rows(db_session, conn, ("staged", "buy"), ("staged", "dividend"))
    summary = SyncAllResult(results=(
        _ok(conn.id, rows_new=2), SyncResult(connection_id=other.id, result="error", error_code="INSTITUTION_DOWN"),
    ))

    with caplog.at_level(logging.INFO, logger="app.services.scheduler"):
        result = _job(monkeypatch, db_session, summary)

    assert result["status"] == "ok"
    logged = [(r.levelname, r.getMessage()) for r in caplog.records if r.getMessage().startswith("broker_sync.")]
    assert logged == [
        ("INFO", "broker_sync.started"),
        ("WARNING", f"broker_sync.sync_failed connection_id={other.id} broker=IB state=error error_code=INSTITUTION_DOWN"),
        ("INFO", f"broker_sync.rows_waiting connection_id={conn.id} broker=SCHWAB waiting=1 other=1 error=0 "
                 "posted_changed=0 new=2"),
        ("INFO", "broker_sync.finished total=2 ok=1 failed=1 waiting_lines=1"),
    ]


def test_a_sync_whose_holdings_fetch_failed_is_counted_as_failed_not_ok(db_session, monkeypatch, caplog):
    conn = _connection(db_session)
    half = SyncResult(
        connection_id=conn.id, result="ok", complete_fetch=True, holdings_result="error",
        holdings_error_code="INSTITUTION_DOWN",
    )
    running = SyncResult(connection_id=conn.id, result="already_running")

    with caplog.at_level(logging.INFO, logger="app.services.scheduler"):
        _job(monkeypatch, db_session, SyncAllResult(results=(half, running)))

    assert [r.getMessage() for r in caplog.records if r.getMessage().startswith("broker_sync.")] == [
        "broker_sync.started",
        f"broker_sync.sync_failed connection_id={conn.id} broker=SCHWAB state=holdings_error error_code=INSTITUTION_DOWN",
        "broker_sync.finished total=2 ok=0 failed=1 waiting_lines=0",
    ]


def test_a_quiet_day_logs_only_started_and_finished(db_session, monkeypatch, caplog):
    conn = _connection(db_session)

    with caplog.at_level(logging.INFO, logger="app.services.scheduler"):
        _job(monkeypatch, db_session, SyncAllResult(results=(_ok(conn.id),)))

    assert [r.getMessage() for r in caplog.records if r.getMessage().startswith("broker_sync.")] == [
        "broker_sync.started", "broker_sync.finished total=1 ok=1 failed=0 waiting_lines=0",
    ]


def test_a_job_that_cannot_start_says_which_error_in_the_text(monkeypatch, caplog):
    def boom():
        raise RuntimeError("secret detail that must not be logged")

    monkeypatch.setattr("app.services.broker_sync.settings.build_cipher", boom)

    with caplog.at_level(logging.INFO, logger="app.services.scheduler"):
        result = sched.run_broker_sync(MagicMock())

    assert result == {"status": "failed", "error": "RuntimeError"}
    messages = [r.getMessage() for r in caplog.records if r.getMessage().startswith("broker_sync.")]
    assert messages == ["broker_sync.started", "broker_sync.failed error=RuntimeError"]
    assert "secret detail" not in caplog.text


def test_a_notice_query_that_fails_is_a_failed_job_not_a_dead_scheduler(db_session, monkeypatch, caplog):
    conn = _connection(db_session)
    monkeypatch.setattr(notices, "waiting_lines", MagicMock(side_effect=RuntimeError("x")))

    with caplog.at_level(logging.INFO, logger="app.services.scheduler"):
        result = _job(monkeypatch, db_session, SyncAllResult(results=(_ok(conn.id),)))

    assert result == {"status": "failed", "error": "RuntimeError"}
    assert "broker_sync.failed error=RuntimeError" in [r.getMessage() for r in caplog.records]


def test_the_daily_job_never_loads_the_posting_module():
    """The job stages and reports. Posting stays a command a person runs.

    A fresh interpreter runs the whole job (the real `sync_all` and the real notice queries, on an empty
    database, with the outside world replaced) and then looks at what got imported on the way.
    """
    code = """
import sys
from contextlib import contextmanager
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
import app.models  # noqa: F401 - every table
from app.database import Base
from app.services import scheduler
from app.services.broker_sync import plaid_source, settings

engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
Base.metadata.create_all(bind=engine)
Session = sessionmaker(bind=engine)

@contextmanager
def factory():
    db = Session()
    try:
        yield db
    finally:
        db.close()

class Source:
    env = "production"

settings.build_cipher = lambda: object()
settings.build_client = lambda: object()
plaid_source.PlaidSource = lambda client: Source()
result = scheduler.run_broker_sync(factory)
assert result["status"] == "ok", result
loaded = sorted(name for name in sys.modules if name.endswith("broker_sync.posting"))
assert not loaded, loaded
assert "app.services.broker_sync.notices" in sys.modules and "app.services.broker_sync.sync" in sys.modules
print("clean")
"""
    env = {
        "PATH": "/usr/bin:/bin", "PYTHONPATH": f"{SERVICE_ROOT}:{SERVICE_ROOT.parent / 'shared-python-lib'}",
        "POSTGRES_USER": "1", "POSTGRES_PASSWORD": "1", "POSTGRES_HOST": "1", "POSTGRES_PORT": "1", "STOCK_DB": "1",
        "SCHEDULER_ENABLED": "false",
    }
    done = subprocess.run([sys.executable, "-c", code], cwd=SERVICE_ROOT, env=env, capture_output=True, text=True)

    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip().endswith("clean")
