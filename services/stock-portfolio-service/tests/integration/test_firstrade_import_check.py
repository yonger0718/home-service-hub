"""A Firstrade file through the import routes: outcomes, held rows, the confirmation value, all rows or none.
Invented rows only."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from app.database import Base
from app.models.broker_account import BrokerAccount, BrokerEnum
from app.models.broker_sync import BrokerConnection
from app.models.fx_rate import FXRate, FxRate
from app.models.portfolio import BrokerCashFlow, PositionSide, Transaction, TransactionType
from app.models.portfolio_snapshot import PortfolioSnapshot
from app.services import broker_firstrade_service, firstrade_import_check, import_service, post_import_orchestrator
from app.services.broker_sync.locks import LedgerBusy
from app.services.quotes.fx_rate_service import RefreshResult
from app.services.cash_flow_service import cash_flow_fingerprint
from tests.firstrade_files import (
    UNSUPPORTED, buy, csv, deposit, dividend, dividend_note, import_file, lending_note, lending_rebate, post, sell,
)

NOW = datetime(2026, 3, 11, 15, 0, tzinfo=timezone.utc)  # Wednesday, 11:00 in New York: the 10th and 11th are held
FIXTURES = Path(__file__).parents[1] / "unit/fixtures"


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    def set_now(now):
        monkeypatch.setattr(firstrade_import_check, "_now", lambda: now)

    set_now(NOW)
    return set_now


@pytest.fixture
def rates(db_session):
    _add_rates(db_session)


def _add_rates(db, rate="30"):
    for n in range(80):
        db.merge(FXRate(currency="USD", date=date(2026, 1, 1) + timedelta(days=n), rate_to_twd=Decimal(rate), source="test"))
    db.commit()


def _add_trade(db, day=date(2026, 3, 2), *, symbol="ZZZT", quantity="4", **over):
    db.add(Transaction(**{
        "symbol": symbol, "market": "US", "name": "Zeta Test Corp", "type": TransactionType.BUY,
        "position_side": PositionSide.LONG, "quantity": Decimal(quantity), "price": Decimal("11.00"),
        "currency": "USD", "fx_rate_to_twd": Decimal("30"), "fee": Decimal("0"), "tax": Decimal("0"),
        "trade_date": datetime(day.year, day.month, day.day, tzinfo=timezone.utc), "broker": "FIRSTRADE", **over,
    }))
    db.commit()


def _tables(db):
    db.rollback()  # what is committed, not what a session still holds
    return {t.name: sorted(map(repr, db.execute(t.select()).all())) for t in Base.metadata.sorted_tables}


def _ledger(db):
    return db.query(Transaction).count(), db.query(BrokerCashFlow).count()


def _dry(client, *lines):
    response = post(client, csv(*lines), dry_run=True)
    assert response.status_code == 200, response.text
    return response.json()


def _value(client, *lines):
    return _dry(client, *lines)["import_check"]["confirmation"]


def _refused(response, detail):
    assert response.status_code == 409, response.text
    body = response.json()
    assert set(body) == {"code", "message", "detail"}
    assert (body["code"], body["detail"]) == (409, detail)
    return body["message"]


def _counts(**counts):
    return {"new": 0, "duplicate": 0, "held": 0, "flagged": 0, "unsupported": 0, "error": 0, **counts}


# --- the check ----------------------------------------------------------------------------------------------


def test_a_mixed_file_gives_every_row_one_outcome(client, db_session, rates):
    _add_trade(db_session, date(2026, 3, 2))
    _add_trade(db_session, date(2026, 3, 3))
    _add_trade(db_session, date(2026, 3, 4), quantity="1")
    _add_trade(db_session, date(2026, 3, 4), quantity="3")
    before = _tables(db_session)

    body = _dry(
        client, buy(), buy("2026/3/3"), buy("2026/3/4"), buy(symbol="YYYT"), sell(), deposit(), UNSUPPORTED,
        buy(quantity="four"),
    )

    check = body["import_check"]
    assert check["counts"] == _counts(new=3, duplicate=2, flagged=1, unsupported=1, error=1)
    assert sum(check["counts"].values()) == 8
    assert (check["coverage_start"], check["coverage_end"], check["warnings"]) == ("2026-03-02", "2026-03-04", [])
    assert [(r["row_index"], r["status"]) for r in body["rows"]] == [
        (1, "duplicate"), (2, "duplicate"), (3, "flagged"), (4, "new"), (5, "new"), (6, "new"),
    ]
    assert sorted((e["row_index"], e["code"]) for e in body["errors"]) == [
        (3, "reshaped_fill"), (7, "unsupported_row"), (8, "parse_error"),
    ]
    assert (body["parsed"], body["created"], body["skipped_duplicates"]) == (6, 0, 2)
    assert _tables(db_session) == before


@pytest.mark.parametrize(
    "now, held_from",
    [
        (NOW, date(2026, 3, 10)),
        (datetime(2026, 3, 12, 2, 0, tzinfo=timezone.utc), date(2026, 3, 10)),   # still the 11th in New York
        (datetime(2026, 3, 14, 15, 0, tzinfo=timezone.utc), date(2026, 3, 12)),  # Saturday
        (datetime(2026, 3, 16, 15, 0, tzinfo=timezone.utc), date(2026, 3, 13)),  # Monday
        (datetime(2026, 4, 3, 15, 0, tzinfo=timezone.utc), date(2026, 4, 1)),    # Good Friday
    ],
)
def test_the_hold_day_is_the_market_day_before_the_latest_one(now, held_from):
    assert firstrade_import_check.held_from_day(now) == held_from


def test_a_recent_fill_is_held_and_not_written(client, db_session, rates):
    raw = csv(buy("2026/3/9"), buy("2026/3/10"), deposit("2026/3/11"))
    body = post(client, raw, dry_run=True).json()
    check = body["import_check"]
    assert (check["held_from"], check["counts"]) == ("2026-03-10", _counts(new=1, held=2))
    assert (check["coverage_start"], check["coverage_end"]) == ("2026-03-09", "2026-03-09")
    assert [r["status"] for r in body["rows"]] == ["new", "held", "held"]

    written = import_file(client, raw).json()

    assert (written["parsed"], written["created"], written["skipped_duplicates"], written["errors"]) == (3, 1, 0, [])
    assert written["counts"] == {"created": 1, "skipped": 0, "rejected": 0}
    assert _ledger(db_session) == (1, 0)


def test_held_wins_over_every_other_outcome_of_a_recent_day(client, db_session, rates):
    _add_trade(db_session, date(2026, 3, 10))
    _add_trade(db_session, date(2026, 3, 11), quantity="1")
    body = _dry(
        client, buy("2026/3/10"), buy("2026/3/11"), UNSUPPORTED.replace("2026/3/3", "2026/3/11"),
        buy("2026/3/11", quantity="four"),
    )
    assert body["import_check"]["counts"] == _counts(held=4)
    assert (body["errors"], body["skipped_duplicates"]) == ([], 0)
    assert body["import_check"]["coverage_start"] is body["import_check"]["coverage_end"] is None


def test_an_export_that_starts_too_late_is_warned_about(client, db_session, rates, clock):
    clock(NOW + timedelta(days=14))
    _add_trade(db_session, date(2026, 2, 27))
    db_session.add(BrokerCashFlow(
        broker="FIRSTRADE", date=date(2026, 3, 6), type="deposit", amount=Decimal("70"), currency="USD",
    ))
    db_session.commit()
    warning = [{"code": "coverage_gap", "previous_end": "2026-03-06", "first_day": "2026-03-16"}]
    assert _dry(client, buy("2026/3/16"), buy("2026/3/18"))["import_check"]["warnings"] == warning
    # A row repeated inside the file connects it to nothing.
    assert _dry(client, deposit("2026/3/16"), deposit("2026/3/16"))["import_check"]["warnings"] == warning
    assert import_file(client, csv(buy("2026/3/16"))).json()["created"] == 1  # a warning does not stop the import


def test_an_overlapping_export_and_an_empty_ledger_give_no_warning(client, db_session, rates):
    assert _dry(client, buy())["import_check"]["warnings"] == []
    _add_trade(db_session)
    assert _dry(client, buy(), buy("2026/3/6"))["import_check"]["warnings"] == []


# --- the value ----------------------------------------------------------------------------------------------


def test_the_value_holds_while_file_ledger_and_hold_day_do(client, db_session, clock):
    _add_trade(db_session)
    value = _value(client, buy(), buy("2026/3/5"))
    assert _value(client, buy(), buy("2026/3/5")) == value

    _add_rates(db_session)
    assert _value(client, buy(), buy("2026/3/5")) == value  # a rate is not part of the result
    db_session.query(Transaction).update({"name": "Zeta Renamed Corp"})
    db_session.commit()
    body = _dry(client, buy(), buy("2026/3/5"))
    assert body["rows"][1]["payload"]["name"] == "Zeta Renamed Corp"
    assert body["import_check"]["confirmation"] == value  # nor is a display name

    clock(NOW + timedelta(days=1))
    assert _value(client, buy(), buy("2026/3/5")) != value


def test_the_value_changes_with_the_ledger_and_with_the_file(client, db_session, rates):
    value = _value(client, buy(), buy("2026/3/5"))
    assert _value(client, buy(), buy("2026/3/5"), "") != value  # one more line break
    _add_trade(db_session, date(2026, 3, 5))
    assert _value(client, buy(), buy("2026/3/5")) != value


# --- the import ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("route", ["csv", "transactions"])
@pytest.mark.parametrize("confirmation", [None, " "])
def test_an_import_without_a_value_is_refused(client, db_session, rates, route, confirmation):
    before = _tables(db_session)
    _refused(post(client, csv(buy()), dry_run=False, confirmation=confirmation, route=route), "confirmation_required")
    assert _tables(db_session) == before


def test_a_ledger_change_after_the_dry_run_is_refused(client, db_session, rates):
    value = _value(client, buy(), buy("2026/3/5"))
    _add_trade(db_session)
    before = _tables(db_session)
    _refused(post(client, csv(buy(), buy("2026/3/5")), dry_run=False, confirmation=value), "preview_changed")
    assert _tables(db_session) == before


def test_the_value_of_another_file_is_refused_and_asks_no_rate_source(client, db_session, monkeypatch):
    value = _value(client, buy())
    monkeypatch.setattr(import_service, "_fetch_fx_history", lambda *a: pytest.fail("asked"))
    _refused(post(client, csv(buy(symbol="YYYT")), dry_run=False, confirmation=value), "preview_changed")
    assert _ledger(db_session) == (0, 0)


def test_a_hold_day_that_moved_is_refused(client, db_session, rates, clock):
    value = _value(client, buy())
    clock(NOW + timedelta(days=1))
    _refused(post(client, csv(buy()), dry_run=False, confirmation=value), "preview_changed")


def test_the_second_import_of_the_same_file_is_refused(client, db_session, rates):
    raw = csv(buy(), deposit())
    value = post(client, raw, dry_run=True).json()["import_check"]["confirmation"]
    assert post(client, raw, dry_run=False, confirmation=value).json()["created"] == 2
    _refused(post(client, raw, dry_run=False, confirmation=value), "preview_changed")
    assert _ledger(db_session) == (1, 1)


def test_a_trade_that_arrives_while_the_rates_are_fetched_is_seen(client, db_session, monkeypatch):
    """The check is made again under the lock, not taken from before the fetch."""
    raw = csv(buy(), buy(symbol="YYYT"))
    value = post(client, raw, dry_run=True).json()["import_check"]["confirmation"]

    def fetch(db, period):
        _add_rates(db)
        _add_trade(db)
        return RefreshResult(ok_count=1, skipped_count=0, errors=[])

    monkeypatch.setattr(import_service, "_fetch_fx_history", fetch)
    _refused(post(client, raw, dry_run=False, confirmation=value), "preview_changed")
    assert _ledger(db_session) == (1, 0)


def test_the_check_is_made_and_the_rows_are_written_under_the_ledger_lock(client, db_session, rates, monkeypatch):
    raw = csv(buy())
    value = post(client, raw, dry_run=True).json()["import_check"]["confirmation"]
    steps = []
    check, write = firstrade_import_check.check, firstrade_import_check._write
    monkeypatch.setattr(
        firstrade_import_check, "lock_ledger_for_write",
        lambda db, *, cash_flows=False: steps.append(("lock", cash_flows)),
    )
    monkeypatch.setattr(firstrade_import_check, "check", lambda *a, **k: steps.append("check") or check(*a, **k))
    monkeypatch.setattr(firstrade_import_check, "_write", lambda *a: steps.append("write") or write(*a))
    assert post(client, raw, dry_run=False, confirmation=value).status_code == 200
    assert steps == ["check", ("lock", True), "check", "write"]


def test_a_busy_ledger_is_refused(client, db_session, rates, monkeypatch):
    value = _value(client, buy())

    def busy(db, *, cash_flows=False):
        raise LedgerBusy("busy")

    monkeypatch.setattr(firstrade_import_check, "lock_ledger_for_write", busy)
    _refused(post(client, csv(buy()), dry_run=False, confirmation=value), "ledger_busy")
    assert _ledger(db_session) == (0, 0)


def test_missing_rates_are_fetched_and_a_rate_that_cannot_be_found_refuses(client, db_session, monkeypatch):
    raw = csv(buy(), deposit())
    value = post(client, raw, dry_run=True).json()["import_check"]["confirmation"]
    _refused(post(client, raw, dry_run=False, confirmation=value), "fx_missing")
    assert _ledger(db_session) == (0, 0)

    def fetch(db, period):
        _add_rates(db, "31")
        return RefreshResult(ok_count=1, skipped_count=0, errors=[])

    monkeypatch.setattr(import_service, "_fetch_fx_history", fetch)
    body = post(client, raw, dry_run=False, confirmation=value).json()
    assert (body["created"], [r["fx_pending"] for r in body["rows"]]) == (2, [False, False])
    assert db_session.query(Transaction).one().fx_rate_to_twd == Decimal("31")


def test_a_trade_the_ledger_cannot_hold_is_an_error_and_does_not_stop_the_rest(client, db_session, rates):
    lines = buy(), deposit(), buy(symbol="YYYT", quantity="0"), buy("2026/3/4")

    dry = _dry(client, *lines)
    assert dry["import_check"]["counts"] == _counts(new=3, error=1)
    assert [(e["row_index"], e["code"]) for e in dry["errors"]] == [(3, "parse_error")]
    assert "YYYT" not in dry["errors"][0]["message"]
    assert [r["row_index"] for r in dry["rows"]] == [1, 2, 4]

    body = import_file(client, csv(*lines)).json()
    assert (body["created"], body["dry_run"]) == (3, False)
    assert _ledger(db_session) == (2, 1)

    recent = _dry(client, buy(), buy("2026/3/10", symbol="YYYT", quantity="0"))
    assert recent["import_check"]["counts"] == _counts(duplicate=1, held=1)
    assert recent["errors"] == []


def test_a_failure_in_the_middle_leaves_the_ledger_as_it_was(client, db_session, rates, caplog, monkeypatch):
    _add_trade(db_session, date(2026, 2, 2), symbol="XXXT")
    lines = buy(), deposit(), buy(symbol="YYYT"), buy("2026/3/4"), buy("2026/3/5")
    value = _value(client, *lines)
    before = _tables(db_session)
    build = import_service.broker_transaction

    def unwritable(row, rate):  # the parser lets no such row through: here the database's own check refuses
        trade = build(row, rate)
        if trade.symbol == "YYYT":
            trade.quantity = Decimal("0")
        return trade

    monkeypatch.setattr(import_service, "broker_transaction", unwritable)

    message = _refused(post(client, csv(*lines), dry_run=False, confirmation=value), "write_failed")

    assert "row 3 " in message and "YYYT" not in message and "YYYT" not in caplog.text
    assert _tables(db_session) == before


def test_a_crash_after_the_last_row_leaves_nothing_behind(client, db_session, rates, monkeypatch):
    raw = csv(buy(), deposit())
    value = post(client, raw, dry_run=True).json()["import_check"]["confirmation"]
    before = _tables(db_session)

    def crash(*_args):
        raise RuntimeError("x")

    monkeypatch.setattr(firstrade_import_check, "_recompute_day_trade_flags", crash)
    with pytest.raises(RuntimeError):
        post(client, raw, dry_run=False, confirmation=value)
    assert _tables(db_session) == before


def test_flagged_and_unsupported_rows_do_not_stop_the_new_ones(client, db_session, rates):
    _add_trade(db_session, quantity="1")
    _add_trade(db_session, quantity="3")
    body = import_file(client, csv(buy(), buy(symbol="YYYT"), deposit(), UNSUPPORTED)).json()
    assert body["import_check"]["counts"] == _counts(new=2, flagged=1, unsupported=1)
    assert (body["created"], body["dry_run"], len(body["created_ids"])) == (2, False, 1)
    assert sorted(e["code"] for e in body["errors"]) == ["reshaped_fill", "unsupported_row"]
    assert _ledger(db_session) == (3, 1)


def test_an_import_with_nothing_new_succeeds_and_writes_nothing(client, db_session, rates):
    import_file(client, csv(buy(), deposit()))
    before = _tables(db_session)
    response = import_file(client, csv(buy(), deposit()))
    assert response.status_code == 200
    assert (response.json()["created"], response.json()["skipped_duplicates"]) == (0, 2)
    assert response.json()["recalc_scheduled"] is False
    assert _tables(db_session) == before


def test_the_import_writes_what_the_row_by_row_write_does(client, db_session, rates):
    raw = csv(buy(), sell(), deposit(), deposit())
    columns = [c.name for c in Transaction.__table__.columns if c.name not in ("id", "created_at", "updated_at")]

    def written():
        return (
            [[getattr(t, c) for c in columns] for t in db_session.query(Transaction).order_by(Transaction.id)],
            [(f.date, f.type, f.amount, f.currency, f.fx_rate_to_twd, f.note, f.import_fingerprint)
             for f in db_session.query(BrokerCashFlow)],
        )

    assert import_file(client, raw).json()["created"] == 3
    by_route = written()
    db_session.query(Transaction).delete()
    db_session.query(BrokerCashFlow).delete()
    db_session.commit()
    import_service.commit_transactions(db_session, broker_firstrade_service.parse(raw), dry_run=False)
    assert written() == by_route


def test_the_day_trade_flags_of_a_written_day_are_computed_again(client, db_session, rates):
    _add_trade(db_session, date(2026, 3, 2), quantity="1", price=Decimal("9"), is_day_trade=True)
    _add_trade(db_session, date(2026, 3, 3), quantity="1", price=Decimal("9"), is_day_trade=True)
    import_file(client, csv(buy("2026/3/2")))
    flags = db_session.query(Transaction.trade_date, Transaction.is_day_trade).order_by(Transaction.id).all()
    assert [(day.day, flag) for day, flag in flags] == [(2, False), (3, True), (2, False)]


def test_the_recalculation_is_scheduled_for_written_trades_only(client, db_session, rates, monkeypatch):
    calls = []
    monkeypatch.setattr(post_import_orchestrator, "is_enabled", lambda: True)
    monkeypatch.setattr(post_import_orchestrator, "schedule_chain_sync", lambda _s, **kwargs: calls.append(kwargs))
    post(client, csv(buy()), dry_run=False)
    value = _value(client, buy(), buy("2026/3/5"))
    assert calls == []
    body = post(client, csv(buy(), buy("2026/3/5")), dry_run=False, confirmation=value).json()
    assert body["recalc_scheduled"] is True
    assert [(c["recalc_from"], c["touched_symbols"]) for c in calls] == [(date(2026, 3, 2), {"ZZZT"})]


def test_a_synced_broker_is_refused_before_the_value_is_asked(client, db_session):
    db_session.add(BrokerConnection(
        purpose="brokerage", broker="FIRSTRADE", environment="production", status="active", automatic=True,
    ))
    db_session.commit()
    response = post(client, csv(buy()), dry_run=False)
    assert response.status_code == 409
    assert "FIRSTRADE" in response.json()["message"] and "detail" not in response.json()


# --- other formats ------------------------------------------------------------------------------------------

GENERIC = b"symbol,type,quantity,price,trade_date,fee,tax,name\n0000,BUY,10,6.00,2026-03-11T01:30:00Z,0,0,Zeta\n"
SCHWAB = (
    b'"Date","Action","Symbol","Description","Quantity","Price","Fees & Comm","Amount"\n'
    b'"03/11/2026","Buy","ZZZT","ZETA TEST CORP","4","11.00","0.00","-$44.00"\n'
)


@pytest.mark.parametrize("raw", [GENERIC, SCHWAB], ids=["generic", "schwab"])
@pytest.mark.parametrize("route", ["csv", "transactions"])
def test_a_file_of_another_format_needs_no_value_and_holds_nothing(client, db_session, rates, raw, route, monkeypatch):
    monkeypatch.setattr(firstrade_import_check, "run", lambda *a, **k: pytest.fail("a Firstrade file only"))
    dry = post(client, raw, dry_run=True, route=route).json()
    response = post(client, raw, dry_run=False, route=route)
    assert response.status_code == 200, response.text
    assert "import_check" not in dry and "import_check" not in response.json()
    assert (response.json()["created"], _ledger(db_session)) == (1, (1, 0))
    assert [r["status"] for r in response.json()["rows"]] == ["new"]


def test_the_ib_sample_imports_without_a_value(client, db_session):
    for n in range(60):
        db_session.merge(FXRate(currency="USD", date=date(2026, 5, 20) + timedelta(days=n), rate_to_twd=Decimal("30"), source="test"))
    db_session.commit()
    response = post(client, (FIXTURES / "ib_sample.csv").read_bytes(), dry_run=False)
    assert response.json()["created"] > 0 and "import_check" not in response.json()


def test_a_market_day_that_passes_while_the_lock_is_awaited_refuses(client, db_session, rates, clock, monkeypatch):
    """The hold day is read again under the lock: the value of yesterday's dry run does not write today."""
    raw = csv(buy())
    value = post(client, raw, dry_run=True).json()["import_check"]["confirmation"]
    monkeypatch.setattr(
        firstrade_import_check, "lock_ledger_for_write",
        lambda db, *, cash_flows=False: clock(NOW + timedelta(days=1)),
    )
    _refused(post(client, raw, dry_run=False, confirmation=value), "preview_changed")
    assert _ledger(db_session) == (0, 0)


