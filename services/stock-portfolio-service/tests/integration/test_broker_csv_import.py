from datetime import date, datetime, timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from app.models import portfolio as models
from app.models.fx_rate import FXRate
from app.services import broker_firstrade_service


FIXTURES = Path(__file__).parents[1] / "unit/fixtures"


def _seed_fx(db_session, currency: str, *dates: date) -> None:
    for d in dates:
        db_session.merge(
            FXRate(
                currency=currency,
                date=d,
                rate_to_twd=Decimal("31.42000000") if currency == "USD" else Decimal("42.00000000"),
                source="test",
            )
        )
    db_session.commit()


def _upload(client, filename: str):
    raw = (FIXTURES / filename).read_bytes()
    return client.post(
        "/api/portfolio/imports/csv",
        files={"file": (filename, BytesIO(raw), "text/csv")},
    )


def test_broker_csv_imports_stamp_broker_cash_flows_and_dedupe(client, db_session) -> None:
    _seed_fx(
        db_session,
        "USD",
        date(2026, 4, 22),
        date(2026, 5, 20),
        date(2026, 5, 21),
        date(2026, 5, 22),
        date(2026, 6, 3),
        date(2026, 6, 4),
        date(2026, 7, 8),
        date(2026, 7, 21),
        date(2026, 7, 22),
        date(2026, 7, 23),
    )

    for filename, broker in [
        ("ib_sample.csv", "IB"),
        ("firstrade_sample.csv", "FIRSTRADE"),
        ("schwab_sample.csv", "SCHWAB"),
    ]:
        response = _upload(client, filename)
        assert response.status_code == 200
        body = response.json()
        assert body["created"] > 0
        assert body["errors"] == []
        assert db_session.query(models.Transaction).filter_by(broker=broker).count() > 0
        assert db_session.query(models.BrokerCashFlow).filter_by(broker=broker).count() > 0

        second = _upload(client, filename)
        assert second.status_code == 200
        second_body = second.json()
        assert second_body["created"] == 0
        assert second_body["skipped_duplicates"] == body["created"]


def test_broker_cash_flow_endpoint_returns_one_row_per_active_broker(
    client, db_session
) -> None:
    _seed_fx(
        db_session,
        "USD",
        date(2026, 4, 22),
        date(2026, 5, 20),
        date(2026, 5, 21),
        date(2026, 5, 22),
        date(2026, 6, 3),
        date(2026, 6, 4),
        date(2026, 7, 8),
        date(2026, 7, 21),
        date(2026, 7, 22),
        date(2026, 7, 23),
    )
    for filename in ("ib_sample.csv", "firstrade_sample.csv", "schwab_sample.csv"):
        assert _upload(client, filename).status_code == 200

    response = client.get("/api/portfolio/broker-cash-flows")

    assert response.status_code == 200
    brokers = {row["broker"] for row in response.json()}
    assert brokers == {"IB", "FIRSTRADE", "SCHWAB"}


_FIRSTRADE_INVENTED_CSV = (
    '"日期","交易類別","數量","說明","代號","賬戶類別","價格","金額"\n'
    '"2025/7/14","買進","0.47445","Acme Test Corp","ACME","現金","123.45","-58.57"\n'
    '"2025/7/14","買進","3","Beta Test Inc","BETA","現金","40.00","-120.00"\n'
    '"2025/7/15","存款","0","ACH DEPOSIT TEST","","現金","0.00","500.00"\n'
).encode("utf-8")


def _upload_bytes(client, raw: bytes, filename: str = "firstrade_invented.csv"):
    return client.post(
        "/api/portfolio/imports/csv",
        files={"file": (filename, BytesIO(raw), "text/csv")},
    )


def test_firstrade_reimport_matches_legacy_4dp_rows(client, db_session) -> None:
    _seed_fx(db_session, "USD", date(2025, 7, 14), date(2025, 7, 15))
    parsed = broker_firstrade_service.parse(_FIRSTRADE_INVENTED_CSV)
    assert parsed.errors == []
    tx_rows = [r for r in parsed.rows if r.payload["_kind"] == "transaction"]
    cf_rows = [r for r in parsed.rows if r.payload["_kind"] == "cash_flow"]

    for row in tx_rows:
        p = row.payload
        db_session.add(
            models.Transaction(
                symbol=p["symbol"],
                market=p["market"],
                name=p["name"],
                type=models.TransactionType(p["type"]),
                position_side=models.PositionSide.LONG,
                quantity=p["quantity"],  # 4-decimal quantity stored by pre-widening code
                price=p["price"],
                currency="USD",
                fx_rate_to_twd=Decimal("31.42000000"),
                trade_date=p["trade_date"],
                fee=p["fee"],
                tax=p["tax"],
                broker=models.Broker.FIRSTRADE.value,
                import_fingerprint=row.fingerprint,
            )
        )
    for row in cf_rows:
        p = row.payload
        db_session.add(
            models.BrokerCashFlow(
                broker=p["broker"],
                date=p["date"],
                type=p["cash_flow_type"],
                amount=p["amount"],
                currency=p["currency"],
                fx_rate_to_twd=Decimal("31.42000000"),
                note=p["note"],
                import_fingerprint=row.fingerprint,
            )
        )
    db_session.commit()

    tx_before = db_session.query(models.Transaction).count()
    cf_before = db_session.query(models.BrokerCashFlow).count()

    response = _upload_bytes(client, _FIRSTRADE_INVENTED_CSV)

    assert response.status_code == 200
    body = response.json()
    assert body["errors"] == []
    assert body["created"] == 0
    assert body["skipped_duplicates"] == 3
    assert db_session.query(models.Transaction).count() == tx_before
    assert db_session.query(models.BrokerCashFlow).count() == cf_before


