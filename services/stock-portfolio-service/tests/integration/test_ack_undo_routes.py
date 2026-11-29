"""復原 for 已處理 (#426): the ack returns a signed undo token; ``…/ack/undo`` clears that ack while nothing on the row moved.

The undo never writes an ack value from the request: it only clears the ack it reverses, so a forged or replayed token can
at most make an incident pending again. Fictional amounts and shas only.
"""
from __future__ import annotations

import base64
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.models.broker_account import BrokerAccount, BrokerEnum
from app.models.cathay_statement import CathayStatementDay
from app.services import ack_undo_token, broker_cathay_statement_service, sinopac_futures_statement_service as futures_svc
from app.services import broker_cathay_service
from tests.integration.test_cathay_statement_routes import _held
from tests.integration.test_futures_statement_import import daily, day_row, month_row, monthly

CATHAY = "/api/portfolio/imports/cathay-statement"
FUTURES = "/api/portfolio/imports/sinopac-futures-statement"
D = date(2026, 3, 9)


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    """Every _now() call is one second later, so each write leaves a distinct timestamp."""
    start = datetime(2026, 3, 20, 1, 0, tzinfo=timezone.utc)
    ticks = iter(range(10_000))
    clock = lambda: start + timedelta(seconds=next(ticks))  # noqa: E731
    monkeypatch.setattr(broker_cathay_statement_service, "_now", clock)
    monkeypatch.setattr(futures_svc, "_now", clock)


@pytest.fixture(autouse=True)
def _env(monkeypatch, db_session):
    monkeypatch.setenv("CASH_LEG_ENABLED", "true")
    monkeypatch.setitem(broker_cathay_service.NAME_TO_SYMBOL, "範例電子", ["9999"])
    db_session.add(BrokerAccount(
        broker=BrokerEnum.CATHAY, nickname="Cathay TWD", currency="TWD",
        opening_balance=Decimal("0"), opening_date=date(2026, 1, 1), is_active=True,
    ))
    db_session.commit()


def _flip(token: str) -> str:
    head, _, sig = token.partition(".")
    raw = bytearray(base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4)))
    raw[0] ^= 1
    return f"{head}.{base64.urlsafe_b64encode(bytes(raw)).decode().rstrip('=')}"


# --- 國泰 ------------------------------------------------------------------------------------


def _cathay_day(db, d=D) -> CathayStatementDay:
    db.expire_all()
    return db.query(CathayStatementDay).filter(CathayStatementDay.trade_date == d).one()


def _cathay_ack(client, d=D) -> str:
    response = client.post(f"{CATHAY}/days/{d.isoformat()}/ack")
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"trade_date", "ack_status", "undo_token"}
    return body["undo_token"]


def _cathay_undo(client, token, d=D):
    return client.post(f"{CATHAY}/days/{d.isoformat()}/ack/undo", json={"undo_token": token})


def _cathay_pending(client) -> list[str]:
    return [i["trade_date"] for i in client.get(f"{CATHAY}/pending").json()["items"]]


def test_cathay_undo_makes_the_day_pending_again(client, db_session):
    assert client.post(CATHAY, json=_held()).json()["outcome"] == "held"
    token = _cathay_ack(client)
    assert _cathay_pending(client) == []
    response = _cathay_undo(client, token)
    assert (response.status_code, response.json()) == (200, {})
    assert _cathay_pending(client) == [D.isoformat()]
    day = _cathay_day(db_session)
    assert (day.ack_sha256, day.ack_status, day.ack_at) == (None, None, None)
    assert _cathay_undo(client, token).status_code == 409  # undo twice: the row moved (ack_at)


def test_cathay_ack_and_undo_take_the_import_date_lock_first(client, monkeypatch):
    """AGENT-648 P1: the statement import reads the day under the per-date advisory lock with a plain SELECT, so an
    ack / undo that only held the row lock could commit between that read and the import's write. Both take the same
    date lock before they read the row (a no-op on SQLite; this pins the call and its order)."""
    client.post(CATHAY, json=_held())
    events: list[str] = []
    real_query = broker_cathay_statement_service.Session.query

    def lock(db, dates):
        events.append(f"lock:{','.join(d.isoformat() for d in dates)}")

    def query(self, *args, **kwargs):
        if args and args[0] is CathayStatementDay:
            events.append("read")
        return real_query(self, *args, **kwargs)

    monkeypatch.setattr(broker_cathay_statement_service, "lock_trade_dates", lock)
    monkeypatch.setattr(broker_cathay_statement_service.Session, "query", query)
    token = _cathay_ack(client)
    assert events[:2] == [f"lock:{D.isoformat()}", "read"]
    events.clear()
    assert _cathay_undo(client, token).status_code == 200
    assert events[:2] == [f"lock:{D.isoformat()}", "read"]


