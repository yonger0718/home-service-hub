from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.models import portfolio as models
from app.models.fx_rate import FXRate
from app.services import broker_firstrade_service, import_service
from app.services.quotes import fx_rate_service as quote_fx_rate_service
from app.services.cash_flow_service import cash_flow_fingerprint
from tests.firstrade_files import buy, csv, deposit, dividend, dividend_note, lending_note, lending_rebate, sell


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
    assert buy["price"] == Decimal("14.20")
    assert buy["fee"] == Decimal("0")
    assert "account_class" not in buy
    sell = next(
        row.payload
        for row in parsed.rows
        if row.payload["_kind"] == "transaction" and row.payload["type"] == "SELL"
    )
    assert sell["quantity"] == Decimal("23")
    assert sell["price"] == Decimal("16.95")
    deposit = next(row.payload for row in parsed.rows if row.payload.get("cash_flow_type") == "deposit")
    assert deposit["amount"] == Decimal("1800.00")
    interest = next(row.payload for row in parsed.rows if row.payload.get("cash_flow_type") == "interest")
    assert interest["amount"] == Decimal("0.03")


def test_firstrade_commit_populates_fx_and_is_idempotent(db_session) -> None:
    _seed_usd_fx(
        db_session,
        date(2026, 4, 22),
        date(2026, 5, 20),
        date(2026, 5, 21),
        date(2026, 5, 22),
        date(2026, 7, 21),
        date(2026, 7, 22),
        date(2026, 7, 23),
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
    _seed_usd_fx(db_session, date(2026, 7, 23))
    raw = (
        '"日期","交易類別","數量","說明","代號","賬戶類別","價格","金額"\n'
        '"2026/7/23","買進","10","Energy Fuels Inc","UUUU","融資","14.20","-142.00"\n'
        '"2026/7/22","買進","23","Energy Fuels Inc","UUUU","融資","16.40","-377.20"\n'
    ).encode("utf-8")
    parsed = broker_firstrade_service.parse(raw)

    result = import_service.commit_transactions(db_session, parsed, dry_run=False)

    assert result.created == 1
    assert len(result.errors) == 1
    assert result.errors[0].row_index == 2
    assert "missing FX rate for 2026-07-22 USD" in result.errors[0].message


_HEADER = '"日期","交易類別","數量","說明","代號","賬戶類別","價格","金額"\n'


def _csv(*lines: str) -> bytes:
    return (_HEADER + "\n".join(lines) + "\n").encode("utf-8")


def _cash_rows(parsed):
    return [row.payload for row in parsed.rows if row.payload["_kind"] == "cash_flow"]


def test_parse_maps_withdrawal_dividend_and_wire_rebate() -> None:
    parsed = broker_firstrade_service.parse(
        _csv(
            '"2026/9/29","提款","0","ACH DISBURSEMENT SEN(2026092800000042)","","融資","0.00","-1,750.00"',
            '"2026/9/8","股息","0","ISHARES TRUST CASH DIV ON 25 SHS NON-RES TAX WITHHELD $2.31000","SGOV","融資","0.00","7.69"',
            '"2026/7/27","其他","0","rebate for wire 2026-07-23","","現金","0.00","25.00"',
        )
    )

    assert parsed.errors == []
    withdrawal, dividend, tax, rebate = _cash_rows(parsed)
    assert (tax["cash_flow_type"], tax["amount"], tax["withholding"]) == ("fee", Decimal("-2.3100"), True)
    assert (withdrawal["cash_flow_type"], withdrawal["amount"]) == ("withdrawal", Decimal("-1750.00"))
    assert (dividend["cash_flow_type"], dividend["amount"]) == ("dividend_cash", Decimal("7.69"))
    assert (rebate["cash_flow_type"], rebate["amount"]) == ("deposit", Decimal("25.00"))
    assert rebate["note"] == "rebate for wire 2026-07-23"


def test_parse_skips_internal_cash_margin_transfers() -> None:
    parsed = broker_firstrade_service.parse(
        _csv(
            '"2026/7/27","其他","0","XFER CASH TO MARGIN","","現金","0.00","-25.00"',
            '"2026/7/27","其他","0","XFER MARGIN TO CASH","","融資","0.00","25.00"',
        )
    )

    assert parsed.rows == []
    assert parsed.errors == []


def test_parse_reports_unknown_rows_instead_of_dropping_them() -> None:
    parsed = broker_firstrade_service.parse(
        _csv('"2026/7/27","其他","0","SOMETHING NEW","","現金","0.00","-3.00"')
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
        _csv('"2026/7/23","買進","10","***ENERGY FUELS INC UNSOLICITED S/D: 07/24/2026","UUUU","融資","14.20","-142.00"')
    )
    clean = broker_firstrade_service.parse(
        _csv('"2026/7/23","買進","10","Energy Fuels Inc","UUUU","融資","14.20","-142.00"')
    )

    assert noisy.rows[0].fingerprint == clean.rows[0].fingerprint


def test_identical_fills_in_one_file_are_kept_and_reimport_is_duplicate(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 7, 23))
    raw = _csv(
        '"2026/7/23","買進","10","Energy Fuels Inc","UUUU","融資","14.20","-142.00"',
        '"2026/7/23","買進","10","Energy Fuels Inc","UUUU","融資","14.20","-142.00"',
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
            price=Decimal("14.20"),
            currency="USD",
            fx_rate_to_twd=Decimal("31.42"),
            trade_date=datetime(2026, 7, 23, tzinfo=timezone.utc),
            fee=Decimal("0"),
            tax=Decimal("0"),
            broker="FIRSTRADE",
            import_fingerprint=fingerprint,
        )
    )
    db_session.commit()


def test_trade_already_stored_under_another_fingerprint_is_duplicate(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 7, 23))
    _add_existing_trade(db_session, name="Energy Fuels Inc", fingerprint="legacy-name-based-hash")
    raw = _csv(
        '"2026/7/23","買進","10","***ENERGY FUELS INC UNSOLICITED S/D: 07/24/2026","UUUU","融資","14.20","-142.00"',
        '"2026/7/23","買進","20","***ENERGY FUELS INC UNSOLICITED S/D: 07/24/2026","UUUU","融資","13.85","-277.00"',
    )

    result = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert result.created == 1
    assert result.skipped_duplicates == 1
    names = {tx.name for tx in db_session.query(models.Transaction).filter_by(symbol="UUUU")}
    assert names == {"Energy Fuels Inc"}


def test_cash_flow_already_stored_under_another_fingerprint_is_duplicate(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 9, 29))
    db_session.add(
        models.BrokerCashFlow(
            broker="FIRSTRADE",
            date=date(2026, 9, 29),
            type="withdrawal",
            amount=Decimal("-1750"),
            currency="USD",
            fx_rate_to_twd=Decimal("31.42"),
            note="ACH DISBURSEMENT SEN(2026092800000042)",
            import_fingerprint="firstrade-cashfix|manual",
        )
    )
    db_session.commit()
    raw = _csv('"2026/9/29","提款","0","ACH DISBURSEMENT SEN(2026092800000042)","","融資","0.00","-1,750.00"')

    result = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert result.created == 0
    assert result.skipped_duplicates == 1
    assert db_session.query(models.BrokerCashFlow).count() == 1


def test_missing_fx_falls_back_to_the_latest_prior_rate(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 7, 23))
    raw = _csv('"2026/7/25","其他","0","rebate for wire 2026-07-23","","現金","0.00","25.00"')

    result = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert result.errors == []
    flow = db_session.query(models.BrokerCashFlow).one()
    assert flow.fx_rate_to_twd == Decimal("31.42000000")


def test_missing_fx_still_fails_when_no_recent_prior_rate(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 6, 19))
    raw = _csv('"2026/7/25","其他","0","rebate for wire 2026-07-23","","現金","0.00","25.00"')

    result = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert result.created == 0
    assert "missing FX rate for 2026-07-25 USD" in result.errors[0].message


