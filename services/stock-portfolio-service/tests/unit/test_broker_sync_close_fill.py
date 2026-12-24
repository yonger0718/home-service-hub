"""Unit tests for the closes filled after a posting batch.

Every symbol, quantity, price and date here is invented. The history source is always a fake: no test asks the
network. The scenario: a deposit on Wednesday 2025-08-27, a buy of ZZZT on the 28th that is still held, and a buy
of QQQXZZ on Friday the 29th that is sold on Wednesday 2025-09-03. Monday 2025-09-01 is a US market holiday.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pandas as pd
import pytest
import structlog
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.cli.broker_sync import main as cli_main
from app.models.broker_sync import BrokerPostingBatch
from app.models.portfolio import BrokerCashFlow, Transaction
from app.models.price_history import PriceHistory
from app.services import networth_backfill_service
from app.services.broker_sync import close_fill
from app.services.broker_sync.close_fill import (
    CloseFetchFailed,
    NotFillable,
    fill_closes,
    last_finished_us_session,
    period_covering,
)
from app.services.broker_sync.posting import review_posting, review_undo, undo
from app.services.quotes import yfinance_fetcher
from app.services.quotes.yfinance_fetcher import QuoteRow
from tests.unit.test_broker_sync_posting import (
    SELL,
    _connection,
    _deposit,
    _holdings,
    _ledger_trade,
    _post,
    _rates,
    _run,
    _staged,
)

# Tuesday 2025-09-16, noon in New York: that day's session is open, Monday the 15th is the last finished one.
NOW = datetime(2025, 9, 16, 16, 0, tzinfo=timezone.utc)
TODAY = date(2025, 9, 16)
DEPOSIT_DAY, BUY_DAY, LABOR_DAY = date(2025, 8, 27), date(2025, 8, 28), date(2025, 9, 1)
# The market days from the batch's first trade (August 28th) to the last finished session (September 15th).
MARKET_DAYS = [date(2025, 8, 28), date(2025, 8, 29)] + [
    date(2025, 9, day) for day in (2, 3, 4, 5, 8, 9, 10, 11, 12, 15)
]
QQQXZZ_HELD = [date(2025, 8, 29), date(2025, 9, 2)]  # bought on the 29th, sold on September 3rd


def _bar(symbol, day, close="15.25", *, market="US", currency="USD") -> QuoteRow:
    close = Decimal(close)
    return QuoteRow(
        symbol=symbol, market=market, date=day, open=close, high=close + 1, low=close - 1, close=close,
        volume=1000, currency=currency,
    )


def _weekdays(first=date(2025, 8, 20), last=TODAY) -> list[date]:
    days = [first + timedelta(days=offset) for offset in range((last - first).days + 1)]
    return [day for day in days if day.weekday() < 5]


class _Source:
    """A history source that answers from a list of bars and remembers what it was asked for."""

    def __init__(self, bars=None, *, symbols=("ZZZT", "QQQXZZ"), without=()):
        if bars is None:
            # More than is wanted on purpose: a holiday bar, the unfinished session, days before the batch.
            bars = [_bar(symbol, day) for symbol in symbols for day in _weekdays()]
        self.bars = [bar for bar in bars if (bar.symbol, bar.date) not in without]
        self.calls: list[tuple[list, str]] = []

    def __call__(self, items, period):
        self.calls.append((list(items), period))
        return [bar for bar in self.bars if (bar.symbol, bar.market) in items], []


def _scenario(db):
    """A deposit, a buy that is still held, and a buy and a sell that close each other."""
    conn = _connection(db)
    _rates(db, first=date(2025, 8, 18))
    run = _run(db, conn, "transactions")
    rows = [
        _deposit(db, conn, run, posting=DEPOSIT_DAY),
        _staged(db, conn, run, "buy", posting=date(2025, 8, 29), when="2025-08-28T00:00:00Z"),
        _staged(db, conn, run, "buy", symbol="QQQXZZ", quantity="5", price="20",
                posting=date(2025, 9, 2), when="2025-08-29T00:00:00Z"),
        _staged(db, conn, run, "sell", symbol="QQQXZZ", quantity="-5", price="22", fees="0.25",
                posting=date(2025, 9, 4), when="2025-09-03T00:00:00Z"),
    ]
    _holdings(db, conn, {"ZZZT": "10"}, "884.75")
    return conn, run, rows


def _posted(db):
    conn, _run_, _rows = _scenario(db)
    report = _post(db, conn)
    return conn, report.batch_id


def _closes(db) -> dict[tuple[str, str, date], tuple]:
    db.expire_all()
    return {
        (row.symbol, row.market, row.date): (Decimal(str(row.close)), row.currency, row.source)
        for row in db.query(PriceHistory)
    }


def _days(db, symbol) -> list[date]:
    return sorted(day for (name, _market, day) in _closes(db) if name == symbol)


# ---- which days ----


def test_the_held_market_days_without_a_close_are_filled(db_session):
    conn, batch_id = _posted(db_session)
    source = _Source()

    report = fill_closes(db_session, conn, batch_id=batch_id, fetch=source, now=NOW)

    # ZZZT is held from its buy on; the holiday and the session still open get no row although the source has one.
    assert _days(db_session, "ZZZT") == MARKET_DAYS
    assert LABOR_DAY not in _days(db_session, "ZZZT") and TODAY not in _days(db_session, "ZZZT")
    # QQQXZZ was held at the close of two market days and sold on the third.
    assert _days(db_session, "QQQXZZ") == QQQXZZ_HELD
    assert set(_closes(db_session).values()) == {(Decimal("15.25"), "USD", "yfinance")}
    assert (report.symbols, report.not_covered, report.unanswered) == (2, 0, 0)
    assert (report.days_filled, report.days_missing, report.dry_run) == (14, 0, False)
    assert report.replay_from == DEPOSIT_DAY  # the deposit: the batch's earliest ledger day
    assert source.calls == [([("QQQXZZ", "US"), ("ZZZT", "US")], "1mo")]


def test_a_close_that_exists_is_never_changed(db_session):
    conn, batch_id = _posted(db_session)
    db_session.add(PriceHistory(
        symbol="ZZZT", market="US", date=date(2025, 9, 3), close=Decimal("99.5"), currency="USD", source="manual",
    ))
    db_session.commit()

    report = fill_closes(db_session, conn, batch_id=batch_id, fetch=_Source(), now=NOW)

    assert _closes(db_session)[("ZZZT", "US", date(2025, 9, 3))] == (Decimal("99.5"), "USD", "manual")
    assert (report.days_filled, report.days_missing) == (13, 0)


def test_a_row_another_writer_stored_meanwhile_is_left_as_it_is(db_session):
    conn, batch_id = _posted(db_session)

    def racing(items, period):
        # The scheduled refresh stores a close after the fill looked and before it writes.
        db_session.add(PriceHistory(
            symbol="ZZZT", market="US", date=date(2025, 9, 15), close=Decimal("77.75"), currency="USD",
            source="yfinance",
        ))
        db_session.commit()
        return _Source()(items, period)

    report = fill_closes(db_session, conn, batch_id=batch_id, fetch=racing, now=NOW)

    assert _closes(db_session)[("ZZZT", "US", date(2025, 9, 15))][0] == Decimal("77.75")
    assert (report.days_filled, report.days_missing) == (13, 0)


def test_a_second_run_writes_nothing(db_session):
    conn, batch_id = _posted(db_session)
    fill_closes(db_session, conn, batch_id=batch_id, fetch=_Source(), now=NOW)
    before = _closes(db_session)
    source = _Source()

    report = fill_closes(db_session, conn, batch_id=batch_id, fetch=source, now=NOW)

    assert _closes(db_session) == before
    assert (report.days_filled, report.days_missing) == (0, 0)
    assert source.calls == []  # nothing is owed, so the source is not asked


def test_a_day_the_source_has_no_close_for_stays_empty_and_is_counted(db_session):
    conn, batch_id = _posted(db_session)
    source = _Source(symbols=("ZZZT",), without={("ZZZT", date(2025, 9, 8))})

    report = fill_closes(db_session, conn, batch_id=batch_id, fetch=source, now=NOW)

    assert date(2025, 9, 8) not in _days(db_session, "ZZZT") and len(_days(db_session, "ZZZT")) == 11
    assert _days(db_session, "QQQXZZ") == []  # nothing is carried over from another day or another symbol
    assert (report.days_filled, report.days_missing, report.unanswered) == (11, 3, 1)


def test_a_bar_without_a_usable_close_is_not_written(db_session):
    conn, batch_id = _posted(db_session)
    bars = [_bar("ZZZT", day) for day in MARKET_DAYS[1:]] + [_bar("ZZZT", MARKET_DAYS[0], "0.00004")]

    report = fill_closes(db_session, conn, batch_id=batch_id, fetch=_Source(bars), now=NOW)

    assert _days(db_session, "ZZZT") == MARKET_DAYS[1:]
    assert (report.days_filled, report.days_missing) == (11, 3)


def test_days_another_broker_holds_the_symbol_count_and_other_symbols_do_not(db_session):
    conn, _run_, _rows = _scenario(db_session)
    # Another broker holds QQQXZZ all along, and a symbol the batch does not trade.
    _ledger_trade(db_session, broker="FIRSTRADE", symbol="QQQXZZ", quantity="3", day=date(2025, 8, 20))
    _ledger_trade(db_session, broker="FIRSTRADE", symbol="WWWTZZ", quantity="4", day=date(2025, 8, 20))
    batch_id = _post(db_session, conn, accept=[]).batch_id
    source = _Source(symbols=("ZZZT", "QQQXZZ", "WWWTZZ"))

    fill_closes(db_session, conn, batch_id=batch_id, fetch=source, now=NOW)

    # From the batch's first trade day on, not from the other broker's buy.
    assert _days(db_session, "QQQXZZ") == MARKET_DAYS
    assert _days(db_session, "WWWTZZ") == []
    assert [items for items, _period in source.calls] == [[("QQQXZZ", "US"), ("ZZZT", "US")]]


def test_a_symbol_no_broker_holds_any_more_gets_no_later_day(db_session):
    conn, batch_id = _posted(db_session)
    _ledger_trade(db_session, broker="SCHWAB", symbol="ZZZT", type_=SELL, quantity="10", day=date(2025, 9, 9))

    fill_closes(db_session, conn, batch_id=batch_id, fetch=_Source(), now=NOW)

    assert _days(db_session, "ZZZT") == [day for day in MARKET_DAYS if day < date(2025, 9, 9)]


def test_a_dry_run_counts_and_writes_nothing(db_session):
    conn, batch_id = _posted(db_session)

    report = fill_closes(db_session, conn, batch_id=batch_id, dry_run=True, fetch=_Source(), now=NOW)

    assert _closes(db_session) == {}
    assert (report.days_filled, report.days_missing, report.dry_run) == (14, 0, True)


def test_a_market_without_a_calendar_takes_the_days_the_source_returns(db_session):
    conn, batch_id = _posted(db_session)
    # Posting writes US rows only; the row is moved to stand for a holding at another market.
    db_session.query(Transaction).filter_by(symbol="ZZZT").update({"market": "LSE"})
    db_session.query(Transaction).filter_by(symbol="QQQXZZ").update({"market": "TW"})
    db_session.commit()
    days = [DEPOSIT_DAY, BUY_DAY, date(2025, 8, 29), LABOR_DAY]
    source = _Source([_bar("ZZZT", day, market="LSE", currency="GBp") for day in days])

    report = fill_closes(db_session, conn, batch_id=batch_id, fetch=source, now=NOW)

    # The first day is before the buy. The last is a holiday of another market only. No day is called missing:
    # there is no calendar to say which days the market traded, and the report says so instead of saying zero.
    assert _days(db_session, "ZZZT") == [BUY_DAY, date(2025, 8, 29), LABOR_DAY]
    assert set(_closes(db_session).values()) == {(Decimal("15.25"), "GBp", "yfinance")}
    # The other symbol's market has its own feed: it is counted and not asked for.
    assert (report.symbols, report.not_covered, report.days_filled, report.days_missing) == (2, 1, 3, 0)
    assert report.uncounted == 1
    assert [items for items, _period in source.calls] == [[("ZZZT", "LSE")]]


def _to_a_market_without_a_calendar(db):
    conn, batch_id = _posted(db)
    db.query(Transaction).filter_by(symbol="ZZZT").update({"market": "LSE"})
    db.query(Transaction).filter_by(symbol="QQQXZZ").update({"market": "TW"})
    db.commit()
    return conn, batch_id


@pytest.mark.parametrize("now, written_last", [
    # Noon in London on the 16th: the bar of the 16th may be an intraday value.
    (datetime(2025, 9, 16, 11, 0, tzinfo=timezone.utc), date(2025, 9, 15)),
    # Half past midnight in London on the 17th, still the 16th in UTC: the earlier of the two days is the limit.
    (datetime(2025, 9, 16, 23, 30, tzinfo=timezone.utc), date(2025, 9, 15)),
    # The next morning the bar of the 16th is a close.
    (datetime(2025, 9, 17, 9, 0, tzinfo=timezone.utc), date(2025, 9, 16)),
])
def test_a_market_without_a_calendar_never_takes_a_bar_of_the_current_day_or_later(db_session, now, written_last):
    """Nothing says whether that market's session has ended, and the source passes the bar on when its own
    session data is missing: a bar dated today could be an intraday value kept as a close for good."""
    conn, batch_id = _to_a_market_without_a_calendar(db_session)
    days = [BUY_DAY, date(2025, 9, 15), date(2025, 9, 16), date(2025, 9, 17), date(2025, 9, 18)]
    source = _Source([_bar("ZZZT", day, market="LSE", currency="GBp") for day in days])

    report = fill_closes(db_session, conn, batch_id=batch_id, fetch=source, now=now)

    expected = [day for day in days if day <= written_last]
    assert _days(db_session, "ZZZT") == expected
    assert (report.days_filled, report.days_missing, report.uncounted) == (len(expected), 0, 1)


def test_a_dry_run_counts_no_bar_of_the_current_day_for_a_market_without_a_calendar(db_session):
    conn, batch_id = _to_a_market_without_a_calendar(db_session)
    source = _Source([_bar("ZZZT", day, market="LSE", currency="GBp") for day in (BUY_DAY, TODAY)])

    report = fill_closes(db_session, conn, batch_id=batch_id, dry_run=True, fetch=source, now=NOW)

    assert (report.days_filled, report.uncounted) == (1, 1) and _closes(db_session) == {}


def test_the_markets_are_the_ones_the_history_source_serves():
    assert set(close_fill.HISTORY_MARKETS) == set(yfinance_fetcher._SYMBOL_SUFFIX)


@pytest.mark.parametrize("now, expected", [
    (datetime(2025, 9, 15, 19, 59, tzinfo=timezone.utc), date(2025, 9, 12)),  # Monday before the close: Friday
    (datetime(2025, 9, 15, 20, 0, tzinfo=timezone.utc), date(2025, 9, 15)),   # Monday at the close
    (datetime(2025, 8, 30, 15, 0, tzinfo=timezone.utc), date(2025, 8, 29)),   # Saturday
    (datetime(2025, 9, 1, 21, 0, tzinfo=timezone.utc), date(2025, 8, 29)),    # a holiday Monday, after 16:00
    (datetime(2025, 9, 17, 2, 0, tzinfo=timezone.utc), date(2025, 9, 16)),    # Tuesday evening in New York
])
def test_the_last_finished_us_session(now, expected):
    assert last_finished_us_session(now) == expected


@pytest.mark.parametrize("first, period", [
    (date(2025, 8, 28), "1mo"), (date(2025, 8, 11), "3mo"), (date(2025, 4, 14), "6mo"), (date(2024, 12, 2), "1y"),
    (date(2024, 3, 18), "2y"), (date(2022, 4, 4), "5y"), (date(2019, 1, 7), "10y"), (date(2011, 1, 3), "max"),
])
def test_the_period_reaches_back_to_the_first_day(first, period):
    assert period_covering(first, TODAY) == period


# ---- what it refuses, and what a failure leaves ----


def test_only_a_batch_of_the_connection_that_is_not_undone(db_session):
    conn, batch_id = _posted(db_session)
    other = _connection(db_session, broker="FIRSTRADE", automatic=False)
    source = _Source()

    with pytest.raises(NotFillable, match=f"connection {other.id} has no batch {batch_id}"):
        fill_closes(db_session, other, batch_id=batch_id, fetch=source, now=NOW)
    with pytest.raises(NotFillable, match="has no batch 99"):
        fill_closes(db_session, conn, batch_id=99, fetch=source, now=NOW)
    undo(db_session, conn, batch_id=batch_id, confirm=review_undo(db_session, conn).confirmation)
    with pytest.raises(NotFillable, match="was undone"):
        fill_closes(db_session, conn, batch_id=batch_id, fetch=source, now=NOW)

    assert source.calls == [] and _closes(db_session) == {}


def test_a_source_that_fails_writes_nothing_and_is_named_by_its_kind_only(db_session):
    conn, batch_id = _posted(db_session)

    def failing(items, period):
        raise RuntimeError(f"could not download {items}")

    with pytest.raises(CloseFetchFailed) as raised:
        fill_closes(db_session, conn, batch_id=batch_id, fetch=failing, now=NOW)

    assert str(raised.value) == "the history source could not be asked (RuntimeError)"
    assert _closes(db_session) == {}


class _Ticker:
    """Stands for ``yf.Ticker``: the metadata of each symbol, or the error asking for it raises."""

    metadata: dict[str, object] = {}

    def __init__(self, yf_symbol: str) -> None:
        self.yf_symbol = yf_symbol

    def get_history_metadata(self):
        value = self.metadata[self.yf_symbol]
        if isinstance(value, Exception):
            raise value
        return value


def _history(symbols, days, close=15.25) -> pd.DataFrame:
    index = pd.to_datetime(days)
    one = pd.DataFrame(
        {"Open": close, "High": close + 1, "Low": close - 1, "Close": close, "Volume": 1000.0}, index=index
    )
    return pd.concat({symbol: one for symbol in symbols}, axis=1)


def _everything_logged(caplog, logs) -> str:
    """Every stdlib record and every structlog event of the test, as one text."""
    return " | ".join([record.getMessage() for record in caplog.records] + [repr(event) for event in logs])


SECRETS = ("ZZZT", "QQQXZZ", "15.25", "no data", "delisted")


def test_the_real_history_source_names_no_symbol_and_no_source_message_when_the_download_fails(
    monkeypatch, caplog
):
    def failing(tickers, **kwargs):
        logging.getLogger("yfinance").error("%s: possibly delisted; no data at 15.25", tickers)
        raise RuntimeError(f"no data for {tickers} at 15.25")

    monkeypatch.setattr(yfinance_fetcher.yf, "download", failing)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _Ticker)
    caplog.set_level(logging.DEBUG)

    with structlog.testing.capture_logs() as logs:
        rows, errors = close_fill._quiet_history([("ZZZT", "US"), ("QQQXZZ", "US")], "1mo")

    assert rows == [] and errors == ["RuntimeError", "RuntimeError"]
    text = _everything_logged(caplog, logs)
    assert not any(secret in text for secret in SECRETS)
    assert [(e["event"], e["count"], e["kinds"]) for e in logs] == [
        ("quotes.yfinance.history_skipped", 2, ["RuntimeError"])
    ]
    assert logging.getLogger("yfinance").disabled is False  # the library's own logger is given back


def test_the_real_history_source_names_no_symbol_when_one_symbol_fails_and_one_answers(monkeypatch, caplog):
    days = [BUY_DAY, date(2025, 8, 29)]
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda tickers, **kw: _history(["ZZZT", "QQQXZZ"], days))
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _Ticker)
    monkeypatch.setattr(_Ticker, "metadata", {
        "ZZZT": {"currency": "USD"},
        "QQQXZZ": ValueError("QQQXZZ: no data found, symbol may be delisted"),
    })
    caplog.set_level(logging.DEBUG)

    with structlog.testing.capture_logs() as logs:
        rows, errors = close_fill._quiet_history([("ZZZT", "US"), ("QQQXZZ", "US"), ("ZZZT", "XX")], "1mo")

    assert [(row.symbol, row.date, row.close) for row in rows] == [
        ("ZZZT", day, Decimal("15.25")) for day in days
    ]
    assert sorted(errors) == ["UnsupportedMarket", "ValueError"]
    text = _everything_logged(caplog, logs)
    assert not any(secret in text for secret in SECRETS)
    assert [(e["event"], e["count"], e["kinds"]) for e in logs] == [
        ("quotes.yfinance.history_skipped", 2, ["UnsupportedMarket", "ValueError"])
    ]


def test_every_other_caller_of_the_history_source_still_gets_the_symbol_and_the_reason(monkeypatch):
    def failing(tickers, **kwargs):
        raise RuntimeError("no data")

    monkeypatch.setattr(yfinance_fetcher.yf, "download", failing)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _Ticker)

    with structlog.testing.capture_logs() as logs:
        rows, errors = yfinance_fetcher.fetch_history([("ZZZT", "US")], period="1mo")

    assert rows == [] and errors == ["ZZZT: ZZZT download failed: no data"]
    assert [(e["event"], e["symbol"]) for e in logs] == [("quotes.yfinance.skip", "ZZZT")]


def test_a_fill_through_the_real_history_source_logs_counts_only_when_the_source_fails(
    db_session, monkeypatch, caplog
):
    conn, batch_id = _posted(db_session)

    def failing(tickers, **kwargs):
        raise RuntimeError(f"no data for {tickers} at 15.25")

    monkeypatch.setattr(yfinance_fetcher.yf, "download", failing)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _Ticker)
    caplog.set_level(logging.DEBUG)

    with structlog.testing.capture_logs() as logs:
        report = fill_closes(db_session, conn, batch_id=batch_id, fetch=close_fill._quiet_history, now=NOW)

    assert (report.unanswered, report.days_filled, report.days_missing) == (2, 0, 14)
    text = _everything_logged(caplog, logs)
    assert not any(secret in text for secret in SECRETS)
    assert _closes(db_session) == {}


def test_the_default_source_of_a_fill_is_the_quiet_one(monkeypatch):
    monkeypatch.undo()  # conftest's stand-in for the default source
    assert close_fill._fetch_history is close_fill._quiet_history


def test_a_year_outside_the_market_calendar_is_refused(db_session):
    conn, batch_id = _posted(db_session)

    with pytest.raises(NotFillable, match="does not cover 2031"):
        fill_closes(db_session, conn, batch_id=batch_id, fetch=_Source(), now=datetime(2031, 1, 6, tzinfo=timezone.utc))


def test_the_log_line_carries_counts_only(db_session, caplog):
    conn, batch_id = _posted(db_session)
    caplog.set_level(logging.INFO, logger=close_fill.__name__)

    fill_closes(db_session, conn, batch_id=batch_id, fetch=_Source(without={("ZZZT", date(2025, 9, 8))}), now=NOW)

    lines = [record.getMessage() for record in caplog.records if record.name == close_fill.__name__]
    assert lines == [
        f"broker_sync.closes_filled connection_id={conn.id} batch_id={batch_id} symbols=2 not_covered=0 "
        "unanswered=0 filled=13 missing=1 uncounted=0 dry_run=false"
    ]
    assert "ZZZT" not in lines[0] and "15.25" not in lines[0]


def test_it_holds_no_lock_and_no_transaction_while_the_source_is_asked(db_session):
    conn, batch_id = _posted(db_session)
    open_transactions = []

    def source(items, period):
        open_transactions.append(db_session.in_transaction())
        return _Source()(items, period)

    report = fill_closes(db_session, conn, batch_id=batch_id, fetch=source, now=NOW)

    assert open_transactions == [False]
    assert report.days_filled == 14 and not db_session.in_transaction()
    # The module does not even import the locks: a fill cannot wait for, or hold up, a sync, a post or an upload.
    assert not {"connection_sync_lock", "lock_ledger_for_write", "locks", "posting"} & set(vars(close_fill))


# ---- the replay ----


def _replay_warnings(db, caplog) -> set[tuple[str, str]]:
    caplog.clear()
    caplog.set_level(logging.WARNING, logger=networth_backfill_service.__name__)
    networth_backfill_service.replay_snapshots_range(db, DEPOSIT_DAY, MARKET_DAYS[-1])
    db.rollback()
    return {
        (record.symbol, record.date)
        for record in caplog.records
        if record.getMessage() == "networth_backfill.replay.missing_price"
    }


def test_after_the_fill_the_replay_misses_no_close_of_the_batch(db_session, caplog):
    conn, batch_id = _posted(db_session)
    # Another symbol has closes on every day, as in production: the replay then knows the market was open and
    # values a held symbol without a close at zero instead of carrying its last close.
    for day in MARKET_DAYS:
        db_session.add(PriceHistory(
            symbol="WWWTZZ", market="US", date=day, close=Decimal("8.5"), currency="USD", source="yfinance",
        ))
    db_session.commit()
    before = _replay_warnings(db_session, caplog)
    assert ("ZZZT", "2025-08-28") in before and ("QQQXZZ", "2025-09-02") in before

    fill_closes(db_session, conn, batch_id=batch_id, fetch=_Source(), now=NOW)

    assert _replay_warnings(db_session, caplog) == set()


# ---- command line ----


def _factory(db):
    return sessionmaker(autocommit=False, autoflush=False, bind=db.get_bind())


def test_cli_post_fills_the_closes_and_says_which_snapshots_are_stale(db_session, capsys):
    conn, _run_, _rows = _scenario(db_session)
    value = review_posting(db_session, conn).confirmation
    source = _Source(without={("ZZZT", date(2025, 9, 8))})

    code = cli_main(
        ["post", "--connection", str(conn.id), "--confirm", value],
        db_factory=_factory(db_session), close_fetch=source, now=NOW, today=TODAY,
    )

    out = capsys.readouterr().out
    assert code == 0
    assert f"connection {conn.id}: batch 1, 4 row(s) written to the ledger, 0 row(s) sent to review" in out
    assert "closes: 2 symbol(s) of the batch, 13 day(s) filled, 1 day(s) still without a close" in out
    assert f"  to try those days again: fill-closes --connection {conn.id} --batch 1" in out
    assert "snapshots from 2025-08-27 on are stale and need a replay; none was started. To run it:" in out
    assert (
        '  POST /api/portfolio/history/backfill-networth {"from": "2025-08-27", "to": "2025-09-16", '
        '"phase": "snapshots"}'
    ) in out
    assert len(_days(db_session, "ZZZT")) == 11 and len(_days(db_session, "QQQXZZ")) == 2
    assert db_session.query(Transaction).count() == 3


def test_cli_a_failed_fill_leaves_the_batch_posted(db_session, capsys):
    conn, _run_, _rows = _scenario(db_session)
    value = review_posting(db_session, conn).confirmation

    def failing(items, period):
        raise RuntimeError(f"could not download {items}")

    code = cli_main(
        ["post", "--connection", str(conn.id), "--confirm", value],
        db_factory=_factory(db_session), close_fetch=failing, now=NOW, today=TODAY,
    )

    captured = capsys.readouterr()
    assert code == 0
    assert "batch 1, 4 row(s) written to the ledger" in captured.out
    assert (
        "warning: the batch is posted, but its closes were not filled: the history source could not be asked "
        "(RuntimeError)"
    ) in captured.out
    assert f"  to fill them: fill-closes --connection {conn.id} --batch 1" in captured.out
    assert "ZZZT" not in captured.out.split("warning:")[1] and "could not download" not in captured.out
    assert db_session.query(Transaction).count() == 3 and db_session.query(BrokerCashFlow).count() == 1
    assert db_session.query(BrokerPostingBatch).filter_by(undone_at=None).count() == 1
    assert _closes(db_session) == {}


def test_cli_a_fill_that_breaks_in_any_other_way_leaves_the_batch_posted(db_session, capsys, monkeypatch):
    conn, _run_, _rows = _scenario(db_session)
    value = review_posting(db_session, conn).confirmation

    def broken(*args, **kwargs):
        raise KeyError("ZZZT")

    monkeypatch.setattr("app.cli.broker_sync.fill_closes", broken)

    code = cli_main(["post", "--connection", str(conn.id), "--confirm", value], db_factory=_factory(db_session))

    out = capsys.readouterr().out
    assert code == 0
    assert "warning: the batch is posted, but its closes were not filled: KeyError" in out
    assert "ZZZT" not in out.split("warning:")[1].split("\n")[0]
    assert db_session.query(Transaction).count() == 3


class _FragileSession(Session):
    """A session whose database can go away: from then on anything that needs the database raises, a rollback
    and the reload of an expired row included."""

    dead = False

    def _gone(self):
        return OperationalError("SELECT 1", {}, Exception("server closed the connection unexpectedly"))

    def _connection_for_bind(self, *args, **kwargs):
        if self.dead:
            raise self._gone()
        return super()._connection_for_bind(*args, **kwargs)

    def rollback(self):
        if self.dead:
            raise self._gone()
        return super().rollback()


def _fragile_factory(db):
    return sessionmaker(autocommit=False, autoflush=False, bind=db.get_bind(), class_=_FragileSession)


def test_cli_a_database_that_goes_away_during_the_fill_leaves_the_post_a_success(db_session, capsys, monkeypatch):
    conn, _run_, _rows = _scenario(db_session)
    connection_id = conn.id
    value = review_posting(db_session, conn).confirmation

    def broken(db, connection, **kwargs):
        db.dead = True
        db.expire_all()  # every loaded row, the connection included, would have to be read again
        raise db._gone()

    monkeypatch.setattr("app.cli.broker_sync.fill_closes", broken)

    code = cli_main(
        ["post", "--connection", str(connection_id), "--confirm", value], db_factory=_fragile_factory(db_session)
    )

    captured = capsys.readouterr()
    assert code == 0
    assert f"connection {connection_id}: batch 1, 4 row(s) written to the ledger" in captured.out
    assert "warning: the batch is posted, but its closes were not filled: OperationalError" in captured.out
    assert f"  to fill them: fill-closes --connection {connection_id} --batch 1" in captured.out
    assert captured.err == ""
    db_session.expire_all()
    assert db_session.query(BrokerPostingBatch).filter_by(undone_at=None).count() == 1


@pytest.mark.parametrize("command", ["post", "fill-closes"])
def test_cli_a_database_that_goes_away_after_the_fill_still_prints_the_whole_result(
    db_session, capsys, monkeypatch, command
):
    if command == "post":
        conn, _run_, _rows = _scenario(db_session)
        argv = ["post", "--connection", str(conn.id), "--confirm", review_posting(db_session, conn).confirmation]
    else:
        conn, batch_id = _posted(db_session)
        argv = ["fill-closes", "--connection", str(conn.id), "--batch", str(batch_id)]
    connection_id = conn.id

    def then_gone(db, connection, **kwargs):
        report = close_fill.fill_closes(db, connection, **kwargs)
        db.dead = True
        db.expire_all()
        return report

    monkeypatch.setattr("app.cli.broker_sync.fill_closes", then_gone)

    code = cli_main(
        argv, db_factory=_fragile_factory(db_session),
        close_fetch=_Source(without={("ZZZT", date(2025, 9, 8))}), now=NOW, today=TODAY,
    )

    captured = capsys.readouterr()
    assert code == 0 and captured.err == ""
    assert "closes: 2 symbol(s) of the batch, 13 day(s) filled, 1 day(s) still without a close" in captured.out
    assert f"  to try those days again: fill-closes --connection {connection_id} --batch 1" in captured.out
    assert "snapshots from 2025-08-27 on are stale and need a replay; none was started. To run it:" in captured.out


def test_cli_says_when_missing_days_cannot_be_counted(db_session, capsys):
    conn, batch_id = _to_a_market_without_a_calendar(db_session)
    source = _Source([_bar("ZZZT", day, market="LSE", currency="GBp") for day in (BUY_DAY, date(2025, 8, 29))])

    code = cli_main(
        ["fill-closes", "--connection", str(conn.id), "--batch", str(batch_id)],
        db_factory=_factory(db_session), close_fetch=source, now=NOW, today=TODAY,
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "closes: 2 symbol(s) of the batch, 2 day(s) filled, 0 day(s) still without a close" in out
    assert (
        "note: missing days cannot be counted for 1 symbol(s) of a market without a calendar; rerun later" in out
    )
    assert f"  to try those days again: fill-closes --connection {conn.id} --batch {batch_id}" in out
    assert "note: 1 symbol(s) are of a market the history source does not serve; left alone" in out


def test_cli_a_report_and_a_refused_post_ask_for_no_close(db_session, capsys):
    conn, _run_, _rows = _scenario(db_session)
    source = _Source()
    base = ["--connection", str(conn.id)]

    assert cli_main(["post", *base], db_factory=_factory(db_session), close_fetch=source, now=NOW) == 0
    assert cli_main(
        ["post", *base, "--confirm", "0" * 12], db_factory=_factory(db_session), close_fetch=source, now=NOW
    ) == 1

    assert source.calls == [] and _closes(db_session) == {}
    assert "closes:" not in capsys.readouterr().out


def test_cli_fill_closes_dry_run_then_write(db_session, capsys):
    conn, batch_id = _posted(db_session)
    base = ["fill-closes", "--connection", str(conn.id), "--batch", str(batch_id)]
    kwargs = dict(db_factory=_factory(db_session), close_fetch=_Source(), now=NOW, today=TODAY)

    assert cli_main([*base, "--dry-run"], **kwargs) == 0
    out = capsys.readouterr().out
    assert "closes: 2 symbol(s) of the batch, 14 day(s) would be filled, 0 day(s) still without a close" in out
    assert "dry run: nothing was written" in out
    assert _closes(db_session) == {}

    assert cli_main(base, **kwargs) == 0
    out = capsys.readouterr().out
    assert "closes: 2 symbol(s) of the batch, 14 day(s) filled, 0 day(s) still without a close" in out
    assert "to try those days again" not in out
    assert "snapshots from 2025-08-27 on are stale and need a replay; none was started. To run it:" in out
    assert len(_closes(db_session)) == 14
    assert "ZZZT" not in out and "15.25" not in out

    assert cli_main(["fill-closes", "--connection", str(conn.id), "--batch", "99"], **kwargs) == 1
    assert f"error: connection {conn.id} has no batch 99" in capsys.readouterr().err


def test_cli_undo_post_leaves_the_closes(db_session, capsys):
    conn, batch_id = _posted(db_session)
    fill_closes(db_session, conn, batch_id=batch_id, fetch=_Source(), now=NOW)
    before = _closes(db_session)
    value = review_undo(db_session, conn).confirmation

    code = cli_main(
        ["undo-post", "--connection", str(conn.id), "--batch", str(batch_id), "--confirm", value],
        db_factory=_factory(db_session),
    )

    assert code == 0 and db_session.query(Transaction).count() == 0
    assert len(before) == 14 and _closes(db_session) == before


def test_no_test_reaches_the_history_source_by_default():
    """conftest replaces the default source, so a ``post`` in any test file stays off the network."""
    assert close_fill._fetch_history([("ZZZT", "US")], "1mo") == ([], [])


def test_the_fill_commands_say_that_a_shortened_session_is_filled_late(capsys):
    with pytest.raises(SystemExit):
        cli_main(["fill-closes", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "Run it again later" in text and "shortened US session" in text
