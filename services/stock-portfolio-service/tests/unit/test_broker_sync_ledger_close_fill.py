"""Unit tests for the whole-ledger close fill (``fill-history-closes``).

Every symbol, quantity, price, close and date here is invented. The history source is always a fake: no test
asks the network. Prices are chosen so that a close and the trade of its day are a few percent apart at most,
unless the test is about the check that compares them.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pandas as pd
import pytest

from app.cli.broker_sync import main as cli_main
from app.models.corporate_action import CorporateAction
from app.models.portfolio import PositionSide, Transaction, TransactionType
from app.models.price_history import PriceHistory
from app.services.broker_sync import close_fill
from app.services.broker_sync.close_fill import (
    NO_CLOSE,
    NO_PRICE,
    OTHER_CURRENCY,
    VERDICT_FAILED,
    VERDICT_NOT_FOUND,
    VERDICT_NOTHING,
    VERDICT_OUT_OF_RANGE,
    VERDICT_SPLIT_DATE,
    VERDICT_UNVERIFIABLE,
    VERDICT_WRITE,
    fill_ledger_closes,
)
from app.services.quotes import yfinance_fetcher
from app.services.quotes.yfinance_fetcher import QuoteRow, SymbolHistory

BUY, SELL = TransactionType.BUY, TransactionType.SELL
# Tuesday 2025-09-16, noon in New York: that day's session is open, Monday the 15th is the last finished one.
NOW = datetime(2025, 9, 16, 16, 0, tzinfo=timezone.utc)
TODAY = date(2025, 9, 16)
LABOR_DAY = date(2025, 9, 1)
# The US market days from Thursday August 28th to the last finished session.
MARKET_DAYS = [date(2025, 8, 28), date(2025, 8, 29)] + [
    date(2025, 9, day) for day in (2, 3, 4, 5, 8, 9, 10, 11, 12, 15)
]


def _trade(db, symbol="ZZZT", *, day=date(2025, 8, 28), type_=BUY, quantity="10", price="15", market="US",
           currency="USD", broker="FIRSTRADE", side=PositionSide.LONG, adjustment_kind=None) -> Transaction:
    row = Transaction(
        broker=broker, symbol=symbol, market=market, type=type_, position_side=side,
        quantity=Decimal(quantity), price=Decimal(price), currency=currency, fx_rate_to_twd=Decimal("31.5"),
        fee=Decimal("0"), tax=Decimal("0"), adjustment_kind=adjustment_kind,
        trade_date=datetime(day.year, day.month, day.day, tzinfo=timezone.utc),
    )
    db.add(row)
    db.commit()
    return row


def _bar(symbol, day, close="15.25", *, market="US", currency="USD", volume=1000) -> QuoteRow:
    close = Decimal(close)
    return QuoteRow(
        symbol=symbol, market=market, date=day, open=close, high=close + 1, low=close - 1, close=close,
        volume=volume, currency=currency,
    )


def _weekdays(first=date(2025, 8, 20), last=TODAY) -> list[date]:
    days = [first + timedelta(days=offset) for offset in range((last - first).days + 1)]
    return [day for day in days if day.weekday() < 5]


class _Source:
    """A history source that answers one symbol at a time from a table and remembers what it was asked for."""

    def __init__(self, histories: dict | None = None, **closes):
        # ``closes``: SYMBOL="15.25" gives that symbol a flat series over every weekday, more than is wanted on
        # purpose (a holiday bar, the unfinished session, days before the first buy).
        self.histories = dict(histories or {})
        for symbol, close in closes.items():
            self.histories[(symbol, "US")] = SymbolHistory(
                rows=[_bar(symbol, day, close) for day in _weekdays()], splits=[]
            )
        self.calls: list[tuple[tuple[str, str], str]] = []

    def __call__(self, key, period):
        self.calls.append((key, period))
        answer = self.histories.get(key)
        if isinstance(answer, list):  # a script: one entry per call
            answer = answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _closes(db) -> dict[tuple[str, str, date], tuple]:
    db.expire_all()
    return {
        (row.symbol, row.market, row.date): (Decimal(str(row.close)), row.currency, row.source)
        for row in db.query(PriceHistory)
    }


def _days(db, symbol) -> list[date]:
    return sorted(day for (name, _market, day) in _closes(db) if name == symbol)


def _fill(db, source, **kwargs):
    kwargs.setdefault("now", NOW)
    kwargs.setdefault("sleep", lambda seconds: None)
    return fill_ledger_closes(db, fetch=source, **kwargs)


def _line(report, symbol):
    [line] = [line for line in report.symbols if line.symbol == symbol]
    return line


# ---- which symbols, which days ----


def test_every_foreign_symbol_ever_held_gets_its_held_market_days(db_session):
    _trade(db_session, "ZZZT")                                           # still held
    _trade(db_session, "QQQXZZ", day=date(2025, 8, 29), price="20")      # sold again on September 3rd
    _trade(db_session, "QQQXZZ", day=date(2025, 9, 3), type_=SELL, price="20.5")
    _trade(db_session, "2330", market="TW", currency="TWD", price="600")  # its market has a feed of its own
    source = _Source(ZZZT="15.25", QQQXZZ="20.25")

    report = _fill(db_session, source)

    # The holiday and the session still open get no row although the source has a bar for each.
    assert _days(db_session, "ZZZT") == MARKET_DAYS
    assert _days(db_session, "QQQXZZ") == [date(2025, 8, 29), date(2025, 9, 2)]
    assert _days(db_session, "2330") == []
    assert set(_closes(db_session).values()) == {
        (Decimal("15.25"), "USD", "yfinance"), (Decimal("20.25"), "USD", "yfinance"),
    }
    # One request per symbol, each with the period that reaches its first held day.
    assert source.calls == [(("QQQXZZ", "US"), "1mo"), (("ZZZT", "US"), "1mo")]
    assert [(line.symbol, line.market, line.verdict, line.written) for line in report.symbols] == [
        ("QQQXZZ", "US", VERDICT_WRITE, 2), ("ZZZT", "US", VERDICT_WRITE, 12),
    ]
    line = _line(report, "ZZZT")
    assert (line.held_from, line.held_to) == (date(2025, 8, 28), date(2025, 9, 15))
    assert (line.days_needed, line.days_found, line.days_without_close, line.counted) == (12, 12, 0, True)
    assert (line.trades, line.compared, line.out_of_range) == (1, 1, 0)
    assert report.days_written == 14 and report.replay_from == date(2025, 8, 28) and report.dry_run is False


def test_the_days_between_two_holdings_are_not_filled(db_session):
    _trade(db_session, day=date(2025, 8, 28))
    _trade(db_session, day=date(2025, 9, 3), type_=SELL, price="15.5")
    _trade(db_session, day=date(2025, 9, 10), price="15.5")

    _fill(db_session, _Source(ZZZT="15.25"))

    held = [date(2025, 8, 28), date(2025, 8, 29), date(2025, 9, 2)] + [date(2025, 9, d) for d in (10, 11, 12, 15)]
    assert _days(db_session, "ZZZT") == held


def test_a_symbol_never_held_at_a_close_is_not_asked_for(db_session):
    _trade(db_session, day=date(2025, 9, 3))
    _trade(db_session, day=date(2025, 9, 3), type_=SELL, price="15.5")
    source = _Source(ZZZT="15.25")

    report = _fill(db_session, source)

    assert source.calls == [] and report.symbols == [] and _closes(db_session) == {}
    assert report.never_held == 1


def test_only_the_named_symbols_when_some_are_named(db_session):
    _trade(db_session, "ZZZT")
    _trade(db_session, "QQQXZZ", price="20")
    source = _Source(ZZZT="15.25", QQQXZZ="20.25")

    report = _fill(db_session, source, only=[("zzzt", "us"), ("WWWTZZ", "US")])

    assert source.calls == [(("ZZZT", "US"), "1mo")]
    assert _days(db_session, "QQQXZZ") == []
    assert report.not_in_ledger == [("WWWTZZ", "US")]


def test_a_named_symbol_is_left_out(db_session):
    _trade(db_session, "ZZZT")
    _trade(db_session, "QQQXZZ", price="20")
    source = _Source(ZZZT="15.25", QQQXZZ="20.25")

    report = _fill(db_session, source, skip=[("qqqxzz", "US"), ("WWWTZZ", "US")])

    assert source.calls == [(("ZZZT", "US"), "1mo")]
    assert [line.symbol for line in report.symbols] == ["ZZZT"] and report.skipped == [("QQQXZZ", "US")]
    assert _days(db_session, "QQQXZZ") == []


def test_a_close_that_exists_is_never_changed_and_a_second_run_writes_nothing(db_session):
    _trade(db_session)
    db_session.add(PriceHistory(
        symbol="ZZZT", market="US", date=date(2025, 9, 3), close=Decimal("14.5"), currency="USD", source="manual",
    ))
    db_session.commit()

    first = _fill(db_session, _Source(ZZZT="15.25"))
    before = _closes(db_session)
    second = _fill(db_session, _Source(ZZZT="15.25"))

    assert before[("ZZZT", "US", date(2025, 9, 3))] == (Decimal("14.5"), "USD", "manual")
    assert (first.days_written, _line(first, "ZZZT").days_needed) == (11, 11)
    assert _closes(db_session) == before
    assert (second.days_written, _line(second, "ZZZT").verdict, second.replay_from) == (0, VERDICT_NOTHING, None)


def test_a_row_another_writer_stored_meanwhile_is_left_as_it_is(db_session):
    _trade(db_session)
    source = _Source(ZZZT="15.25")

    def racing(key, period):
        db_session.add(PriceHistory(
            symbol="ZZZT", market="US", date=date(2025, 9, 15), close=Decimal("15.75"), currency="USD",
            source="yfinance",
        ))
        db_session.commit()
        return source(key, period)

    report = _fill(db_session, racing)

    assert _closes(db_session)[("ZZZT", "US", date(2025, 9, 15))][0] == Decimal("15.75")
    assert report.days_written == 11


def test_a_day_the_source_has_no_close_for_stays_empty_and_is_counted(db_session):
    _trade(db_session)
    bars = [_bar("ZZZT", day) for day in _weekdays() if day != date(2025, 9, 8)]

    report = _fill(db_session, _Source({("ZZZT", "US"): SymbolHistory(rows=bars, splits=[])}))

    assert date(2025, 9, 8) not in _days(db_session, "ZZZT") and len(_days(db_session, "ZZZT")) == 11
    line = _line(report, "ZZZT")
    assert (line.days_needed, line.days_found, line.days_without_close) == (12, 11, 1)


def test_a_dry_run_counts_and_writes_nothing(db_session):
    _trade(db_session)

    report = _fill(db_session, _Source(ZZZT="15.25"), dry_run=True)

    assert _closes(db_session) == {}
    line = _line(report, "ZZZT")
    assert (line.verdict, line.days_found, line.written) == (VERDICT_WRITE, 12, 12)
    assert (report.days_written, report.dry_run, report.replay_from) == (12, True, date(2025, 8, 28))


@pytest.mark.parametrize("now, written_last", [
    # Noon in London on the 16th: the bar of the 16th may be an intraday value.
    (datetime(2025, 9, 16, 11, 0, tzinfo=timezone.utc), date(2025, 9, 15)),
    # The next morning the bar of the 16th is a close.
    (datetime(2025, 9, 17, 9, 0, tzinfo=timezone.utc), date(2025, 9, 16)),
])
def test_a_market_without_a_calendar_takes_the_source_s_days_but_never_the_current_day(
    db_session, now, written_last
):
    _trade(db_session, market="LSE", currency="GBp", price="1520")
    days = [date(2025, 8, 27), date(2025, 8, 28), LABOR_DAY, date(2025, 9, 15), date(2025, 9, 16), date(2025, 9, 17)]
    bars = [_bar("ZZZT", day, "1525", market="LSE", currency="GBp") for day in days]
    source = _Source({("ZZZT", "LSE"): SymbolHistory(rows=bars, splits=[])})

    report = _fill(db_session, source, now=now)

    # The day before the buy is not held. September 1st is a holiday of another market only.
    expected = [day for day in days[1:] if day <= written_last]
    assert _days(db_session, "ZZZT") == expected
    assert set(_closes(db_session).values()) == {(Decimal("1525"), "GBp", "yfinance")}
    line = _line(report, "ZZZT")
    # No calendar says which days that market traded: the days without a close are an upper bound, and say so.
    assert (line.days_found, line.counted, line.verdict) == (len(expected), False, VERDICT_WRITE)


def test_a_us_session_that_ended_today_is_left_for_a_later_run(db_session):
    _trade(db_session)
    after_the_close = datetime(2025, 9, 16, 21, 30, tzinfo=timezone.utc)  # 17:30 in New York on the 16th

    _fill(db_session, _Source(ZZZT="15.25"), now=after_the_close)

    assert _days(db_session, "ZZZT") == MARKET_DAYS  # the 16th has a bar and gets no row


def test_an_lse_symbol_quoted_in_dollars_and_a_trade_booked_in_pounds(db_session):
    _trade(db_session, "ZZZT", market="LSE", currency="USD", price="61")
    # The ledger row is in pounds, the source quotes pence: the two are compared in the same unit.
    _trade(db_session, "QQQXZZ", market="LSE", currency="GBP", price="15.2")
    source = _Source({
        ("ZZZT", "LSE"): SymbolHistory(rows=[_bar("ZZZT", d, "61.5", market="LSE") for d in MARKET_DAYS], splits=[]),
        ("QQQXZZ", "LSE"): SymbolHistory(
            rows=[_bar("QQQXZZ", d, "1525", market="LSE", currency="GBp") for d in MARKET_DAYS], splits=[]
        ),
    })

    report = _fill(db_session, source)

    assert _closes(db_session)[("ZZZT", "LSE", date(2025, 9, 2))] == (Decimal("61.5"), "USD", "yfinance")
    assert _closes(db_session)[("QQQXZZ", "LSE", date(2025, 9, 2))] == (Decimal("1525"), "GBp", "yfinance")
    line = _line(report, "QQQXZZ")
    assert (line.verdict, line.compared) == (VERDICT_WRITE, 1)
    assert line.ratio_min == line.ratio_max == Decimal("1.003")


def test_a_held_day_before_the_years_the_calendar_knows_takes_the_source_s_days(db_session):
    _trade(db_session, day=date(2021, 12, 30))
    _trade(db_session, day=date(2022, 1, 4), type_=SELL, price="15.5")
    days = [date(2021, 12, 30), date(2021, 12, 31), date(2022, 1, 3), date(2022, 1, 4)]
    source = _Source({("ZZZT", "US"): SymbolHistory(rows=[_bar("ZZZT", day) for day in days], splits=[])})

    report = _fill(db_session, source)

    assert _days(db_session, "ZZZT") == days[:3]
    assert source.calls == [(("ZZZT", "US"), "5y")]
    assert _line(report, "ZZZT").counted is False


# ---- dividends and splits ----


class _HistoryTicker:
    frames: dict[str, pd.DataFrame] = {}

    def __init__(self, yf_symbol: str) -> None:
        self.yf_symbol = yf_symbol

    def history(self, **kwargs):
        return type(self).frames[self.yf_symbol]

    def get_history_metadata(self) -> dict[str, object]:
        return {"currency": "USD"}


def test_a_dividend_payer_is_stored_at_its_close_not_at_the_adjusted_close(db_session, monkeypatch):
    """The source's own path, with a library that answers from a table: ``Close`` and ``Adj Close`` differ on
    the days before the payment, and what is stored is ``Close``."""
    _trade(db_session, day=date(2025, 9, 2), price="50")
    days = [date(2025, 9, 2), date(2025, 9, 3), date(2025, 9, 4), date(2025, 9, 5)]
    closes, adjusted = [50.25, 50.75, 50.5, 51.0], [49.8, 50.3, 50.5, 51.0]
    _HistoryTicker.frames = {"ZZZT": pd.DataFrame(
        {
            "Open": closes, "High": [c + 1 for c in closes], "Low": [c - 1 for c in closes], "Close": closes,
            "Adj Close": adjusted, "Volume": [900] * 4, "Dividends": [0.0, 0.0, 0.45, 0.0],
            "Stock Splits": [0.0] * 4,
        },
        index=pd.to_datetime(days),
    )}
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _HistoryTicker)
    monkeypatch.setattr(close_fill, "_fetch_symbol_history", close_fill._quiet_symbol_history)

    report = fill_ledger_closes(db_session, now=NOW, sleep=lambda seconds: None)

    stored = {day: close for (_s, _m, day), (close, _c, _src) in _closes(db_session).items()}
    assert stored == dict(zip(days, [Decimal("50.25"), Decimal("50.75"), Decimal("50.5"), Decimal("51")]))
    assert _line(report, "ZZZT").verdict == VERDICT_WRITE


def _split_history(symbol, split_day, ratio, before, after, *, market="US"):
    """Bars as the source gives them: flat at ``before`` until the split, at ``after`` from it on."""
    rows = [_bar(symbol, day, before if day < split_day else after, market=market) for day in _weekdays()]
    return SymbolHistory(rows=rows, splits=[(split_day, Decimal(ratio))])


def test_a_split_after_the_holding_was_sold_is_undone(db_session):
    """Three new shares for one on September 10th. The ledger bought 4 at 90 and sold them before the split; the
    source restates those days at a third. What is stored is the price of the day."""
    _trade(db_session, quantity="4", price="90")
    _trade(db_session, day=date(2025, 9, 4), type_=SELL, quantity="4", price="92")
    source = _Source({("ZZZT", "US"): _split_history("ZZZT", date(2025, 9, 10), "3", "30.5", "30.5")})

    report = _fill(db_session, source)

    assert set(_closes(db_session).values()) == {(Decimal("91.5"), "USD", "yfinance")}
    assert _days(db_session, "ZZZT") == [date(2025, 8, 28), date(2025, 8, 29), date(2025, 9, 2), date(2025, 9, 3)]
    line = _line(report, "ZZZT")
    assert (line.verdict, line.compared, line.out_of_range, line.splits_restored) == (VERDICT_WRITE, 2, 0, 1)
    assert (line.ratio_min, line.ratio_max) == (Decimal("0.995"), Decimal("1.017"))


def test_a_holding_kept_through_a_split_is_stored_on_each_side_at_the_price_of_the_day(db_session):
    """No corporate action is recorded: each side of the split day is stored at the price quoted that day. More
    shares are bought on the split day at the new price."""
    _trade(db_session, quantity="4", price="90")
    _trade(db_session, day=date(2025, 9, 10), quantity="8", price="30.6")
    source = _Source({("ZZZT", "US"): _split_history("ZZZT", date(2025, 9, 10), "3", "30.5", "31")})

    report = _fill(db_session, source)

    closes = _closes(db_session)
    assert closes[("ZZZT", "US", date(2025, 9, 9))][0] == Decimal("91.5")
    assert closes[("ZZZT", "US", date(2025, 9, 10))][0] == Decimal("31")
    line = _line(report, "ZZZT")
    assert (line.trades, line.compared, line.not_compared, line.verdict) == (2, 2, 0, VERDICT_WRITE)


def test_the_volume_goes_the_other_way_than_the_price(db_session):
    """The source restates the volume for later splits too: three times the shares before a 3-for-1 split."""
    _trade(db_session, quantity="4", price="90")
    _trade(db_session, "QQQXZZ", quantity="50", price="2.1")
    source = _Source({
        ("ZZZT", "US"): _split_history("ZZZT", date(2025, 9, 10), "3", "30.5", "31"),
        ("QQQXZZ", "US"): _split_history("QQQXZZ", date(2025, 9, 10), "0.2", "10.25", "10.25"),
    })

    _fill(db_session, source)

    volumes = {(row.symbol, row.date): row.volume for row in db_session.query(PriceHistory)}
    assert volumes[("ZZZT", date(2025, 9, 9))] == 333 and volumes[("ZZZT", date(2025, 9, 10))] == 1000
    assert volumes[("QQQXZZ", date(2025, 9, 9))] == 5000 and volumes[("QQQXZZ", date(2025, 9, 10))] == 1000


def test_a_reverse_split_is_undone(db_session):
    """One new share for five on September 10th: the source restates the earlier days at five times the price."""
    _trade(db_session, quantity="50", price="2.1")
    _trade(db_session, day=date(2025, 9, 4), type_=SELL, quantity="50", price="2")
    source = _Source({("ZZZT", "US"): _split_history("ZZZT", date(2025, 9, 10), "0.2", "10.25", "10.25")})

    report = _fill(db_session, source)

    assert set(_closes(db_session).values()) == {(Decimal("2.05"), "USD", "yfinance")}
    assert _line(report, "ZZZT").verdict == VERDICT_WRITE


def test_a_split_the_corporate_actions_already_apply_is_not_undone_twice(db_session):
    """With the split recorded, the replay reads the earlier trades at the new share count (12 at 30), so the
    earlier closes have to stay on that basis too: as the source gives them."""
    _trade(db_session, quantity="4", price="90")
    db_session.add(CorporateAction(
        symbol="ZZZT", market="US", effective_date=date(2025, 9, 10), action_type="SPLIT", ratio=Decimal("3"),
        source="manual", source_event_key="0000-test-split",
    ))
    db_session.commit()
    source = _Source({("ZZZT", "US"): _split_history("ZZZT", date(2025, 9, 10), "3", "30.5", "31")})

    report = _fill(db_session, source)

    closes = _closes(db_session)
    assert closes[("ZZZT", "US", date(2025, 9, 9))][0] == Decimal("30.5")
    assert closes[("ZZZT", "US", date(2025, 9, 10))][0] == Decimal("31")
    line = _line(report, "ZZZT")
    assert (line.verdict, line.ratio_min, line.splits_restored) == (VERDICT_WRITE, Decimal("1.017"), 0)


def test_a_restated_price_with_no_split_to_undo_it_fails_the_check(db_session):
    """The source restates the days before a split but lists none: nothing says how to undo it."""
    _trade(db_session, quantity="4", price="90")
    source = _Source(ZZZT="30.5")

    report = _fill(db_session, source)

    assert _closes(db_session) == {}
    line = _line(report, "ZZZT")
    assert (line.verdict, line.compared, line.out_of_range, line.written) == (VERDICT_OUT_OF_RANGE, 1, 1, 0)
    assert line.ratio_min == line.ratio_max == Decimal("0.339")


# ---- the check against the ledger's own prices ----


def test_one_trade_out_of_range_keeps_the_whole_symbol_out_and_the_others_in(db_session):
    _trade(db_session, "ZZZT", price="15")
    _trade(db_session, "ZZZT", day=date(2025, 9, 3), quantity="5", price="15.5")
    _trade(db_session, "ZZZT", day=date(2025, 9, 5), type_=SELL, quantity="3", price="19.5")  # 15.25 / 19.5
    _trade(db_session, "QQQXZZ", price="20")
    source = _Source(ZZZT="15.25", QQQXZZ="20.25")

    report = _fill(db_session, source)

    assert _days(db_session, "ZZZT") == [] and _days(db_session, "QQQXZZ") == MARKET_DAYS
    line = _line(report, "ZZZT")
    assert (line.verdict, line.trades, line.compared, line.out_of_range, line.written) == (
        VERDICT_OUT_OF_RANGE, 3, 3, 1, 0
    )
    assert (line.ratio_min, line.ratio_max) == (Decimal("0.782"), Decimal("1.017"))
    assert report.days_written == 12 and report.replay_from == date(2025, 8, 28)


@pytest.mark.parametrize("price, verdict", [
    ("19.0625", VERDICT_WRITE),         # 15.25 / 19.0625 = 0.8 exactly
    ("19.07", VERDICT_OUT_OF_RANGE),
    ("12.2", VERDICT_WRITE),            # 15.25 / 12.2 = 1.25 exactly
    ("12.19", VERDICT_OUT_OF_RANGE),
])
def test_the_range_is_inclusive(db_session, price, verdict):
    _trade(db_session, price=price)

    report = _fill(db_session, _Source(ZZZT="15.25"))

    assert _line(report, "ZZZT").verdict == verdict


def test_a_short_row_is_compared_too(db_session):
    _trade(db_session)
    _trade(db_session, day=date(2025, 9, 3), type_=SELL, quantity="2", price="40", side=PositionSide.SHORT)

    report = _fill(db_session, _Source(ZZZT="15.25"))

    line = _line(report, "ZZZT")
    assert (line.verdict, line.compared, line.out_of_range) == (VERDICT_OUT_OF_RANGE, 2, 1)
    assert _closes(db_session) == {}


def test_a_trade_is_compared_with_the_close_that_is_stored_for_its_day(db_session):
    _trade(db_session)
    db_session.add(PriceHistory(
        symbol="ZZZT", market="US", date=date(2025, 8, 28), close=Decimal("30"), currency="USD", source="manual",
    ))
    db_session.commit()

    report = _fill(db_session, _Source(ZZZT="15.25"))

    line = _line(report, "ZZZT")
    assert (line.verdict, line.ratio_max) == (VERDICT_OUT_OF_RANGE, Decimal("2.000"))
    assert len(_closes(db_session)) == 1


def test_a_sell_on_a_day_that_is_not_filled_is_still_compared(db_session):
    """The day of the last sell is not held at the close and gets no row; the source's close of that day is
    what the sell is compared with."""
    _trade(db_session)
    _trade(db_session, day=date(2025, 9, 3), type_=SELL, price="15.4")

    report = _fill(db_session, _Source(ZZZT="15.25"))

    assert date(2025, 9, 3) not in _days(db_session, "ZZZT")
    assert _line(report, "ZZZT").compared == 2


def test_a_symbol_with_no_trade_to_compare_is_not_written(db_session):
    _trade(db_session, price="0")                                       # shares received without a price
    _trade(db_session, "QQQXZZ", day=date(2025, 8, 30), price="20")     # a day the source has no close for
    _trade(db_session, "WWWTZZ", price="20", currency="CAD")            # another currency than the close's
    source = _Source(ZZZT="15.25", QQQXZZ="20.25", WWWTZZ="20.25")

    report = _fill(db_session, source)

    assert _closes(db_session) == {}
    assert [(line.symbol, line.verdict, line.trades, line.compared) for line in report.symbols] == [
        ("QQQXZZ", VERDICT_UNVERIFIABLE, 1, 0), ("WWWTZZ", VERDICT_UNVERIFIABLE, 1, 0),
        ("ZZZT", VERDICT_UNVERIFIABLE, 1, 0),
    ]


def test_a_symbol_the_source_does_not_know_is_listed_and_nothing_is_guessed(db_session):
    _trade(db_session, "ZZZT")
    _trade(db_session, "QQQXZZ", price="20")
    source = _Source(QQQXZZ="20.25")  # nothing for ZZZT

    report = _fill(db_session, source)

    assert _days(db_session, "ZZZT") == [] and _days(db_session, "QQQXZZ") == MARKET_DAYS
    line = _line(report, "ZZZT")
    assert (line.verdict, line.days_found, line.written, line.max_change) == (VERDICT_NOT_FOUND, 0, 0, None)
    assert line.days_needed == 12


# ---- asking the source ----


def test_one_request_per_symbol_with_a_pause_between_them(db_session):
    for symbol in ("ZZZT", "QQQXZZ", "WWWTZZ"):
        _trade(db_session, symbol)
    pauses: list[float] = []

    _fill(db_session, _Source(ZZZT="15.25", QQQXZZ="15.25", WWWTZZ="15.25"), sleep=pauses.append, pause=2.5)

    assert pauses == [2.5, 2.5]


def test_a_failure_is_tried_once_more_and_then_listed_without_stopping_the_others(db_session):
    for symbol in ("ZZZT", "QQQXZZ", "WWWTZZ"):
        _trade(db_session, symbol)
    flat = lambda symbol: SymbolHistory(rows=[_bar(symbol, day) for day in _weekdays()], splits=[])  # noqa: E731
    source = _Source({
        ("QQQXZZ", "US"): [ConnectionError("QQQXZZ refused"), flat("QQQXZZ")],
        ("WWWTZZ", "US"): [TimeoutError("WWWTZZ"), TimeoutError("WWWTZZ")],
        ("ZZZT", "US"): flat("ZZZT"),
    })
    pauses: list[float] = []

    report = _fill(db_session, source, sleep=pauses.append)

    assert [key for key, _period in source.calls] == [
        ("QQQXZZ", "US"), ("QQQXZZ", "US"), ("WWWTZZ", "US"), ("WWWTZZ", "US"), ("ZZZT", "US"),
    ]
    assert pauses == [1.5, 1.5, 1.5, 1.5]  # one before each retry, one between symbols
    assert [(line.symbol, line.verdict) for line in report.symbols] == [
        ("QQQXZZ", VERDICT_WRITE), ("WWWTZZ", VERDICT_FAILED), ("ZZZT", VERDICT_WRITE),
    ]
    assert _line(report, "WWWTZZ").failure == "TimeoutError"
    assert _days(db_session, "WWWTZZ") == [] and _days(db_session, "ZZZT") == MARKET_DAYS


def test_the_log_line_carries_counts_and_names_no_symbol(db_session, caplog):
    _trade(db_session, "ZZZT")
    _trade(db_session, "QQQXZZ", price="90")
    caplog.set_level(logging.INFO)

    _fill(db_session, _Source(ZZZT="15.25", QQQXZZ="15.25"))

    [line] = [r.getMessage() for r in caplog.records if "ledger_closes_filled" in r.getMessage()]
    assert "symbols=2" in line and "written=12" in line and "out_of_range=1" in line and "dry_run=false" in line
    assert "ZZZT" not in caplog.text and "QQQXZZ" not in caplog.text and "15.25" not in caplog.text


def test_without_a_source_of_its_own_a_test_cannot_reach_the_network(db_session):
    """The suite's stand-in answers "not known" for everything (``conftest``)."""
    _trade(db_session)

    report = fill_ledger_closes(db_session, now=NOW, sleep=lambda seconds: None)

    assert _line(report, "ZZZT").verdict == VERDICT_NOT_FOUND