def test_a_market_day_that_passes_while_the_rates_are_fetched_refuses(client, db_session, clock, monkeypatch):
    raw = csv(buy())
    value = post(client, raw, dry_run=True).json()["import_check"]["confirmation"]

    def fetch(db, period):
        _add_rates(db)
        clock(NOW + timedelta(days=1))
        return RefreshResult(ok_count=1, skipped_count=0, errors=[])

    monkeypatch.setattr(import_service, "_fetch_fx_history", fetch)
    _refused(post(client, raw, dry_run=False, confirmation=value), "preview_changed")
    assert _ledger(db_session) == (0, 0)


# --- withheld tax ---------------------------------------------------------------------------------------------


def _fees(db):
    return sorted(
        (row.date.isoformat(), row.amount) for row in db.query(BrokerCashFlow).filter(BrokerCashFlow.type == "fee")
    )


def _dividends(db):
    return db.query(BrokerCashFlow).filter(BrokerCashFlow.type == "dividend_cash").count()


def _add_stored_dividend(db, day=date(2026, 3, 3), amount="10.00"):
    """A dividend as an import before this change wrote it: the amount before tax, and no tax row."""
    note = dividend_note()
    db.add(BrokerCashFlow(
        broker="FIRSTRADE", date=day, type="dividend_cash", amount=Decimal(amount), currency="USD",
        fx_rate_to_twd=Decimal("30"), note=note,
        import_fingerprint=cash_flow_fingerprint(
            broker="FIRSTRADE", date_=day, type_="dividend_cash", amount=Decimal(amount), currency="USD", note=note,
        ),
    ))
    db.commit()