def test_firstrade_endpoint_import_twice_is_idempotent(client, db_session) -> None:
    _seed_fx(db_session, "USD", date(2025, 7, 14), date(2025, 7, 15))

    first = _upload_bytes(client, _FIRSTRADE_INVENTED_CSV)
    assert first.status_code == 200
    first_body = first.json()
    assert first_body["errors"] == []
    assert first_body["created"] == 3

    second = _upload_bytes(client, _FIRSTRADE_INVENTED_CSV)
    assert second.status_code == 200
    second_body = second.json()
    assert second_body["errors"] == []
    assert second_body["created"] == 0
    assert second_body["skipped_duplicates"] == 3


def test_firstrade_csv_matches_existing_8dp_trade_by_content_key(client, db_session) -> None:
    _seed_fx(db_session, "USD", date(2025, 7, 14))
    # Stored trade from an 8dp source whose quantity rounds half-up to 0.4745,
    # with a different fingerprint than the CSV parser produces.
    db_session.add(
        models.Transaction(
            symbol="ACME",
            market="US",
            name="Acme Test Corp",
            type=models.TransactionType.BUY,
            position_side=models.PositionSide.LONG,
            quantity=Decimal("0.47445123"),
            price=Decimal("123.45"),
            currency="USD",
            fx_rate_to_twd=Decimal("31.42000000"),
            trade_date=datetime(2025, 7, 14, tzinfo=timezone.utc),
            fee=Decimal("0"),
            tax=Decimal("0"),
            broker=models.Broker.FIRSTRADE.value,
            import_fingerprint="other-source-8dp-fingerprint",
        )
    )
    db_session.commit()

    csv_raw = (
        '"日期","交易類別","數量","說明","代號","賬戶類別","價格","金額"\n'
        '"2025/7/14","買進","0.47445","Acme Test Corp","ACME","現金","123.45","-58.57"\n'
    ).encode("utf-8")

    response = _upload_bytes(client, csv_raw)

    assert response.status_code == 200
    body = response.json()
    assert body["errors"] == []
    assert body["created"] == 0
    assert body["skipped_duplicates"] == 1
    assert db_session.query(models.Transaction).filter_by(symbol="ACME").count() == 1


# --- File imports keep storing four decimals after the column was widened -------------------
# Until the widening, Numeric(18, 4) rounded every file-imported quantity on insert. The hex
# values are the fingerprints the unmodified four-decimal code produced for these invented rows.

_SCHWAB_FINE_CSV = (
    '"Date","Action","Symbol","Description","Quantity","Price","Fees & Comm","Amount"\n'
    '"07/08/2026","Buy","ACME","ACME TEST CORP","0.12345678","100.00","0.00","-$12.35"\n'
    '"07/08/2026","Buy","BETA","BETA TEST INC","0.12345","40.00","0.00","-$4.94"\n'
).encode("utf-8")
_SCHWAB_FINE_FP = {
    "ACME": "5a4cee5e7bd7350f80e03836b54c0f92d1ab19072a18ad39f85bf48eb44176af",
    "BETA": "3fc52bd61db1c25d0865f0b5ad09baec8d51c8ceadcc023d0b1ce3b557e6c880",
}
_IB_FINE_FP = "882193fafd0dc2af0b56d5cedbda913625257f52b81b52e70456ab039445940f"


def test_schwab_csv_stores_four_decimal_quantity_and_the_old_fingerprint(client, db_session) -> None:
    _seed_fx(db_session, "USD", date(2026, 7, 8))

    first = _upload_bytes(client, _SCHWAB_FINE_CSV, "schwab_fine.csv")
    assert first.status_code == 200
    assert (first.json()["created"], first.json()["errors"]) == (2, [])

    stored = {t.symbol: t for t in db_session.query(models.Transaction).filter_by(broker="SCHWAB").all()}
    # 0.12345678 -> 0.1235, and the half-way 0.12345 rounds up (half even would give 0.1234).
    assert stored["ACME"].quantity == Decimal("0.1235")
    assert stored["BETA"].quantity == Decimal("0.1235")
    assert {s: t.import_fingerprint for s, t in stored.items()} == _SCHWAB_FINE_FP

    second = _upload_bytes(client, _SCHWAB_FINE_CSV, "schwab_fine.csv")
    assert (second.json()["created"], second.json()["skipped_duplicates"]) == (0, 2)
    assert db_session.query(models.Transaction).filter_by(broker="SCHWAB").count() == 2


def test_ib_csv_stores_four_decimal_quantity_and_the_old_fingerprint(client, db_session) -> None:
    _seed_fx(db_session, "USD", *(date(2026, 6, d) for d in range(1, 6)))
    raw = (FIXTURES / "ib_sample.csv").read_bytes()
    fine = raw.replace("買,ACWD,3.0,".encode("utf-8"), "買,ACWD,0.12345678,".encode("utf-8"), 1)
    assert fine != raw

    first = _upload_bytes(client, fine, "ib_fine.csv")
    assert first.status_code == 200 and first.json()["errors"] == []
    assert first.json()["created"] > 0

    ib_rows = db_session.query(models.Transaction).filter_by(broker="IB")
    row = ib_rows.filter_by(symbol="ACWD", quantity=Decimal("0.1235")).one()
    assert row.import_fingerprint == _IB_FINE_FP
    assert ib_rows.filter(models.Transaction.quantity == Decimal("0.12345678")).count() == 0

    trades = ib_rows.count()
    second = _upload_bytes(client, fine, "ib_fine.csv")
    assert second.json()["created"] == 0
    assert ib_rows.count() == trades