# ---- the largest move of one day ----


def _series(symbol, closes: dict[date, str]) -> SymbolHistory:
    return SymbolHistory(rows=[_bar(symbol, day, close) for day, close in sorted(closes.items())], splits=[])


def test_the_largest_change_between_two_consecutive_closes_of_the_held_period(db_session):
    _trade(db_session)
    closes = {day: "15.25" for day in MARKET_DAYS}
    closes[date(2025, 9, 4)] = "16.47"   # +8.00 % from the day before, then −7.41 % back
    db_session.add(PriceHistory(
        symbol="ZZZT", market="US", date=date(2025, 9, 9), close=Decimal("13.42"), currency="USD", source="manual",
    ))  # a stored close counts too: −12.00 % from the day before
    db_session.commit()

    report = _fill(db_session, _Source({("ZZZT", "US"): _series("ZZZT", closes)}))

    line = _line(report, "ZZZT")
    assert (line.max_change, line.max_change_from, line.max_change_to) == (
        Decimal("13.64"), date(2025, 9, 9), date(2025, 9, 10)
    )
    assert report.large_moves == []


def test_a_change_of_more_than_thirty_percent_is_listed_whatever_the_verdict(db_session):
    _trade(db_session, "ZZZT")
    _trade(db_session, "QQQXZZ", price="20")
    wrong = {day: "15.25" if day < date(2025, 9, 10) else "45.75" for day in MARKET_DAYS}  # a split left in
    edge = {day: "20" if day < date(2025, 9, 10) else "26" for day in MARKET_DAYS}         # +30 % exactly

    report = _fill(db_session, _Source({
        ("ZZZT", "US"): _series("ZZZT", wrong), ("QQQXZZ", "US"): _series("QQQXZZ", edge),
    }))

    assert [(m.symbol, m.market, m.percent, m.day_from, m.day_to) for m in report.large_moves] == [
        ("ZZZT", "US", Decimal("200.00"), date(2025, 9, 9), date(2025, 9, 10)),
    ]
    assert _line(report, "QQQXZZ").max_change == Decimal("30.00")


