"""GET /api/portfolio/broker-cash-flows/rows: the stored broker cash rows, read only. Invented data only."""
import logging
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import event

from app.models import portfolio as models

ROWS = "/api/portfolio/broker-cash-flows/rows"
ITEM_KEYS = {"id", "broker", "date", "type", "amount", "currency", "note", "symbol", "created_at"}


def _row(db, broker, day, type_, amount, note=None, currency="USD", fingerprint=None, symbol=None):
    row = models.BrokerCashFlow(
        broker=broker, date=day, type=type_, amount=Decimal(amount), currency=currency,
        fx_rate_to_twd=Decimal("30.12345678"), note=note, import_fingerprint=fingerprint, symbol=symbol,
    )
    db.add(row)
    db.commit()
    return row.id


@pytest.fixture
def seeded(db_session):
    """Seven rows over three brokers; two pairs share a day, so the id decides their order."""
    return {
        "ft_deposit": _row(db_session, "FIRSTRADE", date(2031, 3, 3), "deposit", "500", "invented wire", fingerprint="0000-fp-a"),
        "ft_dividend": _row(db_session, "FIRSTRADE", date(2031, 3, 10), "dividend_cash", "12.3456", "INVENTED FUND CASH DIV"),
        "ft_tax": _row(
            db_session, "FIRSTRADE", date(2031, 3, 10), "fee", "-3.7", "TAX WITHHELD ON: INVENTED FUND CASH DIV",
            symbol="ZZZT",
        ),
        "ft_interest": _row(db_session, "FIRSTRADE", date(2031, 3, 17), "interest", "0.05"),
        "ib_deposit": _row(db_session, "IB", date(2031, 3, 10), "deposit", "2000", "invented transfer"),
        "ib_withdrawal": _row(db_session, "IB", date(2031, 3, 20), "withdrawal", "-150"),
        "schwab_deposit": _row(db_session, "SCHWAB", date(2031, 2, 1), "deposit", "75.5"),
    }


def _ids(response):
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


def test_no_rows_answers_an_empty_page(client):
    response = client.get(ROWS)
    assert response.status_code == 200
    assert response.json() == {"items": [], "total": 0, "offset": 0, "limit": 50}


def test_an_item_carries_the_agreed_fields_and_nothing_else(client, seeded):
    body = client.get(ROWS, params={"broker": "FIRSTRADE", "type": "fee"}).json()
    assert body["total"] == 1
    item = body["items"][0]
    assert set(item) == ITEM_KEYS
    assert item["id"] == seeded["ft_tax"]
    assert item["broker"] == "FIRSTRADE"
    assert item["date"] == "2031-03-10"
    assert item["type"] == "fee"
    assert item["amount"] == "-3.7000"  # a string, signed, with the column's four decimals
    assert item["currency"] == "USD"
    assert item["note"] == "TAX WITHHELD ON: INVENTED FUND CASH DIV"
    assert item["symbol"] == "ZZZT"
    assert item["created_at"]


def test_the_fingerprint_and_the_rate_are_not_in_the_answer(client, seeded):
    text = client.get(ROWS, params={"limit": 200}).text
    assert "fingerprint" not in text
    assert "0000-fp-a" not in text
    assert "fx_rate" not in text
    assert "30.12345678" not in text


def test_amounts_keep_their_sign_and_four_decimals(client, seeded):
    amounts = {item["id"]: item["amount"] for item in client.get(ROWS, params={"limit": 200}).json()["items"]}
    assert amounts[seeded["ft_dividend"]] == "12.3456"
    assert amounts[seeded["ft_deposit"]] == "500.0000"
    assert amounts[seeded["ib_withdrawal"]] == "-150.0000"
    assert amounts[seeded["ft_interest"]] == "0.0500"
    assert all(isinstance(value, str) for value in amounts.values())


def test_a_missing_note_is_null(client, seeded):
    item = client.get(ROWS, params={"type": "interest"}).json()["items"][0]
    assert item["note"] is None


