from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.models import portfolio as models
from app.models.fx_rate import FXRate
from app.services import broker_firstrade_service, import_service
from app.services.quotes import fx_rate_service as quote_fx_rate_service


FIXTURE = Path(__file__).parent / "fixtures/firstrade_sample.csv"


@pytest.fixture(autouse=True)
def backfill_calls(monkeypatch):
    """Record the missing-FX backfill (conftest already keeps it off the network)."""
    calls: list[str] = []

    def fake_backfill(db, period):
        calls.append(period)
        return quote_fx_rate_service.RefreshResult(ok_count=0, skipped_count=0, errors=[])

    monkeypatch.setattr(import_service, "_fetch_fx_history", fake_backfill)
    return calls


def _seed_usd_fx(db_session, *dates: date) -> None:
    for d in dates:
        db_session.merge(
            FXRate(
                currency="USD",
                date=d,
                rate_to_twd=Decimal("31.42000000"),
                source="test",
            )
        )
    db_session.commit()


def test_parse_firstrade_sample_emits_equity_and_cash_rows() -> None:
    parsed = broker_firstrade_service.parse(FIXTURE.read_bytes())

    assert parsed.errors == []
    assert len([row for row in parsed.rows if row.payload["_kind"] == "transaction"]) == 8
    assert len([row for row in parsed.rows if row.payload["_kind"] == "cash_flow"]) == 3
    buy = parsed.rows[0].payload
    assert buy["broker"] == "FIRSTRADE"
    assert buy["market"] == "US"
    assert buy["currency"] == "USD"
    assert buy["symbol"] == "UUUU"
    assert buy["type"] == "BUY"
    assert buy["quantity"] == Decimal("10")
    assert buy["price"] == Decimal("15.65")
    assert buy["fee"] == Decimal("0")
    assert "account_class" not in buy
    sell = next(
        row.payload
        for row in parsed.rows
        if row.payload["_kind"] == "transaction" and row.payload["type"] == "SELL"
    )
    assert sell["quantity"] == Decimal("27")
    assert sell["price"] == Decimal("18.71")
    deposit = next(row.payload for row in parsed.rows if row.payload.get("cash_flow_type") == "deposit")
    assert deposit["amount"] == Decimal("2500.00")
    interest = next(row.payload for row in parsed.rows if row.payload.get("cash_flow_type") == "interest")
    assert interest["amount"] == Decimal("0.05")


def test_firstrade_commit_populates_fx_and_is_idempotent(db_session) -> None:
    _seed_usd_fx(
        db_session,
        date(2026, 4, 16),
        date(2026, 5, 14),
        date(2026, 5, 15),
        date(2026, 5, 18),
        date(2026, 6, 3),
        date(2026, 6, 4),
        date(2026, 6, 5),
    )
    parsed = broker_firstrade_service.parse(FIXTURE.read_bytes())

    first = import_service.commit_transactions(db_session, parsed, dry_run=False)
    second = import_service.commit_transactions(db_session, parsed, dry_run=False)

    assert first.errors == []
    assert first.created == 11
    assert second.created == 0
    assert second.skipped_duplicates == 11
    tx = db_session.query(models.Transaction).filter_by(symbol="UUUU").first()
    assert tx.broker == "FIRSTRADE"
    assert tx.fx_rate_to_twd == Decimal("31.42000000")
    assert db_session.query(models.BrokerCashFlow).count() == 3


def test_firstrade_missing_fx_rejects_only_that_row(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 6, 5))
    raw = (
        '"日期","交易類別","數量","說明","代號","賬戶類別","價格","金額"\n'
        '"2026/6/5","買進","10","Energy Fuels Inc","UUUU","融資","15.65","-156.50"\n'
        '"2026/6/4","買進","27","Energy Fuels Inc","UUUU","融資","17.99","-485.73"\n'
    ).encode("utf-8")
    parsed = broker_firstrade_service.parse(raw)

    result = import_service.commit_transactions(db_session, parsed, dry_run=False)

    assert result.created == 1
    assert len(result.errors) == 1
    assert result.errors[0].row_index == 2
    assert "missing FX rate for 2026-06-04 USD" in result.errors[0].message


_HEADER = '"日期","交易類別","數量","說明","代號","賬戶類別","價格","金額"\n'


def _csv(*lines: str) -> bytes:
    return (_HEADER + "\n".join(lines) + "\n").encode("utf-8")


def _cash_rows(parsed):
    return [row.payload for row in parsed.rows if row.payload["_kind"] == "cash_flow"]


def test_parse_maps_withdrawal_dividend_and_wire_rebate() -> None:
    parsed = broker_firstrade_service.parse(
        _csv(
            '"2026/9/23","提款","0","ACH DISBURSEMENT SEN(2026092200991319)","","融資","0.00","-3,000.00"',
            '"2026/9/4","股息","0","ISHARES TRUST CASH DIV ON 40 SHS NON-RES TAX WITHHELD $3.68000","SGOV","融資","0.00","12.28"',
            '"2026/6/8","其他","0","rebate for wire 2026-06-05","","現金","0.00","25.00"',
        )
    )

    assert parsed.errors == []
    withdrawal, dividend, rebate = _cash_rows(parsed)
    assert (withdrawal["cash_flow_type"], withdrawal["amount"]) == ("withdrawal", Decimal("-3000.00"))
    assert (dividend["cash_flow_type"], dividend["amount"]) == ("dividend_cash", Decimal("12.28"))
    assert (rebate["cash_flow_type"], rebate["amount"]) == ("deposit", Decimal("25.00"))
    assert rebate["note"] == "rebate for wire 2026-06-05"


