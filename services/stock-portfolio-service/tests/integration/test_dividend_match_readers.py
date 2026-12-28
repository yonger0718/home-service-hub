"""Every reader that counts foreign dividends takes them from the one match: the summary and its XIRR flows, the
daily snapshot, the replayed history, the stored snapshots after an import, and the dividends list. Invented rows
only."""

import random
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from unittest.mock import patch

import pytest

from app.models import portfolio as models
from app.models.fx_rate import FXRate
from app.models.portfolio_snapshot import PortfolioSnapshot
from app.models.price_history import PriceHistory
from app.routers import portfolio as portfolio_router
from app.services import networth_backfill_service, portfolio_service, portfolio_snapshot_service
from tests.dividend_histories import SYMBOLS, generate
from tests.firstrade_files import buy, csv, dividend, dividend_note, import_file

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


def _on(monkeypatch, day: date) -> None:
    """Make ``day`` today for the summary and the list."""

    class Day(date):
        @classmethod
        def today(cls) -> date:
            return day

    monkeypatch.setattr(portfolio_service, "date_type", Day)
    monkeypatch.setattr(portfolio_router, "date_type", Day)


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


def _estimate(db, *, symbol="ZZZT", amount="10.00", ex=EX, fx="30"):
    row = models.Dividend(
        symbol=symbol, market="US", amount=D(amount), currency="USD", fx_rate_to_twd=D(fx) if fx is not None else None,
        ex_dividend_date=_utc(ex), received_date=_utc(ex), fee=D("0"), tax=D("0"), source="yfinance",
        quantity_at_record_date=D("10"),
    )
    db.add(row)
    db.commit()
    return row


