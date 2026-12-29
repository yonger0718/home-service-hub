"""Unit tests for the warrant close fill (``fill-warrant-closes``).

Every code, name, quantity, price, close and date here is invented. The exchange is always a fake: no test asks
the network. Prices are chosen so that a trade lies within the low and high of its day, unless the test is about
the check that compares them.
"""

from __future__ import annotations

import json
import logging
import os
import stat
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.cli.broker_sync import main as cli_main
from app.models.portfolio import PositionSide, Transaction, TransactionType
from app.models.price_history import PriceHistory
from app.services.broker_sync import warrant_close_fill
from app.services.broker_sync.close_fill import (
    NO_CLOSE,
    NO_PRICE,
    OTHER_CURRENCY,
    VERDICT_FAILED,
    VERDICT_NOT_FOUND,
    VERDICT_NOTHING,
    VERDICT_OUT_OF_RANGE,
    VERDICT_UNVERIFIABLE,
    VERDICT_WRITE,
    NotFillable,
)
from app.services.broker_sync.warrant_close_fill import (
    BULL_BEAR,
    MARKET_CLOSED,
    NOT_LISTED,
    NO_RANGE,
    OTHER_EXCHANGE,
    SOURCE,
    VERDICT_IDENTITY,
    fill_warrant_closes,
)
from app.services import twse_warrant_report
from app.services.twse_warrant_report import (
    KIND_CALL,
    KIND_PUT,
    REPORT_TYPE,
    CacheDirUnusable,
    ReportCache,
    ReportUnusable,
    WarrantReport,
    WarrantRow,
    roc_day,
)

BUY, SELL = TransactionType.BUY, TransactionType.SELL
# Tuesday 2025-09-16, noon in Taipei: Monday the 15th is the last day taken.
NOW = datetime(2025, 9, 16, 4, 0, tzinfo=timezone.utc)
TODAY = date(2025, 9, 16)

NAME = "虛構甲測試41購01"      # a call's name used as the ledger's symbol
CODE = "039901"               # the code the exchange lists it under
PUT_NAME = "虛構乙測試41售01"
PUT_CODE = "03990P"
OTHER = "虛構丙測試42購01"
OTHER_CODE = "039903"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """No test of this file may reach the exchange, whatever it forgets to fake."""
    def refuse(*args, **kwargs):
        raise AssertionError("a test asked the network")

    monkeypatch.setattr(twse_warrant_report.requests, "get", refuse)


def _d(day: int) -> date:
    return date(2025, 9, day)


def _trade(db, symbol=NAME, *, day=_d(8), type_=BUY, quantity="1000", price="1.45", market="TW",
           currency="TWD", side=PositionSide.LONG, adjustment_kind=None, instrument_type=None) -> Transaction:
    row = Transaction(
        broker="TW_CATHAY", symbol=symbol, market=market, type=type_, position_side=side,
        quantity=Decimal(quantity), price=Decimal(price), currency=currency, fee=Decimal("0"), tax=Decimal("0"),
        adjustment_kind=adjustment_kind, instrument_type=instrument_type,
        trade_date=datetime(day.year, day.month, day.day, tzinfo=timezone.utc),
    )
    db.add(row)
    db.commit()
    return row


def _held(db, symbol=NAME, *, first=8, last=12, buy="1.45", sell="1.55", **kwargs) -> None:
    """Bought on the first day, sold in full on the last: held at the close from the first to the day before."""
    _trade(db, symbol, day=_d(first), price=buy, **kwargs)
    _trade(db, symbol, day=_d(last), type_=SELL, price=sell, **kwargs)


def _row(code=CODE, name=NAME, close="1.50", *, low=None, high=None, volume=20000) -> WarrantRow:
    """A warrant's row of one day; ``close=None``: listed, did not trade."""
    if close is None:
        return WarrantRow(code=code, name=name, open=None, high=None, low=None, close=None, volume=0,
                          turnover=Decimal("0"))
    value = Decimal(close)
    return WarrantRow(
        code=code, name=name, open=value, high=Decimal(high) if high else value + Decimal("0.10"),
        low=Decimal(low) if low else value - Decimal("0.10"), close=value, volume=volume,
        turnover=value * volume,
    )


FILLER = WarrantRow(code="039999", name="虛構填充測試49購09", open=Decimal("3"), high=Decimal("3"),
                    low=Decimal("3"), close=Decimal("3"), volume=1000, turnover=Decimal("3000"))


class _Exchange:
    """A fake of the exchange: the same rows on every weekday unless a day says otherwise, and a record of what
    was asked. ``days``: {(day, kind): rows | Exception | [answer per call]}; ``closed``: days without a row."""

    def __init__(self, calls=(), puts=(), *, days=None, closed=()):
        self.default = {KIND_CALL: [*calls, FILLER], KIND_PUT: [*puts, FILLER]}
        self.days = dict(days or {})
        self.closed = set(closed)
        self.asked: list[tuple[date, str]] = []

    def __call__(self, day, kind):
        self.asked.append((day, kind))
        answer = self.days.get((day, kind))
        if isinstance(answer, tuple):  # a script: one entry per call
            script = list(answer)
            answer = script.pop(0)
            self.days[(day, kind)] = tuple(script) if script else answer
        if isinstance(answer, Exception):
            raise answer
        if answer is not None:
            return WarrantReport(day=day, kind=kind, rows=list(answer))
        if day in self.closed or day.weekday() >= 5:
            return WarrantReport(day=day, kind=kind, rows=[])
        return WarrantReport(day=day, kind=kind, rows=list(self.default[kind]))


def _closes(db) -> dict[tuple[str, str, date], tuple]:
    db.expire_all()
    return {
        (row.symbol, row.market, row.date): (Decimal(str(row.close)), row.currency, row.source)
        for row in db.query(PriceHistory)
    }


def _days(db, symbol=NAME) -> list[date]:
    return sorted(day for (name, _market, day) in _closes(db) if name == symbol)


def _fill(db, exchange, **kwargs):
    kwargs.setdefault("now", NOW)
    kwargs.setdefault("sleep", lambda seconds: None)
    return fill_warrant_closes(db, fetch=exchange, **kwargs)


def _line(report, symbol=NAME):
    [line] = [line for line in report.symbols if line.symbol == symbol]
    return line


