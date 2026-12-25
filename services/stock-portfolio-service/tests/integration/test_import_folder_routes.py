"""Folder runs, mail days and the extended summary over HTTP, following the folder job spec. Invented data only."""

import logging
from datetime import date, datetime, timedelta, timezone

import pytest

from app.models.import_batch import BrokerImportBatch, BrokerImportFolderRun, BrokerImportMailDay
from app.services import import_batch_service as service
from tests.import_batch_helpers import add_trade, buy, csv, deposit

URL = "/api/portfolio/imports/batches"
RUN = {
    "result": "ok", "error_kind": None, "files_seen": 2, "files_posted": 1, "files_known": 0, "files_skipped": 1,
    "files_failed": 0,
}
MONDAY = "2026-03-02"
FRIDAY = datetime(2026, 3, 6, 5, 0, tzinfo=timezone.utc)  # 00:00 in New York


@pytest.fixture
def at(monkeypatch):
    def move(now: datetime) -> None:
        monkeypatch.setattr(service, "_now", lambda: now)

    move(FRIDAY)
    return move


def _put(client, *days, **extra):
    return client.put(f"{URL}/mail-days", json={"days": list(days), **extra})


def _reminder(client):
    return client.get(f"{URL}/summary").json()["mail_reminder"]


def _reminds(days, first, last):
    return {"days": days, "first_day": first, "last_day": last}


# --- folder runs --------------------------------------------------------------------------------------------


def test_a_reported_run_is_stored_and_is_the_last_one_in_the_summary(client, db_session, at):
    assert client.get(f"{URL}/summary").json()["last_folder_run"] is None
    client.post(f"{URL}/folder-runs", json={**RUN, "result": "failed", "error_kind": "drive_listing"})

    response = client.post(f"{URL}/folder-runs", json=RUN)

    expected = {**RUN, "finished_at": "2026-03-06T05:00:00+00:00"}
    assert (response.status_code, response.json()) == (201, expected)
    stored = db_session.query(BrokerImportFolderRun).order_by(BrokerImportFolderRun.id).all()
    assert [(run.result, run.error_kind) for run in stored] == [("failed", "drive_listing"), ("ok", None)]
    assert (stored[1].files_posted, stored[1].files_skipped) == (1, 1)
    assert client.get(f"{URL}/summary").json()["last_folder_run"] == expected


@pytest.mark.parametrize("over", [
    {"file_name": "x"}, {"result": "latched"}, {"files_seen": -1}, {"files_seen": 10_001}, {"files_seen": "1"},
    {"files_seen": True}, {"files_failed": None}, {"error_kind": ""}, {"error_kind": "Upper"},
    {"error_kind": "with space"}, {"error_kind": "a" * 41}, {"error_kind": "line\n"},
    {"error_kind": "zzzt"}, {"error_kind": "portfolio_http_5000"}, {"error_kind": "drive_listing_zzzt"},
])
def test_a_run_report_with_anything_else_is_refused(client, db_session, over):
    assert client.post(f"{URL}/folder-runs", json={**RUN, **over}).status_code == 422
    assert db_session.query(BrokerImportFolderRun).count() == 0


def test_the_newest_200_runs_are_kept(client, db_session, at):
    for n in range(203):
        service.record_folder_run(
            db_session, result="ok", error_kind=None, counts={name: n for name in service.FOLDER_RUN_COUNTS}, now=FRIDAY
        )
    seen = [n for (n,) in db_session.query(BrokerImportFolderRun.files_seen).order_by(BrokerImportFolderRun.id)]
    assert seen == list(range(3, 203))


# --- mail days ----------------------------------------------------------------------------------------------


def test_the_same_day_twice_is_one_row(client, db_session, at):
    assert _put(client, MONDAY, MONDAY).json() == {"stored": 1, "known": 0, "ignored": 0}
    again = _put(client, MONDAY, "2026-03-03")
    assert (again.status_code, again.json()) == (200, {"stored": 1, "known": 1, "ignored": 0})
    days = [day for (day,) in db_session.query(BrokerImportMailDay.day).order_by(BrokerImportMailDay.day)]
    assert days == [date(2026, 3, 2), date(2026, 3, 3)]


@pytest.mark.parametrize("body", [
    {"days": [MONDAY], "subject": "x"}, {}, [MONDAY], {"days": MONDAY}, {"days": [MONDAY, "2026-02-30"]},
    {"days": [MONDAY, "20260303"]}, {"days": [MONDAY, "2026-03-03T00:00:00"]}, {"days": [MONDAY, 5]},
    {"days": [MONDAY] * 401},
])
def test_something_else_in_the_body_is_refused_and_nothing_is_stored(client, db_session, at, body):
    assert client.put(f"{URL}/mail-days", json=body).status_code == 422
    assert db_session.query(BrokerImportMailDay).count() == 0


def test_days_older_than_60_days_and_future_days_are_ignored(client, db_session, at):
    today = date(2026, 3, 6)
    sent = [today - timedelta(days=61), today - timedelta(days=60), today, today + timedelta(days=1)]
    assert _put(client, *(day.isoformat() for day in sent)).json() == {"stored": 2, "known": 0, "ignored": 2}


