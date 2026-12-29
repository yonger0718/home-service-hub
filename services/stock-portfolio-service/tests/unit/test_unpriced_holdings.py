"""Which holdings had no price to be valued at on a day: the notion the snapshot replay lists as ``unpriced`` and
``missing_fx``, asked for single days (#604). Every figure here is invented."""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import event

from app.models import portfolio as portfolio_models
from app.services import networth_backfill_service as nbs
from app.services import unpriced_holdings
from app.services.portfolio_service import _load_adjusted_transactions
from app.services.unpriced_holdings import NO_CLOSE_YET, NO_FX_RATE, UnpricedOnDay

from .test_networth_backfill_service import _seed_fx, _seed_price, _seed_tx

BUY, SELL = portfolio_models.TransactionType.BUY, portfolio_models.TransactionType.SELL
MON, TUE, WED, THU = date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4), date(2026, 3, 5)


def _trade(db, symbol, side, qty, d, market="TW", currency="TWD", fx="1", **kwargs):
    return _seed_tx(
        db, symbol=symbol, side=side, qty=qty, price="10", trade_date=d, market=market, currency=currency,
        fx_rate_to_twd=fx, **kwargs,
    )


def _us_price(db, symbol, d, close="12"):
    _seed_price(db, symbol=symbol, d=d, close=close, source="yfinance", market="US", currency="USD")


def _on(db, *days):
    return unpriced_holdings.unpriced_on(db, days, _load_adjusted_transactions(db))


def test_a_symbol_never_priced_is_listed_on_every_day_it_is_held(db_session):
    _trade(db_session, "2330", BUY, 10, MON)
    _trade(db_session, "033747", BUY, 1000, TUE)
    _seed_price(db_session, symbol="2330", d=MON, close="500")
    db_session.commit()

    assert _on(db_session, MON, TUE, WED) == {
        MON: [],
        TUE: [UnpricedOnDay("033747", "TW", NO_CLOSE_YET)],
        WED: [UnpricedOnDay("033747", "TW", NO_CLOSE_YET)],
    }


def test_a_first_close_after_the_purchase_ends_the_listing_on_its_day(db_session):
    _seed_fx(db_session, currency="USD", d=MON, rate="30")
    _trade(db_session, "QLD", BUY, 4, MON, market="US", currency="USD", fx="30")
    _us_price(db_session, "QLD", WED)
    db_session.commit()

    got = _on(db_session, MON, TUE, WED, THU)

    assert got[MON] == got[TUE] == [UnpricedOnDay("QLD", "US", NO_CLOSE_YET)]
    assert got[WED] == [] and got[THU] == []


def test_a_position_sold_before_the_day_is_not_listed(db_session):
    _trade(db_session, "033747", BUY, 1000, MON)
    _trade(db_session, "033747", SELL, 1000, TUE)
    db_session.commit()

    got = _on(db_session, MON, TUE, WED)

    assert got[MON] == [UnpricedOnDay("033747", "TW", NO_CLOSE_YET)]
    assert got[TUE] == [] and got[WED] == []


def test_a_foreign_holding_with_a_close_and_no_rate_is_listed_as_no_fx_rate(db_session):
    _trade(db_session, "UUUU", BUY, 5, MON, market="US", currency="USD", fx="30")
    _us_price(db_session, "UUUU", MON)
    _seed_fx(db_session, currency="USD", d=WED, rate="30")
    db_session.commit()

    got = _on(db_session, MON, TUE, WED)

    assert got[MON] == got[TUE] == [UnpricedOnDay("UUUU", "US", NO_FX_RATE)]
    assert got[WED] == []


def test_pence_prices_use_the_pound_rate(db_session):
    _trade(db_session, "VUKE", BUY, 5, MON, market="LSE", currency="GBp", fx="0.4")
    _seed_price(db_session, symbol="VUKE", d=MON, close="3000", source="yfinance", market="LSE", currency="GBp")
    _seed_fx(db_session, currency="GBP", d=TUE, rate="40")
    db_session.commit()

    got = _on(db_session, MON, TUE)

    assert got[MON] == [UnpricedOnDay("VUKE", "LSE", NO_FX_RATE)]
    assert got[TUE] == []