def test_missing_history_is_backfilled_once_before_commit(db_session, monkeypatch, backfill_calls) -> None:
    def fake_backfill(db, period):
        backfill_calls.append(period)
        _seed_usd_fx(db, date(2024, 12, 2), date(2024, 12, 4))
        return quote_fx_rate_service.RefreshResult(ok_count=2, skipped_count=0, errors=[])

    monkeypatch.setattr(import_service, "_fetch_fx_history", fake_backfill)
    raw = _csv(
        '"2024/12/4","其他","0","REBATE FOR WIRE 2024-12-02","","現金","0.00","25.00"',
        '"2024/12/2","存款","0","Wire Funds Received","","融資","0.00","1,900.00"',
    )

    result = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert result.errors == []
    assert result.created == 2
    assert len(backfill_calls) == 1
    assert backfill_calls[0] in {"2y", "5y"}


def test_no_backfill_when_every_row_has_a_rate(db_session, backfill_calls) -> None:
    _seed_usd_fx(db_session, date(2026, 7, 23))
    raw = _csv('"2026/7/23","買進","10","Energy Fuels Inc","UUUU","融資","14.20","-142.00"')

    import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert backfill_calls == []


def test_parse_gives_one_name_per_symbol_without_a_clean_description() -> None:
    parsed = broker_firstrade_service.parse(
        _csv(
            '"2024/8/20","買進","1","VANGUARD STAR FD VANGUARD TOTAL INTL STOCK INDEX FD ETF SHS UNSOLICITED PRODUCT DESCRIPTION UNDER SEPARATE COVER S/D: 08/21/2024","VXUS","融資","61.40","-61.40"',
            '"2024/8/19","買進","0.32145","VANGUARD STAR FD VANGUARD TOTAL INTL STOCK INDEX FD ETF SHS PRODUCT DESCRIPTION UNDER SEPARATE COVER S/D: 08/20/2024","VXUS","融資","62.2199","-20.00"',
        )
    )

    assert {row.payload["name"] for row in parsed.rows} == {
        "VANGUARD STAR FD VANGUARD TOTAL INTL STOCK INDEX FD ETF SHS"
    }


def test_five_decimal_fractional_share_matches_its_stored_four_decimal_row(db_session) -> None:
    from datetime import datetime, timezone

    _seed_usd_fx(db_session, date(2024, 8, 19))
    db_session.add(
        models.Transaction(
            symbol="VXUS",
            market="US",
            name="Vanguard Total International Stock ETF",
            type=models.TransactionType.BUY,
            position_side=models.PositionSide.LONG,
            quantity=Decimal("0.3215"),  # Numeric(_, 4) rounds 0.32145 half-up
            price=Decimal("62.2199"),
            currency="USD",
            fx_rate_to_twd=Decimal("31.42"),
            trade_date=datetime(2024, 8, 19, tzinfo=timezone.utc),
            fee=Decimal("0"),
            tax=Decimal("0"),
            broker="FIRSTRADE",
            import_fingerprint="legacy",
        )
    )
    db_session.commit()
    raw = _csv('"2024/8/19","買進","0.32145","VANGUARD STAR FD ETF SHS S/D: 08/20/2024","VXUS","融資","62.2199","-20.00"')

    result = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert (result.created, result.skipped_duplicates) == (0, 1)


def test_a_fingerprint_match_owns_its_stored_row_before_content_matching(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 7, 23))
    wire_a = '"2026/7/23","存款","0","Wire A","","融資","0.00","100.00"'
    import_service.commit_transactions(db_session, broker_firstrade_service.parse(_csv(wire_a)), dry_run=False)
    raw = _csv('"2026/7/23","存款","0","Wire B","","融資","0.00","100.00"', wire_a)

    result = import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)

    assert (result.created, result.skipped_duplicates) == (1, 1)
    notes = {flow.note for flow in db_session.query(models.BrokerCashFlow)}
    assert notes == {"Wire A", "Wire B"}


def test_a_trade_fingerprint_match_owns_its_stored_row_before_content_matching(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 7, 23))
    fill = '"2026/7/23","買進","10","Energy Fuels Inc","UUUU","融資","14.20","-142.00"'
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
    _seed_usd_fx(db_session, date(2026, 7, 23))
    raw = _csv(
        '"2026/7/23","買進","0.47441","ABC CORP","ABC","融資","10.00","-4.74"',
        '"2026/7/23","買進","0.47442","ABC CORP","ABC","融資","10.00","-4.74"',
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


@pytest.mark.parametrize("marked", [True, False])
def test_backfill_sell_fees_never_picks_an_adjustment_row(db_session, marked) -> None:
    """Stored first with the content of the file's sell (at price zero, as adjustments are), so only the mark decides."""
    first = _store_sell(db_session, fee=Decimal("0"))
    trade = _store_sell(db_session, fee=Decimal("0"))
    first.adjustment_kind = "rounding_residue" if marked else None
    first.price = trade.price = Decimal("0")
    db_session.commit()
    parsed = broker_firstrade_service.parse(_csv(_FEE_SELL))
    parsed.rows[0].payload["price"] = Decimal("0")

    updates = broker_firstrade_service.backfill_sell_fees(db_session, [parsed], apply=True)

    picked, left = (trade, first) if marked else (first, trade)
    assert [u.transaction_id for u in updates] == [picked.id]
    db_session.expire_all()
    assert (picked.fee, left.fee) == (Decimal("0.03"), Decimal("0"))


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
# Row by row the two shapes never match. The later shape is not written (it would count the shares twice) and not
# called a duplicate (rounded quantities cannot prove it): its rows are errors for the user to compare.

_SPLIT = (
    '"2026/7/23","買進","1","Energy Fuels Inc","UUUU","融資","14.20","-14.20"',
    '"2026/7/23","買進","1","Energy Fuels Inc","UUUU","融資","14.20","-14.20"',
)
_MERGED = ('"2026/7/23","買進","2","***ENERGY FUELS INC UNSOLICITED S/D: 07/24/2026","UUUU","融資","14.20","-28.40"',)
_AT_1420 = "UUUU BUY 14.2000 on 2026-07-23"
_AT_7 = "UUUU BUY 7.0000 on 2026-07-23"
_AGREE = "agree to the 4 decimals stored, in rows that do not match one to one"
_DIFFER = "in rows that match no stored row"


def _import(db_session, *lines: str, dry_run: bool = False):
    parsed = broker_firstrade_service.parse(_csv(*lines))
    return parsed, import_service.commit_transactions(db_session, parsed, dry_run=dry_run)


def _stored_quantities(db_session, type_=models.TransactionType.BUY) -> list[Decimal]:
    rows = db_session.query(models.Transaction).filter_by(symbol="UUUU", type=type_).order_by(models.Transaction.id)
    return [tx.quantity for tx in rows]


def _assert_flagged(db_session, stored: tuple[str, ...], incoming: tuple[str, ...], wording: str) -> None:
    """Every incoming row is an error carrying `wording`, in dry run and commit, and nothing stored changes."""
    _seed_usd_fx(db_session, date(2026, 7, 23))
    _, first = _import(db_session, *stored)
    assert (first.created, first.errors) == (len(stored), [])
    before = _stored_quantities(db_session)

    for dry_run in (True, False):
        rows, result = _import(db_session, *incoming, dry_run=dry_run)

        assert [row.status for row in rows.rows] == ["error"] * len(incoming)
        assert (result.created, result.skipped_duplicates) == (0, 0)
        assert [error.row_index for error in result.errors] == list(range(1, len(incoming) + 1))
        assert all(wording in error.message for error in result.errors), [error.message for error in result.errors]
    assert _stored_quantities(db_session) == before


@pytest.mark.parametrize("first, second", [(_SPLIT, _MERGED), (_MERGED, _SPLIT)], ids=["split-then-merged", "merged-then-split"])
def test_a_fill_reshaped_between_exports_is_flagged_and_not_written(db_session, first, second) -> None:
    _assert_flagged(db_session, first, second, f"{_AT_1420}: stored quantity 2 and this file's 2 {_AGREE}")


def test_a_reshaped_fill_is_flagged_on_every_import_and_the_stored_shape_stays_duplicate(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 7, 23))
    _import(db_session, *_SPLIT)
    _import(db_session, *_MERGED)

    rows, again = _import(db_session, *_MERGED)
    _, back = _import(db_session, *_SPLIT)

    assert [row.status for row in rows.rows] == ["error"]
    assert (again.created, again.skipped_duplicates, len(again.errors)) == (0, 0, 1)
    assert (back.created, back.skipped_duplicates, back.errors) == (0, 2, [])
    assert _stored_quantities(db_session) == [Decimal("1.0000"), Decimal("1.0000")]