def test_a_large_move_across_a_split_the_ledger_does_not_record_says_so(db_session):
    """A holding kept through a split with no corporate action: the price of the day falls to a third. The move
    is listed like any other, with the share-basis change that falls between the two days."""
    _trade(db_session, quantity="4", price="90")
    source = _Source({("ZZZT", "US"): _split_history("ZZZT", date(2025, 9, 10), "3", "30.5", "30.5")})

    report = _fill(db_session, source)

    [move] = report.large_moves
    assert (move.percent, move.day_from, move.day_to, move.split, move.others) == (
        Decimal("66.67"), date(2025, 9, 9), date(2025, 9, 10), Decimal("3"), 0
    )
    assert _line(report, "ZZZT").verdict == VERDICT_WRITE


def test_a_run_with_nothing_left_to_write_still_explains_a_large_move(db_session):
    """Everything is stored already. The stored closes show the move, so the source is asked for its splits."""
    _trade(db_session, quantity="4", price="90")
    history = _split_history("ZZZT", date(2025, 9, 10), "3", "30.5", "30.5")
    _fill(db_session, _Source({("ZZZT", "US"): history}))
    source = _Source({("ZZZT", "US"): history})

    report = _fill(db_session, source)

    assert [key for key, _period in source.calls] == [("ZZZT", "US")]
    [move] = report.large_moves
    assert (move.percent, move.split) == (Decimal("66.67"), Decimal("3"))
    line = _line(report, "ZZZT")
    assert (line.verdict, line.written, report.days_written) == (VERDICT_NOTHING, 0, 0)