def test_parse_skips_internal_cash_margin_transfers() -> None:
    parsed = broker_firstrade_service.parse(
        _csv(
            '"2026/6/8","其他","0","XFER CASH TO MARGIN","","現金","0.00","-25.00"',
            '"2026/6/8","其他","0","XFER MARGIN TO CASH","","融資","0.00","25.00"',
        )
    )

    assert parsed.rows == []
    assert parsed.errors == []


def test_parse_reports_unknown_rows_instead_of_dropping_them() -> None:
    parsed = broker_firstrade_service.parse(
        _csv('"2026/6/8","其他","0","SOMETHING NEW","","現金","0.00","-3.00"')
    )

    assert parsed.rows == []
    assert len(parsed.errors) == 1
    assert "其他" in parsed.errors[0].message
    assert "SOMETHING NEW" in parsed.errors[0].message


def test_parse_strips_broker_noise_from_names() -> None:
    parsed = broker_firstrade_service.parse(
        _csv(
            '"2026/10/26","買進","1","***CAMECO CORP UNSOLICITED S/D: 10/27/2026","CCJ","融資","90.00","-90.00"',
            '"2026/10/25","買進","1","VANECK ETF TR VANECK SEMICONDUCTOR ETF UNSOLICITED EXEC TIME: 2026-10-25 23:02:17 S/D: 10/27/2026","SMH","融資","300.00","-300.00"',
        )
    )

    names = [row.payload["name"] for row in parsed.rows]
    assert names == ["CAMECO CORP", "VANECK ETF TR VANECK SEMICONDUCTOR ETF"]


def test_parse_prefers_a_clean_description_for_the_whole_symbol() -> None:
    parsed = broker_firstrade_service.parse(
        _csv(
            '"2026/10/26","買進","1","***CAMECO CORP UNSOLICITED S/D: 10/27/2026","CCJ","融資","90.00","-90.00"',
            '"2026/10/20","買進","1","Cameco Corporation","CCJ","融資","80.00","-80.00"',
        )
    )

    assert {row.payload["name"] for row in parsed.rows} == {"Cameco Corporation"}


def test_trade_fingerprint_ignores_the_description() -> None:
    noisy = broker_firstrade_service.parse(
        _csv('"2026/6/5","買進","10","***ENERGY FUELS INC UNSOLICITED S/D: 06/08/2026","UUUU","融資","15.65","-156.50"')
    )
    clean = broker_firstrade_service.parse(
        _csv('"2026/6/5","買進","10","Energy Fuels Inc","UUUU","融資","15.65","-156.50"')
    )

    assert noisy.rows[0].fingerprint == clean.rows[0].fingerprint


def test_identical_fills_in_one_file_are_kept_and_reimport_is_duplicate(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 6, 5))
    raw = _csv(
        '"2026/6/5","買進","10","Energy Fuels Inc","UUUU","融資","15.65","-156.50"',
        '"2026/6/5","買進","10","Energy Fuels Inc","UUUU","融資","15.65","-156.50"',
    )

    first = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)
    second = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert first.created == 2
    assert second.created == 0
    assert second.skipped_duplicates == 2


def _add_existing_trade(db_session, *, name: str, fingerprint: str | None) -> None:
    from datetime import datetime, timezone

    db_session.add(
        models.Transaction(
            symbol="UUUU",
            market="US",
            name=name,
            type=models.TransactionType.BUY,
            position_side=models.PositionSide.LONG,
            quantity=Decimal("10"),
            price=Decimal("15.65"),
            currency="USD",
            fx_rate_to_twd=Decimal("31.42"),
            trade_date=datetime(2026, 6, 5, tzinfo=timezone.utc),
            fee=Decimal("0"),
            tax=Decimal("0"),
            broker="FIRSTRADE",
            import_fingerprint=fingerprint,
        )
    )
    db_session.commit()


def test_trade_already_stored_under_another_fingerprint_is_duplicate(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 6, 5))
    _add_existing_trade(db_session, name="Energy Fuels Inc", fingerprint="legacy-name-based-hash")
    raw = _csv(
        '"2026/6/5","買進","10","***ENERGY FUELS INC UNSOLICITED S/D: 06/08/2026","UUUU","融資","15.65","-156.50"',
        '"2026/6/5","買進","20","***ENERGY FUELS INC UNSOLICITED S/D: 06/08/2026","UUUU","融資","15.00","-300.00"',
    )

    result = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert result.created == 1
    assert result.skipped_duplicates == 1
    names = {tx.name for tx in db_session.query(models.Transaction).filter_by(symbol="UUUU")}
    assert names == {"Energy Fuels Inc"}


