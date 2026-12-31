"""Snapshot replay: a held symbol with no close on the day is valued at its last known close, and the result says
which symbols on which days were valued that way (#604). Every figure here is invented."""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal

from app.models import portfolio as portfolio_models
from app.models.portfolio_snapshot import PortfolioSnapshot
from app.services import networth_backfill_service as nbs
from app.services import post_import_orchestrator

from .test_networth_backfill_service import _seed_fx, _seed_price, _seed_tx

BUY = portfolio_models.TransactionType.BUY


def _buy(db, symbol: str, qty: int, price: str, d: date, market: str = "TW", currency: str = "TWD", fx: str = "1"):
    return _seed_tx(
        db, symbol=symbol, side=BUY, qty=qty, price=price, trade_date=d, market=market, currency=currency,
        fx_rate_to_twd=fx,
    )


def _us_price(db, symbol: str, d: date, close: str):
    _seed_price(db, symbol=symbol, d=d, close=close, source="yfinance", market="US", currency="USD")


def _lse_price(db, symbol: str, d: date, close: str):
    _seed_price(db, symbol=symbol, d=d, close=close, source="yfinance", market="LSE", currency="USD")


def _snaps(db) -> dict[date, PortfolioSnapshot]:
    return {row.date: row for row in db.query(PortfolioSnapshot).all()}


def _weekdays(start: date, end: date) -> list[date]:
    out, cur = [], start
    while cur <= end:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


MON, TUE, WED = date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4)


def test_symbol_without_a_close_while_its_market_has_one_is_valued_at_its_last_close(db_session):
    """The London case: one symbol of the market has a row that day, the two held ones do not."""
    _seed_fx(db_session, currency="USD", d=MON, rate="30")
    _buy(db_session, "2330", 10, "500", MON)
    _buy(db_session, "AVGS", 40, "20", MON, market="LSE", currency="USD", fx="30")
    _buy(db_session, "VALU", 50, "10", MON, market="LSE", currency="USD", fx="30")
    for d in (MON, TUE):
        _seed_price(db_session, symbol="2330", d=d, close="510")
    _lse_price(db_session, "AVGS", MON, "21")
    _lse_price(db_session, "VALU", MON, "11")
    _lse_price(db_session, "IB01", TUE, "100")  # not held: the only London row of the day
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, MON, TUE)

    snaps = _snaps(db_session)
    # 2330 (TW): 5100 less sell costs 7 = 5093; LSE holdings stay gross.
    expected = Decimal("5093") + Decimal(40 * 21 * 30) + Decimal(50 * 11 * 30)
    assert snaps[MON].total_market_value == expected
    assert snaps[TUE].total_market_value == expected
    assert [nbs.serialize_carried_price(c) for c in result.carried_prices] == [
        {
            "symbol": "AVGS", "market": "LSE", "close_date": "2026-03-02", "from": "2026-03-03", "to": "2026-03-03",
            "days": 1, "reason": "no_close", "max_age_days": 1, "price_stale": False,
        },
        {
            "symbol": "VALU", "market": "LSE", "close_date": "2026-03-02", "from": "2026-03-03", "to": "2026-03-03",
            "days": 1, "reason": "no_close", "max_age_days": 1, "price_stale": False,
        },
    ]
    assert result.unpriced == [] and result.missing_fx == [] and result.market_closed_carries == 0


def test_a_close_carried_for_more_than_seven_days_is_marked_stale_and_still_counted(db_session):
    start, end = date(2026, 3, 2), date(2026, 3, 13)
    days = _weekdays(start, end)
    _buy(db_session, "2330", 10, "500", start)
    _buy(db_session, "0050", 20, "100", start)
    for d in days:
        _seed_price(db_session, symbol="2330", d=d, close="510")
    _seed_price(db_session, symbol="0050", d=start, close="110")
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, start, end)

    snaps = _snaps(db_session)
    # 2330: 5100 - 7 = 5093; 0050: 2200 - 3 = 2197
    for d in days:
        assert snaps[d].total_market_value == Decimal("5093") + Decimal("2197"), d
    assert [nbs.serialize_carried_price(c) for c in result.carried_prices] == [
        {
            "symbol": "0050", "market": "TW", "close_date": "2026-03-02", "from": "2026-03-03", "to": "2026-03-13",
            "days": 9, "reason": "no_close", "max_age_days": 11, "price_stale": True,
        }
    ]