def test_an_extra_fill_at_the_same_price_and_day_is_still_imported(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 7, 23))
    _import(db_session, *_SPLIT)

    rows, result = _import(db_session, *_SPLIT, _SPLIT[0])

    assert (result.created, result.skipped_duplicates, result.errors) == (1, 2, [])
    assert [row.status for row in rows.rows] == ["duplicate", "duplicate", "new"]
    assert _stored_quantities(db_session) == [Decimal("1.0000")] * 3


def test_rows_that_match_as_they_are_leave_the_rest_to_be_compared(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 7, 23))
    five = '"2026/7/23","買進","5","Energy Fuels Inc","UUUU","融資","14.20","-71.00"'
    _import(db_session, *_SPLIT, five)

    rows, result = _import(db_session, five, *_MERGED)

    # The 5 answers its stored row and stays out of the totals: 2 against 2, not 7 against 7.
    assert [row.status for row in rows.rows] == ["duplicate", "error"]
    assert (result.created, result.skipped_duplicates) == (0, 1)
    assert [error.row_index for error in result.errors] == [2]
    assert f"{_AT_1420}: stored quantity 2 and this file's 2 {_AGREE}" in result.errors[0].message


@pytest.mark.parametrize(
    "stored, incoming, stored_total, file_total",
    [
        ((_SPLIT[0],), _MERGED, "1", "2"),  # an export taken before the second partial fill
        (_MERGED, (_SPLIT[0],), "2", "1"),  # that early export, imported late
        (
            _SPLIT,
            (*_MERGED, '"2026/7/23","買進","3","Energy Fuels Inc","UUUU","融資","14.20","-42.60"'),
            "2",
            "5",
        ),
    ],
    ids=["file-has-more", "file-has-less", "merged-row-beside-another-fill"],
)
def test_totals_that_differ_are_flagged_and_nothing_is_guessed(db_session, stored, incoming, stored_total, file_total) -> None:
    _assert_flagged(db_session, stored, incoming, f"{_AT_1420}: stored quantity {stored_total}, this file {file_total} {_DIFFER}")


def test_only_the_same_side_price_and_day_are_compared(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 7, 23), date(2026, 7, 27))
    _import(db_session, *_SPLIT)

    rows, result = _import(
        db_session,
        '"2026/7/23","賣出","2","Energy Fuels Inc","UUUU","融資","14.20","28.40"',
        '"2026/7/23","買進","2","Energy Fuels Inc","UUUU","融資","14.21","-28.42"',
        '"2026/7/27","買進","2","Energy Fuels Inc","UUUU","融資","14.20","-28.40"',
        '"2026/7/23","買進","2","Energy Transfer LP","ET","融資","14.20","-28.40"',
    )

    assert (result.created, result.skipped_duplicates, result.errors) == (4, 0, [])
    assert {row.status for row in rows.rows} == {"new"}


def test_a_sell_reshaped_between_exports_is_flagged_and_the_stored_rows_keep_their_fees(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 7, 23))
    _import(
        db_session,
        '"2026/7/23","賣出","30","Energy Fuels Inc","UUUU","融資","14.20","425.99"',
        '"2026/7/23","賣出","70","Energy Fuels Inc","UUUU","融資","14.20","993.98"',
    )

    rows, result = _import(db_session, '"2026/7/23","賣出","100","Energy Fuels Inc","UUUU","融資","14.20","1419.96"')

    assert [row.status for row in rows.rows] == ["error"]
    assert (result.created, result.skipped_duplicates) == (0, 0)
    assert f"UUUU SELL 14.2000 on 2026-07-23: stored quantity 100 and this file's 100 {_AGREE}" in result.errors[0].message
    sells = db_session.query(models.Transaction).filter_by(symbol="UUUU", type=models.TransactionType.SELL)
    assert sorted((tx.quantity, tx.fee) for tx in sells) == [(Decimal("30.0000"), Decimal("0.01")), (Decimal("70.0000"), Decimal("0.02"))]


def test_a_row_claimed_by_its_fingerprint_is_not_counted_again(db_session) -> None:
    """The merged row is stored under its own fingerprint; a later split export must not see it as spare quantity."""
    _seed_usd_fx(db_session, date(2026, 7, 23))
    _import(db_session, *_MERGED)

    rows, result = _import(db_session, *_MERGED, *_SPLIT)

    # The merged row owns the stored row, so nothing stored is left for the two partial rows: one export never lists
    # a fill in both shapes, so they are fills of their own.
    assert [row.status for row in rows.rows] == ["duplicate", "new", "new"]
    assert (result.created, result.skipped_duplicates, result.errors) == (2, 1, [])


def test_a_row_matched_by_content_is_not_part_of_the_comparison(db_session) -> None:
    """A stored row under an older fingerprint answers its own incoming row; only what is left is compared."""
    _seed_usd_fx(db_session, date(2026, 7, 23))
    _add_existing_trade(db_session, name="Energy Fuels Inc", fingerprint="legacy-name-based-hash")  # 10 @ 14.20
    ten = '"2026/7/23","買進","10","Energy Fuels Inc","UUUU","融資","14.20","-142.00"'

    _, first = _import(db_session, ten, _SPLIT[0])  # one partial fill stored beside it
    assert (first.created, first.skipped_duplicates, first.errors) == (1, 1, [])
    rows, result = _import(db_session, ten, *_MERGED)

    # 10 answers the legacy row. That leaves stored 1 against the file's 2: flagged, and only that row.
    assert [row.status for row in rows.rows] == ["duplicate", "error"]
    assert (result.created, result.skipped_duplicates) == (0, 1)
    assert [error.row_index for error in result.errors] == [2]
    assert f"stored quantity 1, this file 2 {_DIFFER}" in result.errors[0].message

    _, second = _import(db_session, ten, *_SPLIT)  # the second partial fill arrives
    assert (second.created, second.skipped_duplicates, second.errors) == (1, 2, [])
    rows, result = _import(db_session, ten, *_MERGED)

    assert [row.status for row in rows.rows] == ["duplicate", "error"]
    assert (result.created, result.skipped_duplicates) == (0, 1)
    assert f"stored quantity 2 and this file's 2 {_AGREE}" in result.errors[0].message


def test_a_fingerprint_match_takes_one_stored_row_only(db_session) -> None:
    """Two identical partial fills are stored and the file lists one: the other is still spare quantity."""
    _seed_usd_fx(db_session, date(2026, 7, 23))
    _import(db_session, *_SPLIT)

    rows, result = _import(db_session, _SPLIT[0], '"2026/7/23","買進","4","Energy Fuels Inc","UUUU","融資","14.20","-56.80"')

    assert [row.status for row in rows.rows] == ["duplicate", "error"]
    assert (result.created, result.skipped_duplicates) == (0, 1)
    assert f"stored quantity 1, this file 4 {_DIFFER}" in result.errors[0].message
    assert _stored_quantities(db_session) == [Decimal("1.0000"), Decimal("1.0000")]


# Why equal totals are never called a duplicate: the export has 5 decimals and the column 4, and a stored row does not
# record whether it was rounded. Each case below is flagged; some are the same fills, some hide a new one, and the
# stored quantities cannot tell which.
_PART_A = '"2026/7/23","買進","0.12345","Energy Fuels Inc","UUUU","融資","7.00","-0.86"'  # stored 0.1235
_PART_B = '"2026/7/23","買進","0.23445","Energy Fuels Inc","UUUU","融資","7.00","-1.64"'  # stored 0.2345
_WHOLE = '"2026/7/23","買進","0.35790","***ENERGY FUELS INC UNSOLICITED S/D: 07/24/2026","UUUU","融資","7.00","-2.51"'  # 0.3579