def test_cash_flow_already_stored_under_another_fingerprint_is_duplicate(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 9, 23))
    db_session.add(
        models.BrokerCashFlow(
            broker="FIRSTRADE",
            date=date(2026, 9, 23),
            type="withdrawal",
            amount=Decimal("-3000"),
            currency="USD",
            fx_rate_to_twd=Decimal("31.42"),
            note="ACH DISBURSEMENT SEN(2026092200991319)",
            import_fingerprint="firstrade-cashfix|manual",
        )
    )
    db_session.commit()
    raw = _csv('"2026/9/23","提款","0","ACH DISBURSEMENT SEN(2026092200991319)","","融資","0.00","-3,000.00"')

    result = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert result.created == 0
    assert result.skipped_duplicates == 1
    assert db_session.query(models.BrokerCashFlow).count() == 1


def test_missing_fx_falls_back_to_the_latest_prior_rate(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 6, 5))
    raw = _csv('"2026/6/7","其他","0","rebate for wire 2026-06-05","","現金","0.00","25.00"')

    result = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert result.errors == []
    flow = db_session.query(models.BrokerCashFlow).one()
    assert flow.fx_rate_to_twd == Decimal("31.42000000")


def test_missing_fx_still_fails_when_no_recent_prior_rate(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 5, 1))
    raw = _csv('"2026/6/7","其他","0","rebate for wire 2026-06-05","","現金","0.00","25.00"')

    result = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert result.created == 0
    assert "missing FX rate for 2026-06-07 USD" in result.errors[0].message


def test_missing_history_is_backfilled_once_before_commit(db_session, monkeypatch, backfill_calls) -> None:
    def fake_backfill(db, period):
        backfill_calls.append(period)
        _seed_usd_fx(db, date(2024, 9, 30), date(2024, 10, 2))
        return quote_fx_rate_service.RefreshResult(ok_count=2, skipped_count=0, errors=[])

    monkeypatch.setattr(import_service, "_fetch_fx_history", fake_backfill)
    raw = _csv(
        '"2024/10/2","其他","0","REBATE FOR WIRE 2024-09-30","","現金","0.00","25.00"',
        '"2024/9/30","存款","0","Wire Funds Received","","融資","0.00","2,600.00"',
    )

    result = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert result.errors == []
    assert result.created == 2
    assert len(backfill_calls) == 1
    assert backfill_calls[0] in {"2y", "5y"}


def test_no_backfill_when_every_row_has_a_rate(db_session, backfill_calls) -> None:
    _seed_usd_fx(db_session, date(2026, 6, 5))
    raw = _csv('"2026/6/5","買進","10","Energy Fuels Inc","UUUU","融資","15.65","-156.50"')

    import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert backfill_calls == []


def test_parse_gives_one_name_per_symbol_without_a_clean_description() -> None:
    parsed = broker_firstrade_service.parse(
        _csv(
            '"2024/10/22","買進","1","VANGUARD STAR FD VANGUARD TOTAL INTL STOCK INDEX FD ETF SHS UNSOLICITED PRODUCT DESCRIPTION UNDER SEPARATE COVER S/D: 10/23/2024","VXUS","融資","62.87","-62.87"',
            '"2024/10/21","買進","0.47445","VANGUARD STAR FD VANGUARD TOTAL INTL STOCK INDEX FD ETF SHS PRODUCT DESCRIPTION UNDER SEPARATE COVER S/D: 10/22/2024","VXUS","融資","63.2299","-30.00"',
        )
    )

    assert {row.payload["name"] for row in parsed.rows} == {
        "VANGUARD STAR FD VANGUARD TOTAL INTL STOCK INDEX FD ETF SHS"
    }


def test_five_decimal_fractional_share_matches_its_stored_four_decimal_row(db_session) -> None:
    from datetime import datetime, timezone

    _seed_usd_fx(db_session, date(2024, 10, 21))
    db_session.add(
        models.Transaction(
            symbol="VXUS",
            market="US",
            name="Vanguard Total International Stock ETF",
            type=models.TransactionType.BUY,
            position_side=models.PositionSide.LONG,
            quantity=Decimal("0.4745"),  # Numeric(_, 4) rounds 0.47445 half-up
            price=Decimal("63.2299"),
            currency="USD",
            fx_rate_to_twd=Decimal("31.42"),
            trade_date=datetime(2024, 10, 21, tzinfo=timezone.utc),
            fee=Decimal("0"),
            tax=Decimal("0"),
            broker="FIRSTRADE",
            import_fingerprint="legacy",
        )
    )
    db_session.commit()
    raw = _csv('"2024/10/21","買進","0.47445","VANGUARD STAR FD ETF SHS S/D: 10/22/2024","VXUS","融資","63.2299","-30.00"')

    result = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert (result.created, result.skipped_duplicates) == (0, 1)


def test_a_fingerprint_match_owns_its_stored_row_before_content_matching(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 6, 5))
    wire_a = '"2026/6/5","存款","0","Wire A","","融資","0.00","100.00"'
    import_service.commit_transactions(db_session, broker_firstrade_service.parse(_csv(wire_a)), dry_run=False)
    raw = _csv('"2026/6/5","存款","0","Wire B","","融資","0.00","100.00"', wire_a)

    result = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert (result.created, result.skipped_duplicates) == (1, 1)
    notes = {flow.note for flow in db_session.query(models.BrokerCashFlow)}
    assert notes == {"Wire A", "Wire B"}


