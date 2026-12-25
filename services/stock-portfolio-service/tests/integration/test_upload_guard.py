"""A broker that broker sync feeds takes no file uploads (``upload_guard``)."""

from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest

from app.models import portfolio as models
from app.models.broker_sync import BrokerConnection, BrokerSourceTransaction, BrokerSyncRun
from app.models.fx_rate import FXRate
from tests.firstrade_files import import_file

FIXTURES = Path(__file__).parents[1] / "unit/fixtures"
CATHAY_CSV = "根據您篩選的結果\n".encode()


@pytest.fixture(autouse=True)
def _no_allow_list(monkeypatch):
    monkeypatch.delenv("BROKER_FILE_UPLOAD_ALLOWED", raising=False)


def _connection(db, broker="SCHWAB", *, automatic=True, environment="production", status="active") -> BrokerConnection:
    conn = BrokerConnection(
        purpose="brokerage", broker=broker, environment=environment, status=status, automatic=automatic,
    )
    db.add(conn)
    db.commit()
    return conn


def _fetched_row(db, conn, state="posted") -> None:
    run = BrokerSyncRun(connection_id=conn.id, kind="transactions", result="ok", complete_fetch=True)
    db.add(run)
    db.flush()
    db.add(BrokerSourceTransaction(
        connection_id=conn.id, source_transaction_id="src-invented-1", source_account_id="acct-invented-1",
        source_type="buy", kind="buy", amount=Decimal("125"), currency="USD", posting_date=date(2025, 12, 9),
        first_seen_run_id=run.id, last_seen_run_id=run.id, state=state,
        raw_json="{}" if state == "error" else None,
    ))
    db.commit()


def _rates(db) -> None:
    for offset in range(120):
        db.merge(FXRate(
            currency="USD", date=date(2026, 4, 1) + timedelta(days=offset),
            rate_to_twd=Decimal("31.42000000"), source="test",
        ))
    db.commit()


def _upload(client, filename="schwab_sample.csv", *, route="csv", raw=None, **params):
    raw = (FIXTURES / filename).read_bytes() if raw is None else raw
    return client.post(
        f"/api/portfolio/imports/{route}", params=params, files={"file": (filename, BytesIO(raw), "text/csv")}
    )


def _reason(response) -> str:
    return response.json()["message"]


def _ledger_rows(db) -> tuple[int, int]:
    return db.query(models.Transaction).count(), db.query(models.BrokerCashFlow).count()


@pytest.mark.parametrize("route", ["csv", "transactions"])
@pytest.mark.parametrize("dry_run", ["true", "false"])
def test_a_file_of_a_broker_with_an_automatic_connection_is_refused(client, db_session, route, dry_run):
    _rates(db_session)
    conn = _connection(db_session)

    response = _upload(client, route=route, dry_run=dry_run)

    assert response.status_code == 409
    detail = _reason(response)
    assert "SCHWAB" in detail and f"connection {conn.id}" in detail and "No ledger entries were written" in detail
    assert _ledger_rows(db_session) == (0, 0)


@pytest.mark.parametrize("status", ["login_required", "unverified", "pending"])
def test_the_refusal_does_not_depend_on_the_connections_status(client, db_session, status):
    _rates(db_session)
    _connection(db_session, status=status)

    assert _upload(client).status_code == 409
    assert _ledger_rows(db_session) == (0, 0)


def test_files_of_other_brokers_still_import(client, db_session):
    _rates(db_session)
    _connection(db_session)

    for filename, broker in [("ib_sample.csv", "IB"), ("firstrade_sample.csv", "FIRSTRADE")]:
        response = import_file(client, (FIXTURES / filename).read_bytes(), filename=filename)
        assert response.status_code == 200, response.text
        assert response.json()["created"] > 0
        assert db_session.query(models.Transaction).filter_by(broker=broker).count() > 0
    assert db_session.query(models.Transaction).filter_by(broker="SCHWAB").count() == 0


@pytest.mark.parametrize("environment, automatic", [("sandbox", False), ("production", False)])
def test_a_connection_that_feeds_nothing_leaves_uploads_open(client, db_session, environment, automatic):
    _rates(db_session)
    _connection(db_session, environment=environment, automatic=automatic)

    response = _upload(client)

    assert response.status_code == 200, response.text
    assert response.json()["created"] > 0


@pytest.mark.parametrize("state", ["staged", "posted", "review", "error", "ignored", "matched_existing"])
def test_rows_broker_sync_fetched_keep_uploads_shut_after_the_connection_stops_being_automatic(
    client, db_session, state
):
    _rates(db_session)
    conn = _connection(db_session, automatic=False, status="unverified")
    _fetched_row(db_session, conn, state)

    response = _upload(client)

    assert response.status_code == 409
    assert "broker sync fetched" in _reason(response) and f"connection {conn.id}" in _reason(response)
    assert _ledger_rows(db_session) == (0, 0)