def test_cathay_undo_puts_the_earlier_ack_time_back(client, db_session):
    client.post(CATHAY, json=_held())
    _cathay_ack(client)
    first_at = _cathay_day(db_session).ack_at
    assert client.post(CATHAY, json=_held(sha="b" * 64)).json()["outcome"] == "held"  # a new version: pending again
    token = _cathay_ack(client)
    assert _cathay_undo(client, token).status_code == 200
    day = _cathay_day(db_session)
    assert (day.ack_sha256, day.ack_status) == (None, None)
    assert day.ack_at.replace(tzinfo=None) == first_at.replace(tzinfo=None)
    assert _cathay_pending(client) == [D.isoformat()]


def test_cathay_same_sha_resend_after_the_ack_refuses(client, db_session):
    client.post(CATHAY, json=_held())
    token = _cathay_ack(client)
    assert client.post(CATHAY, json=_held()).json()["outcome"] == "held"  # the daily re-post moves last_at
    response = _cathay_undo(client, token)
    assert (response.status_code, response.json()["message"]) == (409, "changed")
    assert _cathay_pending(client) == []  # nothing written


@pytest.mark.parametrize("mangle", ["flip", "other_date", "garbage", "other_process"])
def test_cathay_forged_tokens_refuse(client, db_session, monkeypatch, mangle):
    client.post(CATHAY, json=_held())
    client.post(CATHAY, json=_held(trade_date=date(2026, 3, 10)))
    token = _cathay_ack(client)
    target = D
    if mangle == "flip":
        token = _flip(token)
    elif mangle == "other_date":
        _cathay_ack(client, date(2026, 3, 10))
        target = date(2026, 3, 10)
    elif mangle == "garbage":
        token = "not-a-token"
    else:  # an API restart makes a new key: open tokens stop working
        monkeypatch.setattr(ack_undo_token, "_KEY", b"k" * 32)
    response = _cathay_undo(client, token, target)
    assert (response.status_code, response.json()["message"]) == (409, "changed")
    assert D.isoformat() not in _cathay_pending(client) and target.isoformat() not in _cathay_pending(client)


def test_cathay_undo_body_is_strict(client):
    client.post(CATHAY, json=_held())
    token = _cathay_ack(client)
    assert client.post(f"{CATHAY}/days/{D.isoformat()}/ack/undo", json={"undo_token": token, "x": 1}).status_code == 422
    assert client.post(f"{CATHAY}/days/{D.isoformat()}/ack/undo", json={"undo_token": "a" * 2049}).status_code == 422
    assert client.post(f"{CATHAY}/days/{D.isoformat()}/ack/undo", json={}).status_code == 422


def test_cathay_undo_of_a_missing_day_refuses(client):
    client.post(CATHAY, json=_held())
    token = _cathay_ack(client)
    assert _cathay_undo(client, token, date(2026, 3, 11)).status_code == 409


# --- 永豐期貨 --------------------------------------------------------------------------------


def _post(client, payload):
    response = client.post(FUTURES, json=payload.model_dump(mode="json"))
    assert response.status_code == 200, response.text
    return response.json()["outcome"]


def _ack(client, key, status) -> str:
    response = client.post(f"{FUTURES}/days/{key}/ack", params={"status": status})
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"undo_token"}
    return body["undo_token"]


def _undo(client, key, status, token):
    return client.post(f"{FUTURES}/days/{key}/ack/undo", params={"status": status}, json={"undo_token": token})


def _pending(client) -> list[tuple[str, str]]:
    return [(i["key"], i["status"]) for i in client.get(f"{FUTURES}/pending").json()["items"]]


def _prev_findings(client):
    _post(client, daily("2026-03-09", balance="100", deposits="100"))
    _post(client, daily("2026-03-10", prev="90", balance="100", deposits="10"))  # prev does not chain: findings


def test_futures_undo_findings_makes_it_pending_again(client, db_session):
    _prev_findings(client)
    token = _ack(client, "2026-03-10", "findings")
    assert _pending(client) == []
    response = _undo(client, "2026-03-10", "findings", token)
    assert (response.status_code, response.json()) == (200, {})
    assert _pending(client) == [("2026-03-10", "findings")]
    row = day_row(db_session, date(2026, 3, 10))
    assert (row.ack_findings_sha, row.ack_at) == (None, None)
    assert _undo(client, "2026-03-10", "findings", token).status_code == 409