def test_a_trade_fingerprint_match_owns_its_stored_row_before_content_matching(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 6, 5))
    fill = '"2026/6/5","買進","10","Energy Fuels Inc","UUUU","融資","15.65","-156.50"'
    raw = _csv(fill, fill)
    parsed = broker_firstrade_service.parse(raw)
    import_service.commit_transactions(db_session, parsed, dry_run=False)
    # Only the file's second fill (#2) stays stored; the first must be re-booked.
    db_session.query(models.Transaction).filter_by(import_fingerprint=parsed.rows[0].fingerprint).delete()
    db_session.commit()

    result = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert (result.created, result.skipped_duplicates) == (1, 1)
    assert db_session.query(models.Transaction).count() == 2


def test_five_decimal_fills_that_store_alike_get_distinct_fingerprints(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 6, 5))
    raw = _csv(
        '"2026/6/5","買進","0.47441","ABC CORP","ABC","融資","10.00","-4.74"',
        '"2026/6/5","買進","0.47442","ABC CORP","ABC","融資","10.00","-4.74"',
    )
    parsed = broker_firstrade_service.parse(raw)

    assert parsed.rows[0].fingerprint != parsed.rows[1].fingerprint
    first = import_service.commit_transactions(db_session, parsed, dry_run=False)
    second = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)
    assert (first.created, second.created, second.skipped_duplicates) == (2, 0, 2)


def test_sell_books_the_fee_netted_out_of_the_proceeds() -> None:
    parsed = broker_firstrade_service.parse(
        _csv('"2026/9/21","賣出","-10","ABC CORP S/D: 09/22/2026","ABC","融資","10.00","99.97"')
    )

    assert parsed.rows[0].payload["fee"] == Decimal("0.03")


def test_sub_cent_gaps_and_buys_book_no_fee() -> None:
    parsed = broker_firstrade_service.parse(
        _csv(
            '"2025/11/4","賣出","-1","ABC CORP","ABC","融資","334.475","334.48"',
            '"2025/11/5","賣出","-1","ABC CORP","ABC","融資","10.004","10.00"',
            '"2026/7/29","買進","50","ABC CORP","ABC","融資","11.1199","-556.00"',
        )
    )

    assert [row.payload["fee"] for row in parsed.rows] == [Decimal("0")] * 3


def _store_sell(db_session, *, fee: Decimal, quantity: str = "10") -> models.Transaction:
    from datetime import datetime, timezone

    tx = models.Transaction(
        symbol="ABC",
        market="US",
        name="ABC CORP",
        type=models.TransactionType.SELL,
        position_side=models.PositionSide.LONG,
        quantity=Decimal(quantity),
        price=Decimal("10.00"),
        currency="USD",
        fx_rate_to_twd=Decimal("31.42"),
        trade_date=datetime(2026, 9, 21, tzinfo=timezone.utc),
        fee=fee,
        tax=Decimal("0"),
        broker="FIRSTRADE",
        import_fingerprint=None,
    )
    db_session.add(tx)
    db_session.commit()
    return tx


_FEE_SELL = '"2026/9/21","賣出","-10","ABC CORP","ABC","融資","10.00","99.97"'


def test_reimporting_a_sell_stored_without_fee_is_still_duplicate(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 9, 21))
    _store_sell(db_session, fee=Decimal("0"))

    result = import_service.commit_transactions(
        db_session, broker_firstrade_service.parse(_csv(_FEE_SELL)), dry_run=False
    )

    assert (result.created, result.skipped_duplicates) == (0, 1)


def test_backfill_sell_fees_dry_run_writes_nothing(db_session) -> None:
    tx = _store_sell(db_session, fee=Decimal("0"))

    updates = broker_firstrade_service.backfill_sell_fees(
        db_session, [broker_firstrade_service.parse(_csv(_FEE_SELL))], apply=False
    )

    assert [(u.transaction_id, u.fee) for u in updates] == [(tx.id, Decimal("0.03"))]
    db_session.expire_all()
    assert db_session.get(models.Transaction, tx.id).fee == Decimal("0")


def test_backfill_sell_fees_applies_once_and_skips_rows_with_a_fee(db_session) -> None:
    empty = _store_sell(db_session, fee=Decimal("0"))
    priced = _store_sell(db_session, fee=Decimal("0.05"), quantity="20")
    raw = _csv(_FEE_SELL, '"2026/9/21","賣出","-20","ABC CORP","ABC","融資","10.00","199.94"')

    first = broker_firstrade_service.backfill_sell_fees(
        db_session, [broker_firstrade_service.parse(raw)], apply=True
    )
    second = broker_firstrade_service.backfill_sell_fees(
        db_session, [broker_firstrade_service.parse(raw)], apply=True
    )

    assert [u.transaction_id for u in first] == [empty.id]
    assert second == []
    db_session.expire_all()
    assert db_session.get(models.Transaction, empty.id).fee == Decimal("0.03")
    assert db_session.get(models.Transaction, priced.id).fee == Decimal("0.05")