def test_everything_priced_gives_an_empty_list_for_each_day(db_session):
    _seed_fx(db_session, currency="USD", d=date(2026, 2, 20), rate="30")
    _trade(db_session, "2330", BUY, 10, MON)
    _trade(db_session, "UUUU", BUY, 5, MON, market="US", currency="USD", fx="30")
    _seed_price(db_session, symbol="2330", d=date(2026, 2, 20), close="500")  # an earlier close is a price
    _us_price(db_session, "UUUU", MON)
    db_session.commit()

    assert _on(db_session, MON, WED, date(2026, 3, 7)) == {MON: [], WED: [], date(2026, 3, 7): []}


def test_a_short_position_is_not_a_holding(db_session):
    _trade(db_session, "2317", SELL, 100, MON, position_side=portfolio_models.PositionSide.SHORT)
    db_session.commit()

    assert _on(db_session, MON, TUE) == {MON: [], TUE: []}


def test_a_day_before_the_first_trade_and_no_days_at_all(db_session):
    _trade(db_session, "033747", BUY, 1000, TUE)
    db_session.commit()

    assert _on(db_session, MON) == {MON: []}
    assert _on(db_session) == {}


def test_days_may_come_unsorted_and_repeated(db_session):
    _trade(db_session, "033747", BUY, 1000, TUE)
    db_session.commit()

    got = _on(db_session, WED, MON, WED, TUE)

    assert list(got) == [MON, TUE, WED]
    assert got[MON] == [] and got[TUE] == got[WED] == [UnpricedOnDay("033747", "TW", NO_CLOSE_YET)]


def _price_in(db, symbol, d, currency, market="US", close="12"):
    _seed_price(db, symbol=symbol, d=d, close=close, source="yfinance", market=market, currency=currency)


def _replay_listing(db, days) -> dict[date, set]:
    """What a replay of ``days`` lists as unpriced and as missing FX, per day."""
    result = nbs.replay_snapshots_range(db, days[0], days[-1], dry_run=True)
    listing: dict[date, set] = {d: set() for d in days}
    for runs, reason in ((result.unpriced, NO_CLOSE_YET), (result.missing_fx, NO_FX_RATE)):
        for run in runs:
            for d in days:
                if run.from_date <= d <= run.to_date:
                    listing[d].add((run.symbol, run.market, reason))
    return listing


def _guard_listing(db, days) -> dict[date, set]:
    got = nbs.unpriced_holdings_on(db, days)
    return {d: {(u.symbol, u.market, u.reason) for u in got[d]} for d in days}


def test_a_symbol_is_read_in_the_currency_of_its_latest_close_not_of_the_currency_that_started_last(db_session):
    """Closes in USD, then in GBP, then in USD again, and only the pound has a rate: on the third day the latest
    close is a dollar one, so the holding has no rate, whatever currency its rows had in between."""
    _trade(db_session, "UUUU", BUY, 5, MON, market="US", currency="USD", fx="30")
    _price_in(db_session, "UUUU", MON, "USD")
    _price_in(db_session, "UUUU", TUE, "GBP")
    _price_in(db_session, "UUUU", WED, "USD")
    _seed_fx(db_session, currency="GBP", d=MON, rate="40")
    db_session.commit()

    no_rate = [UnpricedOnDay("UUUU", "US", NO_FX_RATE)]
    assert _on(db_session, MON, TUE, WED, THU) == {MON: no_rate, TUE: [], WED: no_rate, THU: no_rate}


def test_the_listing_of_a_currency_switch_and_back_is_the_replays(db_session):
    _trade(db_session, "2330", BUY, 10, MON)
    _trade(db_session, "UUUU", BUY, 5, MON, market="US", currency="USD", fx="30")
    days = [MON, TUE, WED, THU]
    for d in days:
        _seed_price(db_session, symbol="2330", d=d, close="500")
    _price_in(db_session, "UUUU", MON, "USD")
    _price_in(db_session, "UUUU", TUE, "GBP")
    _price_in(db_session, "UUUU", WED, "USD")  # THU: no row, the dollar close is carried
    _seed_fx(db_session, currency="GBP", d=MON, rate="40")
    db_session.commit()

    from_replay = _replay_listing(db_session, days)

    assert from_replay[WED] == from_replay[THU] == {("UUUU", "US", NO_FX_RATE)} and from_replay[TUE] == set()
    assert _guard_listing(db_session, days) == from_replay