def test_a_row_without_a_symbol_has_a_null_symbol(client, seeded):
    """Only the tax row was stored with one; every other item still has the key."""
    symbols = {item["id"]: item["symbol"] for item in client.get(ROWS).json()["items"]}
    assert symbols.pop(seeded["ft_tax"]) == "ZZZT"
    assert len(symbols) == 6 and set(symbols.values()) == {None}


def test_rows_come_newest_first_and_the_id_breaks_a_tie(client, seeded):
    assert _ids(client.get(ROWS)) == [
        seeded["ib_withdrawal"], seeded["ft_interest"],
        seeded["ib_deposit"], seeded["ft_tax"], seeded["ft_dividend"],  # one day: the higher id first
        seeded["ft_deposit"], seeded["schwab_deposit"],
    ]


def test_filter_by_broker(client, seeded):
    response = client.get(ROWS, params={"broker": "IB"})
    assert _ids(response) == [seeded["ib_withdrawal"], seeded["ib_deposit"]]
    assert response.json()["total"] == 2


def test_filter_by_type(client, seeded):
    response = client.get(ROWS, params={"type": "deposit"})
    assert _ids(response) == [seeded["ib_deposit"], seeded["ft_deposit"], seeded["schwab_deposit"]]
    assert response.json()["total"] == 3


def test_both_dates_are_inclusive(client, seeded):
    response = client.get(ROWS, params={"date_from": "2031-03-03", "date_to": "2031-03-10"})
    assert _ids(response) == [seeded["ib_deposit"], seeded["ft_tax"], seeded["ft_dividend"], seeded["ft_deposit"]]


def test_one_day_is_a_range_of_its_own(client, seeded):
    response = client.get(ROWS, params={"date_from": "2031-03-10", "date_to": "2031-03-10"})
    assert _ids(response) == [seeded["ib_deposit"], seeded["ft_tax"], seeded["ft_dividend"]]


def test_date_from_alone_and_date_to_alone(client, seeded):
    assert _ids(client.get(ROWS, params={"date_from": "2031-03-17"})) == [seeded["ib_withdrawal"], seeded["ft_interest"]]
    assert _ids(client.get(ROWS, params={"date_to": "2031-03-03"})) == [seeded["ft_deposit"], seeded["schwab_deposit"]]


def test_filters_combine(client, seeded):
    response = client.get(ROWS, params={
        "broker": "FIRSTRADE", "type": "fee", "date_from": "2031-03-01", "date_to": "2031-03-31",
    })
    assert _ids(response) == [seeded["ft_tax"]]
    assert _ids(client.get(ROWS, params={"broker": "IB", "type": "fee"})) == []
    assert _ids(client.get(ROWS, params={"broker": "SCHWAB", "date_from": "2031-03-01"})) == []


def test_total_counts_the_filter_not_the_page(client, seeded):
    body = client.get(ROWS, params={"broker": "FIRSTRADE", "limit": 2}).json()
    assert (len(body["items"]), body["total"], body["offset"], body["limit"]) == (2, 4, 0, 2)


def test_pages_neither_overlap_nor_skip(client, seeded):
    whole = _ids(client.get(ROWS, params={"limit": 200}))
    paged = []
    for offset in range(0, 8, 3):
        paged += _ids(client.get(ROWS, params={"limit": 3, "offset": offset}))
    assert paged == whole
    assert len(set(paged)) == 7


def test_an_offset_past_the_end_is_an_empty_page_with_the_total(client, seeded):
    body = client.get(ROWS, params={"offset": 50}).json()
    assert body == {"items": [], "total": 7, "offset": 50, "limit": 50}


def test_the_default_limit_is_50_and_200_is_allowed(client, db_session):
    for index in range(55):
        db_session.add(models.BrokerCashFlow(
            broker="IB", date=date(2031, 4, 1), type="interest", amount=Decimal("0.01"), currency="USD",
        ))
    db_session.commit()
    assert len(client.get(ROWS).json()["items"]) == 50
    body = client.get(ROWS, params={"limit": 200}).json()
    assert (len(body["items"]), body["total"], body["limit"]) == (55, 55, 200)