def test_the_new_routes_need_the_write_scope(client, at, monkeypatch):
    monkeypatch.setenv("PORTFOLIO_API_TOKENS", "job:job-test,viewer:viewer-test")
    monkeypatch.setenv("PORTFOLIO_TOKEN_SCOPES", "job=read,write; viewer=read")
    job, viewer = ({"Authorization": f"Bearer {name}-test"} for name in ("job", "viewer"))
    for method, path, body, good in (
        ("POST", "folder-runs", RUN, 201), ("PUT", "mail-days", {"days": [MONDAY]}, 200)
    ):
        assert client.request(method, f"{URL}/{path}", json=body).status_code == 401
        assert client.request(method, f"{URL}/{path}", json=body, headers=viewer).status_code == 403
        assert client.request(method, f"{URL}/{path}", json=body, headers=job).status_code == good


def test_log_lines_carry_results_and_counts_only(client, at, caplog):
    caplog.set_level(logging.INFO, logger=service.__name__)
    client.post(f"{URL}/folder-runs", json=RUN)
    _put(client, MONDAY)
    lines = [record.getMessage() for record in caplog.records if record.name == service.__name__]
    assert lines == [
        "import_batch.folder_run run_id=1 result=ok seen=2 posted=1 known=0 skipped=1 failed=0",
        "import_batch.mail_days stored=1 known=0 ignored=0",
    ]


# --- the reminder -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("now, reminder", [
    (datetime(2026, 3, 4, 15, 0, tzinfo=timezone.utc), None),                    # Wednesday
    (datetime(2026, 3, 6, 4, 59, tzinfo=timezone.utc), None),                    # still Thursday in New York
    (FRIDAY, _reminds(1, MONDAY, MONDAY)),
    (datetime(2026, 5, 1, 15, 0, tzinfo=timezone.utc), _reminds(1, MONDAY, MONDAY)),  # 60 days later
    (datetime(2026, 5, 2, 15, 0, tzinfo=timezone.utc), None),                    # 61 days later
])
def test_a_reminder_starts_after_three_market_days_and_ends_after_60_days(client, at, now, reminder):
    _put(client, MONDAY)
    at(now)
    assert _reminder(client) == reminder


def test_weekends_and_holidays_do_not_count_as_market_days(client, at):
    at(datetime(2026, 4, 8, 15, 0, tzinfo=timezone.utc))
    _put(client, "2026-04-02")  # Thursday before Good Friday; since then Monday and Tuesday have ended
    assert _reminder(client) is None
    at(datetime(2026, 4, 9, 15, 0, tzinfo=timezone.utc))
    assert _reminder(client) == _reminds(1, "2026-04-02", "2026-04-02")


def test_several_days_make_one_reminder(client, at):
    _put(client, MONDAY, "2026-03-03")
    at(datetime(2026, 3, 10, 15, 0, tzinfo=timezone.utc))
    assert _reminder(client) == _reminds(2, MONDAY, "2026-03-03")


def test_a_day_a_waiting_or_confirmed_batch_covers_is_not_in_the_reminder(client, db_session, at):
    _put(client, MONDAY, "2026-03-03", "2026-03-04")
    at(datetime(2026, 3, 11, 15, 0, tzinfo=timezone.utc))
    posted = client.post(URL, files={"file": ("invented.csv", csv(buy("2026/3/2"), deposit("2026/3/3")), "text/csv")})
    assert posted.status_code == 201
    batch = db_session.get(BrokerImportBatch, posted.json()["id"])

    for state in ("waiting", "confirmed"):
        batch.state = state
        db_session.commit()
        assert _reminder(client) == _reminds(1, "2026-03-04", "2026-03-04")
    batch.state = "rejected"
    db_session.commit()
    assert _reminder(client) == _reminds(3, MONDAY, "2026-03-04")


def test_a_day_the_ledger_has_reached_is_not_in_the_reminder(client, db_session, at):
    at(datetime(2026, 3, 11, 15, 0, tzinfo=timezone.utc))
    _put(client, MONDAY, "2026-03-03", "2026-03-04")
    add_trade(db_session, date(2026, 3, 5), broker="SCHWAB")
    assert _reminder(client)["days"] == 3
    add_trade(db_session, date(2026, 3, 3))
    assert _reminder(client) == _reminds(1, "2026-03-04", "2026-03-04")


def test_a_day_outside_the_market_calendar_is_left_out_and_the_summary_is_answered(client, at):
    at(datetime(2031, 1, 15, 15, 0, tzinfo=timezone.utc))
    _put(client, "2030-12-20", "2030-12-31")
    assert _reminder(client) == _reminds(1, "2030-12-20", "2030-12-20")


def test_the_summary_counts_the_waiting_batches_with_a_coverage_gap(client, db_session, at):
    at(datetime(2026, 3, 11, 15, 0, tzinfo=timezone.utc))
    add_trade(db_session, date(2026, 2, 20), symbol="YYYT")
    for symbol in ("A", "B"):
        client.post(URL, files={"file": ("invented.csv", csv(buy(symbol=symbol)), "text/csv")})
    assert client.get(f"{URL}/summary").json()["coverage_gaps"] == 2
    client.post(f"{URL}/1/reject")
    assert client.get(f"{URL}/summary").json()["coverage_gaps"] == 1