def test_exactly_seven_days_is_not_stale(db_session):
    start, end = date(2026, 3, 2), date(2026, 3, 9)
    _buy(db_session, "2330", 10, "500", start)
    _buy(db_session, "0050", 20, "100", start)
    for d in _weekdays(start, end):
        _seed_price(db_session, symbol="2330", d=d, close="510")
    _seed_price(db_session, symbol="0050", d=start, close="110")
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, start, end)

    (run,) = result.carried_prices
    assert (run.max_age_days, run.price_stale) == (7, False)
    assert nbs.PRICE_STALE_AFTER_DAYS == 7


def test_foreign_market_holiday_within_seven_days_is_counted_but_not_listed(db_session):
    _seed_fx(db_session, currency="USD", d=MON, rate="30")
    _buy(db_session, "2330", 10, "500", MON)
    _buy(db_session, "UUUU", 5, "10", MON, market="US", currency="USD", fx="30")
    _buy(db_session, "LEU", 2, "50", MON, market="US", currency="USD", fx="30")
    for d in (MON, TUE, WED):
        _seed_price(db_session, symbol="2330", d=d, close="510")
    for d in (MON, WED):  # TUE: no US row at all
        _us_price(db_session, "UUUU", d, "12")
        _us_price(db_session, "LEU", d, "60")
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, MON, WED)

    assert _snaps(db_session)[TUE].total_market_value == Decimal("5093") + Decimal(5 * 12 * 30) + Decimal(2 * 60 * 30)
    assert result.carried_prices == []
    assert result.market_closed_carries == 2  # two symbols, one day each


def test_a_closed_market_carry_older_than_seven_days_is_listed_as_stale(db_session):
    start, end = date(2026, 3, 2), date(2026, 3, 11)
    _seed_fx(db_session, currency="USD", d=start, rate="30")
    _buy(db_session, "2330", 10, "500", start)
    _buy(db_session, "UUUU", 5, "10", start, market="US", currency="USD", fx="30")
    for d in _weekdays(start, end):
        _seed_price(db_session, symbol="2330", d=d, close="510")
    _us_price(db_session, "UUUU", start, "12")
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, start, end)

    (run,) = result.carried_prices
    assert (run.symbol, run.reason, run.price_stale, run.max_age_days, run.days) == ("UUUU", "market_closed", True, 9, 7)
    assert result.market_closed_carries == 0
    assert _snaps(db_session)[end].total_market_value == Decimal("5093") + Decimal(5 * 12 * 30)


def test_a_symbol_never_priced_still_counts_zero_and_is_listed(db_session, caplog, rendered_log_lines):
    _buy(db_session, "2330", 10, "500", MON)
    _buy(db_session, "033747", 1000, "2", MON)
    for d in (MON, TUE):
        _seed_price(db_session, symbol="2330", d=d, close="520")
    db_session.commit()

    with caplog.at_level("WARNING"):
        result = nbs.replay_snapshots_range(db_session, MON, TUE)

    snaps = _snaps(db_session)
    for d in (MON, TUE):
        assert snaps[d].total_market_value == Decimal("5193")
        assert snaps[d].total_cost == Decimal("7000")
    assert [nbs.serialize_unpriced(u) for u in result.unpriced] == [
        {"symbol": "033747", "market": "TW", "from": "2026-03-02", "to": "2026-03-03", "days": 2}
    ]
    assert result.carried_prices == []
    assert sum(r.message == "networth_backfill.replay.missing_price" for r in caplog.records) == 2
    # The per-day warning renders no symbol; the run's own line does.
    (line,) = rendered_log_lines("networth_backfill.replay.unpriced")
    assert line["level"] == "warning"
    assert {k: line[k] for k in ("symbol", "market", "from", "to", "days")} == {
        "symbol": "033747", "market": "TW", "from": "2026-03-02", "to": "2026-03-03", "days": 2,
    }