def test_a_dry_run_says_how_many_of_its_rows_are_withheld_tax_and_until_when_it_holds(client, db_session, rates):
    body = _dry(client, buy(), dividend(), dividend("2026/3/4", amount="20.00", tax="6.00000"), deposit())

    check = body["import_check"]
    assert check["counts"] == _counts(new=6)  # four lines of the file, two of them with a tax row
    assert check["withholding"] == {"rows": 2, "new": 2, "new_amount": "9.00", "currency": "USD"}
    assert check["valid_until"] == "2026-03-12T04:00:00+00:00"  # New York 00:00 of the next market day
    taxes = [r for r in body["cash_flows"] if r["payload"].get("withholding")]
    assert [(r["row_index"], r["status"], r["payload"]["cash_flow_type"]) for r in taxes] == [
        (2, "new", "fee"), (3, "new", "fee"),
    ]


def test_the_deadline_skips_the_weekend(client, db_session, rates, clock):
    clock(datetime(2026, 3, 13, 15, 0, tzinfo=timezone.utc))  # a Friday
    assert _dry(client, buy())["import_check"]["valid_until"] == "2026-03-16T04:00:00+00:00"


def test_an_old_file_brings_the_tax_of_a_dividend_the_ledger_has(client, db_session, rates):
    _add_stored_dividend(db_session)

    dry = _dry(client, dividend())
    assert dry["import_check"]["counts"] == _counts(new=1, duplicate=1)
    assert dry["import_check"]["withholding"] == {"rows": 1, "new": 1, "new_amount": "3.00", "currency": "USD"}

    body = import_file(client, csv(dividend())).json()
    assert (body["created"], body["skipped_duplicates"]) == (1, 1)
    assert (_dividends(db_session), _fees(db_session)) == (1, [("2026-03-03", Decimal("-3.0000"))])
    tax = db_session.query(BrokerCashFlow).filter(BrokerCashFlow.type == "fee").one()
    assert tax.note == "TAX WITHHELD ON: " + dividend_note() and tax.fx_rate_to_twd == Decimal("30")