# ---- which symbols, which days, which reports ----


def test_a_warrant_recorded_by_name_gets_the_closes_of_its_held_days_under_the_ledger_s_symbol(db_session):
    _held(db_session)
    exchange = _Exchange([_row()])

    report = _fill(db_session, exchange)

    # Held at the close from the buy to the day before the sale; the sale's day is asked for the check only.
    assert _days(db_session) == [_d(8), _d(9), _d(10), _d(11)]
    assert set(_closes(db_session).values()) == {(Decimal("1.5"), "TWD", SOURCE)}
    assert exchange.asked == [(_d(day), KIND_CALL) for day in (8, 9, 10, 11, 12)]
    line = _line(report)
    assert (line.verdict, line.days_needed, line.days_found, line.written) == (VERDICT_WRITE, 4, 4, 4)
    assert (line.trades, line.compared, line.not_compared, line.out_of_range) == (2, 2, 0, 0)
    assert line.listed_as == (CODE, NAME)
    assert (report.days_written, report.replay_from, report.reports_asked) == (4, _d(8), 5)


def test_the_row_keeps_the_day_s_prices_volume_and_turnover_and_nothing_else_of_the_report(db_session):
    _held(db_session, first=8, last=9)
    exchange = _Exchange([_row(close="1.50", low="1.40", high="1.62", volume=7000), _row(OTHER_CODE, OTHER, "9")])

    _fill(db_session, exchange)

    [stored] = db_session.query(PriceHistory).all()
    assert (stored.symbol, stored.market, stored.date) == (NAME, "TW", _d(8))
    assert (stored.open, stored.high, stored.low, stored.close) == (
        Decimal("1.5"), Decimal("1.62"), Decimal("1.4"), Decimal("1.5")
    )
    assert (stored.volume, stored.turnover) == (7000, Decimal("10500"))


def test_a_code_of_digits_asks_the_call_report_a_code_with_a_letter_asks_both(db_session):
    _held(db_session, CODE)
    _held(db_session, PUT_CODE, buy="0.52", sell="0.48")
    exchange = _Exchange([_row()], [_row(PUT_CODE, PUT_NAME, "0.50")])

    report = _fill(db_session, exchange)

    assert _days(db_session, CODE) == _days(db_session, PUT_CODE) == [_d(8), _d(9), _d(10), _d(11)]
    # One request per day and category, shared by the two warrants.
    assert sorted(exchange.asked) == sorted(
        (_d(day), kind) for day in (8, 9, 10, 11, 12) for kind in (KIND_CALL, KIND_PUT)
    )
    assert _line(report, PUT_CODE).listed_as == (PUT_CODE, PUT_NAME)
    assert _line(report, CODE).verdict == _line(report, PUT_CODE).verdict == VERDICT_WRITE


def test_a_put_recorded_by_name_asks_the_put_report_only(db_session):
    _held(db_session, PUT_NAME, buy="0.52", sell="0.48")
    exchange = _Exchange(puts=[_row(PUT_CODE, PUT_NAME, "0.50")])

    _fill(db_session, exchange)

    assert {kind for _day, kind in exchange.asked} == {KIND_PUT}
    assert len(_days(db_session, PUT_NAME)) == 4


def test_a_name_is_matched_whatever_its_width_and_spacing(db_session):
    _held(db_session)
    exchange = _Exchange([_row(name="虛構甲測試４１購０１ ")])

    report = _fill(db_session, exchange)

    assert _line(report).verdict == VERDICT_WRITE and len(_days(db_session)) == 4


def test_what_is_no_warrant_is_not_looked_at(db_session):
    _held(db_session)
    _trade(db_session, "2330", price="600")                          # a share
    _trade(db_session, "00631L", price="200")                        # a fund: six characters, not 03 to 08
    _trade(db_session, "ZZZT", market="US", currency="USD", price="15")
    _trade(db_session, "虛構公司", price="50")                         # a name that is no warrant's
    exchange = _Exchange([_row()])

    report = _fill(db_session, exchange)

    assert [line.symbol for line in report.symbols] == [NAME]


def test_a_row_stamped_as_a_warrant_and_a_named_symbol_are_taken_whatever_they_look_like(db_session):
    _held(db_session, "W1", instrument_type="上市認購(售)權證")
    _held(db_session, "W2")
    exchange = _Exchange([_row("W1", "虛構丁測試41購05"), _row("W2", "虛構戊測試41購06")])

    assert [line.symbol for line in _fill(db_session, exchange, dry_run=True).symbols] == ["W1"]
    report = _fill(db_session, exchange, only=["w2"])

    assert [line.symbol for line in report.symbols] == ["W2"]
    assert _line(report, "W2").verdict == VERDICT_WRITE
    assert {kind for _day, kind in exchange.asked} == {KIND_CALL, KIND_PUT}


def test_only_and_skip_name_ledger_symbols(db_session):
    _held(db_session)
    _held(db_session, OTHER, buy="0.62", sell="0.66")
    exchange = _Exchange([_row(), _row(OTHER_CODE, OTHER, "0.64")])

    report = _fill(db_session, exchange, skip=[OTHER], only=[NAME, OTHER, "039777"])

    assert [line.symbol for line in report.symbols] == [NAME]
    assert (report.skipped, report.not_in_ledger) == ([OTHER], ["039777"])
    assert _days(db_session, OTHER) == []


def test_never_the_current_day_and_no_weekend(db_session):
    _trade(db_session, day=_d(11))   # a Thursday; still held on Tuesday the 16th, the current day
    exchange = _Exchange([_row()])

    _fill(db_session, exchange)

    assert _days(db_session) == [_d(11), _d(12), _d(15)]
    assert sorted(day for day, _kind in exchange.asked) == [_d(11), _d(12), _d(15)]


def test_a_day_the_market_did_not_trade_is_not_owed_a_close(db_session):
    _held(db_session)
    exchange = _Exchange([_row()], closed=[_d(10)])

    report = _fill(db_session, exchange)

    assert _days(db_session) == [_d(8), _d(9), _d(11)]
    line = _line(report)
    assert (line.verdict, line.days_needed, line.days_found) == (VERDICT_WRITE, 3, 3)
    assert report.days_closed == 1