def test_a_symbol_bought_before_its_first_close_is_unpriced_until_that_close(db_session):
    _seed_fx(db_session, currency="USD", d=MON, rate="30")
    _buy(db_session, "2330", 10, "500", MON)
    _buy(db_session, "QLD", 4, "25", MON, market="US", currency="USD", fx="30")
    for d in (MON, TUE, WED):
        _seed_price(db_session, symbol="2330", d=d, close="510")
        _us_price(db_session, "SGOV", d, "100")  # the US market has rows every day
    _us_price(db_session, "QLD", WED, "26")
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, MON, WED)

    snaps = _snaps(db_session)
    assert snaps[MON].total_market_value == Decimal("5093")
    assert snaps[TUE].total_market_value == Decimal("5093")
    assert snaps[WED].total_market_value == Decimal("5093") + Decimal(4 * 26 * 30)
    assert [nbs.serialize_unpriced(u) for u in result.unpriced] == [
        {"symbol": "QLD", "market": "US", "from": "2026-03-02", "to": "2026-03-03", "days": 2}
    ]
    assert result.carried_prices == []


def test_every_held_symbol_unpriced_is_still_a_data_gap_day(db_session):
    """The other half, every held symbol missing its row but having an earlier close, now gets a real row:
    ``test_replay_values_a_day_without_the_held_symbols_row_at_its_last_close`` in the service's test file."""
    _buy(db_session, "033747", 1000, "2", MON)
    _seed_price(db_session, symbol="0050", d=MON, close="170")
    db_session.add(
        PortfolioSnapshot(
            date=MON, total_market_value=Decimal("0"), total_cost=Decimal("2000"),
            total_unrealized_pnl=Decimal("-2000"), total_dividends=Decimal("0"), total_realized_pnl=Decimal("0"),
            portfolio_xirr=None,
        )
    )
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, MON, MON)

    assert db_session.get(PortfolioSnapshot, MON) is None
    assert result.stale_rows_deleted == 1
    assert [(u.symbol, u.days) for u in result.unpriced] == [("033747", 1)]


def test_a_close_stored_before_the_purchase_is_the_last_known_close(db_session):
    """The close is looked up by date, not remembered from the days the symbol was already held."""
    _seed_fx(db_session, currency="USD", d=MON, rate="30")
    _buy(db_session, "2330", 10, "500", MON)
    _buy(db_session, "UUUU", 5, "10", TUE, market="US", currency="USD", fx="30")
    for d in (MON, TUE):
        _seed_price(db_session, symbol="2330", d=d, close="510")
    _us_price(db_session, "UUUU", MON, "12")  # in range, the day before the purchase
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, MON, TUE)

    assert _snaps(db_session)[TUE].total_market_value == Decimal("5093") + Decimal(5 * 12 * 30)
    assert result.market_closed_carries == 1


def test_a_close_from_before_the_range_is_carried_with_its_date(db_session):
    before = date(2026, 2, 20)
    _buy(db_session, "2330", 10, "500", before)
    _buy(db_session, "0050", 20, "100", before)
    _seed_price(db_session, symbol="0050", d=before, close="110")
    _seed_price(db_session, symbol="2330", d=MON, close="510")
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, MON, MON)

    assert _snaps(db_session)[MON].total_market_value == Decimal("5093") + Decimal("2197")
    (run,) = result.carried_prices
    assert (run.close_date, run.max_age_days, run.price_stale) == (before, 10, True)


def test_a_new_close_ends_the_run_and_a_later_gap_starts_another(db_session):
    start = date(2026, 3, 2)
    days = _weekdays(start, date(2026, 3, 6))
    _buy(db_session, "2330", 10, "500", start)
    _buy(db_session, "0050", 20, "100", start)
    for d in days:
        _seed_price(db_session, symbol="2330", d=d, close="510")
    _seed_price(db_session, symbol="0050", d=days[0], close="110")
    _seed_price(db_session, symbol="0050", d=days[2], close="120")
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, days[0], days[-1])

    assert [(c.close_date, c.from_date, c.to_date, c.days) for c in result.carried_prices] == [
        (days[0], days[1], days[1], 1),
        (days[2], days[3], days[4], 2),
    ]
    snaps = _snaps(db_session)
    assert snaps[days[1]].total_market_value == Decimal("5093") + Decimal("2197")
    assert snaps[days[4]].total_market_value == Decimal("5093") + Decimal("2397")