def _fraction_row(quantity: str) -> str:
    return f'"2026/7/23","買進","{quantity}","Energy Fuels Inc","UUUU","融資","7.00","-1.00"'


@pytest.mark.parametrize(
    "stored, incoming, totals",
    [
        # 0.12345 + 0.23445 is stored as 0.3580; its merged row as 0.3579. The same fill, as far as anyone can say.
        ((_PART_A, _PART_B), (_WHOLE,), "stored quantity 0.358 and this file's 0.3579"),
        ((_WHOLE,), (_PART_A, _PART_B), "stored quantity 0.3579 and this file's 0.358"),
        # Stored 0.1112 + 0.2223 = 0.3335 (from 0.11115 + 0.22225); a later 0.00020 fill is inside the merged 0.33360.
        ((_fraction_row("0.11115"), _fraction_row("0.22225")), (_fraction_row("0.33360"),), "stored quantity 0.3335 and this file's 0.3336"),
        # A new fill of its own beside the merged row, exactly making up the rounding.
        ((_PART_A, _PART_B), (_WHOLE, _fraction_row("0.00010")), "stored quantity 0.358 and this file's 0.358"),
        ((_fraction_row("0.5"), _fraction_row("0.25")), (_fraction_row("0.75"),), "stored quantity 0.75 and this file's 0.75"),
        # Stored whole numbers are no more exact: 0.99996 + 1.99996 is stored as 1 + 2, and the merged 3.00000 holds
        # a new 0.00008.
        ((_fraction_row("0.99996"), _fraction_row("1.99996")), (_fraction_row("3.00000"),), "stored quantity 3 and this file's 3"),
        # Nor is an incoming one: 1.99996 against stored 1 + 1.
        ((_fraction_row("1"), _fraction_row("1")), (_fraction_row("1.99996"),), "stored quantity 2 and this file's 2"),
    ],
    ids=[
        "rounds-apart", "rounds-apart-reversed", "new-fill-inside-the-merged-row", "new-fill-beside-it",
        "equal-fractions", "stored-whole-numbers-that-were-rounded", "incoming-rounds-to-a-whole-number",
    ],
)
def test_totals_that_agree_are_flagged_too_because_rounding_hides_small_fills(db_session, stored, incoming, totals) -> None:
    _assert_flagged(db_session, stored, incoming, f"{_AT_7}: {totals} {_AGREE}")


def test_fractional_totals_further_apart_than_rounding_are_reported_as_differing(db_session) -> None:
    # Stored 0.3580 in 2 rows, 1 incoming row: rounding explains up to 0.00015; 0.3582 is 0.0002 away.
    _assert_flagged(
        db_session, (_PART_A, _PART_B), (_fraction_row("0.35820"),), f"{_AT_7}: stored quantity 0.358, this file 0.3582 {_DIFFER}"
    )


def _hand_row(quantity: str, fingerprint: str, row_index: int) -> import_service.ParsedRow:
    template = broker_firstrade_service.parse(_csv('"2026/7/23","買進","1","Energy Fuels Inc","UUUU","融資","14.20","-14.20"')).rows[0]
    return import_service.ParsedRow(
        row_index=row_index, fingerprint=fingerprint, payload={**template.payload, "quantity": Decimal(quantity)}
    )


def test_a_row_built_with_more_decimals_than_the_column_is_compared_as_it_would_be_stored(db_session) -> None:
    _seed_usd_fx(db_session, date(2026, 7, 23))
    _import(db_session, *_SPLIT)

    parsed = import_service.ParseResult(rows=[_hand_row("1.99996", "hand", 1)], errors=[])
    result = import_service.commit_transactions(db_session, parsed, dry_run=False)

    assert [row.status for row in parsed.rows] == ["error"]
    assert f"{_AT_1420}: stored quantity 2 and this file's 2 {_AGREE}" in result.errors[0].message


@pytest.mark.parametrize("quantity", ["2", "5"], ids=["totals-agree", "totals-differ"])
def test_a_fingerprint_repeated_after_a_flagged_row_is_an_in_batch_duplicate(db_session, quantity) -> None:
    """The parser never repeats a fingerprint, but the walk that finds the groups and the one that writes must agree
    when a caller does: the second row is the in-batch duplicate it always was, not a new trade."""
    _seed_usd_fx(db_session, date(2026, 7, 23))
    _import(db_session, *_SPLIT)

    for dry_run in (True, False):
        parsed = import_service.ParseResult(rows=[_hand_row(quantity, "same", 1), _hand_row(quantity, "same", 2)], errors=[])
        result = import_service.commit_transactions(db_session, parsed, dry_run=dry_run)

        assert [row.status for row in parsed.rows] == ["error", "duplicate"]
        assert (result.created, len(result.errors)) == (0, 1)
    assert _stored_quantities(db_session) == [Decimal("1.0000"), Decimal("1.0000")]


@pytest.mark.parametrize(
    ("line", "message"),
    [
        (buy(symbol="XXXT", quantity="0"), "the quantity is not greater than 0"),
        (buy(symbol="XXXT", quantity="0.00004"), "the quantity is not greater than 0"),  # stored as 0.0000
        (sell("2026/3/2", symbol="XXXT", quantity="0"), "the quantity is not greater than 0"),
        (buy(symbol="XXXT", price="-11.00"), "the price is negative"),
        (buy(symbol=" "), "the row has no symbol"),
    ],
    ids=["zero quantity", "quantity stored as zero", "zero quantity sell", "negative price", "blank symbol"],
)
def test_a_trade_the_ledger_cannot_hold_is_an_error_and_not_a_row(line, message) -> None:
    parsed = broker_firstrade_service.parse(csv(buy(), line, buy()))

    assert [(row.row_index, row.payload["fingerprint_note"]) for row in parsed.rows] == [(1, None), (3, "#2")]
    assert [(e.row_index, e.code, e.message, e.day) for e in parsed.errors] == [
        (2, import_service.PARSE_ERROR, message, date(2026, 3, 2)),
    ]


def test_what_the_ledger_accepts_stays_a_row() -> None:
    """Only what the database refuses is turned away: a price of zero and a cash amount of zero are stored."""
    parsed = broker_firstrade_service.parse(csv(buy(price="0.00"), deposit(amount="0.00")))

    assert [row.payload["_kind"] for row in parsed.rows] == ["transaction", "cash_flow"]
    assert parsed.errors == []


def _legacy_dividend_fingerprint(amount="10.00", note=None, day=date(2026, 3, 3)) -> str:
    """The fingerprint a dividend row had before its tax became a row."""
    return cash_flow_fingerprint(
        broker="FIRSTRADE", date_=day, type_="dividend_cash", amount=Decimal(amount), currency="USD",
        note=dividend_note() if note is None else note,
    )


def test_a_dividend_with_withheld_tax_is_two_rows_of_one_line() -> None:
    parsed = broker_firstrade_service.parse(csv(dividend()))

    assert parsed.errors == []
    paid, tax = parsed.rows
    assert (paid.row_index, tax.row_index) == (1, 1)
    assert (paid.payload["cash_flow_type"], paid.payload["amount"]) == ("dividend_cash", Decimal("10.00"))
    assert "withholding" not in paid.payload
    assert paid.fingerprint == _legacy_dividend_fingerprint()  # a dividend the ledger has stays a duplicate
    assert (tax.payload["cash_flow_type"], tax.payload["amount"]) == ("fee", Decimal("-3.0000"))
    assert tax.payload["withholding"] is True
    assert tax.payload["date"] == paid.payload["date"]
    assert tax.payload["note"] == "TAX WITHHELD ON: " + dividend_note()
    assert tax.fingerprint != paid.fingerprint