def test_no_stretch_of_days_imported_again_withholds_twice(client, db_session, rates):
    first = dividend("2026/3/2"), dividend("2026/3/3")
    second = dividend("2026/3/3"), dividend("2026/3/4")
    for lines in (first, second, first, second, (*first, dividend("2026/3/4")), second[::-1]):
        assert import_file(client, csv(*lines)).status_code == 200

    assert _dividends(db_session) == 3
    assert _fees(db_session) == [(day, Decimal("-3.0000")) for day in ("2026-03-02", "2026-03-03", "2026-03-04")]
    again = _dry(client, *first, dividend("2026/3/4"))["import_check"]
    assert again["counts"] == _counts(duplicate=6)
    assert again["withholding"] == {"rows": 3, "new": 0, "new_amount": "0.00", "currency": "USD"}


def test_two_dividends_alike_in_everything_are_both_written_each_with_its_tax(client, db_session, rates):
    lines = dividend(), dividend()
    assert _dry(client, *lines)["import_check"]["counts"] == _counts(new=4)

    import_file(client, csv(*lines))
    assert (_dividends(db_session), _fees(db_session)) == (2, [("2026-03-03", Decimal("-3.0000"))] * 2)
    assert _dry(client, *lines)["import_check"]["counts"] == _counts(duplicate=4)

    import_file(client, csv(*lines, dividend("2026/3/4")))
    assert (_dividends(db_session), len(_fees(db_session))) == (3, 3)