def test_a_move_just_above_thirty_percent_is_listed_before_it_is_rounded(db_session):
    _trade(db_session, price="100")
    closes = {day: "100" if day < date(2025, 9, 10) else "130.004" for day in MARKET_DAYS}

    report = _fill(db_session, _Source({("ZZZT", "US"): _series("ZZZT", closes)}))

    [move] = report.large_moves
    assert (move.percent, move.day_to) == (Decimal("30.00"), date(2025, 9, 10))
    assert _line(report, "ZZZT").changes_over_limit == 1


def test_rows_that_are_not_written_do_not_count_for_the_move(db_session):
    """The symbol is refused: the wild series of the source is never stored and is no move of the stored one."""
    _trade(db_session, price="90")
    closes = {day: "15.25" if day < date(2025, 9, 10) else "45.75" for day in MARKET_DAYS}

    report = _fill(db_session, _Source({("ZZZT", "US"): _series("ZZZT", closes)}))

    line = _line(report, "ZZZT")
    assert (line.verdict, line.max_change, report.large_moves) == (VERDICT_OUT_OF_RANGE, None, [])


def test_a_stored_close_in_pounds_next_to_new_closes_in_pence_is_no_move(db_session):
    _trade(db_session, market="LSE", currency="GBp", price="1520")
    db_session.add(PriceHistory(
        symbol="ZZZT", market="LSE", date=date(2025, 9, 3), close=Decimal("15.25"), currency="GBP", source="manual",
    ))
    db_session.commit()
    bars = [_bar("ZZZT", day, "1525", market="LSE", currency="GBp") for day in MARKET_DAYS]

    report = _fill(db_session, _Source({("ZZZT", "LSE"): SymbolHistory(rows=bars, splits=[])}))

    line = _line(report, "ZZZT")
    assert (line.verdict, line.max_change, report.large_moves) == (VERDICT_WRITE, Decimal("0.00"), [])