def test_backfill_sell_fees_pairs_identical_sells_one_to_one(db_session) -> None:
    first = _store_sell(db_session, fee=Decimal("0"))
    second = _store_sell(db_session, fee=Decimal("0"))

    updates = broker_firstrade_service.backfill_sell_fees(
        db_session, [broker_firstrade_service.parse(_csv(_FEE_SELL))], apply=True
    )

    assert [u.transaction_id for u in updates] == [first.id]
    db_session.expire_all()
    assert db_session.get(models.Transaction, second.id).fee == Decimal("0")


def test_backfill_sell_fees_pairs_one_to_one_across_files(db_session) -> None:
    first = _store_sell(db_session, fee=Decimal("0"))
    second = _store_sell(db_session, fee=Decimal("0"))
    files = [
        broker_firstrade_service.parse(_csv(_FEE_SELL)),
        broker_firstrade_service.parse(_csv('"2026/9/21","賣出","-10","ABC CORP","ABC","融資","10.00","99.96"')),
    ]

    planned = broker_firstrade_service.backfill_sell_fees(db_session, files, apply=False)
    applied = broker_firstrade_service.backfill_sell_fees(db_session, files, apply=True)

    expected = [(first.id, Decimal("0.03")), (second.id, Decimal("0.04"))]
    assert [(u.transaction_id, u.fee) for u in planned] == expected
    assert [(u.transaction_id, u.fee) for u in applied] == expected
    db_session.expire_all()
    assert [db_session.get(models.Transaction, i).fee for i in (first.id, second.id)] == [
        Decimal("0.03"),
        Decimal("0.04"),
    ]


def test_backfill_sell_fees_counts_a_row_repeated_in_overlapping_files_once(db_session) -> None:
    first = _store_sell(db_session, fee=Decimal("0"))
    second = _store_sell(db_session, fee=Decimal("0"))
    same_export = broker_firstrade_service.parse(_csv(_FEE_SELL))

    updates = broker_firstrade_service.backfill_sell_fees(
        db_session, [same_export, broker_firstrade_service.parse(_csv(_FEE_SELL))], apply=True
    )

    assert [u.transaction_id for u in updates] == [first.id]
    db_session.expire_all()
    assert db_session.get(models.Transaction, second.id).fee == Decimal("0")


# --- one fill, split in one export and merged in another -------------------------------------------------------------
# Firstrade lists an order's partial fills as separate rows until it settles, then as one row with the summed quantity.

_SPLIT = (
    '"2026/6/5","買進","1","Energy Fuels Inc","UUUU","融資","15.65","-15.65"',
    '"2026/6/5","買進","1","Energy Fuels Inc","UUUU","融資","15.65","-15.65"',
)
_MERGED = ('"2026/6/5","買進","2","***ENERGY FUELS INC UNSOLICITED S/D: 06/08/2026","UUUU","融資","15.65","-31.30"',)


def _import(db_session, *lines: str, dry_run: bool = False):
    parsed = broker_firstrade_service.parse(_csv(*lines))
    return parsed, import_service.commit_transactions(db_session, parsed, dry_run=dry_run)


def _stored_quantities(db_session, type_=models.TransactionType.BUY) -> list[Decimal]:
    rows = db_session.query(models.Transaction).filter_by(symbol="UUUU", type=type_).order_by(models.Transaction.id)
    return [tx.quantity for tx in rows]


@pytest.mark.parametrize("first, second", [(_SPLIT, _MERGED), (_MERGED, _SPLIT)], ids=["split-then-merged", "merged-then-split"])
def test_a_fill_reshaped_between_exports_is_duplicate(db_session, first, second) -> None:
    _seed_usd_fx(db_session, date(2026, 6, 5))
    _, stored = _import(db_session, *first)
    before = _stored_quantities(db_session)

    preview_rows, preview = _import(db_session, *second, dry_run=True)
    rows, result = _import(db_session, *second)

    assert stored.created == len(first)
    assert [row.status for row in preview_rows.rows] == ["duplicate"] * len(second)
    assert {row.status_reason for row in preview_rows.rows} == {"reshaped_fill"}
    assert (preview.created, preview.skipped_duplicates, preview.errors) == (0, len(second), [])
    assert (result.created, result.skipped_duplicates, result.errors) == (0, len(second), [])
    assert [row.status for row in rows.rows] == ["duplicate"] * len(second)
    assert _stored_quantities(db_session) == before


def test_reshaped_fill_keeps_importing_a_second_time_as_duplicate(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 6, 5))
    _import(db_session, *_SPLIT)
    _import(db_session, *_MERGED)

    _, again = _import(db_session, *_MERGED)
    _, back = _import(db_session, *_SPLIT)

    assert (again.created, again.skipped_duplicates) == (0, 1)
    assert (back.created, back.skipped_duplicates) == (0, 2)
    assert _stored_quantities(db_session) == [Decimal("1.0000"), Decimal("1.0000")]


def test_an_extra_fill_at_the_same_price_and_day_is_still_imported(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 6, 5))
    _import(db_session, *_SPLIT)

    rows, result = _import(db_session, *_SPLIT, _SPLIT[0])

    assert (result.created, result.skipped_duplicates, result.errors) == (1, 2, [])
    assert [(row.status, row.status_reason) for row in rows.rows] == [("duplicate", None), ("duplicate", None), ("new", None)]
    assert _stored_quantities(db_session) == [Decimal("1.0000")] * 3


