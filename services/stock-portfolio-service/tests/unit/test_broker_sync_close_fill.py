"""Unit tests for the closes filled after a posting batch.

Every symbol, quantity, price and date here is invented. The history source is always a fake: no test asks the
network. The scenario: a deposit on Wednesday 2025-08-27, a buy of ZZZT on the 28th that is still held, and a buy
of QQQXZZ on Friday the 29th that is sold on Wednesday 2025-09-03. Monday 2025-09-01 is a US market holiday.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy.orm import sessionmaker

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
    # there is no calendar to say which days the market traded.
    assert _days(db_session, "ZZZT") == [BUY_DAY, date(2025, 8, 29), LABOR_DAY]
    assert set(_closes(db_session).values()) == {(Decimal("15.25"), "GBp", "yfinance")}
    # The other symbol's market has its own feed: it is counted and not asked for.
    assert (report.symbols, report.not_covered, report.days_filled, report.days_missing) == (2, 1, 3, 0)
    assert [items for items, _period in source.calls] == [[("ZZZT", "LSE")]]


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
        "unanswered=0 filled=13 missing=1 dry_run=false"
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