def test_a_holding_with_no_fx_rate_counts_zero_and_is_listed(db_session, caplog, rendered_log_lines):
    _buy(db_session, "2330", 10, "500", MON)
    _buy(db_session, "UUUU", 5, "10", MON, market="US", currency="USD", fx="30")
    for d in (MON, TUE):
        _seed_price(db_session, symbol="2330", d=d, close="510")
        _us_price(db_session, "UUUU", d, "12")
    _seed_fx(db_session, currency="USD", d=TUE, rate="30")  # no rate on or before MON
    db_session.commit()

    with caplog.at_level("WARNING"):
        result = nbs.replay_snapshots_range(db_session, MON, TUE)

    snaps = _snaps(db_session)
    assert snaps[MON].total_market_value == Decimal("5093")
    assert snaps[TUE].total_market_value == Decimal("5093") + Decimal(5 * 12 * 30)
    assert [nbs.serialize_missing_fx(m) for m in result.missing_fx] == [
        {"symbol": "UUUU", "market": "US", "currency": "USD", "from": "2026-03-02", "to": "2026-03-02", "days": 1}
    ]
    assert any(r.message == "networth_backfill.replay.missing_fx_rate" for r in caplog.records)
    (line,) = rendered_log_lines("networth_backfill.replay.missing_fx")
    assert line["level"] == "warning"
    assert {k: line[k] for k in ("symbol", "market", "currency", "from", "to", "days")} == {
        "symbol": "UUUU", "market": "US", "currency": "USD", "from": "2026-03-02", "to": "2026-03-02", "days": 1,
    }


def test_an_fx_rate_of_an_earlier_day_is_used_without_a_note(db_session):
    """``fx_rate_service.get_rate`` already answers with the latest rate on or before the day."""
    _seed_fx(db_session, currency="USD", d=date(2026, 2, 20), rate="30")
    _buy(db_session, "UUUU", 5, "10", MON, market="US", currency="USD", fx="30")
    _us_price(db_session, "UUUU", MON, "12")
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, MON, MON)

    assert _snaps(db_session)[MON].total_market_value == Decimal(5 * 12 * 30)
    assert result.missing_fx == []


def test_dry_run_fills_the_lists_and_writes_nothing(db_session, capsys):
    _buy(db_session, "2330", 10, "500", MON)
    _buy(db_session, "0050", 20, "100", MON)
    _buy(db_session, "033747", 1000, "2", MON)
    for d in (MON, TUE):
        _seed_price(db_session, symbol="2330", d=d, close="510")
    _seed_price(db_session, symbol="0050", d=MON, close="110")
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, MON, TUE, dry_run=True)

    capsys.readouterr()
    assert db_session.query(PortfolioSnapshot).count() == 0
    assert [(c.symbol, c.from_date) for c in result.carried_prices] == [("0050", TUE)]
    assert [(u.symbol, u.days) for u in result.unpriced] == [("033747", 2)]


def test_carried_runs_are_logged_once_each_and_stale_ones_as_warnings(db_session, rendered_log_lines):
    start, end = date(2026, 3, 2), date(2026, 3, 13)
    _buy(db_session, "2330", 10, "500", start)
    _buy(db_session, "0050", 20, "100", start)
    _buy(db_session, "2317", 5, "100", start)
    for d in _weekdays(start, end):
        _seed_price(db_session, symbol="2330", d=d, close="510")
        if d != date(2026, 3, 4):
            _seed_price(db_session, symbol="2317", d=d, close="105")
    _seed_price(db_session, symbol="0050", d=start, close="110")
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, start, end)

    logged = rendered_log_lines("networth_backfill.replay.carried_price")
    assert sorted((line["symbol"], line["level"], line["price_stale"]) for line in logged) == [
        ("0050", "warning", True),
        ("2317", "info", False),
    ]
    # Each line is the listed entry, whole.
    fields = ("symbol", "market", "close_date", "from", "to", "days", "reason", "max_age_days", "price_stale")
    assert sorted(({k: line[k] for k in fields} for line in logged), key=lambda entry: entry["symbol"]) == sorted(
        (nbs.serialize_carried_price(c) for c in result.carried_prices), key=lambda entry: entry["symbol"]
    )