def test_a_ledger_that_has_one_of_two_like_dividends_gets_what_is_missing(client, db_session, rates):
    _add_stored_dividend(db_session)

    check = _dry(client, dividend(), dividend())["import_check"]
    assert check["counts"] == _counts(new=3, duplicate=1)
    assert check["withholding"]["new"] == 2

    import_file(client, csv(dividend(), dividend()))
    assert (_dividends(db_session), _fees(db_session)) == (2, [("2026-03-03", Decimal("-3.0000"))] * 2)


def test_tax_that_cannot_be_read_is_flagged_and_tax_given_back_is_unsupported(client, db_session, rates):
    unreadable = dividend(note=dividend_note(tax=None) + " NON-RES TAX WITHHELD SEE STATEMENT")
    refund = dividend("2026/3/4", amount="4.50", note="Zeta Test Corp NON-RES TAX REFUND FOR 2025")

    body = import_file(client, csv(deposit(), unreadable, refund, dividend("2026/3/5"))).json()

    assert body["import_check"]["counts"] == _counts(new=3, flagged=1, unsupported=1)
    assert sorted((e["row_index"], e["code"]) for e in body["errors"]) == [(2, "tax_unreadable"), (3, "tax_refund")]
    assert all("Zeta" not in e["message"] for e in body["errors"])
    assert (_dividends(db_session), _fees(db_session)) == (1, [("2026-03-05", Decimal("-3.0000"))])


def test_a_recent_dividend_is_held_together_with_its_tax(client, db_session, rates):
    check = _dry(client, buy(), dividend("2026/3/10"))["import_check"]

    assert check["counts"] == _counts(new=1, held=2)
    assert check["withholding"] == {"rows": 1, "new": 0, "new_amount": "0.00", "currency": "USD"}


def _add_snapshots(db, *days, rate=True):
    db.add(BrokerAccount(
        broker=BrokerEnum.FIRSTRADE, nickname="Invented", currency="USD", opening_balance=Decimal("0"),
        opening_date=date(2026, 1, 1),
    ))
    if rate:
        db.add(FxRate(
            date=date(2026, 1, 1), base_currency="USD", quote_currency="TWD", rate=Decimal("30"), source="test",
        ))
    for n, day in enumerate(days, start=1):
        db.add(PortfolioSnapshot(
            date=day, total_market_value=Decimal(1000 * n), total_cost=Decimal(900 * n),
            total_unrealized_pnl=Decimal(100 * n), total_dividends=Decimal(10 * n), total_realized_pnl=Decimal(5 * n),
            total_cash_twd=Decimal("999"), futures_equity_twd=Decimal(7 * n), portfolio_xirr=Decimal("0.1"),
        ))
    db.commit()


def _snapshots(db, *, dividends=True):
    """Each row as (cash, the other columns). ``dividends=False`` leaves the dividend total out of the others,
    for a test whose import moves it (``_dividend_totals`` reads it)."""
    db.rollback()
    return {
        row.date.isoformat(): (
            row.total_cash_twd,
            (row.total_market_value, row.total_cost, row.total_unrealized_pnl,
             *((row.total_dividends,) if dividends else ()),
             row.total_realized_pnl, row.futures_equity_twd, row.portfolio_xirr),
        )
        for row in db.query(PortfolioSnapshot).order_by(PortfolioSnapshot.date)
    }


def _dividend_totals(db):
    db.rollback()
    return [row.total_dividends for row in db.query(PortfolioSnapshot).order_by(PortfolioSnapshot.date)]


def test_written_tax_sets_the_cash_of_the_snapshots_from_its_day_and_nothing_else(client, db_session, rates):
    _add_stored_dividend(db_session)
    _add_snapshots(db_session, date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4), date(2026, 3, 6))
    before = _snapshots(db_session, dividends=False)

    body = import_file(client, csv(dividend())).json()

    assert body["import_check"]["snapshot_cash_from"] == "2026-03-03"
    after = _snapshots(db_session, dividends=False)
    assert list(after) == list(before)  # no row added, none removed
    assert {day: other for day, (_cash, other) in after.items()} == {day: o for day, (_c, o) in before.items()}
    assert [after[day][0] for day in after] == [
        Decimal("999.0000"),  # the day before the tax: left as it was
        Decimal("210.0000"), Decimal("210.0000"), Decimal("210.0000"),  # (10.00 - 3.00) at a rate of 30
    ]
    # The stored dividend had no symbol and counted nowhere; the file gives it one, so it counts from its day
    # on, after tax. Each dividend total moves by that and keeps what it held (10, 20, 30, 40).
    assert body["import_check"]["snapshot_dividends_from"] == "2026-03-03"
    assert _dividend_totals(db_session) == [Decimal("10.0000"), Decimal("230.0000"), Decimal("240.0000"), Decimal("250.0000")]


