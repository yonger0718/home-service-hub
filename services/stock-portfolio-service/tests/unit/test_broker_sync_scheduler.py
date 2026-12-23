"""Unit tests for the broker_sync scheduler job registration and error handling."""

from __future__ import annotations

import logging
from unittest.mock import MagicMock

from app.services import scheduler as sched
from app.services.broker_sync.sync import SyncAllResult, SyncResult


def test_broker_sync_job_absent_when_flag_unset(monkeypatch):
    monkeypatch.setenv("SCHEDULER_ENABLED", "true")
    monkeypatch.delenv("BROKER_SYNC_ENABLED", raising=False)
    scheduler = sched.build_scheduler(MagicMock())
    assert scheduler.get_job("broker_sync") is None


def test_broker_sync_job_absent_when_scheduler_disabled(monkeypatch):
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("BROKER_SYNC_ENABLED", "true")
    scheduler = sched.build_scheduler(MagicMock())
    assert scheduler.get_job("broker_sync") is None


def test_broker_sync_job_registered_at_18_30_tw_when_enabled(monkeypatch):
    monkeypatch.setenv("SCHEDULER_ENABLED", "true")
    monkeypatch.setenv("BROKER_SYNC_ENABLED", "true")
    scheduler = sched.build_scheduler(MagicMock())
    job = scheduler.get_job("broker_sync")
    assert job is not None
    fields = {f.name: str(f) for f in job.trigger.fields}
    assert fields["hour"] == "18"
    assert fields["minute"] == "30"
    assert str(job.trigger.timezone) == "Asia/Taipei"


def test_run_broker_sync_missing_key_file_returns_failed_without_raising(
    tmp_path, monkeypatch, caplog
):
    monkeypatch.setenv("BROKER_TOKEN_KEY_FILE", str(tmp_path / "missing.key"))
    monkeypatch.setenv("PLAID_ENV", "sandbox")
    monkeypatch.setenv("PLAID_CLIENT_ID", "cid-test")
    monkeypatch.setenv("PLAID_SANDBOX_SECRET", "sec-test")

    with caplog.at_level(logging.INFO):
        result = sched.run_broker_sync(MagicMock())

    assert result == {"status": "failed", "error": "KeyFileError"}
    failed = [r for r in caplog.records if r.getMessage() == "broker_sync.failed error=KeyFileError"]
    assert len(failed) == 1
    assert failed[0].exc_info is None
    assert getattr(failed[0], "error", None) == "KeyFileError"


def test_run_broker_sync_success_logs_started_and_finished(monkeypatch, caplog):
    db = MagicMock()
    factory = MagicMock()
    factory.return_value.__enter__.return_value = db
    factory.return_value.__exit__.return_value = False

    fake_summary = SyncAllResult(
        results=(
            SyncResult(connection_id=1, result="ok", complete_fetch=True, holdings_result="ok"),
            SyncResult(connection_id=2, result="already_running"),
        ),
        login_rechecks=((3, "restored"), (4, "still_login_required")),
        reminders_sent=1,
    )
    monkeypatch.setattr("app.services.broker_sync.settings.build_cipher", lambda: MagicMock())
    monkeypatch.setattr("app.services.broker_sync.settings.build_client", lambda: MagicMock())
    monkeypatch.setattr("app.services.broker_sync.sync.sync_all", lambda *a, **kw: fake_summary)
    monkeypatch.setattr("app.services.broker_sync.notices.failure_lines", lambda db, results: [])
    monkeypatch.setattr("app.services.broker_sync.notices.waiting_lines", lambda db, results, environment: [])

    with caplog.at_level(logging.INFO):
        result = sched.run_broker_sync(factory)

    assert result == {
        "status": "ok",
        "total": 2,
        "ok_count": 1,
        "not_ready_count": 0,
        "already_running_count": 1,
        "error_count": 0,
        "login_rechecked": 2,
        "login_restored": 1,
        "consent_reminders": 1,
    }
    msgs = [r.getMessage() for r in caplog.records]
    assert "broker_sync.started" in msgs
    assert "broker_sync.finished total=2 ok=1 failed=0 waiting_lines=0" in msgs