def test_rows_that_match_as_they_are_leave_the_rest_to_be_compared(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 6, 5))
    five = '"2026/6/5","買進","5","Energy Fuels Inc","UUUU","融資","15.65","-78.25"'
    _import(db_session, *_SPLIT, five)

    rows, result = _import(db_session, five, *_MERGED)

    assert (result.created, result.skipped_duplicates, result.errors) == (0, 2, [])
    assert [(row.status, row.status_reason) for row in rows.rows] == [("duplicate", None), ("duplicate", "reshaped_fill")]


@pytest.mark.parametrize(
    "stored, incoming, stored_total, file_total",
    [
        ((_SPLIT[0],), _MERGED, "1", "2"),  # an export taken before the second partial fill
        (_MERGED, (_SPLIT[0],), "2", "1"),  # that early export, imported late
        (
            _SPLIT,
            (*_MERGED, '"2026/6/5","買進","3","Energy Fuels Inc","UUUU","融資","15.65","-46.95"'),
            "2",
            "5",
        ),
    ],
    ids=["file-has-more", "file-has-less", "merged-row-beside-another-fill"],
)
def test_totals_that_differ_are_flagged_and_nothing_is_guessed(db_session, stored, incoming, stored_total, file_total) -> None:
    _seed_usd_fx(db_session, date(2026, 6, 5))
    _import(db_session, *stored)
    before = _stored_quantities(db_session)

    preview_rows, preview = _import(db_session, *incoming, dry_run=True)
    rows, result = _import(db_session, *incoming)

    for parsed, outcome in ((preview_rows, preview), (rows, result)):
        assert [row.status for row in parsed.rows] == ["error"] * len(incoming)
        assert (outcome.created, outcome.skipped_duplicates) == (0, 0)
        assert [error.row_index for error in outcome.errors] == list(range(1, len(incoming) + 1))
        assert all(
            f"UUUU BUY 15.6500 on 2026-06-05: stored quantity {stored_total}, this file {file_total}" in error.message
            for error in outcome.errors
        )
    assert _stored_quantities(db_session) == before


def test_only_the_same_side_price_and_day_are_compared(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 6, 5), date(2026, 6, 8))
    _import(db_session, *_SPLIT)

    rows, result = _import(
        db_session,
        '"2026/6/5","賣出","2","Energy Fuels Inc","UUUU","融資","15.65","31.30"',
        '"2026/6/5","買進","2","Energy Fuels Inc","UUUU","融資","15.66","-31.32"',
        '"2026/6/8","買進","2","Energy Fuels Inc","UUUU","融資","15.65","-31.30"',
        '"2026/6/5","買進","2","Energy Transfer LP","ET","融資","15.65","-31.30"',
    )

    assert (result.created, result.skipped_duplicates, result.errors) == (4, 0, [])
    assert {row.status for row in rows.rows} == {"new"}


def test_a_sell_reshaped_between_exports_is_duplicate_and_keeps_its_stored_fees(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 6, 5))
    _import(
        db_session,
        '"2026/6/5","賣出","30","Energy Fuels Inc","UUUU","融資","15.65","469.49"',
        '"2026/6/5","賣出","70","Energy Fuels Inc","UUUU","融資","15.65","1095.48"',
    )

    rows, result = _import(db_session, '"2026/6/5","賣出","100","Energy Fuels Inc","UUUU","融資","15.65","1564.96"')

    assert (result.created, result.skipped_duplicates, result.errors) == (0, 1, [])
    assert rows.rows[0].payload["fee"] == Decimal("0.04")
    sells = db_session.query(models.Transaction).filter_by(symbol="UUUU", type=models.TransactionType.SELL)
    assert sorted((tx.quantity, tx.fee) for tx in sells) == [(Decimal("30.0000"), Decimal("0.01")), (Decimal("70.0000"), Decimal("0.02"))]


def test_a_row_claimed_by_its_fingerprint_is_not_counted_again(db_session) -> None:
    """The merged row is stored under its own fingerprint; a later split export must not see it as spare quantity."""
    _seed_usd_fx(db_session, date(2026, 6, 5))
    _import(db_session, *_MERGED)

    rows, result = _import(db_session, *_MERGED, *_SPLIT)

    # The merged row owns the stored row, so nothing stored is left for the two partial rows: one export never lists
    # a fill in both shapes, so they are fills of their own.
    assert [row.status for row in rows.rows] == ["duplicate", "new", "new"]
    assert (result.created, result.skipped_duplicates, result.errors) == (2, 1, [])