def test_an_import_without_tax_rows_leaves_the_cash_of_the_snapshots_alone(client, db_session, rates):
    _add_snapshots(db_session, date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4))
    before = _snapshots(db_session, dividends=False)

    body = import_file(client, csv(deposit(), dividend(tax=None))).json()

    check = body["import_check"]
    assert (body["created"], check["snapshot_cash_from"], check["snapshot_dividends_from"]) == (2, None, "2026-03-03")
    assert _snapshots(db_session, dividends=False) == before
    # The dividend it wrote counts from its day on: 10.00 at a rate of 30, on top of what each row held.
    assert _dividend_totals(db_session) == [Decimal("10.0000"), Decimal("320.0000"), Decimal("330.0000")]


def test_an_import_without_dividend_rows_leaves_the_snapshots_alone(client, db_session, rates):
    _add_snapshots(db_session, date(2026, 3, 3), date(2026, 3, 4))
    before = _snapshots(db_session)

    body = import_file(client, csv(deposit(), buy())).json()

    check = body["import_check"]
    assert (body["created"], check["snapshot_cash_from"], check["snapshot_dividends_from"]) == (2, None, None)
    assert _snapshots(db_session) == before


def test_a_refused_import_leaves_the_snapshots_as_they_were(client, db_session, rates, monkeypatch):
    _add_snapshots(db_session, date(2026, 3, 3), date(2026, 3, 4))
    lines = dividend(), buy(symbol="YYYT")
    value = _value(client, *lines)
    before = _tables(db_session)

    def crash(*_args):
        raise RuntimeError("x")

    monkeypatch.setattr(firstrade_import_check, "_recompute_day_trade_flags", crash)
    with pytest.raises(RuntimeError):
        post(client, csv(*lines), dry_run=False, confirmation=value)
    assert _tables(db_session) == before


def test_a_snapshot_day_without_a_rate_keeps_the_cash_it_has(client, db_session, rates):
    _add_snapshots(db_session, date(2026, 3, 3), date(2026, 3, 4), rate=False)
    before = _snapshots(db_session, dividends=False)

    body = import_file(client, csv(dividend())).json()

    assert (body["created"], body["import_check"]["snapshot_cash_from"]) == (2, "2026-03-03")
    assert _snapshots(db_session, dividends=False) == before


def test_two_dividends_that_state_the_same_tax_are_each_withheld_once(client, db_session, rates):
    note = dividend_note(tax="1.00000")
    lines = dividend(amount="10.00", note=note), dividend(amount="11.00", note=note)
    assert _dry(client, *lines)["import_check"]["counts"] == _counts(new=4)

    for _ in range(2):
        import_file(client, csv(*lines))

    assert (_dividends(db_session), _fees(db_session)) == (2, [("2026-03-03", Decimal("-1.0000"))] * 2)
    assert _dry(client, *lines)["import_check"]["counts"] == _counts(duplicate=4)


def _add_fee(db, note, amount="-3.00"):
    """A stored fee that this import's fingerprints do not know."""
    db.add(BrokerCashFlow(
        broker="FIRSTRADE", date=date(2026, 3, 3), type="fee", amount=Decimal(amount), currency="USD",
        fx_rate_to_twd=Decimal("30"), note=note, import_fingerprint=f"invented-{note}",
    ))
    db.commit()


@pytest.mark.parametrize(
    "note", ["INVENTED WIRE FEE", "withholding tax ZZZT", "預扣稅 ZZZT", None],
    ids=["another kind", "by hand in english", "by hand in chinese", "no note"],
)
def test_a_fee_of_that_day_and_amount_that_no_import_wrote_as_the_tax_flags_the_tax_row(client, db_session, rates, note):
    _add_fee(db_session, note)

    body = import_file(client, csv(dividend(), deposit())).json()

    check = body["import_check"]
    assert check["counts"] == _counts(new=2, flagged=1)  # the dividend and the deposit are written, the tax is asked about
    assert check["withholding"] == {"rows": 1, "new": 0, "new_amount": "0.00", "currency": "USD"}
    assert [(e["row_index"], e["code"]) for e in body["errors"]] == [(1, "tax_conflict")]
    assert (_dividends(db_session), _fees(db_session)) == (1, [("2026-03-03", Decimal("-3.0000"))])
    assert _dry(client, dividend(), deposit())["import_check"]["counts"] == _counts(duplicate=2, flagged=1)


def test_a_fee_of_another_amount_or_day_is_no_conflict(client, db_session, rates):
    _add_fee(db_session, "INVENTED WIRE FEE", amount="-2.00")

    assert _dry(client, dividend())["import_check"]["counts"] == _counts(new=2)


def test_a_tax_row_an_import_wrote_under_another_fingerprint_is_the_same_tax(client, db_session, rates):
    _add_fee(db_session, "TAX WITHHELD ON: " + dividend_note())

    check = _dry(client, dividend())["import_check"]
    assert check["counts"] == _counts(new=1, duplicate=1)
    import_file(client, csv(dividend()))
    assert _fees(db_session) == [("2026-03-03", Decimal("-3.0000"))]


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 0, 1)], ids=["as written", "odd one first"])
def test_a_description_that_ends_like_a_place_loses_no_tax_row(client, db_session, rates, order):
    note = dividend_note(tax="1.00000")
    lines = [dividend(amount="10.00", note=note), dividend(amount="11.00", note=note), dividend(amount="12.00", note=note + " #2")]
    import_file(client, csv(*(lines[i] for i in order)))

    assert (_dividends(db_session), _fees(db_session)) == (3, [("2026-03-03", Decimal("-1.0000"))] * 3)
    for again in ((0, 1, 2), (2, 0, 1), (1, 2, 0)):
        assert _dry(client, *(lines[i] for i in again))["import_check"]["counts"] == _counts(duplicate=6)
        import_file(client, csv(*(lines[i] for i in again)))
    assert (_dividends(db_session), _fees(db_session)) == (3, [("2026-03-03", Decimal("-1.0000"))] * 3)