def test_a_stored_close_is_never_changed_and_its_day_is_not_asked(db_session):
    _held(db_session)
    db_session.add(PriceHistory(symbol=NAME, market="TW", date=_d(9), close=Decimal("1.47"), currency="TWD",
                                source="manual"))
    db_session.commit()
    exchange = _Exchange([_row()])

    report = _fill(db_session, exchange)

    assert _closes(db_session)[(NAME, "TW", _d(9))] == (Decimal("1.47"), "TWD", "manual")
    assert _d(9) not in [day for day, _kind in exchange.asked]
    assert (_line(report).written, _line(report).days_needed) == (3, 3)


# ---- what the report does not have ----


def test_a_held_day_the_report_does_not_list_the_warrant_on_gets_no_row(db_session):
    _held(db_session)
    exchange = _Exchange([_row()], days={(_d(10), KIND_CALL): [FILLER]})

    report = _fill(db_session, exchange)

    assert _days(db_session) == [_d(8), _d(9), _d(11)]
    line = _line(report)
    assert (line.verdict, line.days_needed, line.days_found, line.days_not_listed) == (VERDICT_WRITE, 4, 3, 1)


def test_a_day_without_a_trade_has_no_close_and_nothing_is_written_for_it(db_session):
    _held(db_session)
    exchange = _Exchange([_row()], days={(_d(9), KIND_CALL): [_row(close=None), FILLER]})

    report = _fill(db_session, exchange)

    assert _days(db_session) == [_d(8), _d(10), _d(11)]
    line = _line(report)
    assert (line.verdict, line.days_found, line.days_without_close, line.days_not_listed) == (VERDICT_WRITE, 3, 1, 0)


def test_a_warrant_no_report_lists_stays_without_a_price(db_session):
    _held(db_session)
    exchange = _Exchange([_row(OTHER_CODE, OTHER)])

    report = _fill(db_session, exchange)

    assert _closes(db_session) == {}
    line = _line(report)
    assert (line.verdict, line.failure, line.days_needed, line.days_found, line.written) == (
        VERDICT_NOT_FOUND, None, 4, 0, 0
    )
    assert line.listed_as is None and report.replay_from is None


def test_a_code_of_the_other_exchange_and_a_bull_contract_are_listed_and_not_asked(db_session):
    _held(db_session, "709901")
    _held(db_session, "虛構甲測試41牛01")
    exchange = _Exchange([_row()])

    report = _fill(db_session, exchange)

    assert exchange.asked == [] and _closes(db_session) == {}
    assert (_line(report, "709901").verdict, _line(report, "709901").failure) == (VERDICT_NOT_FOUND, OTHER_EXCHANGE)
    assert (_line(report, "虛構甲測試41牛01").verdict, _line(report, "虛構甲測試41牛01").failure) == (
        VERDICT_NOT_FOUND, BULL_BEAR
    )
    assert _line(report, "709901").asked is False


# ---- the check ----


@pytest.mark.parametrize("price, verdict", [("1.40", VERDICT_WRITE), ("1.60", VERDICT_WRITE),
                                            ("1.39", VERDICT_OUT_OF_RANGE), ("1.61", VERDICT_OUT_OF_RANGE)])
def test_a_trade_has_to_lie_within_the_low_and_high_of_its_day_both_ends_included(db_session, price, verdict):
    _held(db_session, buy=price)
    exchange = _Exchange([_row(close="1.50", low="1.40", high="1.60")])

    report = _fill(db_session, exchange)

    line = _line(report)
    assert line.verdict == verdict
    assert (_closes(db_session) == {}) is (verdict == VERDICT_OUT_OF_RANGE)
    assert line.out_of_range_days == (() if verdict == VERDICT_WRITE else (_d(8),))


def test_one_trade_outside_the_range_and_nothing_is_written_for_the_symbol(db_session):
    _held(db_session, sell="2.40")     # the sale is far above the day's high
    _held(db_session, OTHER, buy="0.62", sell="0.66")
    exchange = _Exchange([_row(), _row(OTHER_CODE, OTHER, "0.64")])

    report = _fill(db_session, exchange)

    assert _days(db_session) == [] and len(_days(db_session, OTHER)) == 4
    line = _line(report)
    assert (line.verdict, line.compared, line.out_of_range, line.out_of_range_days, line.written) == (
        VERDICT_OUT_OF_RANGE, 2, 1, (_d(12),), 0
    )
    assert (line.ratio_min, line.ratio_max) == (Decimal("0.625"), Decimal("1.034"))
    assert report.replay_from == _d(8)   # the other symbol's


@pytest.mark.parametrize(
    "change, reason",
    [
        (lambda db, exchange: exchange.days.update({(_d(12), KIND_CALL): [FILLER]}), NOT_LISTED),
        (lambda db, exchange: exchange.days.update({(_d(12), KIND_CALL): [_row(close=None), FILLER]}), NO_CLOSE),
        (lambda db, exchange: exchange.closed.add(_d(12)), MARKET_CLOSED),
        (lambda db, exchange: _trade(db, day=_d(9), price="0"), NO_PRICE),
        (lambda db, exchange: _trade(db, day=_d(9), currency="USD"), OTHER_CURRENCY),
    ],
)
def test_a_trade_that_cannot_be_set_against_a_report_stops_the_symbol(db_session, change, reason):
    _held(db_session)
    exchange = _Exchange([_row()])
    change(db_session, exchange)

    report = _fill(db_session, exchange)

    line = _line(report)
    assert (line.verdict, line.not_compared, line.not_compared_reason) == (VERDICT_UNVERIFIABLE, 1, reason)
    assert _closes(db_session) == {}


def test_an_adjustment_row_is_no_trade(db_session):
    _held(db_session)
    _trade(db_session, day=_d(10), type_=SELL, quantity="0.0001", price="0", adjustment_kind="rounding_residue")
    exchange = _Exchange([_row()])

    report = _fill(db_session, exchange)

    line = _line(report)
    assert (line.verdict, line.trades, line.adjustments, line.not_compared) == (VERDICT_WRITE, 2, 1, 0)