def test_a_row_matched_by_content_is_not_part_of_the_comparison(db_session) -> None:
    """A stored row under an older fingerprint answers its own incoming row; only what is left is compared."""
    _seed_usd_fx(db_session, date(2026, 6, 5))
    _add_existing_trade(db_session, name="Energy Fuels Inc", fingerprint="legacy-name-based-hash")  # 10 @ 15.65
    ten = '"2026/6/5","買進","10","Energy Fuels Inc","UUUU","融資","15.65","-156.50"'

    _, first = _import(db_session, ten, _SPLIT[0])  # one partial fill stored beside it
    assert (first.created, first.skipped_duplicates, first.errors) == (1, 1, [])
    rows, result = _import(db_session, ten, *_MERGED)

    # 10 answers the legacy row. That leaves stored 1 against the file's 2: flagged, and only that row.
    assert [(row.status, row.status_reason) for row in rows.rows] == [("duplicate", None), ("error", None)]
    assert (result.created, result.skipped_duplicates) == (0, 1)
    assert [error.row_index for error in result.errors] == [2]
    assert "stored quantity 1, this file 2" in result.errors[0].message

    _, second = _import(db_session, ten, *_SPLIT)  # the second partial fill arrives
    assert (second.created, second.skipped_duplicates, second.errors) == (1, 2, [])
    rows, result = _import(db_session, ten, *_MERGED)

    assert [(row.status, row.status_reason) for row in rows.rows] == [("duplicate", None), ("duplicate", "reshaped_fill")]
    assert (result.created, result.skipped_duplicates, result.errors) == (0, 2, [])


def test_a_fingerprint_match_takes_one_stored_row_only(db_session) -> None:
    """Two identical partial fills are stored and the file lists one: the other is still spare quantity."""
    _seed_usd_fx(db_session, date(2026, 6, 5))
    _import(db_session, *_SPLIT)

    rows, result = _import(db_session, _SPLIT[0], '"2026/6/5","買進","4","Energy Fuels Inc","UUUU","融資","15.65","-62.60"')

    assert [row.status for row in rows.rows] == ["duplicate", "error"]
    assert (result.created, result.skipped_duplicates) == (0, 1)
    assert "stored quantity 1, this file 4" in result.errors[0].message
    assert _stored_quantities(db_session) == [Decimal("1.0000"), Decimal("1.0000")]


# Fractional shares: the export has 5 decimals and the column 4, so a stored fraction is not the fill's exact size
# and the totals cannot prove that two shapes are the same fill. Such a group is flagged, never guessed.
_PART_A = '"2026/6/5","買進","0.12345","Energy Fuels Inc","UUUU","融資","7.00","-0.86"'  # stored 0.1235
_PART_B = '"2026/6/5","買進","0.23445","Energy Fuels Inc","UUUU","融資","7.00","-1.64"'  # stored 0.2345
_WHOLE = '"2026/6/5","買進","0.35790","***ENERGY FUELS INC UNSOLICITED S/D: 06/08/2026","UUUU","融資","7.00","-2.51"'  # 0.3579


def _fraction_row(quantity: str) -> str:
    return f'"2026/6/5","買進","{quantity}","Energy Fuels Inc","UUUU","融資","7.00","-1.00"'


def _assert_flagged(db_session, stored: tuple[str, ...], incoming: tuple[str, ...], wording: str) -> None:
    """Every incoming row is an error carrying `wording`, in dry run and commit, and nothing stored changes."""
    _seed_usd_fx(db_session, date(2026, 6, 5))
    _, first = _import(db_session, *stored)
    assert (first.created, first.errors) == (len(stored), [])
    before = _stored_quantities(db_session)

    for dry_run in (True, False):
        rows, result = _import(db_session, *incoming, dry_run=dry_run)

        assert [(row.status, row.status_reason) for row in rows.rows] == [("error", None)] * len(incoming)
        assert (result.created, result.skipped_duplicates) == (0, 0)
        assert [error.row_index for error in result.errors] == list(range(1, len(incoming) + 1))
        assert all(wording in error.message for error in result.errors), [error.message for error in result.errors]
    assert _stored_quantities(db_session) == before


_AGREE = "agree within rounding, but fractional quantities are stored to 4 decimals"


@pytest.mark.parametrize(
    "stored, incoming, totals",
    [
        # 0.12345 + 0.23445 is stored as 0.3580; its merged row as 0.3579. The same fill, as far as anyone can say.
        ((_PART_A, _PART_B), (_WHOLE,), "stored quantity 0.358 and this file's 0.3579"),
        ((_WHOLE,), (_PART_A, _PART_B), "stored quantity 0.3579 and this file's 0.358"),
        # Stored 0.1112 + 0.2223 = 0.3335 (from 0.11115 + 0.22225); a later 0.00020 fill is inside the merged 0.33360.
        # The totals are as close as in the case above, and here a fill would be lost.
        ((_fraction_row("0.11115"), _fraction_row("0.22225")), (_fraction_row("0.33360"),), "stored quantity 0.3335 and this file's 0.3336"),
        # A new fill of its own beside the merged row, exactly making up the rounding.
        ((_PART_A, _PART_B), (_WHOLE, _fraction_row("0.00010")), "stored quantity 0.358 and this file's 0.358"),
        # Totals equal to the last digit still prove nothing once a fraction is involved.
        ((_fraction_row("0.5"), _fraction_row("0.25")), (_fraction_row("0.75"),), "stored quantity 0.75 and this file's 0.75"),
        # A whole part and a fractional part, as a fractional order fills.
        ((_fraction_row("2"), _fraction_row("0.5")), (_fraction_row("2.5"),), "stored quantity 2.5 and this file's 2.5"),
        # Stored fractions against a whole incoming row: the stored halves may each be a rounded 0.49996.
        ((_fraction_row("0.5"), _fraction_row("0.5")), (_fraction_row("1"),), "stored quantity 1 and this file's 1"),
    ],
    ids=[
        "rounds-apart", "rounds-apart-reversed", "new-fill-inside-the-merged-row", "new-fill-beside-it",
        "equal-fractions", "whole-plus-fraction", "stored-fractions-incoming-whole",
    ],
)
def test_a_group_with_a_fractional_quantity_is_flagged_not_decided(db_session, stored, incoming, totals) -> None:
    _assert_flagged(db_session, stored, incoming, f"UUUU BUY 7.0000 on 2026-06-05: {totals} {_AGREE}")