def test_a_re_purchase_long_after_the_last_pence_close_is_valued_in_pounds_and_marked_stale(db_session):
    """Bought, sold the next day, flat for six weeks, bought again with no close since the first day. The carried
    close is in pence, so it is divided by 100 before the pound's rate, and its age runs from the close's date,
    not from the re-purchase."""
    first, back = MON, date(2026, 4, 13)
    end = date(2026, 4, 14)
    _seed_fx(db_session, currency="GBP", d=first, rate="40")
    _buy(db_session, "2330", 10, "500", first)
    _buy(db_session, "VUKE", 20, "2", first, market="LSE", currency="GBP", fx="40")
    _seed_tx(
        db_session, symbol="VUKE", side=portfolio_models.TransactionType.SELL, qty=20, price="2", trade_date=TUE,
        market="LSE", currency="GBP", fx_rate_to_twd="40",
    )
    _buy(db_session, "VUKE", 20, "2", back, market="LSE", currency="GBP", fx="40")
    for d in _weekdays(first, end):
        _seed_price(db_session, symbol="2330", d=d, close="510")
    _seed_price(db_session, symbol="VUKE", d=first, close="250", source="yfinance", market="LSE", currency="GBp")
    # London trades on the day of the re-purchase; the held symbol has no row.
    _seed_price(db_session, symbol="IB01", d=back, close="100", source="yfinance", market="LSE", currency="USD")
    db_session.commit()

    result = nbs.replay_snapshots_range(db_session, first, end)

    snaps = _snaps(db_session)
    in_pounds = Decimal(20) * Decimal("250") / Decimal(100) * Decimal(40)  # 20 shares x 2.50 GBP x 40
    assert snaps[first].total_market_value == Decimal("5093") + in_pounds
    assert snaps[date(2026, 3, 4)].total_market_value == Decimal("5093")  # flat: nothing carried, nothing listed
    assert snaps[back].total_market_value == Decimal("5093") + in_pounds
    assert snaps[end].total_market_value == Decimal("5093") + in_pounds
    assert [nbs.serialize_carried_price(c) for c in result.carried_prices] == [
        {
            "symbol": "VUKE", "market": "LSE", "close_date": "2026-03-02", "from": "2026-04-13", "to": "2026-04-13",
            "days": 1, "reason": "no_close", "max_age_days": 42, "price_stale": True,
        },
        {
            "symbol": "VUKE", "market": "LSE", "close_date": "2026-03-02", "from": "2026-04-14", "to": "2026-04-14",
            "days": 1, "reason": "market_closed", "max_age_days": 43, "price_stale": True,
        },
    ]
    assert result.unpriced == [] and result.missing_fx == [] and result.market_closed_carries == 0


def test_the_listed_runs_are_capped_and_the_totals_say_how_many_there_were(db_session, rendered_log_lines):
    """The worst case for the size of the answer: many symbols whose close is missing every other day, a run per
    symbol and gap."""
    start, end = date(2026, 1, 5), date(2026, 4, 24)
    days = _weekdays(start, end)
    symbols = [f"T{n:02d}" for n in range(30)]
    _buy(db_session, "2330", 10, "500", start)
    for symbol in symbols:
        _buy(db_session, symbol, 10, "10", start)
    for i, d in enumerate(days):
        _seed_price(db_session, symbol="2330", d=d, close="510")
        if i % 2 == 0:
            for symbol in symbols:
                _seed_price(db_session, symbol=symbol, d=d, close="11")
    db_session.commit()
    assert len(days) == 80

    result = nbs.replay_snapshots_range(db_session, start, end, dry_run=True)
    notes = nbs.valuation_notes(result)

    assert nbs.VALUATION_NOTES_LIMIT == 1000
    assert len(result.carried_prices) == 1000 and len(notes["carried_prices"]) == 1000
    assert notes["valuation_notes_total"] == {"carried_prices": 40 * 30, "unpriced": 0, "missing_fx": 0}
    assert notes["valuation_notes_truncated"] == ["carried_prices"]
    # Earliest first: the runs kept are the first 1000 in date order, the ones cut are the latest.
    kept_from = [run["from"] for run in notes["carried_prices"]]
    assert kept_from == sorted(kept_from) and kept_from[0] == days[1].isoformat()
    assert kept_from[-1] < days[-1].isoformat()
    assert len(json.dumps(notes)) < 200_000
    # The log is bounded the same way: a line per kept run and one line for the rest.
    assert len(rendered_log_lines("networth_backfill.replay.carried_price")) == 1000
    (summary,) = rendered_log_lines("networth_backfill.replay.notes_truncated")
    assert summary["level"] == "warning" and summary["limit"] == 1000
    assert summary["totals"] == {"carried_prices": 1200, "unpriced": 0, "missing_fx": 0}
    assert summary["truncated"] == ["carried_prices"]