def test_a_stored_row_without_low_and_high_is_checked_by_the_ratio(db_session):
    _held(db_session)
    _held(db_session, OTHER, buy="0.62", sell="0.66")
    for symbol, close in ((NAME, "2.80"), (OTHER, "1.30")):   # 2.80 / 1.45 = 1.93, 1.30 / 0.62 = 2.10
        db_session.add(PriceHistory(symbol=symbol, market="TW", date=_d(8), close=Decimal(close), currency="TWD",
                                    source="manual"))
    db_session.commit()
    exchange = _Exchange([_row(), _row(OTHER_CODE, OTHER, "0.64")])

    report = _fill(db_session, exchange)

    assert (_line(report).verdict, _line(report, OTHER).verdict) == (VERDICT_WRITE, VERDICT_OUT_OF_RANGE)
    assert _line(report, OTHER).ratio_max == Decimal("2.097")


@pytest.mark.parametrize("high, low", [("1.60", None), (None, "0.50")])
def test_a_stored_row_with_one_end_of_its_range_is_set_against_nothing(db_session, high, low):
    """The ratio is for a stored row with neither end. With one end the trade could be outside the known end and
    still pass the ratio, so it is not compared at all and the symbol is not written."""
    _held(db_session)
    db_session.add(PriceHistory(
        symbol=NAME, market="TW", date=_d(8), close=Decimal("1.50"), currency="TWD", source="manual",
        high=Decimal(high) if high else None, low=Decimal(low) if low else None,
    ))
    db_session.commit()
    exchange = _Exchange([_row()])

    report = _fill(db_session, exchange)

    line = _line(report)
    assert (line.verdict, line.not_compared, line.not_compared_reason) == (VERDICT_UNVERIFIABLE, 1, NO_RANGE)
    assert _days(db_session) == [_d(8)]     # the stored row only


@pytest.mark.parametrize("high, low", [(None, "1.40"), ("1.60", None), (None, None)])
def test_a_report_row_with_a_close_and_no_whole_range_is_never_checked_by_the_ratio(db_session, high, low):
    """The reader refuses such a row. Should a report from anywhere else carry one: a trade at 1.20 against a
    close of 1.50 is within the ratio, and below the known low of 1.40. No ratio decides, nothing is written."""
    _held(db_session, buy="1.20")
    half = WarrantRow(code=CODE, name=NAME, open=None, high=Decimal(high) if high else None,
                      low=Decimal(low) if low else None, close=Decimal("1.50"), volume=1000, turnover=Decimal("1500"))
    exchange = _Exchange([_row()], days={(_d(8), KIND_CALL): [half, FILLER]})

    report = _fill(db_session, exchange)

    line = _line(report)
    assert (line.verdict, line.not_compared, line.not_compared_reason, line.written) == (
        VERDICT_UNVERIFIABLE, 1, NO_RANGE, 0
    )
    assert _closes(db_session) == {}


def test_an_answer_whose_row_has_a_close_and_half_a_range_writes_nothing_for_the_symbol(db_session):
    """Through the reader: low 1.40, no high, close 1.50, a ledger trade at 1.20. The day's report is refused,
    the symbol is failed as a whole, and the other symbol's days that need that report are not written either."""
    _held(db_session, buy="1.20")

    def answer(day, kind):
        cells = lambda code, name, o, h, l, c: [code, name, "1,000", "1,500", o, h, l, c]   # noqa: E731
        rows = [cells(f"03{index:04d}", f"虛構填充{index:04d}購01", "3.00", "3.00", "3.00", "3.00")
                for index in range(1000, 1100)]
        rows.append(cells(CODE, NAME, "1.50", "--" if day == _d(8) else "1.60", "1.40", "1.50"))
        return {
            "stat": "OK", "date": day.strftime("%Y%m%d"), "type": REPORT_TYPE[kind],
            "tables": [{
                "title": f"{roc_day(day)} 每日收盤行情(認購權證(不含牛證))",
                "fields": ["證券代號", "證券名稱", "成交股數", "成交金額", "開盤價", "最高價", "最低價", "收盤價"],
                "data": rows,
            }],
        }

    report = _fill(
        db_session, lambda day, kind: twse_warrant_report.parse_warrant_report(answer(day, kind), day, kind)
    )

    line = _line(report)
    assert (line.verdict, line.written) == (VERDICT_FAILED, 0)
    assert "a close without a low and a high" in line.failure
    assert _closes(db_session) == {}


def test_one_symbol_under_two_names_or_two_codes_is_not_written(db_session):
    _held(db_session, CODE)                                  # by code: the name changes on the 10th
    _held(db_session, OTHER, buy="0.62", sell="0.66")        # by name: the code changes on the 10th
    exchange = _Exchange(
        [_row(), _row(OTHER_CODE, OTHER, "0.64")],
        days={(_d(10), KIND_CALL): [_row(name="虛構己測試43購02"), _row("039904", OTHER, "0.64"), FILLER]},
    )

    report = _fill(db_session, exchange)

    assert _closes(db_session) == {}
    for symbol in (CODE, OTHER):
        line = _line(report, symbol)
        assert (line.verdict, line.written, line.listed_as) == (VERDICT_IDENTITY, 0, None)
        assert line.note == "2 different code and name pairs on the asked days"


def test_a_code_in_both_reports_of_one_day_is_not_written(db_session):
    _held(db_session, PUT_CODE, buy="0.52", sell="0.48")
    exchange = _Exchange([_row(PUT_CODE, "虛構庚測試41購07", "0.50")], [_row(PUT_CODE, PUT_NAME, "0.50")])

    report = _fill(db_session, exchange)

    assert _closes(db_session) == {} and _line(report, PUT_CODE).verdict == VERDICT_IDENTITY


# ---- reports that cannot be used ----


def test_a_report_that_cannot_be_read_is_asked_once_more_and_then_stops_the_symbols_of_its_day(db_session):
    _held(db_session)                                         # the 8th to the 12th
    _held(db_session, OTHER, first=10, last=12, buy="0.62", sell="0.66")
    exchange = _Exchange(
        [_row(), _row(OTHER_CODE, OTHER, "0.64")],
        days={(_d(9), KIND_CALL): ReportUnusable("no table with the report's columns")},
    )
    pauses = []

    report = _fill(db_session, exchange, sleep=pauses.append, pause=2.5)

    assert exchange.asked.count((_d(9), KIND_CALL)) == 2
    assert _days(db_session) == [] and _days(db_session, OTHER) == [_d(10), _d(11)]
    line = _line(report)
    assert line.verdict == VERDICT_FAILED
    assert line.failure == "1 day(s) without a usable report, first 2025-09-09: no table with the report's columns"
    assert (report.reports_asked, report.reports_failed) == (5, 1)
    assert pauses == [2.5] * 5   # between the five reports, and once before the second try


