"""``/api/portfolio/imports/batches`` over HTTP, following the scenarios of the import batch spec. Invented data only."""

from datetime import date
from io import BytesIO
from pathlib import Path

import pytest

from app.models.broker_sync import BrokerConnection
from app.models.import_batch import BrokerImportBatch
from app.services import import_batch_service as service
from app.services import import_service, post_import_orchestrator
from app.services.broker_sync.locks import broker_way_in_lock
from tests.import_batch_helpers import (
    NOW, UNSUPPORTED, add_rates, add_trade, buy, csv, deposit, import_directly, ledger_counts, other_tables,
)

URL = "/api/portfolio/imports/batches"
FIXTURES = Path(__file__).parents[1] / "unit/fixtures"


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr(service, "_now", lambda: NOW)
    monkeypatch.delenv("BROKER_FILE_UPLOAD_ALLOWED", raising=False)


def _post(client, *lines, raw=None, headers=None):
    raw = csv(*lines) if raw is None else raw
    return client.post(URL, files={"file": ("invented.csv", BytesIO(raw), "text/csv")}, headers=headers)


def _confirm(client, batch, *, headers=None, **over):
    body = {"file_sha256": batch["file_sha256"], "preview_digest": batch["preview_digest"], **over}
    return client.post(f"{URL}/{batch['id']}/confirm", json=body, headers=headers)


def test_a_new_file_becomes_a_waiting_batch_and_nothing_else_is_written(client, db_session, monkeypatch):
    monkeypatch.setattr(import_service, "_fetch_fx_history", lambda *a: pytest.fail("a rate source was asked"))
    before = other_tables(db_session)

    response = _post(client, buy(), buy(symbol="YYYT"), deposit())

    assert response.status_code == 201
    body = response.json()
    assert (body["state"], body["rows_new"], len(body["preview_digest"])) == ("waiting", 3, 64)
    assert [row["fx_pending"] for row in body["rows"]] == [True, True, True]
    assert "file_bytes" not in body
    assert other_tables(db_session) == before


def test_the_same_file_again_answers_the_same_batch_with_a_new_preview(client, db_session):
    add_rates(db_session)
    first = _post(client, buy(), deposit()).json()
    import_directly(db_session, buy())

    again = _post(client, buy(), deposit())

    assert again.status_code == 200
    assert (again.json()["id"], again.json()["rows_new"], again.json()["rows_duplicate"]) == (first["id"], 1, 1)
    assert db_session.query(BrokerImportBatch).count() == 1


def test_a_confirmed_file_again_answers_the_confirmed_batch_unchanged(client, db_session):
    add_rates(db_session)
    _confirm(client, _post(client, buy()).json())
    confirmed = client.get(URL).json()[0]

    again = _post(client, buy())

    assert again.status_code == 200
    rows = again.json().pop("rows")
    assert {k: v for k, v in again.json().items() if k != "rows"} == confirmed
    assert [row["outcome"] for row in rows] == ["new"]
    assert ledger_counts(db_session) == (1, 0)


@pytest.mark.parametrize("name", ["schwab_sample.csv", "ib_sample.csv", None])
def test_another_format_is_refused_and_not_kept(client, db_session, name):
    raw = (FIXTURES / name).read_bytes() if name else b"\xff\xfe not a csv"
    response = _post(client, raw=raw)
    assert (response.status_code, response.json()["detail"]) == (422, "not_firstrade")
    assert db_session.query(BrokerImportBatch).count() == 0


def test_a_file_over_the_limit_is_refused(client, db_session):
    assert _post(client, raw=csv(buy()) + b"\n" * (5 * 1024 * 1024)).status_code == 413
    assert db_session.query(BrokerImportBatch).count() == 0


def _connect(db):
    db.add(BrokerConnection(
        purpose="brokerage", broker="FIRSTRADE", environment="production", status="active", automatic=True
    ))
    db.commit()