def test_rows_fetched_through_a_sandbox_connection_do_not_shut_uploads(client, db_session):
    _rates(db_session)
    conn = _connection(db_session, automatic=False, environment="sandbox")
    _fetched_row(db_session, conn, "staged")

    assert _upload(client).status_code == 200


def test_rows_fetched_for_another_broker_do_not_shut_uploads(client, db_session):
    _rates(db_session)
    conn = _connection(db_session, broker="IB", automatic=False)
    _fetched_row(db_session, conn, "staged")

    assert _upload(client).status_code == 200
    assert _upload(client, "ib_sample.csv").status_code == 409


def test_a_first_posting_under_way_and_a_connection_that_loses_automatic_still_leave_the_file_refused(
    client, db_session
):
    """Review case: the first batch is being posted (nothing committed as posted yet), `verify` takes `automatic`
    away in the middle, a file arrives. The rows the posting works on are fetched rows: the file is refused."""
    _rates(db_session)
    conn = _connection(db_session)
    _fetched_row(db_session, conn, "staged")          # what the posting in flight is about to book
    conn.automatic = False                             # verify found another institution and committed
    conn.status = "unverified"
    db_session.commit()

    response = _upload(client)

    assert response.status_code == 409 and "broker sync fetched" in _reason(response)
    assert _ledger_rows(db_session) == (0, 0)


@pytest.mark.parametrize("value", ["SCHWAB", " schwab ", "IB, Schwab,"])
def test_the_allow_list_opens_a_named_broker(client, db_session, monkeypatch, value):
    _rates(db_session)
    _connection(db_session)
    monkeypatch.setenv("BROKER_FILE_UPLOAD_ALLOWED", value)

    response = _upload(client)

    assert response.status_code == 200, response.text
    assert db_session.query(models.Transaction).filter_by(broker="SCHWAB").count() > 0


@pytest.mark.parametrize("value", ["", "IB", "SCHWAB2", "*", "true"])
def test_the_allow_list_opens_nothing_else(client, db_session, monkeypatch, value):
    _rates(db_session)
    _connection(db_session)
    monkeypatch.setenv("BROKER_FILE_UPLOAD_ALLOWED", value)

    assert _upload(client).status_code == 409


def test_no_request_parameter_opens_a_refused_broker(client, db_session):
    _rates(db_session)
    _connection(db_session)

    response = _upload(client, allow="true", force="true", allow_synced_broker="true", override="SCHWAB")

    assert response.status_code == 409
    assert _ledger_rows(db_session) == (0, 0)


def test_a_file_with_the_brokers_header_and_no_usable_row_is_refused_too(client, db_session):
    _connection(db_session)
    header = (FIXTURES / "schwab_sample.csv").read_bytes().splitlines(keepends=True)[0]

    assert _upload(client, raw=header).status_code == 409


def test_a_cathay_file_is_refused_when_that_broker_is_synced(client, db_session):
    _connection(db_session, broker="TW_CATHAY")

    response = _upload(client, "cathay.csv", raw=CATHAY_CSV)

    assert response.status_code == 409
    assert "TW_CATHAY" in _reason(response)


def test_a_file_of_no_known_broker_is_refused_when_manual_entries_are_synced(client, db_session):
    _connection(db_session, broker="TW_MANUAL")
    raw = b"symbol,type,quantity,price,trade_date,fee,tax\nZZZT,BUY,1,10,2025-12-08,0,0\n"

    assert _upload(client, "plain.csv", raw=raw).status_code == 409
    assert _ledger_rows(db_session) == (0, 0)


@pytest.mark.parametrize("dry_run", ["true", "false"])
def test_a_flex_file_is_refused_when_its_broker_is_synced(client, db_session, dry_run):
    _rates(db_session)
    conn = _connection(db_session, broker="IB")
    raw = (FIXTURES / "ib_flex_sample.xml").read_bytes()

    response = client.post(
        "/api/portfolio/imports/ib-flex", params={"dry_run": dry_run},
        files={"file": ("flex.xml", BytesIO(raw), "application/xml")},
    )

    assert response.status_code == 409
    assert f"connection {conn.id}" in _reason(response)
    assert _ledger_rows(db_session) == (0, 0)


def test_a_flex_file_imports_while_another_broker_is_synced(client, db_session):
    _rates(db_session)
    _connection(db_session)
    raw = (FIXTURES / "ib_flex_sample.xml").read_bytes()

    response = client.post(
        "/api/portfolio/imports/ib-flex", files={"file": ("flex.xml", BytesIO(raw), "application/xml")}
    )

    assert response.status_code == 200, response.text