@pytest.mark.parametrize("params", [
    {"limit": 0}, {"limit": 201}, {"limit": "many"}, {"offset": -1},
    {"broker": "NOBODY"}, {"broker": "firstrade"}, {"type": "bonus"},
    {"date_from": "2031-13-01"}, {"date_to": "soon"},
    {"date_from": "2031-03-11", "date_to": "2031-03-10"},
])
def test_a_value_out_of_range_is_422(client, seeded, params):
    assert client.get(ROWS, params=params).status_code == 422


def test_cathay_has_no_rows_here(client, seeded):
    """Its cash is in the legacy ledger; the broker is a valid value, so the answer is an empty page."""
    body = client.get(ROWS, params={"broker": "TW_CATHAY"}).json()
    assert body == {"items": [], "total": 0, "offset": 0, "limit": 50}


def test_the_balances_route_is_still_the_balances_route(client, seeded):
    body = client.get("/api/portfolio/broker-cash-flows", params={"as_of_date": "2031-12-31"}).json()
    assert isinstance(body, list)
    assert {row["broker"] for row in body} >= {"FIRSTRADE", "IB", "SCHWAB"}
    assert all("balance" in row for row in body)


def _table(db):
    db.expire_all()
    return [
        (r.id, r.broker, r.date, r.type, r.amount, r.currency, r.fx_rate_to_twd, r.note, r.symbol, r.import_fingerprint,
         r.created_at)
        for r in db.query(models.BrokerCashFlow).order_by(models.BrokerCashFlow.id)
    ]


def test_a_read_is_one_count_and_one_page_query_and_writes_nothing(client, db_session, seeded):
    before = _table(db_session)
    statements: list[str] = []

    def _seen(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.lstrip().split(None, 1)[0].upper())

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", _seen)
    try:
        response = client.get(ROWS, params={"broker": "FIRSTRADE", "date_from": "2031-03-01", "limit": 3, "offset": 1})
    finally:
        event.remove(engine, "before_cursor_execute", _seen)

    assert response.status_code == 200
    assert len(response.json()["items"]) == 3
    assert statements == ["SELECT", "SELECT"]
    assert not db_session.new and not db_session.dirty and not db_session.deleted
    assert _table(db_session) == before


def test_nothing_of_a_row_is_logged(client, seeded, caplog):
    with caplog.at_level(logging.DEBUG):
        assert client.get(ROWS, params={"limit": 200}).status_code == 200
    logged = "\n".join(record.getMessage() for record in caplog.records)
    for secret in ("invented wire", "INVENTED FUND", "12.3456", "-3.7", "2000"):
        assert secret not in logged


# --- token scopes (issue #117): `read` covers GET, so a read-only label may list the rows. Fictional tokens only.

TOKENS = "reader:reader-test,writer:writer-test,both:both-test"
SCOPES = "reader=read; writer=write; both=read,write"


@pytest.fixture
def auth_on(monkeypatch):
    monkeypatch.setenv("PORTFOLIO_API_TOKENS", TOKENS)
    monkeypatch.setenv("PORTFOLIO_TOKEN_SCOPES", SCOPES)
    monkeypatch.delenv("PORTFOLIO_DOCS_PUBLIC", raising=False)


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_a_read_only_token_lists_the_rows(client, auth_on, seeded):
    response = client.get(ROWS, headers=_auth("reader-test"))
    assert response.status_code == 200
    assert response.json()["total"] == 7
    assert client.get(ROWS, headers=_auth("both-test")).status_code == 200


def test_without_a_token_or_with_a_write_only_token_nothing_is_listed(client, auth_on, seeded):
    response = client.get(ROWS)
    assert (response.status_code, response.json()) == (401, {"detail": "unauthorized"})
    response = client.get(ROWS, headers=_auth("writer-test"))
    assert (response.status_code, response.json()) == (403, {"detail": "scope"})


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_the_path_takes_no_writing_method(client, seeded, db_session, method):
    before = _table(db_session)
    response = getattr(client, method)(ROWS)
    assert response.status_code == 405
    assert _table(db_session) == before
