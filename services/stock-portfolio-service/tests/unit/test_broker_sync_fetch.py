"""Unit tests for PlaidSource fetching, pagination, exact Decimal parsing, kind mapping, and check_row."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Any, Callable

import pytest

from shared_lib.plaid_link.client import PlaidApiError, PlaidClient

from app.services.broker_sync.plaid_source import (
    KIND_BY_TYPE_SUBTYPE,
    PAGINATION_INCONSISTENT,
    PlaidSource,
    map_transaction_kind,
)
from app.services.broker_sync.source import NotReady, SourceTransaction, TransactionsPage
from app.services.broker_sync.sync import check_row

ACCESS_TOKEN = "access-sandbox-fetch-0001"
START = date(2025, 1, 1)
END = date(2026, 12, 22)


class FakeTransport:
    def __init__(self, handler: Callable[[str, dict[str, Any]], tuple[int, str]]):
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._handler = handler

    def __call__(
        self,
        url: str,
        headers: dict[str, str],
        body_bytes: bytes,
        timeout: float,
    ) -> tuple[int, str]:
        path = "/" + url.split(".com/", 1)[1]
        body = json.loads(body_bytes.decode("utf-8"))
        self.calls.append((path, body))
        return self._handler(path, body)


def _make_source(transport: FakeTransport) -> PlaidSource:
    return PlaidSource(
        PlaidClient(
            env="sandbox",
            client_id="cid-fetch-0001",
            secret="sec-fetch-0001",
            transport=transport,
        )
    )


def _raw_tx(
    idx: int,
    *,
    account_id: str = "acct-inv-1",
    security_id: str | None = "sec-01",
    tx_date: str | None = "2026-11-03",
    tx_datetime: str | None = "2026-11-01T00:00:00Z",
    quantity: Any = 3,
    price: Any = 40.5,
    amount: Any = 121.5,
    fees: Any = 0,
    tx_type: str = "buy",
    subtype: str = "buy",
    iso_currency_code: str | None = "USD",
    unofficial_currency_code: str | None = None,
    tx_id: str | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "investment_transaction_id": tx_id if tx_id is not None else f"tx-{idx:04d}",
        "account_id": account_id,
        "security_id": security_id,
        "date": tx_date,
        "name": f"BUY ACME #{idx}",
        "quantity": quantity,
        "amount": amount,
        "price": price,
        "fees": fees,
        "type": tx_type,
        "subtype": subtype,
        "iso_currency_code": iso_currency_code,
        "unofficial_currency_code": unofficial_currency_code,
    }
    if tx_datetime is not None:
        row["transaction_datetime"] = tx_datetime
    return row


def _securities() -> list[dict[str, Any]]:
    return [
        {"security_id": "sec-01", "ticker_symbol": "ACME", "name": "Acme Test Corp"},
        {"security_id": "sec-02", "ticker_symbol": "BETA", "name": "Beta Holdings Inc"},
    ]


def test_fetch_transactions_paginates_1169_rows_over_three_pages():
    all_raw = [_raw_tx(i) for i in range(1, 1170)]

    def handler(path: str, body: dict[str, Any]) -> tuple[int, str]:
        assert path == "/investments/transactions/get"
        offset = body["options"]["offset"]
        count = body["options"]["count"]
        assert count == 500
        assert body["options"]["account_ids"] == ["acct-inv-1"]
        chunk = all_raw[offset : offset + count]
        return 200, json.dumps(
            {
                "investment_transactions": chunk,
                "securities": _securities(),
                "total_investment_transactions": 1169,
                "accounts": [],
                "item": {},
                "request_id": f"req-{offset}",
            }
        )

    transport = FakeTransport(handler)
    source = _make_source(transport)
    res = source.fetch_transactions(ACCESS_TOKEN, START, END, ["acct-inv-1"])

    assert isinstance(res, TransactionsPage)
    assert res.complete is True
    assert res.error_code is None
    assert res.total_transactions == 1169
    assert len(res.transactions) == 1169
    assert len({t.source_transaction_id for t in res.transactions}) == 1169
    assert len(res.raw_pages) == 3
    assert [c[1]["options"]["offset"] for c in transport.calls] == [0, 500, 1000]
    assert [p.seq for p in res.raw_pages] == [0, 1, 2]


def test_fetch_transactions_first_page_not_ready_and_error():
    def handler_nr(path: str, body: dict[str, Any]) -> tuple[int, str]:
        return 400, json.dumps(
            {
                "error_type": "ITEM_ERROR",
                "error_code": "PRODUCT_NOT_READY",
                "request_id": "req-nr",
            }
        )

    res = _make_source(FakeTransport(handler_nr)).fetch_transactions(
        ACCESS_TOKEN, START, END, ["acct-inv-1"]
    )
    assert isinstance(res, NotReady)

    def handler_err(path: str, body: dict[str, Any]) -> tuple[int, str]:
        return 500, json.dumps(
            {
                "error_type": "API_ERROR",
                "error_code": "INTERNAL_SERVER_ERROR",
                "request_id": "req-500",
            }
        )

    with pytest.raises(PlaidApiError) as exc_info:
        _make_source(FakeTransport(handler_err)).fetch_transactions(
            ACCESS_TOKEN, START, END, ["acct-inv-1"]
        )
    assert exc_info.value.error_code == "INTERNAL_SERVER_ERROR"


def test_fetch_transactions_later_page_error_returns_partial():
    page1 = [_raw_tx(i) for i in range(1, 501)]

    def handler(path: str, body: dict[str, Any]) -> tuple[int, str]:
        if body["options"]["offset"] == 0:
            return 200, json.dumps(
                {
                    "investment_transactions": page1,
                    "securities": _securities(),
                    "total_investment_transactions": 800,
                    "request_id": "req-p1",
                }
            )
        return 500, json.dumps(
            {
                "error_type": "API_ERROR",
                "error_code": "INTERNAL_SERVER_ERROR",
                "request_id": "req-p2",
            }
        )

    res = _make_source(FakeTransport(handler)).fetch_transactions(
        ACCESS_TOKEN, START, END, ["acct-inv-1"]
    )
    assert isinstance(res, TransactionsPage)
    assert res.complete is False
    assert res.error_code == "INTERNAL_SERVER_ERROR"
    assert len(res.transactions) == 500
    assert len(res.raw_pages) == 1


@pytest.mark.parametrize("case", [
    "total_changed",
    "short_then_empty",
    "dup_across_pages",
    "dup_within_page",
    "more_than_total",
    "missing_total",
])
def test_fetch_transactions_pagination_inconsistent_cases(case: str):
    def handler(path: str, body: dict[str, Any]) -> tuple[int, str]:
        offset = body["options"]["offset"]
        if case == "total_changed":
            if offset == 0:
                return 200, json.dumps({
                    "investment_transactions": [_raw_tx(i) for i in range(1, 501)],
                    "securities": _securities(),
                    "total_investment_transactions": 1169,
                    "request_id": "r1",
                })
            return 200, json.dumps({
                "investment_transactions": [_raw_tx(i) for i in range(501, 1001)],
                "securities": _securities(),
                "total_investment_transactions": 1170,
                "request_id": "r2",
            })
        if case == "short_then_empty":
            if offset == 0:
                return 200, json.dumps({
                    "investment_transactions": [_raw_tx(i) for i in range(1, 501)],
                    "securities": _securities(),
                    "total_investment_transactions": 1169,
                    "request_id": "r1",
                })
            if offset == 500:
                return 200, json.dumps({
                    "investment_transactions": [_raw_tx(i) for i in range(501, 901)],
                    "securities": _securities(),
                    "total_investment_transactions": 1169,
                    "request_id": "r2",
                })
            return 200, json.dumps({
                "investment_transactions": [],
                "securities": _securities(),
                "total_investment_transactions": 1169,
                "request_id": "r3",
            })
        if case == "dup_across_pages":
            if offset == 0:
                return 200, json.dumps({
                    "investment_transactions": [_raw_tx(i) for i in range(1, 501)],
                    "securities": _securities(),
                    "total_investment_transactions": 600,
                    "request_id": "r1",
                })
            return 200, json.dumps({
                "investment_transactions": [_raw_tx(1)] + [_raw_tx(i) for i in range(502, 601)],
                "securities": _securities(),
                "total_investment_transactions": 600,
                "request_id": "r2",
            })
        if case == "dup_within_page":
            return 200, json.dumps({
                "investment_transactions": [_raw_tx(1), _raw_tx(1)],
                "securities": _securities(),
                "total_investment_transactions": 2,
                "request_id": "r1",
            })
        if case == "more_than_total":
            return 200, json.dumps({
                "investment_transactions": [_raw_tx(1), _raw_tx(2), _raw_tx(3)],
                "securities": _securities(),
                "total_investment_transactions": 2,
                "request_id": "r1",
            })
        if case == "missing_total":
            return 200, json.dumps({
                "investment_transactions": [_raw_tx(1)],
                "securities": _securities(),
                "request_id": "r1",
            })
        raise AssertionError(case)

    res = _make_source(FakeTransport(handler)).fetch_transactions(
        ACCESS_TOKEN, START, END, ["acct-inv-1"]
    )
    assert isinstance(res, TransactionsPage)
    assert res.complete is False
    assert res.error_code == PAGINATION_INCONSISTENT


def test_fetch_numbers_exact_decimals_and_no_floats():
    raw_body = (
        '{"investment_transactions": ['
        '{"investment_transaction_id": "tx-int", "account_id": "acct-inv-1", "security_id": "sec-01",'
        ' "date": "2026-11-03", "transaction_datetime": "2026-11-01T00:00:00Z",'
        ' "name": "BUY ACME", "quantity": 3, "amount": 49.999999544999994, "price": 40.5, "fees": 0,'
        ' "type": "buy", "subtype": "buy", "iso_currency_code": "USD", "unofficial_currency_code": null},'
        '{"investment_transaction_id": "tx-frac", "account_id": "acct-inv-1", "security_id": null,'
        ' "date": "2026-11-04", "name": "BUY FRAC", "quantity": 1.2345678901234567,'
        ' "amount": 49.999999544999994, "price": 40.5, "fees": null,'
        ' "type": "buy", "subtype": "buy", "iso_currency_code": "USD", "unofficial_currency_code": null}'
        '], "securities": [{"security_id": "sec-01", "ticker_symbol": "ACME", "name": "Acme Test Corp"}],'
        ' "total_investment_transactions": 2, "request_id": "req-num"}'
    )

    transport = FakeTransport(lambda path, body: (200, raw_body))
    res = _make_source(transport).fetch_transactions(ACCESS_TOKEN, START, END, ["acct-inv-1"])
    assert isinstance(res, TransactionsPage)
    assert res.complete is True
    tx_int, tx_frac = res.transactions

    assert isinstance(tx_int.quantity, Decimal) and tx_int.quantity == Decimal("3")
    assert isinstance(tx_int.price, Decimal) and tx_int.price == Decimal("40.5")
    assert isinstance(tx_int.amount, Decimal) and tx_int.amount == Decimal("49.999999544999994")
    assert isinstance(tx_int.fees, Decimal) and tx_int.fees == Decimal("0")
    assert tx_int.symbol == "ACME"
    assert tx_int.security_name == "Acme Test Corp"
    assert tx_int.transaction_datetime == "2026-11-01T00:00:00Z"

    assert isinstance(tx_frac.quantity, Decimal) and tx_frac.quantity == Decimal("1.2345678901234567")
    assert isinstance(tx_frac.amount, Decimal) and tx_frac.amount == Decimal("49.999999544999994")
    assert tx_frac.fees is None
    assert tx_frac.symbol is None
    assert tx_frac.security_name is None
    assert tx_frac.transaction_datetime is None


def test_kind_mapping_table_and_unknowns():
    expected_pairs = [
        ("buy", "buy", "buy"),
        ("sell", "sell", "sell"),
        ("cash", "dividend", "dividend"),
        ("cash", "qualified dividend", "dividend"),
        ("cash", "non-qualified dividend", "dividend"),
        ("cash", "interest", "interest"),
        ("cash", "deposit", "deposit"),
        ("cash", "contribution", "deposit"),
        ("cash", "withdrawal", "withdrawal"),
        ("cash", "tax", "tax"),
        ("cash", "tax withheld", "tax"),
        ("cash", "non-resident tax", "tax"),
        ("fee", "tax", "tax"),
        ("fee", "tax withheld", "tax"),
        ("fee", "non-resident tax", "tax"),
        ("fee", "account fee", "fee"),
        ("fee", "management fee", "fee"),
        ("fee", "legal fee", "fee"),
        ("fee", "transfer fee", "fee"),
        ("fee", "trust fee", "fee"),
        ("fee", "miscellaneous fee", "fee"),
        ("fee", "margin expense", "fee"),
        ("cash", "some new subtype", "unknown"),
        ("transfer", "transfer", "unknown"),
        (None, None, "unknown"),
    ]
    for tx_type, subtype, expected in expected_pairs:
        assert map_transaction_kind(tx_type, subtype) == expected
    assert len(KIND_BY_TYPE_SUBTYPE) == 22


def test_fetch_holdings_and_account_ids_guard():
    raw_body = (
        '{"holdings": [{"account_id": "acct-inv-1", "security_id": "sec-01", "quantity": 10,'
        ' "cost_basis": 405.25, "institution_price": 42.125, "institution_price_as_of": "2026-12-21",'
        ' "institution_value": 421.25, "iso_currency_code": "USD"}],'
        ' "securities": [{"security_id": "sec-01", "ticker_symbol": "ACME", "name": "Acme Test Corp"}],'
        ' "accounts": [], "request_id": "req-hold"}'
    )
    transport = FakeTransport(lambda path, body: (200, raw_body))
    source = _make_source(transport)

    with pytest.raises(ValueError, match="account_ids"):
        source.fetch_transactions(ACCESS_TOKEN, START, END, [])
    with pytest.raises(ValueError, match="account_ids"):
        source.fetch_holdings(ACCESS_TOKEN, [])
    assert transport.calls == []

    snap = source.fetch_holdings(ACCESS_TOKEN, ["acct-inv-1"])
    assert transport.calls == [
        ("/investments/holdings/get", {"access_token": ACCESS_TOKEN, "options": {"account_ids": ["acct-inv-1"]}})
    ]
    assert len(snap.holdings) == 1
    h = snap.holdings[0]
    assert h.symbol == "ACME"
    assert isinstance(h.quantity, Decimal) and h.quantity == Decimal("10")
    assert isinstance(h.cost_basis, Decimal) and h.cost_basis == Decimal("405.25")
    assert isinstance(h.institution_price, Decimal) and h.institution_price == Decimal("42.125")
    assert isinstance(h.institution_value, Decimal) and h.institution_value == Decimal("421.25")
    assert h.institution_price_as_of == date(2026, 12, 21)
    assert h.currency == "USD"
    assert len(snap.raw_pages) == 1


def _clean_source_tx(**overrides: Any) -> SourceTransaction:
    base = dict(
        source_transaction_id="tx-0001",
        source_account_id="acct-inv-1",
        source_type="buy",
        source_subtype="buy",
        kind="buy",
        symbol="ACME",
        security_name="Acme Test Corp",
        quantity=Decimal("1.123456789012345678"),  # exactly 18 decimals
        price=Decimal("40.5"),
        amount=Decimal("45.5"),
        fees=Decimal("0"),
        currency="USD",
        posting_date="2026-11-03",
        transaction_datetime="2026-11-01T00:00:00Z",
        raw_json="{}",
    )
    base.update(overrides)
    return SourceTransaction(**base)


def test_check_row_boundaries_and_error_reasons():
    assert check_row(_clean_source_tx()) == []
    # Exactly 20 integer digits and 18 fractional digits fits Numeric(38, 18)
    assert check_row(_clean_source_tx(amount=Decimal("12345678901234567890.123456789012345678"))) == []

    assert "no currency" in check_row(_clean_source_tx(currency=None))
    assert "no currency" in check_row(_clean_source_tx(currency=""))
    assert "no posting date" in check_row(_clean_source_tx(posting_date=None))
    assert "no posting date" in check_row(_clean_source_tx(posting_date="20261103"))

    # 19 fractional digits
    errs_frac = check_row(_clean_source_tx(quantity=Decimal("1.1234567890123456789")))
    assert errs_frac == ["value does not fit: quantity"]
    assert "1.1234567890123456789" not in errs_frac[0]

    # 21 integer digits
    errs_int = check_row(_clean_source_tx(amount=Decimal("123456789012345678901")))
    assert errs_int == ["value does not fit: amount"]
    assert "123456789012345678901" not in errs_int[0]

    # Non-finite
    assert check_row(_clean_source_tx(price=Decimal("NaN"))) == ["value does not fit: price"]
    assert check_row(_clean_source_tx(fees=Decimal("Infinity"))) == ["value does not fit: fees"]

    # Text length limits
    assert check_row(_clean_source_tx(symbol="X" * 33)) == ["text too long: symbol"]
    assert check_row(_clean_source_tx(currency="U" * 9)) == ["text too long: currency"]
    assert check_row(_clean_source_tx(transaction_datetime="2" * 41)) == [
        "text too long: transaction_datetime"
    ]


# --- added in review ---


@pytest.mark.parametrize("totals", [(1169, 1170, 1170), (1169, 1169, 1168), (1169, 1168, 1169)])
def test_a_total_that_moves_while_paging_is_never_a_complete_read(totals):
    """Every id is unique and the row count equals the first total: only the moving total gives it away."""
    pages = {0: range(1, 501), 500: range(501, 1001), 1000: range(1001, 1170)}

    def handler(path: str, body: dict[str, Any]) -> tuple[int, str]:
        offset = body["options"]["offset"]
        return 200, json.dumps({
            "investment_transactions": [_raw_tx(i) for i in pages[offset]],
            "securities": _securities(),
            "total_investment_transactions": totals[offset // 500],
            "request_id": f"r{offset}",
        })

    res = _make_source(FakeTransport(handler)).fetch_transactions(ACCESS_TOKEN, START, END, ["acct-inv-1"])

    assert isinstance(res, TransactionsPage)
    assert res.complete is False
    assert res.error_code == PAGINATION_INCONSISTENT