def test_a_report_that_is_there_on_the_second_try_is_used(db_session):
    _held(db_session)
    exchange = _Exchange([_row()], days={(_d(9), KIND_CALL): (TimeoutError("secret"), [_row(), FILLER])})

    report = _fill(db_session, exchange)

    assert (_line(report).verdict, len(_days(db_session)), report.reports_failed) == (VERDICT_WRITE, 4, 0)


def test_a_transport_error_is_listed_by_its_class_only(db_session):
    _held(db_session)
    exchange = _Exchange([_row()], days={(_d(9), KIND_CALL): TimeoutError("https://example.invalid/?date=1")})

    report = _fill(db_session, exchange)

    assert _line(report).failure == "1 day(s) without a usable report, first 2025-09-09: TimeoutError"


def test_an_empty_report_is_not_believed_when_the_other_category_traded_that_day(db_session):
    _held(db_session, PUT_CODE, buy="0.52", sell="0.48")
    exchange = _Exchange(puts=[_row(PUT_CODE, PUT_NAME, "0.50")], days={(_d(9), KIND_CALL): []})

    report = _fill(db_session, exchange)

    line = _line(report, PUT_CODE)
    assert (line.verdict, _closes(db_session)) == (VERDICT_FAILED, {})
    assert line.failure.endswith("an empty report for a day the market traded")


def test_an_empty_report_is_not_believed_for_a_day_the_stored_daily_reports_cover(db_session, monkeypatch):
    monkeypatch.setattr(warrant_close_fill, "_TRADING_DAY_ROWS", 2)
    _held(db_session)
    for symbol in ("1101", "1102"):
        db_session.add(PriceHistory(symbol=symbol, market="TW", date=_d(9), close=Decimal("40"), currency="TWD",
                                    source="TWSE"))
    db_session.commit()
    exchange = _Exchange([_row()], closed=[_d(9), _d(10)])

    report = _fill(db_session, exchange)

    # The 10th has no stored report: an empty answer for it is a closed day. The 9th has one: it is not.
    assert (_line(report).verdict, report.reports_failed, report.days_closed) == (VERDICT_FAILED, 1, 1)
    assert _days(db_session) == []


def test_a_report_for_another_day_is_refused(db_session):
    _held(db_session)

    def exchange(day, kind):
        return WarrantReport(day=_d(8), kind=kind, rows=[_row(), FILLER])

    report = _fill(db_session, exchange)

    assert _line(report).verdict == VERDICT_FAILED and _closes(db_session) == {}


def test_a_run_that_would_ask_for_too_many_reports_is_refused_before_the_first_request(db_session):
    _held(db_session)
    exchange = _Exchange([_row()])

    with pytest.raises(NotFillable) as raised:
        _fill(db_session, exchange, max_requests=4)

    assert exchange.asked == [] and _closes(db_session) == {}
    assert "5 report(s) would be asked for, more than the limit of 4" in str(raised.value)


def test_an_error_in_one_symbol_does_not_stop_the_others(db_session, monkeypatch):
    _held(db_session)
    _held(db_session, OTHER, buy="0.62", sell="0.66")
    judge = warrant_close_fill._judge

    def failing(plan, answers, note=None):
        if plan.key[0] == NAME:
            raise RuntimeError("1.45 secret")
        return judge(plan, answers, note)

    monkeypatch.setattr(warrant_close_fill, "_judge", failing)

    report = _fill(db_session, _Exchange([_row(), _row(OTHER_CODE, OTHER, "0.64")]))

    assert (_line(report).verdict, _line(report).failure) == (VERDICT_FAILED, "RuntimeError")
    assert _days(db_session) == [] and len(_days(db_session, OTHER)) == 4


# ---- a row stored meanwhile ----


def _racing(db, exchange, **row):
    """An exchange that lets someone else store a close while it is asked."""
    done = []

    def fetch(day, kind):
        if not done:
            done.append(True)
            db.add(PriceHistory(symbol=NAME, market="TW", currency="TWD", source="manual", **row))
            db.commit()
        return exchange(day, kind)
    return fetch


def test_a_close_stored_meanwhile_on_a_trade_day_is_what_the_trade_is_checked_against(db_session):
    """The plan saw no close on the buy's day and the report agrees with the buy. Someone stores another close
    for that day first: the insert keeps theirs, and theirs is far from the buy. Nothing of this run stays."""
    _held(db_session)
    fetch = _racing(db_session, _Exchange([_row()]), date=_d(8), close=Decimal("4.50"))

    report = _fill(db_session, fetch)

    assert _closes(db_session) == {(NAME, "TW", _d(8)): (Decimal("4.5"), "TWD", "manual")}
    line = _line(report)
    assert (line.verdict, line.out_of_range, line.written) == (VERDICT_OUT_OF_RANGE, 1, 0)
    assert line.note == "a close stored during the run was kept"
    assert (report.days_written, report.replay_from) == (0, None)


def test_a_close_stored_meanwhile_that_agrees_is_kept_and_the_rest_is_written(db_session):
    _held(db_session)
    fetch = _racing(db_session, _Exchange([_row()]), date=_d(8), close=Decimal("1.48"))

    report = _fill(db_session, fetch)

    assert _closes(db_session)[(NAME, "TW", _d(8))] == (Decimal("1.48"), "TWD", "manual")
    line = _line(report)
    assert (line.verdict, line.written, report.days_written, report.replay_from) == (VERDICT_WRITE, 3, 3, _d(9))
    assert line.note == "a close stored during the run was kept"


# ---- again, dry, the log ----