@pytest.mark.parametrize("tax", [None, "0.00000", "0"], ids=["nothing stated", "zero", "zero without decimals"])
def test_a_dividend_without_withheld_tax_is_one_row(tax) -> None:
    parsed = broker_firstrade_service.parse(csv(dividend(tax=tax)))

    assert [row.payload["cash_flow_type"] for row in parsed.rows] == ["dividend_cash"]
    assert parsed.errors == []


def test_a_fund_name_with_the_word_tax_is_no_withholding() -> None:
    note = "Zeta TAX EXEMPT Test Fund CASH DIV ON 5 SHS REC 02/27/26 PAY 03/03/26"
    parsed = broker_firstrade_service.parse(csv(dividend(note=note)))

    assert [row.payload["cash_flow_type"] for row in parsed.rows] == ["dividend_cash"]
    assert parsed.errors == []


@pytest.mark.parametrize(
    "note",
    [
        dividend_note(tax=None) + " NON-RES TAX WITHHELD",
        dividend_note(tax=None) + " NON-RES TAX WITHHELD $",
        dividend_note(tax=None) + " NON-RES TAX WITHHELD SEE STATEMENT",
        dividend_note(tax=None) + " NRA WITHHOLDING 3.00",
        dividend_note(tax="10.00000"),  # as much as the dividend
        dividend_note(tax="12.00000"),  # more than the dividend
        dividend_note(tax="1,2"),  # not read as 12
        dividend_note(tax="0.0.5"),  # not read as 0.0
        dividend_note(tax="3.00000."),
        dividend_note(tax="0.00001"),  # above zero, nothing as stored
        dividend_note(tax=None) + " TAX DEDUCTED $3.00",
        dividend_note(tax=None) + " FOREIGN TAX PAID $3.00",
        dividend_note() + " NON-RES TAX WITHHELD $1.00000",
        dividend_note() + " FOREIGN TAX PAID $1.00",
        dividend_note(tax=None) + " FED W/H $3.00",
        dividend_note(tax=None) + " $0.50 PER SHARE",
    ],
    ids=[
        "no amount", "dollar sign only", "words", "another wording", "all of it", "more than it", "comma in the wrong place",
        "two points", "trailing point", "below what is stored", "deducted", "foreign tax", "stated twice",
        "a second tax beside it", "abbreviated", "another dollar amount",
    ],
)
def test_withheld_tax_that_cannot_be_used_flags_the_line_and_books_nothing_of_it(note) -> None:
    parsed = broker_firstrade_service.parse(csv(deposit(), dividend(note=note), deposit("2026/3/4")))

    assert [row.row_index for row in parsed.rows] == [1, 3]
    (error,) = parsed.errors
    assert (error.row_index, error.code, error.day) == (2, import_service.TAX_UNREADABLE, date(2026, 3, 3))
    assert "Zeta" not in error.message and "10" not in error.message


@pytest.mark.parametrize(
    "line",
    [
        dividend(amount="4.50", note="Zeta Test Corp NON-RES TAX REFUND FOR 2025"),
        dividend(amount="-4.50", note="Zeta Test Corp REVERSAL OF NON-RES TAX WITHHELD $4.50000"),
        '"2026/3/3","其他","0","ADJ NON-RES TAX WITHHELD ZZZT","","現金","0.00","4.50"',
        '"2026/3/3","存款","0","TAX RECLAIM CREDIT","","現金","0.00","4.50"',
        '"2026/3/3","利息收入","0","TAX ADJUSTMENT ON INTEREST","","現金","0.00","0.05"',
        '"2026/3/3","存款","0","NRA WITHHOLDING REFUND","","現金","0.00","4.50"',
        '"2026/3/3","存款","0","NON-RES TAX WITHHELD CORRECTION","","現金","0.00","4.50"',
        '"2026/3/3","利息收入","0","TAX REBATE","","現金","0.00","0.05"',
        '"2026/3/3","提款","0","TAXES PAID","","現金","0.00","-4.50"',
        dividend(note=dividend_note() + " CORRECTED"),
        '"2026/3/3","存款","0","FED W/H REFUND","","現金","0.00","4.50"',
        dividend(amount="4.50", note="TAX REIMBURSEMENT"),
        dividend(amount="4.50", note="Zeta Test Corp TAX PAYMENT"),
        '"2026/3/3","其他","0","IRS FORM 1042-S FEE","","現金","0.00","-4.50"',
    ],
    ids=[
        "refund as a dividend", "reversal", "adjustment as other", "reclaim as a deposit", "adjustment as interest",
        "refund without the word tax", "correction as a deposit", "rebate as interest", "tax as a withdrawal",
        "corrected dividend", "abbreviated refund", "reimbursement", "tax without a dividend", "tax form",
    ],
)
def test_tax_given_back_is_not_booked_by_guessing(line) -> None:
    parsed = broker_firstrade_service.parse(csv(deposit(), line))

    assert [row.row_index for row in parsed.rows] == [1]
    (error,) = parsed.errors
    assert (error.row_index, error.code) == (2, import_service.TAX_REFUND)
    assert "Zeta" not in error.message and "4.50" not in error.message


def test_two_dividends_of_one_day_alike_in_everything_are_two_payments() -> None:
    parsed = broker_firstrade_service.parse(csv(dividend(), dividend(), dividend("2026/3/4")))

    assert [(r.row_index, r.payload["cash_flow_type"]) for r in parsed.rows] == [
        (1, "dividend_cash"), (1, "fee"), (2, "dividend_cash"), (2, "fee"), (3, "dividend_cash"), (3, "fee"),
    ]
    assert len({row.fingerprint for row in parsed.rows}) == 6
    assert parsed.rows[0].fingerprint == _legacy_dividend_fingerprint()
    # The place among its likes is counted per day: the same file read again gives the same fingerprints.
    again = broker_firstrade_service.parse(csv(dividend(), dividend(), dividend("2026/3/4")))
    assert [row.fingerprint for row in again.rows] == [row.fingerprint for row in parsed.rows]


def test_other_cash_rows_are_fingerprinted_as_before() -> None:
    parsed = broker_firstrade_service.parse(csv(deposit()))

    assert parsed.rows[0].fingerprint == cash_flow_fingerprint(
        broker="FIRSTRADE", date_=date(2026, 3, 3), type_="deposit", amount=Decimal("70.00"), currency="USD",
        note="INVENTED DEPOSIT",
    )


def test_two_dividends_of_different_amounts_that_state_the_same_tax_keep_both_tax_rows() -> None:
    note = dividend_note(tax="1.00000")
    parsed = broker_firstrade_service.parse(csv(dividend(amount="10.00", note=note), dividend(amount="11.00", note=note)))

    assert [(r.payload["cash_flow_type"], r.payload["amount"]) for r in parsed.rows] == [
        ("dividend_cash", Decimal("10.00")), ("fee", Decimal("-1.0000")),
        ("dividend_cash", Decimal("11.00")), ("fee", Decimal("-1.0000")),
    ]
    assert len({row.fingerprint for row in parsed.rows}) == 4
    first_tax, second_tax = parsed.rows[1], parsed.rows[3]
    assert first_tax.fingerprint == cash_flow_fingerprint(
        broker="FIRSTRADE", date_=date(2026, 3, 3), type_="fee", amount=Decimal("-1"), currency="USD",
        note="TAX WITHHELD ON: " + note,
    )
    assert second_tax.fingerprint == cash_flow_fingerprint(
        broker="FIRSTRADE", date_=date(2026, 3, 3), type_="fee", amount=Decimal("-1"), currency="USD",
        note="TAX WITHHELD ON: " + note + " #2",
    )