def test_closes_of_two_separate_holdings_are_not_compared_with_each_other(db_session):
    _trade(db_session, day=date(2025, 8, 28))
    _trade(db_session, day=date(2025, 9, 2), type_=SELL, price="15.5")
    _trade(db_session, day=date(2025, 9, 10), price="30")
    closes = {day: "15.25" if day < date(2025, 9, 5) else "30.5" for day in MARKET_DAYS}

    report = _fill(db_session, _Source({("ZZZT", "US"): _series("ZZZT", closes)}))

    line = _line(report, "ZZZT")
    assert (line.verdict, line.max_change) == (VERDICT_WRITE, Decimal("0.00"))


# ---- the command ----


def _cli(db_session, argv, source, capsys):
    code = cli_main(
        argv, db_factory=lambda: db_session, ledger_close_fetch=source, now=NOW, today=TODAY,
        sleep=lambda seconds: None,
    )
    out = capsys.readouterr()
    return code, out.out, out.err


def test_the_dry_run_prints_the_table_and_writes_nothing(db_session, capsys):
    _trade(db_session, "ZZZT")
    _trade(db_session, "QQQXZZ", quantity="4", price="90")
    _trade(db_session, "WWWTZZ", price="20")
    wrong = {day: "20.25" if day < date(2025, 9, 10) else "60.75" for day in MARKET_DAYS}
    source = _Source({("WWWTZZ", "US"): _series("WWWTZZ", wrong)}, ZZZT="15.25", QQQXZZ="30.5")

    code, out, err = _cli(db_session, ["fill-history-closes", "--dry-run"], source, capsys)

    assert code == 0 and err == "" and _closes(db_session) == {}
    lines = out.splitlines()
    header = next(line for line in lines if line.startswith("symbol"))
    for column in ("market", "held", "to write", "found", "no close", "trades", "compared", "not compared", "bad",
                   "ratio", "splits",
                   "max 1-day", "verdict"):
        assert column in header
    zzzt = next(line for line in lines if line.startswith("ZZZT"))
    assert zzzt.split() == [
        "ZZZT", "US", "2025-08-28..2025-09-15", "12", "12", "0", "1", "1", "0", "0", "1.017..1.017", "0", "0.00%",
        "write",
    ]
    qqq = next(line for line in lines if line.startswith("QQQXZZ"))
    assert qqq.split()[-3:] == ["out", "of", "range"] and "0.339..0.339" in qqq
    assert "largest single-day change over 30%" in out
    assert "WWWTZZ US 200.00% (2025-09-09 -> 2025-09-10)" in out
    assert "dry run: nothing was written" in out and "24 day(s) would be written" in out
    assert "to write them: fill-history-closes\n" in out
    assert "out of range, nothing written" in out and "QQQXZZ US" in out


def test_the_real_run_prints_the_same_table_with_the_rows_written_and_the_replay(db_session, capsys):
    _trade(db_session, "ZZZT")
    _trade(db_session, "QQQXZZ", quantity="4", price="90")
    source = _Source(ZZZT="15.25", QQQXZZ="30.5")

    code, out, _err = _cli(db_session, ["fill-history-closes"], source, capsys)

    assert code == 0  # a listed symbol is not a failure of the command
    assert _days(db_session, "ZZZT") == MARKET_DAYS and _days(db_session, "QQQXZZ") == []
    header = next(line for line in out.splitlines() if line.startswith("symbol"))
    assert header.split()[-1] == "written"
    assert next(line for line in out.splitlines() if line.startswith("ZZZT")).split()[-1] == "12"
    assert "12 day(s) written" in out
    assert "snapshots from 2025-08-28 on are stale and need a replay; none was started" in out
    assert '"from": "2025-08-28"' in out and '"phase": "snapshots"' in out


def test_the_command_takes_named_symbols_and_a_pause(db_session, capsys):
    _trade(db_session, "ZZZT")
    _trade(db_session, "QQQXZZ", price="20")
    source = _Source(ZZZT="15.25", QQQXZZ="20.25")

    code, out, _err = _cli(
        db_session, ["fill-history-closes", "--only", "US:ZZZT", "--only", "lse:wwwtzz", "--pause", "0"],
        source, capsys,
    )

    assert code == 0 and [key for key, _period in source.calls] == [("ZZZT", "US")]
    assert _days(db_session, "QQQXZZ") == []
    assert "not in the ledger" in out and "WWWTZZ LSE" in out