def test_a_second_run_writes_nothing_and_asks_nothing(db_session):
    _held(db_session)
    _fill(db_session, _Exchange([_row()]))
    before = _closes(db_session)
    exchange = _Exchange([_row(close="1.58")])

    report = _fill(db_session, exchange)

    assert _closes(db_session) == before and exchange.asked == []
    line = _line(report)
    assert (line.verdict, line.written, line.asked, report.days_written) == (VERDICT_NOTHING, 0, False, 0)
    assert report.replay_from is None


def test_a_dry_run_asks_the_same_reports_and_writes_nothing(db_session):
    _held(db_session)
    exchange = _Exchange([_row()])

    report = _fill(db_session, exchange, dry_run=True)

    assert _closes(db_session) == {} and len(exchange.asked) == 5
    assert (_line(report).verdict, _line(report).written, report.days_written, report.dry_run) == (
        VERDICT_WRITE, 4, 4, True
    )
    assert report.replay_from == _d(8)


def test_the_largest_move_between_two_closes_is_listed_above_the_limit(db_session):
    _held(db_session)
    exchange = _Exchange([_row()], days={(_d(10), KIND_CALL): [_row(close="2.10", low="1.90", high="2.20"), FILLER]})

    report = _fill(db_session, exchange)

    line = _line(report)
    assert (line.max_change, line.max_change_from, line.max_change_to, line.changes_over_limit) == (
        Decimal("40.00"), _d(9), _d(10), 1
    )
    [move] = report.large_moves
    assert (move.symbol, move.percent, move.split) == (NAME, Decimal("40.00"), None)
    assert line.verdict == VERDICT_WRITE   # listed for a look, not refused


def test_the_log_line_carries_counts_and_names_no_symbol_and_no_price(db_session, caplog):
    _held(db_session)
    _held(db_session, OTHER, buy="0.62", sell="0.66")
    caplog.set_level(logging.INFO)

    _fill(db_session, _Exchange([_row()]))

    [line] = [r.getMessage() for r in caplog.records if "warrant_closes_filled" in r.getMessage()]
    assert "symbols=2 written=4" in line and "not_found=1" in line and "reports=5" in line
    for secret in (NAME, OTHER, CODE, "1.5", "1.45", "0.62"):
        assert secret not in caplog.text


def test_the_pause_and_the_limit_are_checked_before_anything_is_done(db_session):
    _held(db_session)
    exchange = _Exchange([_row()])

    for kwargs in ({"pause": float("nan")}, {"pause": -1}, {"pause": float("inf")}, {"max_requests": 0}):
        with pytest.raises(ValueError):
            _fill(db_session, exchange, **kwargs)
    assert exchange.asked == []


def test_a_short_holding_does_not_count_as_held_but_its_trades_are_compared(db_session):
    _held(db_session)
    _trade(db_session, day=_d(9), type_=SELL, side=PositionSide.SHORT, price="3.00")

    report = _fill(db_session, _Exchange([_row()]))

    assert (_line(report).verdict, _line(report).out_of_range_days) == (VERDICT_OUT_OF_RANGE, (_d(9),))


# ---- the command ----


def _cli(db_session, argv, exchange, capsys):
    code = cli_main(
        argv, db_factory=lambda: db_session, warrant_report_fetch=exchange, now=NOW, today=TODAY,
        sleep=lambda seconds: None,
    )
    out = capsys.readouterr()
    return code, out.out, out.err


def test_the_dry_run_prints_the_table_and_writes_nothing(db_session, capsys):
    _held(db_session)
    _held(db_session, OTHER, buy="0.62", sell="0.90")
    _held(db_session, "709901")
    exchange = _Exchange([_row(), _row(OTHER_CODE, OTHER, "0.64")])

    code, out, err = _cli(db_session, ["fill-warrant-closes", "--dry-run"], exchange, capsys)

    assert code == 0 and _closes(db_session) == {}
    assert "asked 5 of 5 report(s)" in err
    lines = out.splitlines()
    header = next(line for line in lines if line.startswith("symbol"))
    for column in ("held", "to write", "found", "no close", "not listed", "trades", "compared", "not compared",
                   "bad", "ratio", "max 1-day", "verdict"):
        assert column in header
    assert "written" not in header
    assert any(line.startswith(NAME) and line.rstrip().endswith("write") for line in lines)
    assert any(line.startswith("709901") and "not found (other exchange)" in line for line in lines)
    assert f"out of range, nothing written (a trade is outside the low..high of its day): {OTHER} " \
           "(1 trade(s): 2025-09-12)" in out
    assert f"  {NAME} -> {CODE} {NAME}" in out
    assert "dry run: nothing was written; 4 day(s) would be written" in out
    assert "  to write them: fill-warrant-closes" in out
    assert 'POST /api/portfolio/history/backfill-networth {"from": "2025-09-08", "to": "2025-09-16", ' \
           '"phase": "snapshots"}' in out
    assert "earliest this run wrote" not in out


def test_the_real_run_prints_what_it_wrote_and_keeps_the_columns_in_line_with_wide_names(db_session, capsys):
    _held(db_session)
    _held(db_session, CODE)

    code, out, _err = _cli(db_session, ["fill-warrant-closes", "--pause", "0"], _Exchange([_row()]), capsys)

    assert code == 0 and len(_closes(db_session)) == 8
    lines = out.splitlines()
    header = next(line for line in lines if line.startswith("symbol"))
    rows = [line for line in lines if line.startswith((NAME, CODE)) and "2025-09-08.." in line]
    assert header.rstrip().endswith("written") and len(rows) == 2
    # The held column starts at the same terminal column in every row, a wide character counting two.
    from app.cli.broker_sync import _display_width

    assert len({_display_width(line[: line.index("2025-09-08..")]) for line in rows}) == 1
    assert "8 day(s) written" in out and "earliest this run wrote" in out


def test_only_and_skip_are_passed_on_and_shown_in_the_command_to_run(db_session, capsys):
    _held(db_session)
    _held(db_session, OTHER, buy="0.62", sell="0.66")
    exchange = _Exchange([_row(), _row(OTHER_CODE, OTHER, "0.64")])

    code, out, _err = _cli(
        db_session, ["fill-warrant-closes", "--dry-run", "--skip", OTHER, "--only", NAME, "--only", OTHER],
        exchange, capsys,
    )

    assert code == 0
    assert f"note: left out by name: {OTHER}" in out
    assert f"  to write them: fill-warrant-closes --only {NAME} --only {OTHER} --skip {OTHER}" in out


