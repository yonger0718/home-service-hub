"""Every reader that counts foreign dividends takes them from the one match: the summary and its XIRR flows, the
daily snapshot, the replayed history, the stored snapshots after an import, and the dividends list. Invented rows
only."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

import pytest

from app.models import portfolio as models
from app.models.fx_rate import FXRate
from app.models.portfolio_snapshot import PortfolioSnapshot
from app.models.price_history import PriceHistory
from app.routers import portfolio as portfolio_router
from app.services import networth_backfill_service, portfolio_service, portfolio_snapshot_service
from tests.firstrade_files import csv, dividend, dividend_note, import_file

D = Decimal
BASE = "/api/portfolio"
EX = date(2026, 3, 2)  # the estimate's ex-date
PAID = date(2026, 3, 3)  # the day of the broker's row: tests.firstrade_files.dividend()
TODAY = date(2026, 3, 20)


class FrozenDate(date):
    @classmethod
    def today(cls) -> date:
        return TODAY


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(portfolio_service, "date_type", FrozenDate)
    monkeypatch.setattr(portfolio_router, "date_type", FrozenDate)
    with patch("app.services.portfolio_service.get_stock_quotes", return_value={}):
        yield


def _utc(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def _holding(db, *, symbol="ZZZT", broker="FIRSTRADE", sold=False):
    """Ten shares bought in January, priced on every weekday of March, with a rate for every day."""
    db.add(models.Transaction(
        symbol=symbol, market="US", name="Zeta Test Corp", type=models.TransactionType.BUY,
        position_side=models.PositionSide.LONG, quantity=D("10"), price=D("11.00"), currency="USD",
        fx_rate_to_twd=D("30"), fee=D("0"), tax=D("0"), trade_date=_utc(date(2026, 1, 7)), broker=broker,
    ))
    if sold:
        db.add(models.Transaction(
            symbol=symbol, market="US", name="Zeta Test Corp", type=models.TransactionType.SELL,
            position_side=models.PositionSide.LONG, quantity=D("10"), price=D("12.00"), currency="USD",
            fx_rate_to_twd=D("30"), fee=D("0"), tax=D("0"), trade_date=_utc(date(2026, 3, 12)), broker=broker,
        ))
    for n in range(90):
        day = date(2026, 1, 1) + timedelta(days=n)
        db.merge(FXRate(currency="USD", date=day, rate_to_twd=D("30"), source="test"))
        if day >= date(2026, 2, 25) and day.weekday() < 5:
            db.merge(PriceHistory(symbol=symbol, market="US", date=day, close=D("12.00"), currency="USD", source="test"))
    db.commit()


def _estimate(db, *, symbol="ZZZT", amount="10.00", ex=EX):
    row = models.Dividend(
        symbol=symbol, market="US", amount=D(amount), currency="USD", fx_rate_to_twd=D("30"),
        ex_dividend_date=_utc(ex), received_date=_utc(ex), fee=D("0"), tax=D("0"), source="yfinance",
        quantity_at_record_date=D("10"),
    )
    db.add(row)
    db.commit()
    return row


def _paid(db, amount="10.01", *, tax="3.00", symbol="ZZZT", day=PAID, broker="FIRSTRADE", fx="31"):
    note = f"{symbol} INVENTED CASH DIV"
    rows = [models.BrokerCashFlow(
        broker=broker, date=day, type="dividend_cash", amount=D(amount), currency="USD", fx_rate_to_twd=D(fx),
        note=note, symbol=symbol,
    )]
    if tax is not None:
        rows.append(models.BrokerCashFlow(
            broker=broker, date=day, type="fee", amount=-D(tax), currency="USD", fx_rate_to_twd=D(fx),
            note=f"TAX WITHHELD ON: {note}", symbol=symbol,
        ))
    db.add_all(rows)
    db.commit()
    return rows[0]


def _summary(db):
    return portfolio_service.get_portfolio_summary(db)


def _xirr_flows(db, monkeypatch):
    """Every (day, amount) the summary hands to the XIRR calculation."""
    captured = []
    real = portfolio_service._calculate_xirr

    def spy(cash_flows):
        captured.extend(cash_flows)
        return real(cash_flows)

    monkeypatch.setattr(portfolio_service, "_calculate_xirr", spy)
    _summary(db)
    return captured


# ---------- summary ----------


def test_the_summary_counts_the_estimate_while_no_broker_row_stands_against_it(db_session):
    _holding(db_session)
    _estimate(db_session)

    summary = _summary(db_session)

    assert (summary.total_dividends, summary.holdings[0].total_dividends) == (D("300.00"), D("300.00"))
    assert summary.holdings[0].total_dividends_native == D("10.00")


def test_the_summary_counts_the_brokers_net_at_the_brokers_rate_once_the_row_is_there(db_session):
    _holding(db_session)
    _estimate(db_session)
    _paid(db_session)

    summary = _summary(db_session)

    holding = summary.holdings[0]
    # (10.01 - 3.00) at 31, in place of 10.00 at 30: not both.
    assert (summary.total_dividends, holding.total_dividends) == (D("217.31"), D("217.31"))
    assert holding.total_dividends_native == D("7.01")
    assert summary.market_totals["US"].recorded_dividends == D("7.01")
    assert holding.estimated_pnl_with_dividends == holding.unrealized_pnl + D("217.31")


def test_the_xirr_inflow_is_the_brokers_net_on_the_brokers_day(db_session, monkeypatch):
    _holding(db_session)
    _estimate(db_session)

    assert (EX, D("300.0000")) in _xirr_flows(db_session, monkeypatch)

    _paid(db_session)
    flows = _xirr_flows(db_session, monkeypatch)

    assert (PAID, D("217.31")) in flows
    assert not [flow for flow in flows if flow[0] == EX]


def test_a_sold_position_keeps_its_dividends_in_the_total(db_session, monkeypatch):
    _holding(db_session, sold=True)
    _holding(db_session, symbol="YYYT")  # something still held, so there is a portfolio XIRR to compute
    _estimate(db_session)
    _paid(db_session)

    summary = _summary(db_session)

    assert [holding.symbol for holding in summary.holdings] == ["YYYT"]
    assert summary.total_dividends == D("217.31")
    assert summary.market_totals["US"].recorded_dividends == D("0")  # the per-market card is about what is held
    assert (PAID, D("217.31")) in _xirr_flows(db_session, monkeypatch)


@pytest.mark.parametrize(
    "paid, total",
    [
        (dict(amount="12.00"), "279.00"),  # outside the tolerance: the broker's (12.00 - 3.00) at 31, not the estimate
        (dict(symbol=None), "300.00"),  # no symbol: paired with nothing and counted nowhere, the estimate stands
        (dict(symbol="YYYT", tax=None), "610.31"),  # another symbol: received without an estimate, and the estimate
    ],
)
def test_the_summary_follows_the_state_of_each_line(db_session, paid, total):
    _holding(db_session)
    _estimate(db_session)
    if paid.get("symbol", "ZZZT") is None:
        row = _paid(db_session, tax=None)
        row.symbol = None
        db_session.commit()
    else:
        _paid(db_session, **paid)

    assert _summary(db_session).total_dividends == D(total)


def test_tw_dividends_are_counted_as_before(db_session):
    db_session.add(models.Dividend(
        symbol="9802", market="TW", amount=D("120"), currency="TWD", ex_dividend_date=_utc(EX), fee=D("0"), tax=D("0"),
    ))
    db_session.commit()
    _holding(db_session)
    _estimate(db_session)
    _paid(db_session)

    assert _summary(db_session).total_dividends == D("337.31")


# ---------- snapshots ----------


def test_the_daily_snapshot_stores_the_summarys_total(db_session):
    _holding(db_session)
    _estimate(db_session)
    _paid(db_session)

    row = portfolio_snapshot_service.write_today_snapshot(db_session, today=TODAY)

    assert row.total_dividends == D("217.31")


def _replayed(db, first=date(2026, 2, 27), last=date(2026, 3, 5)):
    networth_backfill_service.replay_snapshots_range(db, first, last)
    return {row.date: row.total_dividends for row in db.query(PortfolioSnapshot).order_by(PortfolioSnapshot.date)}


def test_a_replayed_day_counts_the_estimate_from_its_ex_date_while_nothing_replaces_it(db_session):
    _holding(db_session)
    _estimate(db_session)

    totals = _replayed(db_session)

    assert (totals[date(2026, 2, 27)], totals[EX], totals[PAID], totals[date(2026, 3, 5)]) == (0, 300, 300, 300)


def test_a_replayed_day_counts_the_brokers_net_from_the_brokers_day(db_session):
    _holding(db_session)
    _estimate(db_session)
    _paid(db_session)

    totals = _replayed(db_session)

    # Nothing on the ex-date any more: the money counts once, on the day it was paid.
    assert (totals[date(2026, 2, 27)], totals[EX], totals[PAID], totals[date(2026, 3, 5)]) == (0, 0, D("217.31"), D("217.31"))


def test_the_replay_and_the_summary_agree_on_a_sold_position(db_session):
    _holding(db_session, sold=True)
    _estimate(db_session)
    _paid(db_session)

    totals = _replayed(db_session, last=date(2026, 3, 13))

    # The day of the sale is the last one written: nothing is held after it.
    assert max(totals) == date(2026, 3, 12)
    assert totals[date(2026, 3, 12)] == _summary(db_session).total_dividends == D("217.31")


def _stored(db, *days, total="1000"):
    for n, day in enumerate(days):
        db.add(PortfolioSnapshot(
            date=day, total_market_value=D("5000"), total_cost=D("4000"), total_unrealized_pnl=D("1000"),
            total_dividends=D(total) + n, total_realized_pnl=D("5"), total_cash_twd=D("999"),
            futures_equity_twd=D("7"), portfolio_xirr=D("0.1"),
        ))
    db.commit()


def _rows(db):
    db.rollback()
    return {
        row.date: (
            row.total_dividends,
            (row.total_market_value, row.total_cost, row.total_unrealized_pnl, row.total_realized_pnl,
             row.total_cash_twd, row.futures_equity_twd, row.portfolio_xirr),
        )
        for row in db.query(PortfolioSnapshot).order_by(PortfolioSnapshot.date)
    }


DAYS = (date(2026, 2, 27), EX, PAID, date(2026, 3, 4))


def test_a_shift_moves_each_stored_total_by_what_the_change_did_and_keeps_the_rest(db_session):
    _stored(db_session, *DAYS)
    db_session.add(PortfolioSnapshot(  # a row that only carries cash keeps its 0
        date=date(2026, 3, 5), total_market_value=0, total_cost=0, total_unrealized_pnl=0, total_dividends=0,
        total_realized_pnl=0, total_cash_twd=D("999"), futures_equity_twd=0, portfolio_xirr=None,
    ))
    db_session.commit()
    before = _rows(db_session)
    tw = (date(2026, 1, 5), D("50"))  # in both: it moves nothing

    first = portfolio_snapshot_service.shift_dividends_of_existing_rows(
        db_session, [tw, (EX, D("300"))], [tw, (PAID, D("217.31"))]
    )
    db_session.commit()

    after = _rows(db_session)
    assert first == EX
    assert [after[day][0] for day in after] == [
        D("1000.0000"),  # before the estimate's ex-date: untouched
        D("701.0000"),  # the estimate no longer counts on its ex-date: 1001 - 300
        D("919.3100"), D("920.3100"),  # and the broker's net counts from the day it was paid: -300 + 217.31
        D("0.0000"),
    ]
    assert {day: other for day, (_total, other) in after.items()} == {day: o for day, (_t, o) in before.items()}


def test_a_shift_tells_two_like_flows_from_one(db_session):
    _stored(db_session, *DAYS)
    one = [(PAID, D("70"))]

    assert portfolio_snapshot_service.shift_dividends_of_existing_rows(db_session, one, one) is None
    assert portfolio_snapshot_service.shift_dividends_of_existing_rows(db_session, one, one * 2) == PAID
    db_session.commit()
    assert [total for total, _other in _rows(db_session).values()] == [D("1000"), D("1001"), D("1072"), D("1073")]


def test_the_refresh_by_hand_sets_the_replays_figure_and_changes_nothing_the_second_time(db_session):
    _holding(db_session)
    _estimate(db_session)
    _paid(db_session)
    _stored(db_session, *DAYS)
    before = _rows(db_session)

    changed = portfolio_snapshot_service.refresh_dividends_of_existing_rows(db_session, EX)
    db_session.commit()

    assert changed == [(EX, D("1001.0000"), D("0.0000")), (PAID, D("1002.0000"), D("217.3100")), (date(2026, 3, 4), D("1003.0000"), D("217.3100"))]
    after = _rows(db_session)
    assert [after[day][0] for day in DAYS] == [D("1000.0000"), D("0.0000"), D("217.3100"), D("217.3100")]
    assert {day: other for day, (_total, other) in after.items()} == {day: o for day, (_t, o) in before.items()}
    assert portfolio_snapshot_service.refresh_dividends_of_existing_rows(db_session, EX) == []


def test_the_script_writes_only_with_apply(db_session, monkeypatch, capsys):
    from scripts import refresh_snapshot_dividends as script

    _holding(db_session)
    _estimate(db_session)
    _paid(db_session)
    _stored(db_session, *DAYS)
    before = _rows(db_session)
    monkeypatch.setattr(script, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)

    monkeypatch.setattr("sys.argv", ["refresh_snapshot_dividends", EX.isoformat()])
    assert script.main() == 0
    assert "DRY RUN: would update 3 snapshot rows from 2026-03-02" in capsys.readouterr().out
    assert _rows(db_session) == before

    monkeypatch.setattr("sys.argv", ["refresh_snapshot_dividends", EX.isoformat(), "--apply", "--list"])
    assert script.main() == 0
    printed = capsys.readouterr().out
    assert printed.count("total_dividends") == 3 and "updated 3 snapshot rows from 2026-03-02" in printed
    assert [total for total, _other in _rows(db_session).values()] == [D("1000"), D("0"), D("217.31"), D("217.31")]

    assert script.main() == 0
    assert "nothing to change" in capsys.readouterr().out


# ---------- the Firstrade import ----------


def test_an_import_that_brings_the_paid_row_moves_the_stored_totals_from_the_ex_date(client, db_session):
    _holding(db_session)
    _estimate(db_session)
    _stored(db_session, *DAYS, total="300")  # as a replay wrote them: 0 before the ex-date would be truer, kept simple
    before = _rows(db_session)

    body = import_file(client, csv(dividend())).json()  # 10.00 before tax, 3.00 withheld, paid on PAID, symbol ZZZT

    assert (body["created"], body["import_check"]["snapshot_dividends_from"]) == (2, EX.isoformat())
    after = _rows(db_session)
    assert [after[day][0] for day in DAYS] == [
        D("300.0000"),
        D("1.0000"),  # 301 - the estimate's 300
        D("212.0000"), D("213.0000"),  # 302 - 300 + (10.00 - 3.00) at 30
    ]
    assert {day: other[:4] + other[5:] for day, (_total, other) in after.items()} == {
        day: other[:4] + other[5:] for day, (_t, other) in before.items()
    }  # every column but the dividend total and the cash, which the tax row lowers (its own requirement)
    assert _summary(db_session).total_dividends == D("210.00")


def test_an_import_that_fills_the_symbol_of_a_stored_row_moves_the_stored_totals_too(client, db_session):
    from app.services.cash_flow_service import cash_flow_fingerprint

    _holding(db_session)
    _estimate(db_session)
    note = dividend_note(tax=None)
    db_session.add(models.BrokerCashFlow(  # written before the column existed: no symbol
        broker="FIRSTRADE", date=PAID, type="dividend_cash", amount=D("10.00"), currency="USD", fx_rate_to_twd=D("31"),
        note=note, import_fingerprint=cash_flow_fingerprint(
            broker="FIRSTRADE", date_=PAID, type_="dividend_cash", amount=D("10.00"), currency="USD", note=note,
        ),
    ))
    db_session.commit()
    _stored(db_session, *DAYS, total="300")
    assert _summary(db_session).total_dividends == D("300.00")  # the row has no symbol: the estimate stands

    body = import_file(client, csv(dividend(tax=None))).json()

    check = body["import_check"]
    assert (body["created"], check["symbol_fill"]["filled"], check["snapshot_dividends_from"]) == (0, 1, EX.isoformat())
    assert [total for total, _other in _rows(db_session).values()] == [D("300"), D("1"), D("312"), D("313")]
    assert _summary(db_session).total_dividends == D("310.00")


def test_a_refused_import_moves_no_stored_total(client, db_session, monkeypatch):
    _holding(db_session)
    _estimate(db_session)
    _stored(db_session, *DAYS)
    before = _rows(db_session)

    def crash(*_args):
        raise RuntimeError("x")

    monkeypatch.setattr(portfolio_snapshot_service, "shift_dividends_of_existing_rows", crash)
    with pytest.raises(RuntimeError):
        import_file(client, csv(dividend()))

    assert _rows(db_session) == before
    assert db_session.query(models.BrokerCashFlow).count() == 0


# ---------- GET /dividends ----------


def _listed(client, **params):
    response = client.get(f"{BASE}/dividends", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_the_list_says_for_each_foreign_row_which_money_counts(client, db_session):
    _holding(db_session)
    matched = _estimate(db_session)
    waiting = _estimate(db_session, ex=date(2026, 3, 16), amount="11.00")
    paid = _paid(db_session)
    db_session.add(models.Dividend(
        symbol="9802", market="TW", amount=D("120"), currency="TWD", ex_dividend_date=_utc(EX), fee=D("0"), tax=D("0"),
    ))
    db_session.commit()

    body = _listed(client)

    lines = {item["id"]: item["match_lines"] for item in body["items"]}
    assert len(lines) == 3 and [] in lines.values()  # the TW row has none
    line = lines[matched.id][0]
    assert (line["state"], line["counted"], line["broker"], line["cash_flow_id"]) == ("matched", True, "FIRSTRADE", paid.id)
    assert (line["day"], line["ex_date"], line["paid_date"]) == (PAID.isoformat(), EX.isoformat(), PAID.isoformat())
    assert [D(line[key]) for key in ("estimate", "gross", "tax", "net", "amount")] == [
        D("10.00"), D("10.01"), D("3.00"), D("7.01"), D("7.01"),
    ]
    assert len(line["tax_row_ids"]) == 1
    line = lines[waiting.id][0]
    assert (line["state"], line["counted"], line["cash_flow_id"], line["gross"]) == ("estimated", True, None, None)
    assert D(line["amount"]) == D("11.00")
    assert body["broker_only_lines"] == []


def test_the_list_marks_an_estimate_whose_broker_row_is_late(client, db_session, monkeypatch):
    _holding(db_session)
    _estimate(db_session)

    assert _listed(client)["items"][0]["match_lines"][0]["state"] == "estimated"

    class Later(date):
        @classmethod
        def today(cls) -> date:
            return EX + timedelta(days=61)

    monkeypatch.setattr(portfolio_router, "date_type", Later)
    line = _listed(client)["items"][0]["match_lines"][0]
    assert (line["state"], line["counted"], D(line["amount"])) == ("overdue", True, D("10.00"))


def test_the_list_carries_the_broker_rows_that_are_on_no_item_whatever_the_page(client, db_session):
    _holding(db_session)
    estimate = _estimate(db_session)
    mismatch = _paid(db_session, amount="12.00")
    received = _paid(db_session, symbol="YYYT", tax=None)
    nameless = _paid(db_session, tax=None, day=date(2026, 3, 9))
    nameless.symbol = None
    db_session.commit()

    body = _listed(client, limit=1, offset=5, symbol="NONE")

    assert (body["items"], body["total"]) == ([], 0)
    assert [(line["cash_flow_id"], line["state"], line["reason"], line["counted"], line["dividend_id"]) for line in body["broker_only_lines"]] == [
        (received.id, "received_no_estimate", None, True, None),
        (mismatch.id, "ambiguous", "amount_mismatch", True, estimate.id),
        (nameless.id, "no_symbol", None, False, None),
    ]
    share = _listed(client)["items"][0]["match_lines"][0]
    assert (share["state"], share["reason"], share["counted"]) == ("ambiguous", "amount_mismatch", False)


def test_a_dividend_written_or_changed_answers_without_match_lines(client, db_session):
    response = client.post(f"{BASE}/dividends", json={
        "symbol": "ZZZT", "market": "US", "amount": "5.00", "currency": "USD", "fx_rate_to_twd": "30",
        "ex_dividend_date": "2026-03-02T00:00:00Z",
    })

    assert response.status_code == 200, response.text
    assert response.json()["match_lines"] == []