def test_the_command_leaves_a_named_symbol_out(db_session, capsys):
    _trade(db_session, "ZZZT")
    _trade(db_session, "QQQXZZ", price="20")
    source = _Source(ZZZT="15.25", QQQXZZ="20.25")

    code, out, _err = _cli(db_session, ["fill-history-closes", "--dry-run", "--skip", "US:QQQXZZ"], source, capsys)

    assert code == 0 and [key for key, _period in source.calls] == [("ZZZT", "US")]
    assert "left out by name: QQQXZZ US" in out
    assert "to write them: fill-history-closes --skip US:QQQXZZ\n" in out
    assert not any(line.startswith("QQQXZZ") for line in out.splitlines())


@pytest.mark.parametrize("value", ["ZZZT", "US:", "TW:2330"])
def test_the_command_refuses_a_malformed_symbol(db_session, capsys, value):
    _trade(db_session)
    source = _Source(ZZZT="15.25")

    code, _out, err = _cli(db_session, ["fill-history-closes", "--only", value], source, capsys)

    assert code == 2 and "MARKET:SYMBOL" in err
    assert source.calls == [] and _closes(db_session) == {}


# ---- every trade, and what the table really holds ----


@pytest.mark.parametrize("second, reason", [
    (dict(day=date(2025, 8, 30), type_=SELL, quantity="2", price="15.2"), NO_CLOSE),   # a Saturday: no bar
    (dict(day=date(2025, 9, 3), quantity="2", price="0"), NO_PRICE),                   # no kind: a trade, no price
    (dict(day=date(2025, 9, 3), quantity="2", price="15.2", currency="CAD"), OTHER_CURRENCY),
])
def test_one_trade_that_cannot_be_compared_keeps_the_symbol_out(db_session, second, reason):
    """The first buy agrees with its close. "Every trade" is every trade: the second one decides."""
    _trade(db_session)
    _trade(db_session, **second)
    _trade(db_session, "QQQXZZ", price="20")

    report = _fill(db_session, _Source(ZZZT="15.25", QQQXZZ="20.25"))

    line = _line(report, "ZZZT")
    assert (line.verdict, line.trades, line.compared, line.not_compared, line.written) == (
        VERDICT_UNVERIFIABLE, 2, 1, 1, 0
    )
    assert (line.not_compared_first, line.not_compared_reason) == (second["day"], reason)
    assert _days(db_session, "ZZZT") == [] and _days(db_session, "QQQXZZ") == MARKET_DAYS


def test_a_rounding_residue_row_is_no_trade(db_session):
    """Four trades that agree with their closes and, on the day of the closing sell, the bookkeeping row that
    removes a remainder of share dust at price 0."""
    _trade(db_session, quantity="10", price="15")
    _trade(db_session, day=date(2025, 9, 2), quantity="5", price="15.1")
    _trade(db_session, day=date(2025, 9, 4), type_=SELL, quantity="5", price="15.3")
    _trade(db_session, day=date(2025, 9, 9), type_=SELL, quantity="9.9999", price="15.2")
    _trade(db_session, day=date(2025, 9, 9), type_=SELL, quantity="0.0001", price="0",
           adjustment_kind="rounding_residue")

    report = _fill(db_session, _Source(ZZZT="15.25"))

    line = _line(report, "ZZZT")
    assert (line.verdict, line.trades, line.adjustments, line.compared, line.not_compared) == (
        VERDICT_WRITE, 4, 1, 4, 0
    )
    assert _days(db_session, "ZZZT") == [day for day in MARKET_DAYS if day < date(2025, 9, 9)]


def test_a_symbol_with_every_held_day_stored_is_not_asked_and_not_refused(db_session):
    """Nothing is owed. The closing sell's day has no stored close and cannot be compared: that refuses nothing,
    because there is nothing to write."""
    _trade(db_session)
    _trade(db_session, day=date(2025, 9, 3), type_=SELL, price="15.4")
    for day in (date(2025, 8, 28), date(2025, 8, 29), date(2025, 9, 2)):
        db_session.add(PriceHistory(
            symbol="ZZZT", market="US", date=day, close=Decimal("15.25"), currency="USD", source="yfinance",
        ))
    db_session.commit()
    source = _Source(ZZZT="15.25")

    report = _fill(db_session, source)

    line = _line(report, "ZZZT")
    assert source.calls == []
    assert (line.verdict, line.days_needed, line.trades, line.compared, line.not_compared, line.asked) == (
        VERDICT_NOTHING, 0, 2, 1, 1, False
    )


def test_a_second_run_shows_what_it_did_not_ask_for_and_names_no_replay_day(db_session, capsys):
    """Everything is stored after the first run. The second asks the source for nothing: what only the source
    could say (the sell day's close, the splits) is shown as "-", not as a count, and there is no day to name."""
    _trade(db_session, quantity="4", price="90")
    _trade(db_session, day=date(2025, 9, 4), type_=SELL, quantity="4", price="92")
    history = {("ZZZT", "US"): _split_history("ZZZT", date(2025, 9, 10), "3", "30.5", "30.5")}

    _code, first, _err = _cli(db_session, ["fill-history-closes"], _Source(history), capsys)
    source = _Source(history)
    code, second, _err = _cli(db_session, ["fill-history-closes"], source, capsys)

    def row(out):
        return next(line for line in out.splitlines() if line.startswith("ZZZT")).split()

    assert row(first) == [
        "ZZZT", "US", "2025-08-28..2025-09-03", "4", "4", "0", "2", "2", "0", "0", "0.995..1.017", "1", "0.00%",
        "write", "4",
    ]
    assert "note: that day is the earliest this run wrote." in first
    assert code == 0 and source.calls == []
    assert row(second) == [
        "ZZZT", "US", "2025-08-28..2025-09-03", "0", "0", "0", "2", "1", "-", "0", "1.017..1.017", "-", "0.00%",
        "nothing", "to", "write", "0",
    ]
    assert "0 day(s) written" in second
    assert "the earliest this run wrote" not in second and "need a replay" not in second
    assert 'that has rows to write. "-" here and under splits' in second


@pytest.mark.parametrize("close, verdict", [
    ("0.79996", VERDICT_OUT_OF_RANGE),  # stored as 0.8000; the check is made before that
    ("0.8", VERDICT_WRITE),
    ("1.25", VERDICT_WRITE),
    ("1.25004", VERDICT_OUT_OF_RANGE),  # stored as 1.2500
])
def test_the_range_is_tested_on_the_close_before_it_is_rounded(db_session, close, verdict):
    _trade(db_session, price="1")

    report = _fill(db_session, _Source(ZZZT=close))

    assert _line(report, "ZZZT").verdict == verdict
    assert (_closes(db_session) == {}) is (verdict == VERDICT_OUT_OF_RANGE)


def _racing(db, source, **row):
    """A source that lets someone else store a close while it is asked."""
    def fetch(key, period):
        db.add(PriceHistory(symbol="ZZZT", market="US", currency="USD", source="manual", **row))
        db.commit()
        return source(key, period)
    return fetch


def test_a_close_stored_meanwhile_on_a_trade_day_is_what_the_trade_is_checked_against(db_session):
    """The plan saw no close on the buy's day and the source's agrees with the buy. Someone stores another close
    for that day first: the insert keeps theirs, and theirs is far from the buy. Nothing of this run stays."""
    _trade(db_session)
    fetch = _racing(db_session, _Source(ZZZT="15.25"), date=date(2025, 8, 28), close=Decimal("30"))

    report = _fill(db_session, fetch)

    assert _closes(db_session) == {("ZZZT", "US", date(2025, 8, 28)): (Decimal("30"), "USD", "manual")}
    line = _line(report, "ZZZT")
    assert (line.verdict, line.out_of_range, line.ratio_max, line.written) == (
        VERDICT_OUT_OF_RANGE, 1, Decimal("2.000"), 0
    )
    assert line.note == "a close stored during the run was kept"
    assert (report.days_written, report.replay_from) == (0, None)