def test_exact_incoming_fractions_against_a_stored_whole_fill_are_duplicates(db_session) -> None:
    """Stored 1 share, incoming 0.5 + 0.5 as the export gives them (nothing rounded): the totals are exact."""
    _seed_usd_fx(db_session, date(2026, 6, 5))
    _import(db_session, _fraction_row("1"))

    rows, result = _import(db_session, _fraction_row("0.5"), _fraction_row("0.5"))

    assert [(row.status, row.status_reason) for row in rows.rows] == [("duplicate", "reshaped_fill")] * 2
    assert (result.created, result.skipped_duplicates, result.errors) == (0, 2, [])
    assert _stored_quantities(db_session) == [Decimal("1.0000")]


def test_a_hand_built_row_with_more_decimals_than_the_column_is_not_exact(db_session) -> None:
    """A caller that leaves `quantity_rounded` unset still gets the check: the payload quantity itself is compared."""
    _seed_usd_fx(db_session, date(2026, 6, 5))
    _import(db_session, *_SPLIT)

    parsed = import_service.ParseResult(rows=[_hand_row("1.99996", "hand", 1)], errors=[])
    result = import_service.commit_transactions(db_session, parsed, dry_run=False)

    assert [row.status for row in parsed.rows] == ["error"]
    assert result.created == 0 and "agree within rounding" in result.errors[0].message


def test_a_quantity_that_only_rounds_to_a_whole_number_is_not_exact(db_session) -> None:
    """Stored 1 + 1 against an incoming 1.99996: the column would show 2.0000, the fill is not 2 shares."""
    _assert_flagged(
        db_session,
        (_fraction_row("1"), _fraction_row("1")),
        (_fraction_row("1.99996"),),
        f"UUUU BUY 7.0000 on 2026-06-05: stored quantity 2 and this file's 2 {_AGREE}",
    )


def test_fractional_totals_further_apart_than_rounding_are_a_plain_conflict(db_session) -> None:
    # Stored 0.3580 in 2 rows, 1 incoming row: rounding explains up to 0.00015; 0.3582 is 0.0002 away.
    _assert_flagged(
        db_session,
        (_PART_A, _PART_B),
        (_fraction_row("0.35820"),),
        "UUUU BUY 7.0000 on 2026-06-05: stored quantity 0.358, this file 0.3582 in rows that match no stored row",
    )


def test_the_parser_marks_a_quantity_the_column_rounds(db_session) -> None:
    parsed = broker_firstrade_service.parse(_csv(_fraction_row("0.12345"), _fraction_row("0.1235"), _fraction_row("2"), _fraction_row("2.00000")))

    assert [row.payload["quantity"] for row in parsed.rows] == [Decimal("0.1235"), Decimal("0.1235"), Decimal("2.0000"), Decimal("2.0000")]
    assert [row.quantity_rounded for row in parsed.rows] == [True, False, False, False]


def _hand_row(quantity: str, fingerprint: str, row_index: int) -> import_service.ParsedRow:
    template = broker_firstrade_service.parse(_csv('"2026/6/5","買進","1","Energy Fuels Inc","UUUU","融資","15.65","-15.65"')).rows[0]
    return import_service.ParsedRow(
        row_index=row_index, fingerprint=fingerprint, payload={**template.payload, "quantity": Decimal(quantity)}
    )


@pytest.mark.parametrize("quantity, first_status", [("2", "duplicate"), ("5", "error")], ids=["reshaped", "conflict"])
def test_a_fingerprint_repeated_after_a_group_decision_is_an_in_batch_duplicate(db_session, quantity, first_status) -> None:
    """The parser never repeats a fingerprint, but the walk that finds the groups and the one that writes must agree
    when a caller does: the second row is the in-batch duplicate it always was, not a new trade."""
    _seed_usd_fx(db_session, date(2026, 6, 5))
    _import(db_session, *_SPLIT)

    for dry_run in (True, False):
        parsed = import_service.ParseResult(rows=[_hand_row(quantity, "same", 1), _hand_row(quantity, "same", 2)], errors=[])
        result = import_service.commit_transactions(db_session, parsed, dry_run=dry_run)

        assert [row.status for row in parsed.rows] == [first_status, "duplicate"]
        assert result.created == 0
    assert _stored_quantities(db_session) == [Decimal("1.0000"), Decimal("1.0000")]