@pytest.mark.parametrize("mangle", ["flip", "other_key", "other_process", "status"])
def test_futures_forged_tokens_refuse(client, db_session, monkeypatch, mangle):
    _prev_findings(client)
    token = _ack(client, "2026-03-10", "findings")
    key, status = "2026-03-10", "findings"
    if mangle == "flip":
        token = _flip(token)
    elif mangle == "other_key":
        key = "2026-03-09"
    elif mangle == "other_process":
        monkeypatch.setattr(ack_undo_token, "_KEY", b"k" * 32)
    else:
        status = "conflict"
    response = _undo(client, key, status, token)
    assert (response.status_code, response.json()["message"]) == (409, "changed")
    assert _pending(client) == []


def test_futures_cathay_token_refuses(client):
    client.post(CATHAY, json=_held())
    token = _cathay_ack(client)
    _prev_findings(client)
    _ack(client, "2026-03-10", "findings")
    assert _undo(client, "2026-03-10", "findings", token).status_code == 409


def _month_with_conflict_and_findings(client):
    _post(client, daily("2026-03-09", balance="50", deposits="50"))
    assert _post(client, monthly("2026-03", b="100")) == "imported"  # B 100 vs daily 50, M 100 vs 50: findings
    assert _post(client, monthly("2026-03", b="7", sha="f")) == "conflict"
    assert _pending(client) == [("2026-03", "conflict"), ("2026-03", "findings")]


def test_futures_two_acks_on_one_month(client, db_session):
    """AGENT-643: two acks share ack_at; the second's token cannot undo the first, and the first's token is stale."""
    _month_with_conflict_and_findings(client)
    first = _ack(client, "2026-03", "conflict")
    conflict_at = month_row(db_session, date(2026, 3, 1)).ack_at
    second = _ack(client, "2026-03", "findings")
    assert _undo(client, "2026-03", "conflict", second).status_code == 409  # replayed across status
    assert _undo(client, "2026-03", "conflict", first).status_code == 409  # the row moved after the first ack
    assert _pending(client) == []
    assert _undo(client, "2026-03", "findings", second).status_code == 200
    assert _pending(client) == [("2026-03", "findings")]
    row = month_row(db_session, date(2026, 3, 1))
    assert row.ack_status == "conflict" and row.ack_sha256 == row.last_sha256  # the conflict ack stays
    assert row.ack_findings_sha is None
    assert row.ack_at.replace(tzinfo=None) == conflict_at.replace(tzinfo=None)


def test_futures_conflict_undo_after_findings_change_refuses(client, db_session):
    _month_with_conflict_and_findings(client)
    token = _ack(client, "2026-03", "conflict")
    _post(client, daily("2026-03-10", prev="50", balance="100", deposits="50"))  # the month's findings change
    assert _undo(client, "2026-03", "conflict", token).status_code == 409


def test_futures_same_sha_conflict_resend_refuses(client, db_session):
    _month_with_conflict_and_findings(client)
    token = _ack(client, "2026-03", "conflict")
    assert _post(client, monthly("2026-03", b="7", sha="f")) == "conflict"  # the same other version again
    assert _undo(client, "2026-03", "conflict", token).status_code == 409


def test_futures_findings_back_to_the_same_set_refuses(client, db_session):
    """AGENT-643 re-check: findings A → none → A after the ack leave only findings_since moved."""
    _post(client, daily("2026-03-09", balance="50", deposits="50"))
    _post(client, monthly("2026-03", b="100"))  # A = diff:BM
    month = date(2026, 3, 1)
    sha_a = month_row(db_session, month).findings_sha
    token = _ack(client, "2026-03", "findings")
    _post(client, daily("2026-03-10", prev="50", balance="100", deposits="50"))  # B 100, M 100: no findings
    assert month_row(db_session, month).findings_sha is None
    _post(client, daily("2026-03-11", prev="100", balance="150", deposits="50"))  # B 150, M 150 vs 100: A again
    assert month_row(db_session, month).findings_sha == sha_a
    assert ("2026-03", "findings") not in _pending(client)  # acked A is A again: still acked
    assert _undo(client, "2026-03", "findings", token).status_code == 409


def test_futures_undo_body_is_strict(client):
    _prev_findings(client)
    token = _ack(client, "2026-03-10", "findings")
    url = f"{FUTURES}/days/2026-03-10/ack/undo"
    assert client.post(url, params={"status": "findings"}, json={"undo_token": token, "x": 1}).status_code == 422
    assert client.post(url, params={"status": "bogus"}, json={"undo_token": token}).status_code == 422
    assert client.post(url, json={"undo_token": token}).status_code == 422
    assert client.post(f"{FUTURES}/days/2026-3/ack/undo", params={"status": "findings"},
                       json={"undo_token": token}).status_code == 422