def test_a_currency_the_rate_lookup_does_not_know_never_has_a_rate(db_session):
    """``get_rate`` answers None for a currency outside its list (``fx_rates`` cannot hold a row for one), so the
    replay counts the holding 0; the listing says the same."""
    _trade(db_session, "2330", BUY, 10, MON)
    _trade(db_session, "SAP", BUY, 5, MON, market="US", currency="USD", fx="30")
    _seed_price(db_session, symbol="2330", d=MON, close="500")
    _price_in(db_session, "SAP", MON, "EUR")
    db_session.commit()

    assert _on(db_session, MON) == {MON: [UnpricedOnDay("SAP", "US", NO_FX_RATE)]}
    assert _guard_listing(db_session, [MON]) == _replay_listing(db_session, [MON])


def test_the_listing_is_the_replays_unpriced_and_missing_fx(db_session):
    """One notion: on every day the replay values holdings one by one, what it lists is what this lists."""
    _trade(db_session, "2330", BUY, 10, MON)
    _trade(db_session, "033747", BUY, 1000, MON)
    _trade(db_session, "QLD", BUY, 4, MON, market="US", currency="USD", fx="30")
    _trade(db_session, "UUUU", BUY, 5, MON, market="US", currency="USD", fx="30")
    _trade(db_session, "033747", SELL, 1000, THU)
    days = [MON, TUE, WED, THU]
    for d in days:
        _seed_price(db_session, symbol="2330", d=d, close="500")
        _us_price(db_session, "UUUU", d)
    _us_price(db_session, "QLD", WED)
    _seed_fx(db_session, currency="USD", d=TUE, rate="30")
    db_session.commit()

    from_replay = _replay_listing(db_session, days)

    assert any(from_replay.values())
    assert _guard_listing(db_session, days) == from_replay
    assert from_replay[MON] == {
        ("033747", "TW", NO_CLOSE_YET), ("QLD", "US", NO_CLOSE_YET), ("UUUU", "US", NO_FX_RATE),
    }
    assert from_replay[THU] == set()


def test_the_number_of_queries_does_not_grow_with_the_number_of_days(db_session):
    _trade(db_session, "033747", BUY, 1000, MON)
    _trade(db_session, "2330", BUY, 10, MON)
    _seed_price(db_session, symbol="2330", d=MON, close="500")
    db_session.commit()
    transactions = _load_adjusted_transactions(db_session)
    statements: list[str] = []
    engine = db_session.get_bind()

    def count(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        unpriced_holdings.unpriced_on(db_session, [MON], transactions)
        for_one_day = len(statements)
        statements.clear()
        unpriced_holdings.unpriced_on(db_session, [MON + timedelta(days=n) for n in range(400)], transactions)
        for_many_days = len(statements)
    finally:
        event.remove(engine, "before_cursor_execute", count)

    assert for_one_day == for_many_days == 2
    assert "IN (" in statements[0] and "price_history" in statements[0]  # only the held symbols' rows are read


def test_nothing_held_asks_the_database_nothing(db_session):
    _seed_price(db_session, symbol="2330", d=MON, close="500")
    db_session.commit()
    statements: list[str] = []
    engine = db_session.get_bind()

    def count(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        assert unpriced_holdings.unpriced_on(db_session, [MON, TUE], []) == {MON: [], TUE: []}
    finally:
        event.remove(engine, "before_cursor_execute", count)

    assert statements == []


def test_many_symbols_are_asked_for_in_batches(db_session, monkeypatch):
    monkeypatch.setattr(unpriced_holdings, "_SYMBOLS_PER_QUERY", 2)
    for n in range(5):
        _trade(db_session, f"T{n}", BUY, 10, MON)
        if n != 3:
            _seed_price(db_session, symbol=f"T{n}", d=MON, close="10")
    db_session.commit()

    assert _on(db_session, MON) == {MON: [UnpricedOnDay("T3", "TW", NO_CLOSE_YET)]}