def test_each_list_has_its_own_cap(db_session, monkeypatch, rendered_log_lines):
    monkeypatch.setattr(nbs, "VALUATION_NOTES_LIMIT", 2)
    _buy(db_session, "2330", 10, "500", MON)
    for symbol in ("030001", "030002", "030003"):
        _buy(db_session, symbol, 1000, "2", MON)
    for symbol in ("UUUU", "LEU", "QLD"):
        _buy(db_session, symbol, 5, "10", MON, market="US", currency="USD", fx="30")
        _us_price(db_session, symbol, MON, "12")
    _seed_price(db_session, symbol="2330", d=MON, close="510")
    db_session.commit()

    result = nbs.run_backfill(db_session, MON, MON, phase="snapshots")
    notes = nbs.valuation_notes(result)

    assert [run["symbol"] for run in notes["unpriced"]] == ["030001", "030002"]
    assert [run["symbol"] for run in notes["missing_fx"]] == ["LEU", "QLD"]
    assert notes["valuation_notes_total"] == {"carried_prices": 0, "unpriced": 3, "missing_fx": 3}
    assert notes["valuation_notes_truncated"] == ["unpriced", "missing_fx"]
    assert len(rendered_log_lines("networth_backfill.replay.unpriced")) == 2
    assert len(rendered_log_lines("networth_backfill.replay.missing_fx")) == 2
    (summary,) = rendered_log_lines("networth_backfill.replay.notes_truncated")
    assert summary["totals"] == {"carried_prices": 0, "unpriced": 3, "missing_fx": 3}
    assert summary["truncated"] == ["unpriced", "missing_fx"] and summary["limit"] == 2


def test_nothing_cut_says_so_and_logs_no_summary(db_session, rendered_log_lines):
    _buy(db_session, "2330", 10, "500", MON)
    _buy(db_session, "033747", 1000, "2", MON)
    _seed_price(db_session, symbol="2330", d=MON, close="510")
    db_session.commit()

    notes = nbs.valuation_notes(nbs.replay_snapshots_range(db_session, MON, MON))

    assert notes["valuation_notes_total"] == {"carried_prices": 0, "unpriced": 1, "missing_fx": 0}
    assert notes["valuation_notes_truncated"] == []
    assert rendered_log_lines("networth_backfill.replay.notes_truncated") == []


def test_a_result_longer_than_the_cap_is_cut_where_it_is_turned_into_json(monkeypatch):
    """The cap holds for any result handed over, not only for one a replay already cut."""
    monkeypatch.setattr(nbs, "VALUATION_NOTES_LIMIT", 2)
    runs = [
        nbs.UnpricedHolding(symbol=f"03000{n}", market="TW", from_date=MON, to_date=MON, days=1) for n in range(1, 4)
    ]

    notes = nbs.valuation_notes(nbs.NetworthBackfillResult(unpriced=runs, notes_dropped={"unpriced": 5}))

    assert [run["symbol"] for run in notes["unpriced"]] == ["030001", "030002"]
    assert notes["valuation_notes_total"] == {"carried_prices": 0, "unpriced": 8, "missing_fx": 0}
    assert notes["valuation_notes_truncated"] == ["unpriced"]