def test_a_close_stored_meanwhile_that_agrees_is_kept_and_counts_for_the_move(db_session):
    _trade(db_session)
    fetch = _racing(db_session, _Source(ZZZT="15.25"), date=date(2025, 8, 28), close=Decimal("15.5"))

    report = _fill(db_session, fetch)

    assert _closes(db_session)[("ZZZT", "US", date(2025, 8, 28))] == (Decimal("15.5"), "USD", "manual")
    line = _line(report, "ZZZT")
    assert (line.verdict, line.written, line.days_found, report.days_written) == (VERDICT_WRITE, 11, 11, 11)
    assert (line.ratio_max, line.max_change) == (Decimal("1.033"), Decimal("1.61"))  # 15.5 / 15, 15.5 -> 15.25
    assert report.replay_from == date(2025, 8, 29)  # the earliest day this run wrote, not the earliest planned


def test_a_close_of_the_same_value_stored_meanwhile_is_not_this_run_s_row(db_session):
    """Someone stores the very value this run would have written, on the earliest day. The insert reports it as
    not written: it is not counted, and the replay day is the earliest day this run did write."""
    _trade(db_session)
    fetch = _racing(db_session, _Source(ZZZT="15.25"), date=date(2025, 8, 28), close=Decimal("15.25"))

    report = _fill(db_session, fetch)

    assert _closes(db_session)[("ZZZT", "US", date(2025, 8, 28))] == (Decimal("15.25"), "USD", "manual")
    line = _line(report, "ZZZT")
    assert (line.verdict, line.written, line.days_needed, report.days_written) == (VERDICT_WRITE, 11, 11, 11)
    assert report.replay_from == date(2025, 8, 29)
    assert line.note == "a close stored during the run was kept"


def test_a_close_stored_meanwhile_is_judged_as_stored_even_when_it_equals_the_rounded_plan(db_session):
    """The source's close is 0.8 times the buy exactly and passes before rounding. Someone stores that close
    rounded to four places first: the row is theirs, and against it the buy is just below the range."""
    _trade(db_session, price="1.0003")
    fetch = _racing(db_session, _Source(ZZZT="0.80024"), date=date(2025, 8, 28), close=Decimal("0.8002"))

    report = _fill(db_session, fetch)

    assert _closes(db_session) == {("ZZZT", "US", date(2025, 8, 28)): (Decimal("0.8002"), "USD", "manual")}
    line = _line(report, "ZZZT")
    assert (line.verdict, line.out_of_range, line.written, report.days_written) == (VERDICT_OUT_OF_RANGE, 1, 0, 0)


def test_the_same_close_without_a_competing_row_is_written(db_session):
    _trade(db_session, price="1.0003")

    report = _fill(db_session, _Source(ZZZT="0.80024"))

    assert (_line(report, "ZZZT").verdict, report.days_written) == (VERDICT_WRITE, 12)


# ---- an answer that cannot be read one way only ----


@pytest.mark.parametrize("splits, rows, reason", [
    ([(date(2025, 9, 10), Decimal("2")), (date(2025, 9, 10), Decimal("2"))], None, "duplicate split date"),
    ([(date(2025, 9, 10), Decimal("2")), (date(2025, 9, 10), Decimal("3"))], None, "duplicate split date"),
    ([(date(2025, 9, 10), Decimal("Infinity"))], None, "bad split ratio"),
    ([(date(2025, 9, 10), float("nan"))], None, "bad split ratio"),
    ([(date(2025, 9, 10), Decimal("-2"))], None, "bad split ratio"),
    ([], [date(2025, 9, 3)], "duplicate bar date"),
])
def test_an_ambiguous_answer_is_not_used(db_session, splits, rows, reason):
    """A split that is there twice would be multiplied twice: 2-for-1 would read as 4-for-1 on every earlier
    day. The trade is after the split, so the check against the trades would not see it."""
    _trade(db_session, day=date(2025, 9, 11))
    _trade(db_session, "QQQXZZ", price="20")
    bars = [_bar("ZZZT", day) for day in _weekdays()] + [_bar("ZZZT", day) for day in rows or []]
    source = _Source({("ZZZT", "US"): SymbolHistory(rows=bars, splits=splits)}, QQQXZZ="20.25")

    report = _fill(db_session, source)

    line = _line(report, "ZZZT")
    assert (line.verdict, line.failure, line.written) == (VERDICT_FAILED, reason, 0)
    assert _days(db_session, "ZZZT") == [] and _days(db_session, "QQQXZZ") == MARKET_DAYS


def test_a_value_that_is_no_finite_number_is_a_missing_value(db_session):
    _trade(db_session)
    bars = {day: _bar("ZZZT", day) for day in _weekdays()}
    bars[date(2025, 9, 3)] = _bar("ZZZT", date(2025, 9, 3), "Infinity")
    bars[date(2025, 9, 4)] = QuoteRow(
        symbol="ZZZT", market="US", date=date(2025, 9, 4), open=float("nan"), high=Decimal("Infinity"),
        low=Decimal("-Infinity"), close=float("nan"), volume=None, currency="USD",
    )
    bars[date(2025, 9, 5)] = QuoteRow(
        symbol="ZZZT", market="US", date=date(2025, 9, 5), open=float("inf"), high=float("nan"), low=None,
        close=Decimal("15.25"), volume=float("inf"), currency="USD",
    )

    report = _fill(db_session, _Source({("ZZZT", "US"): SymbolHistory(rows=list(bars.values()), splits=[])}))

    line = _line(report, "ZZZT")
    assert (line.verdict, line.days_found, line.days_without_close) == (VERDICT_WRITE, 10, 2)
    assert date(2025, 9, 3) not in _days(db_session, "ZZZT") and date(2025, 9, 4) not in _days(db_session, "ZZZT")
    [row] = db_session.query(PriceHistory).filter(PriceHistory.date == date(2025, 9, 5)).all()
    assert (Decimal(str(row.close)), row.open, row.high, row.low, row.volume) == (
        Decimal("15.25"), None, None, None, None
    )


# ---- the same split on two dates ----


def _recorded_split(db, day, ratio="3"):
    db.add(CorporateAction(
        symbol="ZZZT", market="US", effective_date=day, action_type="SPLIT", ratio=Decimal(ratio),
        source="manual", source_event_key=f"0000-test-split-{day.isoformat()}",
    ))
    db.commit()


@pytest.mark.parametrize("recorded", [date(2025, 9, 11), date(2025, 9, 9), date(2025, 9, 5), date(2025, 9, 15)])
def test_a_recorded_split_a_few_days_off_the_source_s_date_stops_the_symbol(db_session, recorded):
    """With the action a day late, the split day itself would be stored at a third; a day early, the day before
    at three times. The buy is on the same wrong basis as its close, so the check against it passes."""
    _trade(db_session, quantity="4", price="90")
    _recorded_split(db_session, recorded)
    source = _Source({("ZZZT", "US"): _split_history("ZZZT", date(2025, 9, 10), "3", "30.5", "31")})

    report = _fill(db_session, source)

    line = _line(report, "ZZZT")
    assert (line.verdict, line.out_of_range, line.written) == (VERDICT_SPLIT_DATE, 0, 0)
    assert line.note == f"source 2025-09-10, ledger {recorded.isoformat()}"
    assert _closes(db_session) == {}


@pytest.mark.parametrize("recorded, ratio", [
    (date(2025, 9, 2), "3"),    # eight days off: another event, left to the rule
    (date(2025, 9, 11), "2"),   # another ratio: another event
])
def test_an_action_that_is_not_the_source_s_split_is_left_to_the_rule(db_session, recorded, ratio):
    _trade(db_session, quantity="4", price="90")
    _recorded_split(db_session, recorded, ratio)
    source = _Source({("ZZZT", "US"): _split_history("ZZZT", date(2025, 9, 10), "3", "30.5", "31")})

    report = _fill(db_session, source)

    line = _line(report, "ZZZT")
    assert line.verdict == VERDICT_WRITE and line.splits_restored == 2 and line.note is None
    assert report.large_moves  # two basis changes that do not cancel: the series shows them


