"""The symbol of a broker cash row: what is stored, and that no fingerprint knows about it. Invented rows only."""

from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest

from app.models import portfolio as models
from app.models.fx_rate import FXRate
from app.services import broker_firstrade_service, broker_ib_flex_service, import_service
from app.services.cash_flow_service import CashFlowRow, cash_flow_fingerprint, cash_flow_model, cash_flow_symbol
from tests.firstrade_files import buy, csv, deposit, dividend, dividend_note, sell

FIXTURES = Path(__file__).parent / "fixtures"
INTEREST = '"2026/3/3","利息收入","0","INVENTED INTEREST","","現金","0.00","0.11"'
WITHDRAWAL = '"2026/3/3","提款","0","INVENTED WITHDRAWAL","","現金","0.00","-25.00"'
# The fingerprints of these rows as the release before the column computed them. A change of any of them would
# make every stored row of that kind a new row on the next import.
PINNED = [
    (1, "BUY", "54683e199aec92f7980752ca22e79e36a7d8c1df843246ddb6df641f59aa4513"),
    (2, "SELL", "58579fd92cfb6220df3f77a82960fdfaaf5324c2150a94b13327d7965c7e6b04"),
    (3, "deposit", "8b91dbb3c0dc18df9a9384b59047a55c263afd49ed2b9d863124cee7ad5842a8"),
    (4, "interest", "ae2ba70b5a3e39a5c3fea7d605c66e093d66334607fc4cbdb0d8fe583607e857"),
    (5, "withdrawal", "7eb463bd748c1f4153a3bfe71d33d9be2cf6c7b4c6d6f8e169e6491c59a1e930"),
    (6, "dividend_cash", "103629783f7376133ca6406745ba1e339176f10b15d94de925a0eef9f39e0964"),
    (6, "fee", "159ed55dc00907cdaacce1b86bd7e070fe9aca1c3cc6ab7d56f641cd404a58ce"),
    (7, "dividend_cash", "59a50a36769d8c6ef58085fe7f263819b110a8442e9661b30b82c37752eff0b6"),
    (7, "fee", "dc29da42f882e99d60252a5db7b8c8be7e8f589e3d2aaa161d4886a849acfc02"),
    (8, "dividend_cash", "b2b8ad943a104389a0c91d02a615b1bce0d355e146263f7f43fc6e4a3176b84c"),
]


@pytest.mark.parametrize(
    "value, stored",
    [
        ("ZZZT", "ZZZT"), (" zzzt ", "ZZZT"), ("ZZ.T", "ZZ.T"), ("ZZ-T", "ZZ-T"), ("ZZ T", "ZZ T"), ("9ZT", "9ZT"),
        ("Z" * 32, "Z" * 32),
        ("", None), ("   ", None), (None, None), ("Z" * 33, None), ("ZZ$T", None), ("ZZ/T", None), (".ZZT", None),
        ("ZZT-", None), ("ZZ\tT", None),
    ],
    ids=repr,
)
def test_a_symbol_is_stored_as_stated_or_not_at_all(value, stored) -> None:
    assert cash_flow_symbol(value) == stored
    row = CashFlowRow("FIRSTRADE", date(2026, 3, 3), "dividend_cash", Decimal("1"), "USD", None, None, symbol=value)
    assert cash_flow_model(row, None).symbol == stored


def test_the_fingerprints_of_a_firstrade_file_are_what_they_were_before_the_column() -> None:
    parsed = broker_firstrade_service.parse(csv(
        buy(), sell(), deposit(), INTEREST, WITHDRAWAL, dividend(), dividend(),
        dividend("2026/3/4", amount="20.00", tax=None, symbol=""),
    ))

    assert parsed.errors == []
    assert [
        (row.row_index, row.payload.get("cash_flow_type") or row.payload["type"], row.fingerprint)
        for row in parsed.rows
    ] == PINNED


@pytest.mark.parametrize("symbol", ["ZZZT", "YYYT", "", "ZZ$T"])
def test_the_symbol_is_no_part_of_a_fingerprint(symbol) -> None:
    paid, tax = broker_firstrade_service.parse(csv(dividend(symbol=symbol))).rows

    assert paid.fingerprint == cash_flow_fingerprint(
        broker="FIRSTRADE", date_=date(2026, 3, 3), type_="dividend_cash", amount=Decimal("10.00"), currency="USD",
        note=dividend_note(),
    )
    assert tax.fingerprint == cash_flow_fingerprint(
        broker="FIRSTRADE", date_=date(2026, 3, 3), type_="fee", amount=Decimal("-3.0000"), currency="USD",
        note="TAX WITHHELD ON: " + dividend_note(),
    )


def test_a_dividend_and_its_tax_carry_the_symbol_and_no_other_cash_row_does() -> None:
    with_symbol = deposit().replace('"",', '"ZZZT",', 1)
    parsed = broker_firstrade_service.parse(csv(dividend(symbol="zzzt"), dividend("2026/3/4", symbol=""), with_symbol))

    assert parsed.errors == []
    assert [(row.payload["cash_flow_type"], row.payload.get("symbol")) for row in parsed.rows] == [
        ("dividend_cash", "ZZZT"), ("fee", "ZZZT"), ("dividend_cash", None), ("fee", None), ("deposit", None),
    ]
    assert all("symbol" in row.payload for row in parsed.rows[:2])
    assert all("symbol" not in row.payload for row in parsed.rows[2:])


