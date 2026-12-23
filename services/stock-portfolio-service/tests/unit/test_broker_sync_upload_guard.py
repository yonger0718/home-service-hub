from app.models import portfolio as models
from app.models.broker_sync import BrokerConnection
from app.services.broker_sync import upload_guard
from app.services.broker_sync.settings import file_upload_allowed_brokers


def _connection(db, broker, *, automatic=True) -> BrokerConnection:
    conn = BrokerConnection(
        purpose="brokerage", broker=broker, environment="production", status="active", automatic=automatic
    )
    db.add(conn)
    db.commit()
    return conn


def test_the_allow_list_is_a_set_of_upper_case_names():
    assert file_upload_allowed_brokers({}) == frozenset()
    assert file_upload_allowed_brokers({"BROKER_FILE_UPLOAD_ALLOWED": "  "}) == frozenset()
    assert file_upload_allowed_brokers({"BROKER_FILE_UPLOAD_ALLOWED": "schwab, IB ,,"}) == {"SCHWAB", "IB"}


def test_no_connection_means_no_refusal(db_session):
    assert upload_guard.refusals(db_session, {"SCHWAB", "IB", None, ""}, environ={}) == []


def test_one_refusal_per_synced_broker_in_name_order(db_session):
    schwab = _connection(db_session, "SCHWAB")
    ib = _connection(db_session, "IB")
    _connection(db_session, "FIRSTRADE", automatic=False)

    found = upload_guard.refusals(
        db_session, [models.Broker.SCHWAB, "ib", "FIRSTRADE", "TW_CATHAY"], environ={}
    )

    assert [(r.broker, r.connection_id, r.cause) for r in found] == [
        ("IB", ib.id, upload_guard.AUTOMATIC), ("SCHWAB", schwab.id, upload_guard.AUTOMATIC),
    ]
    assert all("Nothing was read from the file." in r.message for r in found)


def test_the_allow_list_takes_a_broker_out(db_session):
    _connection(db_session, "SCHWAB")
    ib = _connection(db_session, "IB")

    found = upload_guard.refusals(
        db_session, {"SCHWAB", "IB"}, environ={"BROKER_FILE_UPLOAD_ALLOWED": "schwab"}
    )

    assert [(r.broker, r.connection_id) for r in found] == [("IB", ib.id)]