def test_a_thousands_separator_is_read_and_a_fund_named_for_tax_still_has_its_tax_row() -> None:
    note = "Zeta TAX EXEMPT Test Fund CASH DIV ON 900 SHS NON-RES TAX WITHHELD $1,234.50000"
    parsed = broker_firstrade_service.parse(csv(dividend(amount="5,000.00", note=note)))

    assert parsed.errors == []
    assert [row.payload["amount"] for row in parsed.rows] == [Decimal("5000.00"), Decimal("-1234.5000")]


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 0, 1), (1, 2, 0)], ids=["as written", "odd one first", "odd one in the middle"])
def test_a_description_that_ends_like_a_place_cannot_take_another_rows_fingerprint(order) -> None:
    note = dividend_note(tax="1.00000")
    lines = [dividend(amount="10.00", note=note), dividend(amount="11.00", note=note), dividend(amount="12.00", note=note + " #2")]
    parsed = broker_firstrade_service.parse(csv(*(lines[i] for i in order)))

    assert parsed.errors == []
    assert len(parsed.rows) == 6
    assert len({row.fingerprint for row in parsed.rows}) == 6


def test_a_wire_deposit_and_a_plain_refund_are_no_tax_rows() -> None:
    parsed = broker_firstrade_service.parse(
        csv(
            '"2026/3/3","存款","0","FED WIRE DEPOSIT","","現金","0.00","70.00"',
            '"2026/3/4","存款","0","ACH RETURN REFUND","","現金","0.00","5.00"',
        )
    )

    assert parsed.errors == []
    assert [row.payload["cash_flow_type"] for row in parsed.rows] == ["deposit", "deposit"]



# --- fully-paid-lending rebates: interest before tax, and the tax its description states ----------------------


def _interest_fingerprint(amount="0.20", note=None, day=date(2026, 3, 3)) -> str:
    """The fingerprint an interest row has always had: no place, the description as the file has it."""
    return cash_flow_fingerprint(
        broker="FIRSTRADE", date_=day, type_="interest", amount=Decimal(amount), currency="USD",
        note=lending_note() if note is None else note,
    )


def test_a_lending_rebate_with_withheld_tax_is_two_rows_of_one_line() -> None:
    parsed = broker_firstrade_service.parse(csv(lending_rebate()))

    assert parsed.errors == []
    paid, tax = parsed.rows
    assert (paid.row_index, tax.row_index) == (1, 1)
    assert (paid.payload["cash_flow_type"], paid.payload["amount"]) == ("interest", Decimal("0.20"))
    assert paid.payload["note"] == lending_note()
    assert "withholding" not in paid.payload
    assert paid.fingerprint == _interest_fingerprint()  # a rebate the ledger has stays a duplicate
    assert (tax.payload["cash_flow_type"], tax.payload["amount"]) == ("fee", Decimal("-0.0600"))
    assert tax.payload["withholding"] is True
    assert tax.payload["date"] == paid.payload["date"] == date(2026, 3, 3)
    assert tax.payload["note"] == "TAX WITHHELD ON: " + lending_note()
    assert tax.fingerprint == cash_flow_fingerprint(
        broker="FIRSTRADE", date_=date(2026, 3, 3), type_="fee", amount=Decimal("-0.06"), currency="USD",
        note="TAX WITHHELD ON: " + lending_note(),
    )
    assert "symbol" not in paid.payload and "symbol" not in tax.payload


@pytest.mark.parametrize(
    "tax", [None, "0.00000", "0", "0.00001"], ids=["nothing stated", "zero", "zero without decimals", "nothing as stored"]
)
def test_a_lending_rebate_without_tax_is_the_interest_row_it_always_was(tax) -> None:
    parsed = broker_firstrade_service.parse(csv(lending_rebate(tax=tax)))

    assert parsed.errors == []
    (paid,) = parsed.rows
    assert (paid.payload["cash_flow_type"], paid.payload["amount"]) == ("interest", Decimal("0.20"))
    assert paid.fingerprint == _interest_fingerprint(note=lending_note(tax))
    # A stated tax that is nothing as stored is kept on the row as the file states it, for the check's warning.
    assert paid.payload.get("tax_rounds_to_zero") == tax


def test_a_rebate_with_a_tax_row_or_no_stated_tax_carries_no_zero_tax_mark() -> None:
    parsed = broker_firstrade_service.parse(csv(lending_rebate(), lending_rebate("2026/3/4", tax=None), dividend("2026/3/5")))

    assert parsed.errors == []
    assert all("tax_rounds_to_zero" not in row.payload for row in parsed.rows)


@pytest.mark.parametrize("tax", ["0.06000", "0.00001", None], ids=["with tax", "tax of nothing", "no tax"])
def test_a_lending_rebate_gets_no_symbol_whatever_the_line_has_in_its_symbol_column(tax) -> None:
    plain = broker_firstrade_service.parse(csv(lending_rebate(tax=tax)))
    named = broker_firstrade_service.parse(csv(lending_rebate(tax=tax, symbol="ZZZT")))

    assert named.errors == [] and len(named.rows) == (2 if tax == "0.06000" else 1)
    assert all("symbol" not in row.payload for row in plain.rows + named.rows)
    assert [row.fingerprint for row in named.rows] == [row.fingerprint for row in plain.rows]


def test_a_lending_rebate_is_known_by_the_start_of_its_description_in_any_case() -> None:
    parsed = broker_firstrade_service.parse(csv(lending_rebate(note=lending_note().lower())))

    assert parsed.errors == []
    assert [(r.payload["cash_flow_type"], r.payload["amount"]) for r in parsed.rows] == [
        ("interest", Decimal("0.20")), ("fee", Decimal("-0.0600")),
    ]


_PLAIN = lending_note(tax=None)


@pytest.mark.parametrize(
    ("note", "amount"),
    [
        ("FULLYPAID LENDING REBATE Feb2026 REBATE NON-RES TAX WITHHELD", "0.20"),
        ("FULLYPAID LENDING REBATE Feb2026 REBATE NON-RES TAX WITHHELD $0.06000", "0.20"),
        ("FULLYPAID LENDING REBATE Feb2026 REBATE NON-RES TAX WITHHELD DUE 12/31/2040 $0.06000", "0.20"),
        ("FULLYPAID LENDING REBATE Feb2026 REBATE NON-RES TAX WITHHELD DUE 2040-12-31 0.000 $0.06000", "0.20"),
        ("FULLYPAID LENDING REBATE Feb2026 REBATE NON-RES TAX WITHHELD DUE 12/31/2040 0.000 0.06000", "0.20"),
        ("FULLYPAID LENDING REBATE Feb2026 REBATE NON-RES TAX WITHHELD DUE 12/31/2040 0.000 $", "0.20"),
        (lending_note() + " SEE STATEMENT", "0.20"),
        (lending_note(tax="0.20000"), "0.20"),  # as much as the rebate
        (lending_note(tax="0.30000"), "0.20"),  # more than the rebate
        (lending_note(), "-0.20"),  # a rebate taken back that states tax
        (lending_note(), "0"),
        (lending_note(tax="0,06"), "0.20"),
        (lending_note(tax="0.0.6"), "0.20"),
        (lending_note(tax="0.06000."), "0.20"),
        (lending_note().replace("REBATE NON-RES", "REBATE NON-RES TAX WITHHELD $0.01000 NON-RES"), "0.20"),
        (lending_note().replace("REBATE NON-RES", "REBATE $0.50 NON-RES"), "0.20"),
        (lending_note().replace("Feb2026", "Feb2026 $0.50"), "0.20"),
        (_PLAIN + " TAX DEDUCTED 0.06", "0.20"),
        (_PLAIN + " NRA WITHHOLDING 0.06", "0.20"),
        (_PLAIN + " FED W/H", "0.20"),
        (_PLAIN + " $0.06000", "0.20"),
    ],
    ids=[
        "no amount", "the dividend form", "no rate", "another date form", "no dollar sign", "dollar sign only",
        "words after the amount", "all of it", "more than it", "a negative rebate", "a rebate of nothing",
        "comma in the wrong place", "two points", "trailing point", "stated twice", "another dollar amount",
        "an amount after the month",
        "deducted", "another wording", "abbreviated", "an amount without words",
    ],
)
def test_lending_tax_that_cannot_be_used_flags_the_line_and_books_nothing_of_it(note, amount) -> None:
    parsed = broker_firstrade_service.parse(
        csv(deposit(), lending_rebate(note=note, amount=amount), deposit("2026/3/4"))
    )

    assert [row.row_index for row in parsed.rows] == [1, 3]
    (error,) = parsed.errors
    assert (error.row_index, error.code, error.day) == (2, import_service.TAX_UNREADABLE, date(2026, 3, 3))
    assert "LENDING" not in error.message and "0.06" not in error.message and "0.20" not in error.message