def _own(type_, amount, note):
    return cash_flow_fingerprint(
        broker="FIRSTRADE", date_=date(2026, 3, 3), type_=type_, amount=Decimal(amount), currency="USD", note=note,
    )


def test_a_refused_cash_line_says_under_which_fingerprint_an_earlier_release_booked_it() -> None:
    """Before tax in a description was read, a line was booked whole by its category. The ledger may hold that row
    although the line is refused today; the error names it, and makes no row."""
    unreadable = "DIV NON-RES TAX WITHHELD $1.2.3"
    given_back = "INTEREST NON-RES TAX WITHHELD $1.00"
    parsed = broker_firstrade_service.parse(csv(
        dividend(symbol="AAAT", note=unreadable),
        f'"2026/3/3","利息收入","0","{given_back}","","現金","0.00","0.50"',
        f'"2026/3/3","提款","0","{given_back}","","現金","0.00","25.00"',
        '"2026/3/3","其他","0","INVENTED CATEGORY","","現金","0.00","-3.00"',  # no release booked this category
        '"2026/3/3","股息","0","DIV","AAAT","現金","0.00","not a number"',
        '"2026/3/3","買進","4","Zeta Test Corp","","現金","11.00","-44.00"',  # a trade without a symbol
        dividend(),
    ))

    assert [(error.row_index, error.code, error.fingerprint) for error in parsed.errors] == [
        (1, import_service.TAX_UNREADABLE, _own("dividend_cash", "10.00", unreadable)),
        (2, import_service.TAX_REFUND, _own("interest", "0.50", given_back)),
        (3, import_service.TAX_REFUND, _own("withdrawal", "-25.00", given_back)),
        (4, import_service.UNSUPPORTED_ROW, None),
        (5, import_service.PARSE_ERROR, None),
        (6, import_service.PARSE_ERROR, None),
    ]
    assert [row.row_index for row in parsed.rows] == [7, 7]  # the fine line is not touched by the lines before it


def test_the_row_by_row_write_stores_the_symbol_too(db_session) -> None:
    """The path other callers of the parser use (no confirmation value): same rows, same symbols."""
    db_session.add(FXRate(currency="USD", date=date(2026, 3, 3), rate_to_twd=Decimal("30"), source="test"))
    db_session.commit()

    import_service.commit_transactions(db_session, broker_firstrade_service.parse(csv(dividend())), dry_run=False)

    assert {(row.type, row.symbol) for row in db_session.query(models.BrokerCashFlow)} == {
        ("dividend_cash", "ZZZT"), ("fee", "ZZZT"),
    }


def test_an_ib_flex_cash_row_is_stored_with_the_symbol_the_statement_gives(client, db_session) -> None:
    for day in range(1, 31):
        db_session.merge(FXRate(currency="USD", date=date(2026, 6, day), rate_to_twd=Decimal("31.42"), source="test"))
    db_session.commit()
    raw = (FIXTURES / "ib_flex_sample.xml").read_bytes()
    stated = {
        row.fingerprint: row.payload["symbol"] or None
        for row in broker_ib_flex_service.parse(raw).rows if row.payload["_kind"] == "cash_flow"
    }
    assert {symbol for symbol in stated.values() if symbol}  # the sample has a dividend with a symbol

    response = client.post(
        "/api/portfolio/imports/ib-flex", files={"file": ("flex.xml", BytesIO(raw), "application/xml")}
    )

    assert response.status_code == 200, response.text
    stored = {row.import_fingerprint: row.symbol for row in db_session.query(models.BrokerCashFlow)}
    assert stored == stated

    # A statement imported again changes no stored row, a symbol that is missing included.
    db_session.query(models.BrokerCashFlow).update({models.BrokerCashFlow.symbol: None})
    db_session.commit()
    again = client.post(
        "/api/portfolio/imports/ib-flex", files={"file": ("flex.xml", BytesIO(raw), "application/xml")}
    )
    assert again.status_code == 200 and again.json()["created"] == 0
    db_session.expire_all()
    assert {row.symbol for row in db_session.query(models.BrokerCashFlow)} == {None}


def _manual(client, **over):
    body = {"broker": "FIRSTRADE", "date": "2026-03-03", "type": "dividend_cash", "amount": "4.00", "currency": "USD"}
    return client.post("/api/portfolio/broker-cash-flows", json={**body, **over})


@pytest.mark.parametrize("given, stored", [(None, None), ("", None), (" zzzt ", "ZZZT")], ids=repr)
def test_a_row_entered_by_hand_may_name_its_symbol(client, db_session, given, stored) -> None:
    response = _manual(client, **({} if given is None else {"symbol": given}))

    assert response.status_code == 201, response.text
    assert [row.symbol for row in db_session.query(models.BrokerCashFlow)] == [stored]


@pytest.mark.parametrize(
    "over", [{"symbol": "ZZ$T"}, {"symbol": "Z" * 33}, {"symbol": "ZZZT", "broker": "TW_CATHAY", "currency": "TWD"}],
    ids=["not a plain symbol", "too long", "a broker whose cash is not kept here"],
)
def test_a_symbol_that_cannot_be_stored_as_given_is_refused(client, db_session, over) -> None:
    response = _manual(client, **over)

    assert response.status_code == 422, response.text
    assert db_session.query(models.BrokerCashFlow).count() == 0