def _paid(db, amount="10.01", *, tax="3.00", symbol="ZZZT", day=PAID, broker="FIRSTRADE", fx="31"):
    note = f"{symbol} INVENTED CASH DIV"
    rate = D(fx) if fx is not None else None
    rows = [models.BrokerCashFlow(
        broker=broker, date=day, type="dividend_cash", amount=D(amount), currency="USD", fx_rate_to_twd=rate,
        note=note, symbol=symbol,
    )]
    if tax is not None:
        rows.append(models.BrokerCashFlow(
            broker=broker, date=day, type="fee", amount=-D(tax), currency="USD", fx_rate_to_twd=rate,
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


def test_a_line_dated_after_today_is_not_in_the_summary_as_it_is_not_in_a_replay_of_today(db_session, monkeypatch):
    _holding(db_session)
    _estimate(db_session, ex=TODAY + timedelta(days=3))  # an ex-date that is announced and not reached

    assert _summary(db_session).total_dividends == D("0.00")
    assert [flow for flow in _xirr_flows(db_session, monkeypatch) if flow[1] == D("300.00")] == []
    assert portfolio_snapshot_service.write_today_snapshot(db_session, today=TODAY).total_dividends == 0
    totals = _replayed(db_session, first=TODAY - timedelta(days=1), last=TODAY)
    assert totals[TODAY] == 0

    _on(monkeypatch, TODAY + timedelta(days=3))
    assert _summary(db_session).total_dividends == D("300.00")
    assert (TODAY + timedelta(days=3), D("300.00")) in _xirr_flows(db_session, monkeypatch)


# ---------- a line without a rate: the same in every reader ----------


def _everywhere(db, monkeypatch):
    """What each reader counts: the summary, its XIRR inflows of the dividend days, the daily snapshot and the
    replayed days."""
    summary = _summary(db).total_dividends
    # The same inflow goes to the holding's XIRR and to the portfolio's: each (day, amount) once here.
    inflows = sorted({(day, amount.quantize(D("0.01"))) for day, amount in _xirr_flows(db, monkeypatch) if day in (EX, PAID)})
    snapshot = portfolio_snapshot_service.write_today_snapshot(db, today=TODAY).total_dividends
    db.query(PortfolioSnapshot).delete()
    db.commit()
    totals = _replayed(db)
    return summary, inflows, snapshot, (totals[EX], totals[PAID])


def test_a_pair_whose_broker_row_has_no_rate_counts_at_the_estimates_rate_in_every_reader(client, db_session, monkeypatch):
    _holding(db_session)
    _estimate(db_session)
    _paid(db_session, amount="10.00", fx=None)

    # 10.00 less 3.00 at the estimate's 30, on the broker's day: nowhere 0, nowhere at a rate of 1, no error.
    assert _everywhere(db_session, monkeypatch) == (D("210.00"), [(PAID, D("210.00"))], D("210"), (D("0"), D("210")))
    line = _listed(client)["items"][0]["match_lines"][0]
    assert (line["state"], line["counted"], line["rate_source"]) == ("matched", True, "estimate")


def test_a_tax_given_to_no_row_is_taken_off_in_every_reader_when_a_row_beside_it_counts_at_the_estimates_rate(client, db_session, monkeypatch):
    _holding(db_session)
    _estimate(db_session)
    # Two rows of one description, the first without a rate, and one tax row that names that description.
    _paid(db_session, amount="10.00", tax=None, fx=None)
    _paid(db_session, amount="5.00", tax=None, fx="30")
    db_session.add(models.BrokerCashFlow(
        broker="FIRSTRADE", date=PAID, type="fee", amount=D("-3.00"), currency="USD", fx_rate_to_twd=D("30"),
        note="TAX WITHHELD ON: ZZZT INVENTED CASH DIV", symbol="ZZZT",
    ))
    db_session.commit()

    # 10.00 at the estimate's 30, 5.00 at 30, less 3.00 at 30: 360, not the 450 before tax.
    summary, inflows, snapshot, replayed = _everywhere(db_session, monkeypatch)
    assert (summary, snapshot, replayed) == (D("360.00"), D("360"), (D("0"), D("360")))
    assert inflows == [(PAID, D("-90.00")), (PAID, D("150.00")), (PAID, D("300.00"))]
    body = _listed(client)
    lines = body["items"][0]["match_lines"] + body["broker_only_lines"]
    assert [(line["state"], line["reason"], line["counted"], line["rate_source"]) for line in lines] == [
        ("matched", None, True, "estimate"),
        ("received_no_estimate", None, True, "broker"),
        ("tax_without_dividend", "several_dividend_rows", True, "broker"),
    ]


@pytest.mark.parametrize(
    "estimate_fx, paid_fx, state",
    [
        (None, None, "matched"),  # a pair with no rate on either side
        ("skip", None, "received_no_estimate"),  # a broker row with no estimate to lend one
        (None, "skip", "estimated"),  # an estimate without a rate, no broker row
    ],
)
def test_a_line_with_no_rate_is_listed_and_counted_by_no_reader(client, db_session, monkeypatch, estimate_fx, paid_fx, state):
    _holding(db_session)
    if estimate_fx != "skip":
        _estimate(db_session, fx=estimate_fx)
    if paid_fx != "skip":
        _paid(db_session, amount="10.00", fx=paid_fx)

    assert _everywhere(db_session, monkeypatch) == (D("0.00"), [], D("0"), (D("0"), D("0")))
    body = _listed(client)
    lines = body["broker_only_lines"] + [line for item in body["items"] for line in item["match_lines"]]
    assert [(line["state"], line["counted"], line["rate_source"]) for line in lines] == [(state, False, "none")]


# ---------- snapshots ----------


def test_the_daily_snapshot_stores_the_days_dividends_at_the_columns_scale_as_a_replay_does(db_session):
    _holding(db_session)
    _estimate(db_session, amount="1.00")
    _paid(db_session, amount="1.00", tax=None, fx="30.1234")

    row = portfolio_snapshot_service.write_today_snapshot(db_session, today=TODAY)

    # The summary shows cents; the stored row keeps the four decimals of the column, the figure a replay writes.
    assert _summary(db_session).total_dividends == D("30.12")
    assert row.total_dividends == D("30.1234")
    db_session.query(PortfolioSnapshot).delete()
    db_session.commit()
    assert _replayed(db_session)[PAID] == D("30.1234")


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


def test_a_payment_moved_to_a_later_day_leaves_no_fraction_of_a_cent_behind(db_session):
    # 1.00 at 30.1234. One row holds the replay's figure, one the cents the daily snapshot stored before it kept
    # the column's scale; the payment then moves a day later.
    for day, total in ((EX, "30.1234"), (PAID, "30.12")):
        _stored(db_session, day, total=total)
    one = D("1.00") * D("30.1234")

    portfolio_snapshot_service.shift_dividends_of_existing_rows(
        db_session, [(EX, one)], [(date(2026, 3, 4), one)]
    )
    db_session.commit()

    assert [total for total, _other in _rows(db_session).values()] == [D("0"), D("0")]


def test_a_row_still_in_cents_on_a_day_the_change_leaves_alone_gets_the_replays_figure_too(db_session):
    # Two payments, 30.1234 and 63.1356 in TWD, both counted on the ex-date; the second then moves a day later.
    # From that day on the total is what it was, 93.2590, and the rows of those days still hold it in cents.
    one, other = D("1.00") * D("30.1234"), D("2.00") * D("31.5678")
    later, last = date(2026, 3, 4), date(2026, 3, 5)
    for day, total in ((EX, "93.26"), (PAID, "93.26"), (later, "93.2590"), (last, "98.26")):
        _stored(db_session, day, total=total)

    first = portfolio_snapshot_service.shift_dividends_of_existing_rows(
        db_session, [(EX, one), (EX, other)], [(EX, one), (PAID, other)]
    )
    db_session.commit()

    assert first == EX
    stored = {day: total for day, (total, _other) in _rows(db_session).items()}
    counted_to = networth_backfill_service.dividends_counted_to
    after = [(EX, one), (PAID, other)]
    assert stored == {
        EX: D("30.1234"),
        PAID: D("93.2590"),  # its day's figure did not change, its cents did
        later: D("93.2590"),
        last: D("98.26"),  # off by 5 for a reason of its own, on a day that did not move: kept
    }
    assert all(stored[day] == counted_to(after, day) for day in (EX, PAID, later))


def test_a_shift_tells_a_row_in_cents_from_its_number_alone(db_session):
    # The limit of the rule, written down: 30.12 here is not the cents of 30.1234 but an older total that
    # happens to equal them. The shift cannot tell, and puts the row on the figure a replay writes for the day.
    _stored(db_session, EX, total="30.12")
    _stored(db_session, PAID, total="30.13")  # a cent away: not the cents of the figure, it moves by the change
    old, new = D("1.00") * D("30.1234"), D("1.00") * D("40.1234")

    portfolio_snapshot_service.shift_dividends_of_existing_rows(db_session, [(EX, old)], [(EX, new)])
    db_session.commit()

    assert [total for total, _other in _rows(db_session).values()] == [D("40.1234"), D("40.1300")]


def test_a_stored_total_that_was_the_replays_figure_is_the_replays_figure_after_a_shift(db_session):
    """Over many rows and rates with more decimals than the column keeps. A third of the rows hold the replay's
    figure, a third the same rounded to cents (the daily snapshot before it kept the column's scale), and a third
    are off by 5 for a reason of their own, which a shift keeps."""
    rng = random.Random(20260302)
    days = [date(2026, 1, 1) + timedelta(days=n) for n in range(150)]

    def flow():
        return rng.choice(days), D(rng.randint(1, 500_000)) / D(100) * D(rng.randint(290_000, 330_000)) / D(10_000)

    before = sorted((flow() for _ in range(60)), key=lambda item: item[0])
    counted_to = networth_backfill_service.dividends_counted_to
    kinds = {}
    for day in days:
        kinds[day] = rng.choice(("replay", "cents", "off"))
        exact = sum((amount for flow_day, amount in before if flow_day <= day), D("0"))
        total = {
            "replay": counted_to(before, day),
            "cents": exact.quantize(D("0.01"), rounding=ROUND_HALF_UP),
            "off": counted_to(before, day) + 5,
        }[kinds[day]]
        _stored(db_session, day, total=str(total))

    reached = date.max  # the first day any change so far has reached
    for _ in range(25):  # one change of the ledger after another: flows leave, arrive, and move to a later day
        after = list(before)
        for _ in range(rng.randint(1, 4)):
            kind = rng.choice(("leave", "arrive", "move"))
            if kind != "arrive" and after:
                day, amount = after.pop(rng.randrange(len(after)))
                if kind == "move":
                    # To a later day, as it was or lowered: moved as it was, the days after it keep their figure.
                    lowered = amount * rng.choice((D("0.7"), D("1")))
                    after.append((min(day + timedelta(days=rng.randint(1, 9)), days[-1]), lowered))
            else:
                after.append(flow())
        after.sort(key=lambda item: item[0])
        portfolio_snapshot_service.shift_dividends_of_existing_rows(db_session, before, after)
        db_session.commit()
        changed = (Counter(before) - Counter(after)) + (Counter(after) - Counter(before))
        reached = min([reached] + [day for day, _amount in changed])
        stored = {day: total for day, (total, _other) in _rows(db_session).items()}
        for day in days:
            figure = counted_to(after, day)
            if kinds[day] == "off":
                assert stored[day] == figure + 5, day
            elif kinds[day] == "replay" or day >= reached:
                # Also a cents row on a day whose own figure the changes left as it was.
                assert stored[day] == figure, (day, kinds[day])
            else:
                # A cents row dated before every change so far: not read, still the cents of the figure.
                exact = sum((amount for flow_day, amount in after if flow_day <= day), D("0"))
                assert stored[day] == exact.quantize(D("0.01"), rounding=ROUND_HALF_UP), day
        before = after

    cents = [day for day in days if kinds[day] == "cents"]
    assert sum(1 for day in cents if day >= reached) > 20 and any(day < reached for day in cents)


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


def test_the_script_refuses_to_run_without_a_start_day(db_session, monkeypatch, capsys):
    from scripts import refresh_snapshot_dividends as script

    _holding(db_session)
    _estimate(db_session)
    _paid(db_session)
    _stored(db_session, *DAYS)
    before = _rows(db_session)
    monkeypatch.setattr(script, "SessionLocal", lambda: pytest.fail("a session was opened"))

    for argv in (["refresh_snapshot_dividends"], ["refresh_snapshot_dividends", "--apply"], ["refresh_snapshot_dividends", "all"]):
        monkeypatch.setattr("sys.argv", argv)
        with pytest.raises(SystemExit) as stopped:
            script.main()
        assert stopped.value.code == 2
    assert "start" in capsys.readouterr().err
    assert _rows(db_session) == before


def test_the_script_asks_nothing_outside_the_database(db_session, monkeypatch, capsys):
    """No network, no broker, no price or rate source: the figures come from the stored rows alone."""
    import socket

    from app.services import fx_rate_service, import_service, market_data_service, twse_client
    from app.services.broker_sync import plaid_source
    from app.services.quotes import fx_rate_service as quote_rates, yfinance_fetcher
    from scripts import refresh_snapshot_dividends as script

    _holding(db_session)
    _estimate(db_session)
    _paid(db_session)
    _stored(db_session, *DAYS)

    def refuse(*_args, **_kwargs):
        raise AssertionError("the script reached outside the database")

    for target, name in (
        (socket.socket, "connect"), (socket.socket, "connect_ex"), (socket, "create_connection"),
        (socket, "getaddrinfo"), (portfolio_service, "get_stock_quotes"), (import_service, "_fetch_fx_history"),
    ):
        monkeypatch.setattr(target, name, refuse)
    # Every function of the rate and price fetchers and of the Plaid client.
    for module in (fx_rate_service, quote_rates, yfinance_fetcher, market_data_service, twse_client, plaid_source):
        for name, value in vars(module).items():
            if callable(value) and getattr(value, "__module__", None) == module.__name__ and not isinstance(value, type):
                monkeypatch.setattr(module, name, refuse)
    monkeypatch.setattr(script, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)

    for extra in ([], ["--apply"], ["--apply"]):
        monkeypatch.setattr("sys.argv", ["refresh_snapshot_dividends", EX.isoformat(), *extra])
        assert script.main() == 0
    assert "nothing to change" in capsys.readouterr().out
    assert [total for total, _other in _rows(db_session).values()] == [D("1000"), D("0"), D("217.31"), D("217.31")]


def test_the_script_writes_every_row_or_none(db_session, monkeypatch):
    from scripts import refresh_snapshot_dividends as script

    _holding(db_session)
    _estimate(db_session)
    _paid(db_session)
    _stored(db_session, *DAYS)
    before = _rows(db_session)
    monkeypatch.setattr(script, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)

    def fail():
        raise RuntimeError("x")

    monkeypatch.setattr(db_session, "commit", fail)
    monkeypatch.setattr("sys.argv", ["refresh_snapshot_dividends", EX.isoformat(), "--apply"])
    with pytest.raises(RuntimeError):
        script.main()
    monkeypatch.undo()

    assert _rows(db_session) == before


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


def _stored_as_replayed(db, *days):
    """Snapshot rows that hold, as their dividend total, the figure a replay writes for their day."""
    _stored(db, *days)
    portfolio_snapshot_service.refresh_dividends_of_existing_rows(db, days[0])
    db.commit()


def _replay_figures(db, *days):
    flows = portfolio_snapshot_service.dividend_flows(db)
    return [networth_backfill_service.dividends_counted_to(flows, day) for day in days]


def test_an_import_of_trades_alone_moves_the_stored_totals_when_it_changes_who_held_the_symbol(client, db_session):
    # The ledger knows IB to hold the symbol and has the estimate; Firstrade's dividend row is there, its
    # purchase is not. The estimate is all IB's and the row is on its own: 300 and (5.00 - 1.50) at 31.
    _holding(db_session, broker="IB")
    _estimate(db_session)
    _paid(db_session, amount="5.00", tax="1.50")
    _stored_as_replayed(db_session, *DAYS)
    assert [total for total, _other in _rows(db_session).values()] == [D("0"), D("300"), D("408.5"), D("408.5")]
    assert _summary(db_session).total_dividends == D("408.50")

    # The file brings nothing but Firstrade's purchase, dated before the ex-date.
    body = import_file(client, csv(buy(day="2026/2/20", quantity="10"))).json()

    # Half of the estimate is Firstrade's now and its row is the match of it; IB's half is still waited for.
    assert (body["created"], body["import_check"]["snapshot_dividends_from"]) == (1, EX.isoformat())
    assert _summary(db_session).total_dividends == D("258.50")
    stored = [total for total, _other in _rows(db_session).values()]
    assert stored == [D("0"), D("150"), D("258.5"), D("258.5")] == _replay_figures(db_session, *DAYS)


def test_a_missing_purchase_before_the_ex_date_no_longer_makes_the_money_count_twice(client, db_session):
    # Nobody is known to hold the symbol before the ex-date; the estimate is 10.00 and Firstrade paid 10.00 less
    # 3.00. Counted once before the purchase is imported, and once after.
    for n in range(90):
        db_session.merge(FXRate(currency="USD", date=date(2026, 1, 1) + timedelta(days=n), rate_to_twd=D("30"), source="test"))
    _estimate(db_session)
    _paid(db_session, amount="10.00", fx="30")
    _stored_as_replayed(db_session, *DAYS)
    assert [total for total, _other in _rows(db_session).values()] == [D("0"), D("0"), D("210"), D("210")]
    assert _summary(db_session).total_dividends == D("210.00")

    body = import_file(client, csv(buy(day="2026/2/20", quantity="10"))).json()

    assert body["created"] == 1
    assert _summary(db_session).total_dividends == D("210.00")
    stored = [total for total, _other in _rows(db_session).values()]
    assert stored == [D("0"), D("0"), D("210"), D("210")] == _replay_figures(db_session, *DAYS)


def test_an_import_that_fails_after_the_stored_totals_moved_puts_them_back(client, db_session, monkeypatch):
    _holding(db_session)
    _estimate(db_session)
    _stored(db_session, *DAYS)
    before = _rows(db_session)
    shift = portfolio_snapshot_service.shift_dividends_of_existing_rows
    moved = []

    def shift_then_fail(db, flows_before, flows_after):
        moved.append(shift(db, flows_before, flows_after))
        db.flush()
        seen = [row.total_dividends for row in db.query(PortfolioSnapshot).order_by(PortfolioSnapshot.date)]
        moved.append(seen)
        raise RuntimeError("x")

    monkeypatch.setattr(portfolio_snapshot_service, "shift_dividends_of_existing_rows", shift_then_fail)
    with pytest.raises(RuntimeError):
        import_file(client, csv(dividend()))

    # The totals had moved inside the transaction, and none of it is left.
    assert moved[0] == EX and moved[1] != [total for total, _other in before.values()]
    assert _rows(db_session) == before
    assert db_session.query(models.BrokerCashFlow).count() == 0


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


@pytest.mark.parametrize("sort", ["ex_dividend_date:desc", "ex_dividend_date:asc", "amount:desc", "source:asc"])
def test_a_page_of_the_list_holds_the_same_rows_whichever_of_two_like_dated_rows_was_stored_first(client, db_session, sort):
    # Two symbols with one ex-date, twice: stored in one order on the first day and in the other on the second.
    first_day, second_day = date(2026, 3, 2), date(2026, 4, 2)
    for day, symbols in ((first_day, ("YYYT", "ZZZT")), (second_day, ("ZZZT", "YYYT"))):
        for symbol in symbols:
            _estimate(db_session, symbol=symbol, ex=day)

    for day in (first_day, second_day):
        whole = _listed(client, sort=sort, date_from=day.isoformat(), date_to=day.isoformat())["items"]
        assert [item["symbol"] for item in whole] == ["YYYT", "ZZZT"]  # by symbol, not by which id is higher
        pages = [
            _listed(client, sort=sort, date_from=day.isoformat(), date_to=day.isoformat(), limit=1, offset=offset)
            for offset in (0, 1)
        ]
        assert [page["items"][0]["symbol"] for page in pages] == ["YYYT", "ZZZT"]


def test_a_dividend_written_or_changed_answers_without_match_lines(client, db_session):
    response = client.post(f"{BASE}/dividends", json={
        "symbol": "ZZZT", "market": "US", "amount": "5.00", "currency": "USD", "fx_rate_to_twd": "30",
        "ex_dividend_date": "2026-03-02T00:00:00Z",
    })

    assert response.status_code == 200, response.text
    assert response.json()["match_lines"] == []


# ---------- every reader, every day ----------


def _write_history(db, history):
    """An invented history (``tests.dividend_histories``) as stored rows, with a price and a rate for every day."""
    for trade in history.trades:
        db.add(models.Transaction(
            symbol=trade.symbol, market=trade.market, name="Invented Test Corp",
            type=models.TransactionType.BUY if trade.quantity > 0 else models.TransactionType.SELL,
            position_side=models.PositionSide.LONG, quantity=abs(trade.quantity), price=D("11.00"), currency="USD",
            fx_rate_to_twd=D("30"), fee=D("0"), tax=D("0"), trade_date=_utc(trade.day), broker=trade.broker,
        ))
    for estimate in history.estimates:
        db.add(models.Dividend(
            symbol=estimate.symbol, market=estimate.market, amount=estimate.amount, currency=estimate.currency,
            fx_rate_to_twd=estimate.fx_rate_to_twd, ex_dividend_date=_utc(estimate.ex_date),
            received_date=_utc(estimate.ex_date), fee=D("0"), tax=D("0"), source="yfinance",
        ))
    for row in history.rows:
        db.add(models.BrokerCashFlow(
            broker=row.broker, date=row.day, type=row.type, amount=row.amount, currency=row.currency,
            fx_rate_to_twd=row.fx_rate_to_twd, note=row.note, symbol=row.symbol,
        ))
    first = min(trade.day for trade in history.trades) if history.trades else history.as_of
    for n in range((history.as_of - first).days + 2):
        day = first + timedelta(days=n)
        db.merge(FXRate(currency="USD", date=day, rate_to_twd=D("30"), source="test"))
        for symbol in {trade.symbol for trade in history.trades}:
            db.merge(PriceHistory(symbol=symbol, market="US", date=day, close=D("12.00"), currency="USD", source="test"))
    db.commit()


@pytest.mark.parametrize("seed", range(12))
def test_the_summary_the_daily_snapshot_and_the_replay_count_the_same_on_every_day(db_session, monkeypatch, seed):
    rng = random.Random(20260700 + seed)
    history = generate(rng, symbols=[spec for spec in SYMBOLS if spec[1] == "US"])
    while not (history.rows and history.trades):
        history = generate(rng, symbols=[spec for spec in SYMBOLS if spec[1] == "US"])
    _write_history(db_session, history)
    flows = portfolio_snapshot_service.dividend_flows(db_session)
    counted_to = networth_backfill_service.dividends_counted_to
    flow_days = sorted({day for day, _amount in flows})
    days = sorted({day + timedelta(days=step) for day in flow_days for step in (-1, 0)} | {history.as_of})

    for day in days:
        _on(monkeypatch, day)
        exact = sum((amount for flow_day, amount in flows if flow_day <= day), D("0"))
        # The summary shows the cents of what was counted up to its day; the daily snapshot stores the same
        # money at the column's scale.
        assert _summary(db_session).total_dividends == exact.quantize(D("0.01"), rounding=ROUND_HALF_UP), day
        assert portfolio_snapshot_service.write_today_snapshot(db_session, today=day).total_dividends == counted_to(flows, day), day

    db_session.query(PortfolioSnapshot).delete()
    db_session.commit()
    replayed = _replayed(db_session, first=days[0], last=days[-1])
    # A replay writes no row before the first trade; every row it does write is checked.
    assert replayed and max(replayed) >= flow_days[-1]
    for day, total in replayed.items():
        assert total == counted_to(flows, day), day