def test_the_refusal_is_logged_without_file_content(client, db_session, caplog):
    conn = _connection(db_session)

    with caplog.at_level("WARNING", logger="app.routers.imports"):
        _upload(client, dry_run="true")

    lines = [record.getMessage() for record in caplog.records if "file upload refused" in record.getMessage()]
    assert lines == [f"file upload refused: route=transactions broker=SCHWAB connection={conn.id} cause=automatic dry_run=True"]


def test_rows_a_parser_stamps_with_a_synced_broker_are_refused_whatever_the_file_looked_like(
    client, db_session, monkeypatch
):
    from app.services import import_service

    _rates(db_session)
    _connection(db_session)
    schwab = import_service.parse_transactions_csv((FIXTURES / "schwab_sample.csv").read_bytes())
    monkeypatch.setattr(import_service, "parse_transactions_csv", lambda raw, has_header=True: schwab)
    raw = b"symbol,type,quantity,price,trade_date,fee,tax\nZZZT,BUY,1,10,2025-12-08,0,0\n"

    response = _upload(client, "plain.csv", raw=raw)

    assert response.status_code == 409
    assert "SCHWAB" in _reason(response)
    assert _ledger_rows(db_session) == (0, 0)


def test_flex_rows_stamped_with_a_synced_broker_are_refused(client, db_session, monkeypatch):
    from app.services import broker_ib_flex_service

    _rates(db_session)
    _connection(db_session)
    parsed = broker_ib_flex_service.parse((FIXTURES / "ib_flex_sample.xml").read_bytes())
    for row in parsed.rows:
        row.payload["broker"] = models.Broker.SCHWAB
    monkeypatch.setattr(broker_ib_flex_service, "parse", lambda raw: parsed)

    response = client.post(
        "/api/portfolio/imports/ib-flex", files={"file": ("flex.xml", BytesIO(b"<x/>"), "application/xml")}
    )

    assert response.status_code == 409
    assert "SCHWAB" in _reason(response)
    assert _ledger_rows(db_session) == (0, 0)


def test_an_unreadable_flex_file_of_a_synced_broker_gets_the_refusal_not_a_parse_error(client, db_session):
    _connection(db_session, broker="IB")

    response = client.post(
        "/api/portfolio/imports/ib-flex", files={"file": ("flex.xml", BytesIO(b"not xml"), "application/xml")}
    )

    assert response.status_code == 409


# --- the way-in lock: a file import and the switch to broker sync never overlap ---------------------------


def _lock_free(db, broker="SCHWAB") -> bool:
    from app.services.broker_sync.locks import broker_way_in_lock

    with broker_way_in_lock(db, broker, exclusive=True) as free:
        return free


def test_no_file_gets_in_while_its_broker_is_being_switched_to_broker_sync(client, db_session):
    from app.services.broker_sync.locks import broker_way_in_lock

    _rates(db_session)
    with broker_way_in_lock(db_session, "SCHWAB", exclusive=True):
        refused = _upload(client)
        other = _upload(client, "ib_sample.csv")

    assert refused.status_code == 409
    assert "being switched to broker sync" in _reason(refused) and "No ledger entries were written" in _reason(refused)
    assert db_session.query(models.Transaction).filter_by(broker="SCHWAB").count() == 0
    assert other.status_code == 200, other.text
    assert _upload(client).status_code == 200  # the switch did not happen after all: the file is welcome again


def test_a_connection_cannot_become_automatic_while_a_file_of_its_broker_is_on_its_way_in(
    client, db_session, monkeypatch
):
    """The gap the check alone leaves: file passes the check, connection becomes automatic, sync posts, file commits."""
    from app.services import import_service
    from app.services.broker_sync.connections import preflight, verify
    from tests.unit.test_broker_sync_connections import (
        ACCESS_TOKEN, FakeTransport, _default_handler, _make_cipher, _make_source,
    )

    _rates(db_session)
    cipher = _make_cipher()
    source = _make_source(FakeTransport(_default_handler()), env="production")
    conn = preflight(db_session, cipher, broker="SCHWAB", environment="production")
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    conn.status = "unverified"
    db_session.commit()
    conn_id = conn.id
    seen = {}
    real_commit = import_service.commit_transactions

    def paused_commit(db, parsed, *, dry_run):
        # The file is past the check and not yet in the ledger: the moment a switch would slip through.
        during = verify(db, source, cipher, db.get(BrokerConnection, conn_id))
        seen["during"] = (during.status, during.automatic, during.automatic_reason)
        return real_commit(db, parsed, dry_run=dry_run)

    monkeypatch.setattr(import_service, "commit_transactions", paused_commit)

    first = _upload(client)

    assert first.status_code == 200, first.text
    assert first.json()["created"] > 0
    assert seen["during"][:2] == ("active", False) and "being imported" in seen["during"][2]
    db_session.expire_all()
    assert db_session.get(BrokerConnection, conn_id).automatic is False
    rows = db_session.query(models.Transaction).filter_by(broker="SCHWAB").count()
    assert rows == first.json()["created"] - db_session.query(models.BrokerCashFlow).filter_by(broker="SCHWAB").count()

    monkeypatch.setattr(import_service, "commit_transactions", real_commit)
    after = verify(db_session, source, cipher, db_session.get(BrokerConnection, conn_id))
    assert after.automatic is True

    second = _upload(client)
    assert second.status_code == 409 and f"connection {conn_id}" in _reason(second)
    assert db_session.query(models.Transaction).filter_by(broker="SCHWAB").count() == rows


