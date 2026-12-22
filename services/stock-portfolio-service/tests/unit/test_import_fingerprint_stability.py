"""Golden fingerprint tests pinning CSV/broker import hashes before widening quantity to 8dp.

These hard-coded SHA256 literals must never be changed after widening: re-importing
historical files must produce byte-for-byte identical fingerprints so existing rows
are recognised as duplicates.
"""

from datetime import date, datetime, timezone
from decimal import Decimal

from app.services import broker_firstrade_service, cash_flow_service, import_service


def test_broker_transaction_fingerprint_fractional_and_8dp_equivalent() -> None:
    expected = "a4180e719fb74e49c1ee4c95444fdd15cd4dae5d0b46e25848fa16bf10cec34d"
    kwargs = dict(
        broker="FIRSTRADE",
        symbol="ACME",
        market="US",
        type_="BUY",
        price=Decimal("123.45"),
        trade_date=datetime(2025, 7, 14, 0, 0, tzinfo=timezone.utc),
        fee=Decimal("0"),
        tax=Decimal("0"),
        currency="USD",
        note=None,
    )

    assert (
        import_service._broker_transaction_fingerprint(quantity=Decimal("0.4745"), **kwargs)
        == expected
    )
    assert (
        import_service._broker_transaction_fingerprint(quantity=Decimal("0.47450000"), **kwargs)
        == expected
    )


def test_broker_transaction_fingerprint_whole_quantity() -> None:
    expected = "f7b56efe4df6ba3264e5e8dfb3393071b03d0ade7fb35ee151a62ec89118a915"

    actual = import_service._broker_transaction_fingerprint(
        broker="IB",
        symbol="ZETA",
        market="US",
        type_="SELL",
        quantity=Decimal("3"),
        price=Decimal("45.67"),
        trade_date=datetime(2025, 8, 20, 14, 30, tzinfo=timezone.utc),
        fee=Decimal("1.25"),
        tax=Decimal("0"),
        currency="USD",
        note="fill-1",
    )

    assert actual == expected


def test_cash_flow_fingerprint_stability() -> None:
    expected = "5faa2aa10e0179d53cf8761f9a12eb58c92c94e3e3559b73aba07f14b2d5b3fc"

    actual = cash_flow_service.cash_flow_fingerprint(
        broker="FIRSTRADE",
        date_=date(2025, 7, 15),
        type_="deposit",
        amount=Decimal("1500.25"),
        currency="USD",
        note="ACH DEPOSIT TEST",
    )

    assert actual == expected


def test_manual_transaction_fingerprint_stability() -> None:
    expected = "629015e16485382f62e700998458b7a21b028e6d886d68ca22ebdc0cc3c8c6f9"

    actual = import_service._transaction_fingerprint(
        symbol="9991",
        type_="BUY",
        quantity=1000,
        price=Decimal("52.30"),
        trade_date=datetime(2025, 6, 10, 0, 0, tzinfo=timezone.utc),
        fee=Decimal("74"),
        tax=Decimal("0"),
    )

    assert actual == expected


def test_dividend_fingerprint_stability() -> None:
    expected = "8f555f121fca7e175bad7df5dfd705ab179c8be9128707387580b2e19bfb4555"

    actual = import_service._dividend_fingerprint(
        symbol="9991",
        amount=Decimal("2500.50"),
        ex_dividend_date=datetime(2025, 9, 1, 0, 0, tzinfo=timezone.utc),
        received_date=datetime(2025, 9, 25, 0, 0, tzinfo=timezone.utc),
    )

    assert actual == expected


def test_firstrade_csv_five_decimal_quantity_rounding_and_fingerprint() -> None:
    raw = (
        '"日期","交易類別","數量","說明","代號","賬戶類別","價格","金額"\n'
        '"2025/7/14","買進","0.47445","Acme Test Corp","ACME","現金","123.45","-58.57"\n'
    ).encode("utf-8")

    parsed = broker_firstrade_service.parse(raw)

    assert parsed.errors == []
    assert len(parsed.rows) == 1
    assert parsed.rows[0].payload["quantity"] == Decimal("0.4745")
    assert (
        parsed.rows[0].fingerprint
        == "a4180e719fb74e49c1ee4c95444fdd15cd4dae5d0b46e25848fa16bf10cec34d"
    )