def test_on_the_last_day_of_the_calendar_a_dry_run_has_no_deadline_and_still_answers(client, db_session, rates, clock):
    clock(datetime(2030, 12, 31, 15, 0, tzinfo=timezone.utc))

    check = _dry(client, buy())["import_check"]

    assert check["valid_until"] is None
    assert check["counts"] == _counts(new=1)



# --- fully-paid-lending rebates -------------------------------------------------------------------------------


def _interest(db):
    return sorted(
        (row.date.isoformat(), row.amount) for row in db.query(BrokerCashFlow).filter(BrokerCashFlow.type == "interest")
    )


def _cash(db):
    db.rollback()
    return sum((row.amount for row in db.query(BrokerCashFlow).filter(BrokerCashFlow.broker == "FIRSTRADE")), Decimal("0"))


def _add_stored_rebate(db, day=date(2026, 3, 3), amount="0.20", tax="0.06000"):
    """A lending rebate as an import before the tax rule wrote it: interest before tax, and no tax row."""
    note = lending_note(tax)
    db.add(BrokerCashFlow(
        broker="FIRSTRADE", date=day, type="interest", amount=Decimal(amount), currency="USD",
        fx_rate_to_twd=Decimal("30"), note=note,
        import_fingerprint=cash_flow_fingerprint(
            broker="FIRSTRADE", date_=day, type_="interest", amount=Decimal(amount), currency="USD", note=note,
        ),
    ))
    db.commit()


def test_a_new_lending_rebate_is_written_with_its_tax(client, db_session, rates):
    lines = lending_rebate(), lending_rebate("2026/3/4", amount="0.01", tax=None), deposit()

    check = _dry(client, *lines)["import_check"]
    assert check["counts"] == _counts(new=4)  # three lines, one of them with a tax row
    assert check["withholding"] == {"rows": 1, "new": 1, "new_amount": "0.06", "currency": "USD"}
    assert _ledger(db_session) == (0, 0)  # the dry run wrote nothing

    body = import_file(client, csv(*lines)).json()
    assert body["created"] == 4 and body["errors"] == []
    assert _interest(db_session) == [("2026-03-03", Decimal("0.2000")), ("2026-03-04", Decimal("0.0100"))]
    assert _fees(db_session) == [("2026-03-03", Decimal("-0.0600"))]
    tax = db_session.query(BrokerCashFlow).filter(BrokerCashFlow.type == "fee").one()
    assert tax.note == "TAX WITHHELD ON: " + lending_note() and tax.symbol is None
    assert _dry(client, *lines)["import_check"]["counts"] == _counts(duplicate=4)


def test_an_old_file_brings_the_tax_of_a_lending_rebate_the_ledger_has(client, db_session, rates):
    _add_stored_rebate(db_session)
    assert _cash(db_session) == Decimal("0.2000")

    dry = _dry(client, lending_rebate())
    assert dry["import_check"]["counts"] == _counts(new=1, duplicate=1)
    assert dry["import_check"]["withholding"] == {"rows": 1, "new": 1, "new_amount": "0.06", "currency": "USD"}
    assert [(r["status"], r["payload"]["cash_flow_type"]) for r in dry["cash_flows"]] == [
        ("duplicate", "interest"), ("new", "fee"),
    ]
    assert _cash(db_session) == Decimal("0.2000")  # the dry run wrote nothing

    body = import_file(client, csv(lending_rebate())).json()
    assert (body["created"], body["skipped_duplicates"]) == (1, 1)
    assert _interest(db_session) == [("2026-03-03", Decimal("0.2000"))]  # the stored rebate is as it was
    assert _fees(db_session) == [("2026-03-03", Decimal("-0.0600"))]
    assert _cash(db_session) == Decimal("0.1400")  # lower by the tax, and by nothing else

    again = _dry(client, lending_rebate())["import_check"]
    assert again["counts"] == _counts(duplicate=2)
    assert again["withholding"] == {"rows": 1, "new": 0, "new_amount": "0.00", "currency": "USD"}
    assert import_file(client, csv(lending_rebate())).json()["created"] == 0
    assert _cash(db_session) == Decimal("0.1400")


def test_the_value_of_a_dry_run_before_the_rebate_tax_was_written_is_refused_after_it(client, db_session, rates):
    _add_stored_rebate(db_session)
    value = _value(client, lending_rebate())
    import_file(client, csv(lending_rebate()))

    _refused(post(client, csv(lending_rebate()), dry_run=False, confirmation=value), "preview_changed")
    assert _fees(db_session) == [("2026-03-03", Decimal("-0.0600"))]


def test_the_tax_of_a_lending_rebate_sets_the_cash_of_the_snapshots_from_its_day(client, db_session, rates):
    _add_stored_rebate(db_session, amount="10.00", tax="3.00000")
    _add_snapshots(db_session, date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4))
    before = _snapshots(db_session)

    body = import_file(client, csv(lending_rebate(amount="10.00", tax="3.00000"))).json()

    assert body["import_check"]["snapshot_cash_from"] == "2026-03-03"
    after = _snapshots(db_session)
    assert {day: other for day, (_cash, other) in after.items()} == {day: o for day, (_c, o) in before.items()}
    assert [after[day][0] for day in after] == [Decimal("999.0000"), Decimal("210.0000"), Decimal("210.0000")]


def test_lending_tax_that_cannot_be_read_is_flagged_and_the_rest_is_written(client, db_session, rates):
    unreadable = lending_rebate(note=lending_note(tax=None) + " NON-RES TAX WITHHELD SEE STATEMENT")

    body = import_file(client, csv(deposit(), unreadable, lending_rebate("2026/3/5"))).json()

    assert body["import_check"]["counts"] == _counts(new=3, flagged=1)
    assert [(e["row_index"], e["code"]) for e in body["errors"]] == [(2, "tax_unreadable")]
    assert all("LENDING" not in e["message"] for e in body["errors"])
    assert _interest(db_session) == [("2026-03-05", Decimal("0.2000"))]
    assert _fees(db_session) == [("2026-03-05", Decimal("-0.0600"))]


def test_other_interest_that_speaks_of_tax_is_still_unsupported(client, db_session, rates):
    line = '"2026/3/3","利息收入","0","TAX ADJUSTMENT ON INTEREST","","現金","0.00","0.05"'

    body = import_file(client, csv(deposit(), line)).json()

    assert body["import_check"]["counts"] == _counts(new=1, unsupported=1)
    assert [(e["row_index"], e["code"]) for e in body["errors"]] == [(2, "tax_refund")]
    assert (_interest(db_session), _fees(db_session)) == ([], [])