@pytest.mark.parametrize("case", ["imported", "dry_run", "refused", "unreadable", "crashed"])
def test_every_way_out_of_an_import_gives_the_lock_back(client, db_session, monkeypatch, case):
    from app.services import import_service

    _rates(db_session)
    if case == "refused":
        _connection(db_session)
        assert _upload(client).status_code == 409
    elif case == "unreadable":
        header = (FIXTURES / "schwab_sample.csv").read_bytes().splitlines(keepends=True)[0]
        assert _upload(client, raw=header + b"not,a,row\n").status_code in (200, 400)
    elif case == "crashed":
        def boom(db, parsed, *, dry_run):
            raise RuntimeError("x")

        monkeypatch.setattr(import_service, "commit_transactions", boom)
        with pytest.raises(RuntimeError):
            _upload(client)
    else:
        assert _upload(client, dry_run="true" if case == "dry_run" else "false").status_code == 200

    assert _lock_free(db_session) is True


def test_a_flex_import_holds_and_gives_back_its_brokers_lock(client, db_session, monkeypatch):
    from app.services import broker_ib_flex_service
    from app.services.broker_sync.locks import broker_way_in_lock

    _rates(db_session)
    seen = {}
    real = broker_ib_flex_service.legacy_duplicates

    def watched(db, parsed, **kwargs):
        with broker_way_in_lock(db, "IB", exclusive=True) as free:
            seen["free_during"] = free
        return real(db, parsed, **kwargs)

    monkeypatch.setattr(broker_ib_flex_service, "legacy_duplicates", watched)
    raw = (FIXTURES / "ib_flex_sample.xml").read_bytes()
    with broker_way_in_lock(db_session, "IB", exclusive=True):
        busy = client.post(
            "/api/portfolio/imports/ib-flex", files={"file": ("flex.xml", BytesIO(raw), "application/xml")}
        )
    done = client.post(
        "/api/portfolio/imports/ib-flex", params={"legacy_until": "2026-12-31"},
        files={"file": ("flex.xml", BytesIO(raw), "application/xml")},
    )

    assert busy.status_code == 409 and "being switched" in _reason(busy)
    assert done.status_code == 200, done.text
    assert seen == {"free_during": False}
    assert _lock_free(db_session, "IB") is True


@pytest.mark.parametrize("route", ["csv", "ib-flex"])
def test_the_lock_is_given_back_by_the_handler_itself_not_by_garbage_collection(client, db_session, monkeypatch, route):
    from app.routers import imports as imports_router

    _rates(db_session)
    kept = []

    class Kept(imports_router._WayIn):
        def __init__(self):
            super().__init__()
            kept.append(self)  # a strong reference outlives the request

    monkeypatch.setattr(imports_router, "_WayIn", Kept)
    if route == "csv":
        assert _upload(client).status_code == 200
        broker = "SCHWAB"
    else:
        raw = (FIXTURES / "ib_flex_sample.xml").read_bytes()
        response = client.post(
            "/api/portfolio/imports/ib-flex", files={"file": ("flex.xml", BytesIO(raw), "application/xml")}
        )
        assert response.status_code == 200, response.text
        broker = "IB"

    assert len(kept) == 1 and kept[0].brokers == {broker}
    assert _lock_free(db_session, broker) is True


def test_two_imports_of_one_broker_do_not_shut_each_other_out(client, db_session, monkeypatch):
    from app.services import import_service
    from app.services.broker_sync.locks import broker_way_in_lock

    _rates(db_session)
    seen = {}
    real_commit = import_service.commit_transactions

    def watched(db, parsed, *, dry_run):
        with broker_way_in_lock(db, "SCHWAB", exclusive=False) as shared:
            seen["another_import_could_run"] = shared
        return real_commit(db, parsed, dry_run=dry_run)

    monkeypatch.setattr(import_service, "commit_transactions", watched)

    assert _upload(client).status_code == 200
    assert seen == {"another_import_could_run": True}