@pytest.mark.parametrize("recorded, verdict", [
    (date(2025, 9, 11), VERDICT_SPLIT_DATE),   # a day off: the guard has to see that the two are one event
    (date(2025, 9, 10), VERDICT_WRITE),        # the same day: they cancel
])
def test_a_small_ratio_is_compared_at_the_places_the_ledger_keeps(db_session, recorded, verdict):
    """One new share for 600. The table keeps 0.00166667, the source says 0.0016666666666666668: two parts in a
    million apart, and the same ratio."""
    _trade(db_session, quantity="6000", price="0.05")
    _recorded_split(db_session, recorded, "0.00166667")
    history = _split_history("ZZZT", date(2025, 9, 10), "0.0016666666666666668", "30.5", "30.5")

    report = _fill(db_session, _Source({("ZZZT", "US"): history}))

    line = _line(report, "ZZZT")
    assert line.verdict == verdict
    if verdict == VERDICT_WRITE:
        assert (line.splits_restored, report.large_moves) == (0, [])
    else:
        assert line.note == "source 2025-09-10, ledger 2025-09-11" and _closes(db_session) == {}


def test_a_recorded_ratio_stored_at_eight_places_is_the_source_s_ratio(db_session):
    """One new share for three: the table keeps 0.33333333, the source says 0.3333333333333333."""
    _trade(db_session, quantity="30", price="2")
    _recorded_split(db_session, date(2025, 9, 10), "0.33333333")
    history = _split_history("ZZZT", date(2025, 9, 10), "0.3333333333333333", "6.1", "6.2")

    report = _fill(db_session, _Source({("ZZZT", "US"): history}))

    line = _line(report, "ZZZT")
    assert (line.verdict, line.splits_restored) == (VERDICT_WRITE, 0)


# ---- one symbol's error, and a run that stops ----


def test_an_error_while_one_symbol_is_written_is_listed_and_the_next_symbol_is_written(db_session, monkeypatch):
    for symbol in ("QQQXZZ", "ZZZT"):
        _trade(db_session, symbol)
    insert = close_fill._insert_missing_rows

    def failing(db, rows):
        written = insert(db, rows)  # the rows are in the transaction when the error comes
        if rows[0]["symbol"] == "QQQXZZ":
            raise RuntimeError("QQQXZZ 15.25")
        return written

    monkeypatch.setattr(close_fill, "_insert_missing_rows", failing)

    report = _fill(db_session, _Source(ZZZT="15.25", QQQXZZ="15.25"))

    assert [(line.symbol, line.verdict, line.failure, line.written) for line in report.symbols] == [
        ("QQQXZZ", VERDICT_FAILED, "RuntimeError", 0), ("ZZZT", VERDICT_WRITE, None, 12),
    ]
    assert _days(db_session, "QQQXZZ") == [] and _days(db_session, "ZZZT") == MARKET_DAYS
    assert report.days_written == 12


def test_an_error_while_one_symbol_is_read_is_listed_and_the_next_symbol_is_written(db_session, monkeypatch):
    _trade(db_session, "QQQXZZ", day=date(2025, 8, 29))
    _trade(db_session, "ZZZT")
    period = close_fill.period_covering

    def failing(first, today):  # the plan of the symbol first traded on the 29th
        if first == date(2025, 8, 29):
            raise ArithmeticError("QQQXZZ")
        return period(first, today)

    monkeypatch.setattr(close_fill, "period_covering", failing)
    # ZZZT's answer holds a row that is no bar at all.
    source = _Source({("ZZZT", "US"): SymbolHistory(rows=[object()], splits=[])})
    _trade(db_session, "WWWTZZ")
    source.histories[("WWWTZZ", "US")] = SymbolHistory(rows=[_bar("WWWTZZ", day) for day in _weekdays()], splits=[])

    report = _fill(db_session, source)

    assert [(line.symbol, line.verdict, line.failure) for line in report.symbols] == [
        ("QQQXZZ", VERDICT_FAILED, "ArithmeticError"), ("WWWTZZ", VERDICT_WRITE, None),
        ("ZZZT", VERDICT_FAILED, "AttributeError"),
    ]
    assert _line(report, "QQQXZZ").held_from is None
    assert _days(db_session, "WWWTZZ") == MARKET_DAYS and len(_closes(db_session)) == 12


def test_a_run_that_stops_between_two_symbols_keeps_the_first_and_a_second_run_fills_the_rest(db_session):
    _trade(db_session, "QQQXZZ", day=date(2025, 8, 28), price="20")
    _trade(db_session, "ZZZT", day=date(2025, 9, 2))
    good = _Source(ZZZT="15.25", QQQXZZ="20.25")

    def stopping(key, period):
        if key[0] == "ZZZT":
            raise KeyboardInterrupt
        return good(key, period)

    with pytest.raises(KeyboardInterrupt):
        _fill(db_session, stopping)
    assert _days(db_session, "QQQXZZ") == MARKET_DAYS and _days(db_session, "ZZZT") == []

    report = _fill(db_session, good)

    assert _days(db_session, "ZZZT") == MARKET_DAYS[2:]
    assert [(line.symbol, line.verdict, line.written) for line in report.symbols] == [
        ("QQQXZZ", VERDICT_NOTHING, 0), ("ZZZT", VERDICT_WRITE, 10),
    ]
    # This run only knows its own rows: the first run's earlier day is the owner's to remember.
    assert report.replay_from == date(2025, 9, 2)


@pytest.mark.parametrize("pause", [float("nan"), float("inf"), -1.0])
def test_a_pause_that_is_no_usable_number_is_refused_before_anything_is_done(db_session, pause):
    _trade(db_session)
    source = _Source(ZZZT="15.25")

    with pytest.raises(ValueError):
        _fill(db_session, source, pause=pause)

    assert source.calls == [] and _closes(db_session) == {}


@pytest.mark.parametrize("pause", ["nan", "inf", "-inf", "-1"])
def test_the_command_refuses_such_a_pause(db_session, capsys, pause):
    _trade(db_session)
    source = _Source(ZZZT="15.25")

    code, _out, err = _cli(db_session, ["fill-history-closes", f"--pause={pause}"], source, capsys)

    assert code == 2 and "--pause" in err
    assert source.calls == [] and _closes(db_session) == {}


def test_the_command_lists_what_stopped_each_symbol(db_session, capsys):
    _trade(db_session, "QQQXZZ")
    _trade(db_session, "QQQXZZ", day=date(2025, 8, 30), type_=SELL, quantity="2", price="15.2")
    _trade(db_session, "ZZZT", quantity="4", price="90")
    _recorded_split(db_session, date(2025, 9, 11))
    _trade(db_session, "WWWTZZ", quantity="10")
    _trade(db_session, "WWWTZZ", day=date(2025, 9, 9), type_=SELL, quantity="9.9999", price="15.2")
    _trade(db_session, "WWWTZZ", day=date(2025, 9, 9), type_=SELL, quantity="0.0001", price="0",
           adjustment_kind="rounding_residue")
    source = _Source(
        {("ZZZT", "US"): _split_history("ZZZT", date(2025, 9, 10), "3", "30.5", "31")},
        QQQXZZ="15.25", WWWTZZ="15.25",
    )

    code, out, _err = _cli(db_session, ["fill-history-closes"], source, capsys)

    assert code == 0
    lines = out.splitlines()
    assert next(line for line in lines if line.startswith("QQQXZZ")).split() == [
        "QQQXZZ", "US", "2025-08-28..2025-09-15", "12", "12", "0", "2", "1", "1", "0", "1.017..1.017", "0", "-",
        "unverifiable", "0",
    ]
    assert (
        "unverifiable, nothing written (a trade could not be compared with a close): "
        "QQQXZZ US (1 trade(s) not compared, first 2025-08-30: no close that day)"
    ) in out
    assert next(line for line in lines if line.startswith("ZZZT")).split()[-4:] == ["split", "date", "differs", "0"]
    assert "ZZZT US (source 2025-09-10, ledger 2025-09-11)" in out
    assert next(line for line in lines if line.startswith("WWWTZZ")).split()[6:9] == ["2", "2", "0"]
    assert (
        "note: 1 adjustment row(s) not compared (adjustment_kind is set: bookkeeping, no trade): WWWTZZ US (1)"
    ) in out
    assert "replay from the earliest day of all the runs" in out
    assert _days(db_session, "QQQXZZ") == [] and _days(db_session, "ZZZT") == []