def test_a_recent_lending_rebate_is_held_together_with_its_tax(client, db_session, rates):
    check = _dry(client, buy(), lending_rebate("2026/3/10"))["import_check"]

    assert check["counts"] == _counts(new=1, held=2)
    assert check["withholding"] == {"rows": 1, "new": 0, "new_amount": "0.00", "currency": "USD"}


def test_a_lending_rebate_line_repeated_in_a_file_is_written_once_with_one_tax(client, db_session, rates):
    lines = lending_rebate(), lending_rebate()
    assert _dry(client, *lines)["import_check"]["counts"] == _counts(new=2, duplicate=1)

    import_file(client, csv(*lines))

    assert _interest(db_session) == [("2026-03-03", Decimal("0.2000"))]
    assert _fees(db_session) == [("2026-03-03", Decimal("-0.0600"))]


def _zero_tax_warning(row_index, day, stated):
    return {
        "code": "tax_rounds_to_zero", "row_index": row_index, "date": day, "stated_tax": stated,
        "message": (
            f"row {row_index} ({day}): the stated tax {stated} is zero at four decimals; "
            "the interest is booked and no tax row is written"
        ),
    }


@pytest.mark.parametrize("stated", ["0.00001", "0.00000"], ids=["rounds to zero", "zero"])
def test_a_rebate_whose_tax_is_nothing_as_stored_is_interest_only_and_the_check_says_so(client, db_session, rates, stated):
    lines = deposit("2026/3/2"), lending_rebate(tax=stated), lending_rebate("2026/3/4")
    warning = _zero_tax_warning(2, "2026-03-03", stated)

    dry = _dry(client, *lines)
    check = dry["import_check"]
    assert check["counts"] == _counts(new=4)  # three lines; only the last has a tax row
    assert check["withholding"] == {"rows": 1, "new": 1, "new_amount": "0.06", "currency": "USD"}
    assert check["warnings"] == [warning]
    assert dry["errors"] == []
    assert _ledger(db_session) == (0, 0)

    body = import_file(client, csv(*lines)).json()
    assert body["created"] == 4 and body["errors"] == []
    assert body["import_check"]["warnings"] == [warning]  # the import's answer says it too
    assert _interest(db_session) == [("2026-03-03", Decimal("0.2000")), ("2026-03-04", Decimal("0.2000"))]
    assert _fees(db_session) == [("2026-03-04", Decimal("-0.0600"))]  # none of the 3rd

    again = _dry(client, *lines)["import_check"]
    assert again["counts"] == _counts(duplicate=4)
    assert again["warnings"] == [warning]  # the line is still booked without a tax row
    assert import_file(client, csv(*lines)).json()["created"] == 0
    assert (len(_interest(db_session)), len(_fees(db_session))) == (2, 1)


def test_the_zero_tax_warning_is_no_part_of_the_confirmation_value(client, db_session, rates, monkeypatch):
    lines = lending_rebate(tax="0.00001"), deposit()
    with_warning = _dry(client, *lines)["import_check"]
    assert [w["code"] for w in with_warning["warnings"]] == ["tax_rounds_to_zero"]

    monkeypatch.setattr(firstrade_import_check, "_zero_tax_notices", lambda rows: [])
    without = _dry(client, *lines)["import_check"]

    assert without["warnings"] == []
    assert without["confirmation"] == with_warning["confirmation"]


def test_files_without_such_a_line_get_no_zero_tax_warning(client, db_session, rates):
    lines = buy(), lending_rebate(), lending_rebate("2026/3/4", tax=None), dividend("2026/3/5"), dividend("2026/3/6", tax="0")

    assert _dry(client, *lines)["import_check"]["warnings"] == []


def test_a_held_rebate_is_not_warned_about_and_each_line_is_named(client, db_session, rates):
    lines = lending_rebate(tax="0.00001"), lending_rebate("2026/3/5", tax="0"), lending_rebate("2026/3/10", tax="0.00001")

    check = _dry(client, *lines)["import_check"]

    assert check["counts"] == _counts(new=2, held=1)
    assert check["warnings"] == [_zero_tax_warning(1, "2026-03-03", "0.00001"), _zero_tax_warning(2, "2026-03-05", "0")]


@pytest.mark.parametrize(
    "note",
    [
        "FULLYPAID LENDING REBATE CORRECTION NON-RES TAX WITHHELD DUE 12/31/2040 0.000 $0.06",
        "FULLYPAID LENDING REBATE Feb2026 REBATE REFUND NON-RES TAX WITHHELD DUE 12/31/2040 0.000 $0.06000",
    ],
    ids=["correction", "refund"],
)
def test_a_lending_line_with_correction_wording_is_unsupported_and_nothing_of_it_is_written(client, db_session, rates, note):
    lines = deposit(), lending_rebate(note=note), lending_rebate("2026/3/5")

    body = import_file(client, csv(*lines)).json()

    check = body["import_check"]
    assert check["counts"] == _counts(new=3, unsupported=1)
    assert check["withholding"] == {"rows": 1, "new": 1, "new_amount": "0.06", "currency": "USD"}  # the 3rd line's
    assert check["warnings"] == []
    assert [(e["row_index"], e["code"]) for e in body["errors"]] == [(2, "tax_refund")]
    assert all("LENDING" not in e["message"] for e in body["errors"])
    assert _interest(db_session) == [("2026-03-05", Decimal("0.2000"))]
    assert _fees(db_session) == [("2026-03-05", Decimal("-0.0600"))]


@pytest.mark.parametrize("amount", ["-0.20", "0"], ids=["taken back", "nothing"])
@pytest.mark.parametrize("tax", ["0", "0.00001"], ids=["zero", "rounds to zero"])
def test_a_rebate_not_above_zero_that_states_a_tax_of_nothing_is_flagged_and_not_warned_about(client, db_session, rates, amount, tax):
    lines = deposit(), lending_rebate(amount=amount, tax=tax)

    body = import_file(client, csv(*lines)).json()

    assert body["import_check"]["counts"] == _counts(new=1, flagged=1)
    assert body["import_check"]["warnings"] == []
    assert [(e["row_index"], e["code"]) for e in body["errors"]] == [(2, "tax_unreadable")]
    assert (_interest(db_session), _fees(db_session)) == ([], [])