@pytest.mark.parametrize(
    "argv, message",
    [
        (["--pause", "nan"], "--pause takes a finite number of seconds"),
        (["--pause", "-1"], "--pause takes a finite number of seconds"),
        (["--max-requests", "0"], "--max-requests takes a whole number"),
        (["--only", " "], "--only takes a ledger symbol"),
        (["--max-requests", "2"], "more than the limit of 2"),
    ],
)
def test_a_bad_option_or_too_many_reports_ends_with_an_error_and_writes_nothing(db_session, capsys, argv, message):
    _held(db_session)
    exchange = _Exchange([_row()])

    code, _out, err = _cli(db_session, ["fill-warrant-closes", *argv], exchange, capsys)

    assert code == 2 and message in err
    assert exchange.asked == [] and _closes(db_session) == {}


# ---- the saved answers (--cache-dir) ----

_FIELDS = ["暫停交易", "證券代號", "證券名稱", "成交股數", "成交筆數", "成交金額", "開盤價", "最高價", "最低價", "收盤價",
           "漲跌(+/-)", "漲跌價差", "最後揭示買價", "最後揭示買量", "最後揭示賣價", "最後揭示賣量", "本益比", "標的代號",
           "標的名稱", "標的收盤價/指數"]
_TITLE = {KIND_CALL: "每日收盤行情(認購權證(不含牛證))", KIND_PUT: "每日收盤行情(認售權證(不含熊證))"}


def _cell(value) -> str:
    return "--" if value is None else f"{value:,}"


def _answer(report: WarrantReport) -> bytes:
    """A report as the exchange sends it: the layout of the fixture, built from the fake's rows."""
    data = [
        ["", row.code, row.name, _cell(row.volume), "1", _cell(row.turnover), _cell(row.open), _cell(row.high),
         _cell(row.low), _cell(row.close), "<p> </p>", "0.00", "0.00", "0", "0.00", "0", "0.00", None, None, "0.00"]
        for row in report.rows
    ]
    table = {"title": f"{roc_day(report.day)} {_TITLE[report.kind]}", "fields": _FIELDS, "data": data}
    return json.dumps(
        {"tables": [{} for _ in range(9)] + [table], "type": REPORT_TYPE[report.kind], "stat": "OK",
         "date": report.day.strftime("%Y%m%d")},
        ensure_ascii=False,
    ).encode("utf-8")


class _Wire:
    """The fake exchange one level lower: it answers with bytes, as the network does."""

    def __init__(self, exchange: _Exchange):
        self.exchange = exchange

    @property
    def asked(self):
        return self.exchange.asked

    def __call__(self, day, kind) -> bytes:
        return _answer(self.exchange(day, kind))


@pytest.fixture()
def small_reports(monkeypatch):
    """The fakes list a handful of warrants; a real report has thousands and fewer than 100 is refused."""
    monkeypatch.setattr(twse_warrant_report, "MIN_ROWS", 1)