@pytest.mark.parametrize(
    "line",
    [
        lending_rebate(note="REVERSAL OF " + lending_note()),
        lending_rebate(note="ADJ " + lending_note()),
        lending_rebate(action="其他"),
        lending_rebate(action="存款"),
        lending_rebate(action="股息"),
        lending_rebate(note="FULLYPAID LENDING REBATES NON-RES TAX WITHHELD DUE 12/31/2040 0.000 $0.06000"),
        '"2026/3/3","利息收入","0","INTEREST ON CREDIT BALANCE NON-RES TAX WITHHELD DUE 12/31/2040 0.000 $0.06000","","現金","0.00","0.20"',
    ],
    ids=[
        "the name is not at the start", "an adjustment before the name", "as other", "as a deposit", "as a dividend",
        "another word at the start", "other interest that states tax",
    ],
)
def test_only_a_lending_rebate_in_the_interest_category_is_read_for_its_tax(line) -> None:
    parsed = broker_firstrade_service.parse(csv(deposit(), line))

    assert [row.row_index for row in parsed.rows] == [1]
    (error,) = parsed.errors
    assert (error.row_index, error.code) == (2, import_service.TAX_REFUND)


def test_a_lending_rebate_without_tax_in_another_category_is_booked_by_that_category() -> None:
    parsed = broker_firstrade_service.parse(csv(lending_rebate(tax=None, action="存款")))

    assert parsed.errors == []
    assert [(r.payload["cash_flow_type"], r.payload["amount"]) for r in parsed.rows] == [("deposit", Decimal("0.20"))]


def test_two_lending_rebates_alike_in_everything_are_one_row_and_one_tax() -> None:
    parsed = broker_firstrade_service.parse(csv(lending_rebate(), lending_rebate(), lending_rebate("2026/3/4")))

    assert parsed.errors == []
    assert [(r.row_index, r.payload["cash_flow_type"]) for r in parsed.rows] == [
        (1, "interest"), (1, "fee"), (2, "interest"), (3, "interest"), (3, "fee"),
    ]
    # The second line is the first row again, as two interest lines alike always were; it brings no second tax.
    assert parsed.rows[2].fingerprint == parsed.rows[0].fingerprint == _interest_fingerprint()
    assert len({row.fingerprint for row in parsed.rows}) == 4


def test_two_lending_rebates_of_different_amounts_that_state_the_same_tax_keep_both_tax_rows() -> None:
    parsed = broker_firstrade_service.parse(csv(lending_rebate(amount="0.20"), lending_rebate(amount="0.21")))

    assert [(r.payload["cash_flow_type"], r.payload["amount"]) for r in parsed.rows] == [
        ("interest", Decimal("0.20")), ("fee", Decimal("-0.0600")),
        ("interest", Decimal("0.21")), ("fee", Decimal("-0.0600")),
    ]
    assert len({row.fingerprint for row in parsed.rows}) == 4
    again = broker_firstrade_service.parse(csv(lending_rebate(amount="0.20"), lending_rebate(amount="0.21")))
    assert [row.fingerprint for row in again.rows] == [row.fingerprint for row in parsed.rows]


def test_a_dividend_and_a_lending_rebate_of_one_day_each_keep_their_tax_row() -> None:
    parsed = broker_firstrade_service.parse(csv(dividend(), lending_rebate(), dividend()))

    assert parsed.errors == []
    assert [(r.row_index, r.payload["cash_flow_type"]) for r in parsed.rows] == [
        (1, "dividend_cash"), (1, "fee"), (2, "interest"), (2, "fee"), (3, "dividend_cash"), (3, "fee"),
    ]
    assert len({row.fingerprint for row in parsed.rows}) == 6
    assert parsed.rows[0].payload["symbol"] == "ZZZT" and "symbol" not in parsed.rows[2].payload


def test_plain_interest_is_booked_and_fingerprinted_as_before() -> None:
    note = "INTEREST ON CREDIT BALANCE AT 0.100% 02/01 THRU 02/28"
    parsed = broker_firstrade_service.parse(csv(f'"2026/3/3","利息收入","0","{note}","","現金","0.00","0.11"'))

    assert parsed.errors == []
    (row,) = parsed.rows
    assert (row.payload["cash_flow_type"], row.payload["amount"]) == ("interest", Decimal("0.11"))
    assert row.fingerprint == _interest_fingerprint("0.11", note)


# --- review round 1: correction wording, non-positive rebates, the exact form -----------------------------------

_REFUSED = "a tax refund, correction or other tax row is not booked automatically; enter it by hand"
_SUFFIX = "NON-RES TAX WITHHELD DUE 12/31/2040 0.000 $0.06000"


@pytest.mark.parametrize(
    "note",
    [
        "FULLYPAID LENDING REBATE CORRECTION NON-RES TAX WITHHELD DUE 12/31/2040 0.000 $0.06",
        f"FULLYPAID LENDING REBATE Feb2026 REBATE CORRECTION {_SUFFIX}",
        f"FULLYPAID LENDING REBATE Feb2026 REBATE REFUND {_SUFFIX}",
        f"FULLYPAID LENDING REBATE REFUND {_SUFFIX}",
        f"FULLYPAID LENDING REBATE Feb2026 REBATE REVERSAL {_SUFFIX}",
        f"FULLYPAID LENDING REBATE Feb2026 REBATE ADJ {_SUFFIX}",
        f"FULLYPAID LENDING REBATE Feb2026 REBATE ADJUSTMENT {_SUFFIX}",
        f"FULLYPAID LENDING REBATE Feb2026 REBATE RECLAIM {_SUFFIX}",
        f"FULLYPAID LENDING REBATE Feb2026 REBATE RETURNED {_SUFFIX}",
        f"FULLYPAID LENDING REBATE Feb2026 REBATE REIMBURSEMENT {_SUFFIX}",
        f"FULLYPAID LENDING REBATE Feb2026 REBATE REBATE {_SUFFIX}",
        f"FULLYPAID LENDING REBATE Feb2026 REBATES {_SUFFIX}",
        f"FULLYPAID LENDING REBATE Feb2026 REBATE-CORRECTION {_SUFFIX}",
        f"FULLYPAID LENDING REBATE CORRECTION REBATE {_SUFFIX}",
        f"FULLYPAID LENDING REBATE Feb2026 REBATE {_SUFFIX} CORRECTED",
        f"FULLYPAID LENDING REBATE Feb2026 REBATE {_SUFFIX} REFUND",
        f"fullypaid lending rebate feb2026 rebate correction {_SUFFIX.lower()}",
        "FULLYPAID LENDING REBATE Feb2026 REBATE DUE 12/31/2040 0.000 TAX ADJUSTMENT",
        "FULLYPAID LENDING REBATE Feb2026 REBATE NON-RES TAX WITHHELD REVERSED",
    ],
    ids=[
        "the review's line", "correction before the statement", "refund before the statement", "refund for the month",
        "reversal", "adj", "adjustment", "reclaim", "returned", "reimbursement", "a third rebate word",
        "rebates for the second word", "correction joined to the second word",
        "correction for the month", "corrected after the amount", "refund after the amount", "lower case",
        "an adjustment without the statement", "reversed without an amount",
    ],
)
@pytest.mark.parametrize("amount", ["0.20", "-0.20"], ids=["paid", "taken back"])
def test_a_lending_line_with_correction_wording_is_refused_as_before_the_lending_rule(note, amount) -> None:
    parsed = broker_firstrade_service.parse(csv(deposit(), lending_rebate(note=note, amount=amount)))

    assert [row.row_index for row in parsed.rows] == [1]  # neither interest nor tax is booked
    (error,) = parsed.errors
    assert (error.row_index, error.code, error.message) == (2, import_service.TAX_REFUND, _REFUSED)