def test_a_broker_with_an_automatic_connection_takes_no_batch_and_no_confirmation(client, db_session):
    add_rates(db_session)
    waiting = _post(client, buy()).json()
    _connect(db_session)

    for response in (_post(client, deposit()), _confirm(client, waiting)):
        assert (response.status_code, response.json()["detail"]) == (409, "broker_synced")
        assert "comes in through broker sync" in response.json()["message"]
    assert (db_session.query(BrokerImportBatch).count(), ledger_counts(db_session)) == (1, (0, 0))


def test_no_batch_gets_in_while_its_broker_is_being_switched(client, db_session):
    with broker_way_in_lock(db_session, "FIRSTRADE", exclusive=True):
        assert _post(client, buy()).json()["detail"] == "broker_switching"
    assert _post(client, buy()).status_code == 201


def test_a_mixed_file(client, db_session):
    add_rates(db_session)
    add_trade(db_session)
    body = _post(client, buy(), buy(symbol="YYYT"), deposit(), UNSUPPORTED).json()
    assert (body["rows_new"], body["rows_duplicate"], body["rows_flagged"]) == (2, 1, 1)
    assert [row["code"] for row in body["rows"] if row["outcome"] == "flagged"] == ["unsupported_row"]


def test_recent_rows_are_held(client):
    body = _post(client, buy("2026/3/9"), buy("2026/3/10"), buy("2026/3/11")).json()
    assert [row["outcome"] for row in body["rows"]] == ["new", "held", "held"]
    assert (body["rows_held"], body["held_from"]) == (2, "2026-03-10")


def test_a_gap_is_named_with_both_days(client, db_session):
    add_trade(db_session, date(2026, 2, 10))
    assert _post(client, buy("2026/2/20")).json()["warnings"] == [
        {"code": "coverage_gap", "previous_end": "2026-02-10", "first_day": "2026-02-20"}
    ]


def test_a_ledger_that_changed_in_between_answers_the_new_preview(client, db_session):
    add_rates(db_session)
    batch = _post(client, buy(), deposit()).json()
    import_directly(db_session, buy())

    response = _confirm(client, batch)

    assert (response.status_code, response.json()["detail"]) == (409, "preview_changed")
    assert (response.json()["batch"]["rows_new"], response.json()["batch"]["state"]) == (1, "waiting")
    assert ledger_counts(db_session) == (1, 0)
    assert client.get(f"{URL}/{batch['id']}").json() == response.json()["batch"]


def test_a_count_is_not_enough(client, db_session):
    add_rates(db_session)
    batch = _post(client, buy()).json()
    assert _confirm(client, batch, preview_digest="0" * 64).status_code == 409
    assert _confirm(client, batch, preview_digest="0" * 64, rows_new=1).status_code == 422
    assert client.post(f"{URL}/{batch['id']}/confirm", json={"rows_new": 1}).status_code == 422
    mismatch = _confirm(client, batch, file_sha256="0" * 64)
    assert (mismatch.status_code, mismatch.json()["detail"]) == (409, "file_mismatch")
    assert ledger_counts(db_session) == (0, 0)


def test_confirming_needs_the_confirm_scope(client, db_session, monkeypatch):
    add_rates(db_session)
    monkeypatch.setenv("PORTFOLIO_API_TOKENS", "host:host-test,owner:owner-test,viewer:viewer-test")
    monkeypatch.setenv("PORTFOLIO_TOKEN_SCOPES", "host=read,write; owner=read,write,confirm; viewer=read")
    host, owner, viewer = ({"Authorization": f"Bearer {name}-test"} for name in ("host", "owner", "viewer"))

    assert _post(client, buy(), headers=viewer).status_code == 403
    batch = _post(client, buy(), headers=host).json()
    refused = _confirm(client, batch, headers=host)
    assert (refused.status_code, refused.json()) == (403, {"detail": "scope"})
    assert ledger_counts(db_session) == (0, 0)
    assert _confirm(client, batch, headers=owner).status_code == 200
    other = _post(client, deposit(), headers=host).json()
    assert client.post(f"{URL}/{other['id']}/reject", headers=host).status_code == 200