def test_run_backfill_passes_the_lists_on(db_session, monkeypatch):
    carried = nbs.CarriedPrice(
        symbol="0050", market="TW", close_date=MON, from_date=TUE, to_date=TUE, days=1, reason="no_close",
        max_age_days=1, price_stale=False,
    )
    unpriced = nbs.UnpricedHolding(symbol="033747", market="TW", from_date=MON, to_date=TUE, days=2)
    missing = nbs.MissingFxRate(symbol="UUUU", market="US", currency="USD", from_date=MON, to_date=MON, days=1)
    monkeypatch.setattr(
        nbs,
        "replay_snapshots_range",
        lambda *_a, **_k: nbs.SnapshotReplayResult(
            carried_prices=[carried], unpriced=[unpriced], missing_fx=[missing], market_closed_carries=4
        ),
    )

    result = nbs.run_backfill(db_session, MON, TUE, phase="snapshots")

    assert result.carried_prices == [carried] and result.unpriced == [unpriced] and result.missing_fx == [missing]
    assert result.market_closed_carries == 4
    assert nbs.valuation_notes(result) == {
        "carried_prices": [nbs.serialize_carried_price(carried)],
        "market_closed_carries": 4,
        "unpriced": [nbs.serialize_unpriced(unpriced)],
        "missing_fx": [nbs.serialize_missing_fx(missing)],
        "valuation_notes_total": {"carried_prices": 1, "unpriced": 1, "missing_fx": 1},
        "valuation_notes_truncated": [],
    }


def test_prices_only_phase_answers_with_empty_lists(db_session, monkeypatch):
    monkeypatch.setattr(nbs, "backfill_prices_range", lambda *_a, **_k: nbs.PriceBackfillResult())

    result = nbs.run_backfill(db_session, MON, TUE, phase="prices")

    assert nbs.valuation_notes(result) == {
        "carried_prices": [], "market_closed_carries": 0, "unpriced": [], "missing_fx": [],
        "valuation_notes_total": {"carried_prices": 0, "unpriced": 0, "missing_fx": 0},
        "valuation_notes_truncated": [],
    }


def test_backfill_endpoint_answers_with_the_lists(client, db_session):
    _buy(db_session, "2330", 10, "500", MON)
    _buy(db_session, "0050", 20, "100", MON)
    _buy(db_session, "033747", 1000, "2", MON)
    for d in (MON, TUE):
        _seed_price(db_session, symbol="2330", d=d, close="510")
    _seed_price(db_session, symbol="0050", d=MON, close="110")
    db_session.commit()

    res = client.post(
        "/api/portfolio/history/backfill-networth",
        json={"from": MON.isoformat(), "to": TUE.isoformat(), "phase": "snapshots"},
    )

    assert res.status_code == 200
    body = res.json()
    assert body["snapshots_written"] == 2
    assert body["carried_prices"] == [
        {
            "symbol": "0050", "market": "TW", "close_date": "2026-03-02", "from": "2026-03-03", "to": "2026-03-03",
            "days": 1, "reason": "no_close", "max_age_days": 1, "price_stale": False,
        }
    ]
    assert body["unpriced"] == [
        {"symbol": "033747", "market": "TW", "from": "2026-03-02", "to": "2026-03-03", "days": 2}
    ]
    assert body["missing_fx"] == [] and body["market_closed_carries"] == 0
    assert body["valuation_notes_total"] == {"carried_prices": 1, "unpriced": 1, "missing_fx": 0}
    assert body["valuation_notes_truncated"] == []


def test_post_import_step_detail_carries_the_lists(db_session, monkeypatch):
    from contextlib import contextmanager

    _buy(db_session, "2330", 10, "500", MON)
    _buy(db_session, "0050", 20, "100", MON)
    for d in (MON, TUE):
        _seed_price(db_session, symbol="2330", d=d, close="510")
    _seed_price(db_session, symbol="0050", d=MON, close="110")
    db_session.commit()
    monkeypatch.setattr(nbs, "backfill_prices_range", lambda *_a, **_k: nbs.PriceBackfillResult())

    @contextmanager
    def factory():
        yield db_session

    step = post_import_orchestrator._step_networth_backfill(factory, MON, TUE)

    assert step.status == "ok"
    assert [c["symbol"] for c in step.detail["carried_prices"]] == ["0050"]
    assert step.detail["unpriced"] == [] and step.detail["missing_fx"] == []
    assert step.detail["market_closed_carries"] == 0


def test_post_import_step_with_nothing_held_has_the_empty_lists(db_session):
    from contextlib import contextmanager

    @contextmanager
    def factory():
        yield db_session

    step = post_import_orchestrator._step_networth_backfill(factory, MON, TUE)

    assert step.detail["carried_prices"] == [] and step.detail["unpriced"] == [] and step.detail["missing_fx"] == []
    assert step.detail["market_closed_carries"] == 0