@pytest.mark.parametrize(
    "note",
    [
        "FULLYPAID LENDING REBATE Feb2026 REBATE CORRECTION DUE 12/31/2040 0.000",
        "FULLYPAID LENDING REBATE Feb2026 REBATE CORRECTION $0.06",
        "FULLYPAID LENDING REBATE REFUND",
    ],
    ids=["correction", "correction with a dollar amount", "refund"],
)
def test_correction_wording_without_a_tax_word_is_booked_by_its_category_as_before(note) -> None:
    # What the importer did with such a line before the lending rule, and still does: no word of tax, so interest.
    parsed = broker_firstrade_service.parse(csv(lending_rebate(note=note, amount="-0.20")))

    assert parsed.errors == []
    (row,) = parsed.rows
    assert (row.payload["cash_flow_type"], row.payload["amount"]) == ("interest", Decimal("-0.20"))
    assert row.fingerprint == _interest_fingerprint("-0.20", note)
    assert "tax_rounds_to_zero" not in row.payload


@pytest.mark.parametrize("amount", ["-0.20", "0", "0.00", "0.00004"], ids=["negative", "nothing", "nothing in cents", "nothing as stored"])
@pytest.mark.parametrize("tax", ["0", "0.00000", "0.00001", "0.06000"], ids=["zero", "zero with decimals", "rounds to zero", "above zero"])
def test_a_rebate_that_is_not_above_zero_and_states_tax_is_flagged_whatever_the_tax(amount, tax) -> None:
    parsed = broker_firstrade_service.parse(csv(deposit(), lending_rebate(amount=amount, tax=tax)))

    assert [row.row_index for row in parsed.rows] == [1]  # no interest row, so no warning either
    (error,) = parsed.errors
    assert (error.row_index, error.code) == (2, import_service.TAX_UNREADABLE)


def test_a_rebate_taken_back_that_states_no_tax_is_the_interest_row_it_always_was() -> None:
    parsed = broker_firstrade_service.parse(csv(lending_rebate(amount="-0.20", tax=None)))

    assert parsed.errors == []
    assert [(r.payload["cash_flow_type"], r.payload["amount"]) for r in parsed.rows] == [("interest", Decimal("-0.20"))]


_HEAD = "FULLYPAID LENDING REBATE Feb2026 REBATE"


@pytest.mark.parametrize(
    ("note", "amount"),
    [
        (f"{_HEAD} {_SUFFIX} $0.01000", "0.20"),
        (f"{_HEAD} NON-RES TAX WITHHELD DUE 12/31/2040 $0.01000 $0.06000", "0.20"),
        (f"{_HEAD} NON-RES TAX WITHHELD DUE 12/31/2040 0.000 $0.06000$0.01000", "0.20"),
        (f"{_HEAD} NON-RES TAX WITHHELD DUE 12/31/2040 0.000 $ $0.06000", "0.20"),
        (f"{_HEAD} NON-RES TAX WITHHELD DUE 12/31/2040 0.000% $0.06000", "0.20"),
        (f"{_HEAD} NON-RES TAX WITHHELD DUE 12/31/2040 0.000 0.300 $0.06000", "0.20"),
        (f"{_HEAD} NON-RES TAX WITHHELD DUE 12/31/2040 .5 $0.06000", "0.20"),
        (f"{_HEAD} NON-RES TAX WITHHELD ESTIMATED DUE 12/31/2040 0.000 $0.06000", "0.20"),
        (f"{_HEAD} NON-RES TAX WITHHELD DUE 12/31/2040 0.000 USD $0.06000", "0.20"),
        (f"{_HEAD} PRIOR MONTH {_SUFFIX}", "0.20"),
        (f"{_HEAD} DUE 12/31/2040 0.000 {_SUFFIX}", "0.20"),
        (f"FULLYPAID LENDING REBATE {_SUFFIX}", "0.20"),
        (f"FULLYPAID LENDING REBATE Feb 2026 REBATE {_SUFFIX}", "0.20"),
        (f"FULLYPAID LENDING REBATE $5 REBATE {_SUFFIX}", "0.20"),
        (f"FULLYPAID LENDING REBATE TAX REBATE {_SUFFIX}", "0.20"),
        (f"FULLYPAID LENDING REBATE W/H REBATE {_SUFFIX}", "0.20"),
        (f"{_HEAD} NON-RES TAX WITHHELD DUE 12/31/2040 0.000 $0.19999", "0.20"),
        (f"{_HEAD} NON-RES TAX WITHHELD DUE 12/31/2040 0.000 $0.20001", "0.20004"),
        (f"{_HEAD} NON-RES TAX WITHHELD DUE 1/5/2040 0.000 $0.06000", "0.20"),
        (f"{_HEAD} NON-RES TAX WITHHELD DUE 12/31/2040 0.000 $-0.06000", "0.20"),
    ],
    ids=[
        "a second amount after it", "an amount where the rate stands", "two amounts run together", "two dollar signs",
        "a rate with a percent sign", "two rates", "a rate without a whole part", "a word inside the statement",
        "a word before the amount", "words before the statement", "both forms", "no month", "a month of two words",
        "an amount for the month", "tax for the month", "w/h for the month", "equal to the rebate at four decimals",
        "equal to the rebate as stored", "a short date", "a negative tax",
    ],
)
def test_a_lending_description_that_is_not_exactly_the_form_is_flagged(note, amount) -> None:
    line = f'"2026/3/3","利息收入","0","{note}","","現金","0.00","{amount}"'
    parsed = broker_firstrade_service.parse(csv(deposit(), line, deposit("2026/3/4")))

    assert [row.row_index for row in parsed.rows] == [1, 3]
    (error,) = parsed.errors
    assert (error.row_index, error.code) == (2, import_service.TAX_UNREADABLE)
    assert "LENDING" not in error.message and "0.06" not in error.message and "0.20" not in error.message


@pytest.mark.parametrize(
    "note",
    [
        "FULLYPAID  LENDING   REBATE Feb2026  REBATE NON-RES  TAX WITHHELD  DUE 12/31/2040   0.000  $0.06000",
        "FULLYPAID LENDING REBATE Feb2026 REBATE NON-RES TAX WITHHELD DUE 12/31/2040 0.000 $ 0.06000",
        "Fullypaid Lending Rebate FEB2026 Rebate Non-Res Tax Withheld Due 12/31/2040 0 $0.06",
        "FULLYPAID LENDING REBATE Sept2026 REBATE NON-RES TAX WITHHELD DUE 12/31/2040 30.000 $0.06000",
    ],
    ids=["more blanks", "a blank after the dollar sign", "mixed case and a whole rate", "a month of another length"],
)
def test_blanks_and_case_do_not_change_what_the_form_states(note) -> None:
    parsed = broker_firstrade_service.parse(csv(lending_rebate(note=note)))

    assert parsed.errors == []
    paid, tax = parsed.rows
    assert (paid.payload["cash_flow_type"], paid.payload["amount"], paid.payload["note"]) == ("interest", Decimal("0.20"), note)
    assert paid.fingerprint == _interest_fingerprint(note=note)  # the description as the file has it
    assert (tax.payload["cash_flow_type"], tax.payload["amount"]) == ("fee", Decimal("-0.0600"))
    assert tax.payload["note"] == "TAX WITHHELD ON: " + note


@pytest.mark.parametrize(
    "note",
    ["FULLYPAID LENDING REBATE Feb2026 REBATE", "FULLYPAID LENDING REBATE", "FULLYPAID LENDING REBATE Feb2026 REBATE PAID LATE"],
    ids=["no due date", "the name only", "other words"],
)
def test_a_lending_description_without_tax_words_or_an_amount_is_interest_as_before(note) -> None:
    parsed = broker_firstrade_service.parse(csv(lending_rebate(note=note)))

    assert parsed.errors == []
    (row,) = parsed.rows
    assert (row.payload["cash_flow_type"], row.fingerprint) == ("interest", _interest_fingerprint(note=note))