def test_flagged_rows_do_not_block_and_stay_listed(client, db_session):
    add_rates(db_session)
    batch = _post(client, buy(), UNSUPPORTED, buy(symbol="YYYT")).json()

    response = _confirm(client, batch)

    assert response.status_code == 200
    assert (response.json()["state"], response.json()["rows_written"]) == ("confirmed", 2)
    assert ledger_counts(db_session) == (2, 0)
    rows = client.get(f"{URL}/{batch['id']}").json()["rows"]
    assert [(row["row"], row["outcome"]) for row in rows] == [(1, "new"), (2, "flagged"), (3, "new")]


def test_one_row_that_cannot_be_written_keeps_all_out(client, db_session):
    add_rates(db_session)
    batch = _post(client, buy(), buy(symbol="YYYT"), buy(symbol="XXXT", quantity="0")).json()
    assert batch["rows_new"] == 3

    response = _confirm(client, batch)

    assert (response.status_code, response.json()["detail"]) == (409, "write_failed")
    assert ledger_counts(db_session) == (0, 0)
    assert client.get(f"{URL}/{batch['id']}").json()["state"] == "waiting"


def test_a_missing_rate_keeps_all_out(client, db_session):
    batch = _post(client, buy()).json()
    response = _confirm(client, batch)
    assert (response.status_code, response.json()["detail"]) == (409, "fx_missing")
    assert ledger_counts(db_session) == (0, 0)


def test_a_confirmation_hints_and_starts_nothing(client, db_session, monkeypatch):
    add_rates(db_session)
    monkeypatch.setenv("POST_IMPORT_RECALC_ENABLED", "true")
    monkeypatch.setattr(post_import_orchestrator, "schedule_chain_sync", lambda *a, **k: pytest.fail("started"))
    status = client.get("/api/portfolio/imports/recalc/status").json()
    batch = _post(client, buy("2026/3/2"), buy("2026/3/6", symbol="YYYT")).json()

    follow_up = _confirm(client, batch).json()["follow_up"]

    assert follow_up["recalc_from"] == "2026-03-02"
    assert follow_up["closes_missing"][0] == {"symbol": "YYYT", "day": "2026-03-06"}
    assert len(follow_up["closes_missing"]) == 3 + 7
    assert client.get("/api/portfolio/imports/recalc/status").json() == status


def test_list_read_reject_and_summary(client):
    first = _post(client, buy(), deposit(), UNSUPPORTED).json()
    second = _post(client, buy(symbol="A"), buy(symbol="B"), buy(symbol="C"), buy("2026/3/11"), buy(quantity="x")).json()
    gone = _post(client, buy(symbol="D")).json()

    rejected = client.post(f"{URL}/{gone['id']}/reject")
    assert (rejected.status_code, rejected.json()["state"]) == (200, "rejected")
    again = client.post(f"{URL}/{gone['id']}/reject")
    assert (again.status_code, again.json()["detail"]) == (409, "not_waiting")

    listed = client.get(URL).json()
    assert [b["id"] for b in listed] == [gone["id"], second["id"], first["id"]]
    assert not {"file_bytes", "rows"} & set(listed[0])
    assert [b["id"] for b in client.get(URL, params={"state": "rejected"}).json()] == [gone["id"]]
    assert client.get(URL, params={"state": "other"}).status_code == 422
    assert client.get(f"{URL}/{first['id']}").json() == first
    assert client.get(f"{URL}/999").json()["detail"] == "not_found"
    assert client.get(f"{URL}/{2**31}").status_code == 422
    assert client.get(f"{URL}/summary").json() == {
        "waiting": 2, "rows_new": 5, "rows_flagged": 1, "rows_error": 1, "rows_held": 1,
        "coverage_gaps": 0, "last_folder_run": None, "mail_reminder": None,
    }


def test_an_empty_summary_is_all_zero(client):
    assert set(client.get(f"{URL}/summary").json().values()) == {0, None}


def test_no_route_undoes_a_batch(client):
    paths = [path for path in client.app.openapi()["paths"] if path.startswith(URL)]
    assert sorted(path.removeprefix(URL) for path in paths) == [
        "", "/folder-runs", "/mail-days", "/summary", "/{batch_id}", "/{batch_id}/confirm", "/{batch_id}/reject",
    ]