def _mode(path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def _cached_cli(db_session, argv, wire, capsys):
    code = cli_main(
        ["fill-warrant-closes", *argv], db_factory=lambda: db_session, warrant_answer_fetch=wire, now=NOW,
        today=TODAY, sleep=lambda seconds: None,
    )
    out = capsys.readouterr()
    return code, out.out, out.err


def test_the_answers_of_a_dry_run_are_saved_and_the_real_run_reads_them_without_asking(
    db_session, tmp_path, capsys, small_reports
):
    _held(db_session)
    cache_dir = tmp_path / "answers"
    wire = _Wire(_Exchange([_row()]))

    code, out, _err = _cached_cli(db_session, ["--dry-run", "--cache-dir", str(cache_dir)], wire, capsys)

    assert code == 0 and _closes(db_session) == {} and len(wire.asked) == 5
    assert f"answers: 0 from the cache, 5 fetched ({cache_dir})" in out
    assert f"  to write them: fill-warrant-closes --cache-dir {cache_dir}" in out
    names = sorted(path.name for path in cache_dir.iterdir())
    assert names == [f"MI_INDEX_202509{day:02d}_0999.json" for day in (8, 9, 10, 11, 12)]
    assert _mode(cache_dir) == 0o700 and {_mode(path) for path in cache_dir.iterdir()} == {0o600}

    def nobody(day, kind):
        raise AssertionError("the exchange was asked although the answer is saved")

    code, out, _err = _cached_cli(db_session, ["--cache-dir", str(cache_dir)], nobody, capsys)

    assert code == 0 and _days(db_session) == [_d(8), _d(9), _d(10), _d(11)]
    assert f"answers: 5 from the cache, 0 fetched ({cache_dir})" in out
    assert "4 day(s) written" in out


def test_the_table_is_the_same_with_and_without_saved_answers(db_session, tmp_path, capsys, small_reports):
    _held(db_session)
    _held(db_session, OTHER, buy="0.62", sell="0.90")
    rows = [_row(), _row(OTHER_CODE, OTHER, "0.64")]

    _code, plain, _err = _cli(db_session, ["fill-warrant-closes", "--dry-run"], _Exchange(rows), capsys)
    _code, first, _err = _cached_cli(db_session, ["--dry-run", "--cache-dir", str(tmp_path / "a")],
                                     _Wire(_Exchange(rows)), capsys)
    _code, again, _err = _cached_cli(db_session, ["--dry-run", "--cache-dir", str(tmp_path / "a")],
                                     _Wire(_Exchange([])), capsys)

    def table(text):
        return [line for line in text.splitlines()
                if not line.startswith(("answers:", "  to write them:", "closes of the ledger"))]

    assert table(plain) == table(first) == table(again)


def test_a_saved_answer_that_cannot_be_read_is_refused_and_not_asked_for_again(
    db_session, tmp_path, capsys, small_reports
):
    _held(db_session)
    cache_dir = tmp_path / "answers"
    _cached_cli(db_session, ["--dry-run", "--cache-dir", str(cache_dir)], _Wire(_Exchange([_row()])), capsys)
    broken = cache_dir / "MI_INDEX_20250909_0999.json"
    broken.write_bytes(broken.read_bytes()[:200])
    wire = _Wire(_Exchange([_row()]))

    code, out, _err = _cached_cli(db_session, ["--cache-dir", str(cache_dir)], wire, capsys)

    assert code == 0 and wire.asked == [] and _closes(db_session) == {}
    assert "failed (1 day(s) without a usable report, first 2025-09-09: saved answer: not JSON)" in out
    assert "answers: 4 from the cache, 0 fetched" in out

    code, out, _err = _cached_cli(db_session, ["--cache-dir", str(cache_dir), "--refresh"], wire, capsys)

    assert code == 0 and len(wire.asked) == 5 and len(_days(db_session)) == 4
    assert "answers: 0 from the cache, 5 fetched" in out
    assert twse_warrant_report.parse_warrant_report(broken.read_bytes(), _d(9), KIND_CALL).rows


def test_a_saved_answer_for_another_day_is_refused(tmp_path, small_reports):
    cache = ReportCache(tmp_path / "answers", _Wire(_Exchange([_row()])))
    cache(_d(8), KIND_CALL)
    os.replace(cache.path(_d(8), KIND_CALL), cache.path(_d(9), KIND_CALL))

    with pytest.raises(ReportUnusable) as raised:
        cache(_d(9), KIND_CALL)

    assert str(raised.value) == "saved answer: the answer is for another date"
    assert (cache.from_cache, cache.fetched) == (0, 1)


def test_an_answer_the_strict_reader_refuses_is_not_saved(tmp_path, small_reports):
    cache = ReportCache(tmp_path / "answers", lambda day, kind: b"<html>busy</html>")

    with pytest.raises(ReportUnusable):
        cache(_d(8), KIND_CALL)

    assert list((tmp_path / "answers").iterdir()) == [] and cache.fetched == 0


def test_a_day_saved_in_one_category_is_asked_for_in_the_other_only(db_session, tmp_path, small_reports):
    _held(db_session, PUT_CODE, buy="0.52", sell="0.48")
    wire = _Wire(_Exchange(puts=[_row(PUT_CODE, PUT_NAME, "0.50")]))
    cache = ReportCache(tmp_path / "answers", wire)
    for day in (8, 9, 10, 11, 12):
        cache(_d(day), KIND_PUT)
    wire.asked.clear()
    cache = ReportCache(tmp_path / "answers", wire)

    report = _fill(db_session, cache)

    assert sorted(wire.asked) == [(_d(day), KIND_CALL) for day in (8, 9, 10, 11, 12)]
    assert (cache.from_cache, cache.fetched) == (5, 5)
    assert _line(report, PUT_CODE).verdict == VERDICT_WRITE and len(_days(db_session, PUT_CODE)) == 4


def test_a_day_the_market_did_not_trade_is_saved_like_any_other_answer(tmp_path, small_reports):
    wire = _Wire(_Exchange([_row()], closed=[_d(10)]))
    cache = ReportCache(tmp_path / "answers", wire)

    assert cache(_d(10), KIND_CALL).rows == [] and cache(_d(10), KIND_CALL).rows == []
    assert (len(wire.asked), cache.fetched, cache.from_cache) == (1, 1, 1)


def test_the_cache_directory_has_to_be_the_user_s_own_and_closed_to_others(tmp_path, small_reports):
    open_dir = tmp_path / "open"
    open_dir.mkdir(mode=0o755)
    os.chmod(open_dir, 0o755)
    a_file = tmp_path / "file"
    a_file.write_text("x")
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)

    for directory, why in ((open_dir, "open to the group or to others"), (a_file, "not a directory"),
                           (link, "not a directory")):
        with pytest.raises(CacheDirUnusable) as raised:
            ReportCache(directory)
        assert why in str(raised.value) and str(tmp_path) not in str(raised.value)

    made = tmp_path / "deeper" / "answers"
    ReportCache(made)
    assert _mode(made) == 0o700


def test_an_open_cache_directory_stops_the_command_before_anything_is_asked(
    db_session, tmp_path, capsys, small_reports
):
    _held(db_session)
    open_dir = tmp_path / "open"
    open_dir.mkdir()
    os.chmod(open_dir, 0o750)
    wire = _Wire(_Exchange([_row()]))

    code, _out, err = _cached_cli(db_session, ["--cache-dir", str(open_dir)], wire, capsys)

    assert code == 2 and "open to the group or to others" in err
    assert wire.asked == [] and _closes(db_session) == {} and list(open_dir.iterdir()) == []


def test_refresh_goes_with_a_cache_directory(db_session, capsys):
    _held(db_session)
    wire = _Wire(_Exchange([_row()]))

    code, _out, err = _cached_cli(db_session, ["--refresh"], wire, capsys)

    assert code == 2 and "--refresh goes with --cache-dir" in err and wire.asked == []


def test_a_file_is_written_under_another_name_and_renamed_and_a_stale_one_is_cleared(tmp_path, small_reports):
    cache = ReportCache(tmp_path / "answers", _Wire(_Exchange([_row()])))
    stale = cache.directory / f".{cache.path(_d(8), KIND_CALL).name}.{os.getpid()}.tmp"
    stale.write_bytes(b"half")

    cache(_d(8), KIND_CALL)

    assert [path.name for path in cache.directory.iterdir()] == ["MI_INDEX_20250908_0999.json"]


def test_without_the_option_nothing_is_saved(db_session, tmp_path, capsys, monkeypatch, small_reports):
    monkeypatch.chdir(tmp_path)
    _held(db_session)

    wire = _Wire(_Exchange([_row()]))

    code, out, _err = _cached_cli(db_session, ["--dry-run"], wire, capsys)

    assert code == 0 and len(wire.asked) == 5 and "4 day(s) would be written" in out
    assert "answers:" not in out and list(tmp_path.iterdir()) == []


def test_the_last_day_taken_is_the_day_before_the_current_day_in_taipei():
    assert warrant_close_fill.last_day_taken(datetime(2025, 9, 15, 16, 30, tzinfo=timezone.utc)) == _d(15)
    assert warrant_close_fill.last_day_taken(datetime(2025, 9, 15, 15, 30, tzinfo=timezone.utc)) == _d(14)
    assert timedelta(days=1) == TODAY - warrant_close_fill.last_day_taken(NOW)
