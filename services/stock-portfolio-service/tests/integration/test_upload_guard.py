"""A broker that broker sync feeds takes no file uploads (``upload_guard``)."""

from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest

from app.models import portfolio as models
from app.models.broker_sync import BrokerConnection, BrokerSourceTransaction, BrokerSyncRun
from app.models.fx_rate import FXRate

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


def _posted_row(db, conn) -> None:
    run = BrokerSyncRun(connection_id=conn.id, kind="transactions", result="ok", complete_fetch=True)
    db.add(run)
    db.flush()
    db.add(BrokerSourceTransaction(
        connection_id=conn.id, source_transaction_id="src-invented-1", source_account_id="acct-invented-1",
        source_type="buy", kind="buy", amount=Decimal("125"), currency="USD", posting_date=date(2026, 6, 9),
        first_seen_run_id=run.id, last_seen_run_id=run.id, state="posted",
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
    assert "SCHWAB" in detail and f"connection {conn.id}" in detail and "Nothing was read" in detail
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
        response = _upload(client, filename)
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


def test_rows_that_broker_sync_posted_keep_uploads_shut_after_the_connection_stops_being_automatic(client, db_session):
    _rates(db_session)
    conn = _connection(db_session, automatic=False, status="unverified")
    _posted_row(db_session, conn)

    response = _upload(client)

    assert response.status_code == 409
    assert "broker sync posted" in _reason(response) and f"connection {conn.id}" in _reason(response)
    assert _ledger_rows(db_session) == (0, 0)


def test_staged_rows_alone_do_not_shut_uploads(client, db_session):
    _rates(db_session)
    conn = _connection(db_session, automatic=False, status="unverified")
    _posted_row(db_session, conn)
    db_session.query(BrokerSourceTransaction).update({"state": "staged"})
    db_session.commit()

    assert _upload(client).status_code == 200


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
    raw = b"symbol,type,quantity,price,trade_date,fee,tax\nZZZT,BUY,1,10,2026-06-08,0,0\n"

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
    raw = b"symbol,type,quantity,price,trade_date,fee,tax\nZZZT,BUY,1,10,2026-06-08,0,0\n"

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
