from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import ClassVar

import pandas as pd
import structlog.testing

from app.models import portfolio as models
from app.models.fx_rate import FXRate
from app.services import foreign_dividend_service


def _seed_tx(
    db_session,
    *,
    symbol: str,
    market: str,
    quantity: str,
    side: models.TransactionType = models.TransactionType.BUY,
    trade_date: datetime = datetime(2026, 1, 1),
) -> None:
    db_session.add(
        models.Transaction(
            symbol=symbol,
            market=market,
            type=side,
            quantity=Decimal(quantity),
            price=Decimal("100"),
            currency="USD",
            fx_rate_to_twd=Decimal("31"),
            fee=Decimal("0"),
            tax=Decimal("0"),
            trade_date=trade_date,
        )
    )


def _seed_fx(
    db_session,
    *dates: date,
    currency: str = "USD",
    rate: str = "31.50000000",
) -> None:
    for d in dates:
        db_session.merge(
            FXRate(
                currency=currency,
                date=d,
                rate_to_twd=Decimal(rate),
                source="test",
            )
        )
    db_session.commit()


class FakeTicker:
    calls: ClassVar[list[str]] = []
    failures: ClassVar[set[str]] = set()
    series: ClassVar[dict[str, dict[str, str]]] = {}
    currencies: ClassVar[dict[str, str]] = {}
    split_series: ClassVar[dict[str, dict[str, str]]] = {}

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        FakeTicker.calls.append(symbol)
        if symbol in FakeTicker.failures:
            raise RuntimeError("yfinance down")
        self.fast_info = {"currency": FakeTicker.currencies.get(symbol, "USD")}

    @property
    def splits(self):
        custom = FakeTicker.split_series.get(self.symbol, {})
        return pd.Series([float(v) for v in custom.values()], index=pd.to_datetime(list(custom.keys())), dtype="float64")


    @property
    def dividends(self):
        if self.symbol in FakeTicker.series:
            custom = FakeTicker.series[self.symbol]
            return pd.Series(
                [Decimal(v) for v in custom.values()],
                index=pd.to_datetime(list(custom.keys())),
            )
        if self.symbol == "AAPL":
            return pd.Series(
                [Decimal("0.24"), Decimal("0.25")],
                index=pd.to_datetime(["2026-05-15", "2026-02-14"]),
            )
        return pd.Series([Decimal("0.10")], index=pd.to_datetime(["2026-05-15"]))


def _reset_fake_ticker() -> None:
    FakeTicker.calls = []
    FakeTicker.failures = set()
    FakeTicker.series = {}
    FakeTicker.currencies = {}
    FakeTicker.split_series = {}


def test_refresh_today_upserts_dividends_and_is_idempotent(db_session, monkeypatch) -> None:
    _reset_fake_ticker()
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="10")
    _seed_fx(db_session, date(2026, 5, 15), date(2026, 2, 14))

    first = foreign_dividend_service.refresh_today(db_session)
    second = foreign_dividend_service.refresh_today(db_session)

    assert first["inserted"] == 2
    assert second["inserted"] == 0
    assert second["updated"] == 2
    assert db_session.query(models.Dividend).count() == 2
    row = db_session.query(models.Dividend).filter_by(symbol="AAPL").first()
    assert row.currency == "USD"
    assert row.fx_rate_to_twd == Decimal("31.50000000")


def test_refresh_today_skips_missing_fx_and_isolates_ticker_failure(
    db_session, monkeypatch
) -> None:
    _reset_fake_ticker()
    FakeTicker.failures = {"MSFT"}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="10")
    _seed_tx(db_session, symbol="MSFT", market="US", quantity="10")
    _seed_tx(db_session, symbol="VOD", market="LSE", quantity="10")
    _seed_fx(db_session, date(2026, 5, 15))

    result = foreign_dividend_service.refresh_today(db_session)

    assert result["requested"] == 3
    assert result["inserted"] == 2
    assert result["skipped"] == 2
    assert len(result["errors"]) == 1
    assert "MSFT (US)" in result["errors"][0]
    rows = db_session.query(models.Dividend).all()
    assert {(r.symbol, r.market) for r in rows} == {("AAPL", "US"), ("VOD", "LSE")}
    assert "MSFT" in FakeTicker.calls
    assert "VOD.L" in FakeTicker.calls


def test_refresh_today_fetches_closed_positions_and_skips_tw(
    db_session, monkeypatch
) -> None:
    _reset_fake_ticker()
    FakeTicker.series = {"UUUU": {"2026-02-14": "0.25", "2026-05-15": "0.30"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(
        db_session,
        symbol="UUUU",
        market="US",
        quantity="10",
        trade_date=datetime(2026, 1, 1),
    )
    _seed_tx(
        db_session,
        symbol="UUUU",
        market="US",
        quantity="10",
        side=models.TransactionType.SELL,
        trade_date=datetime(2026, 3, 1),
    )
    _seed_tx(db_session, symbol="2330", market="TW", quantity="10")
    _seed_fx(db_session, date(2026, 2, 14), date(2026, 5, 15))

    result = foreign_dividend_service.refresh_today(db_session)

    assert result["requested"] == 1
    assert result["inserted"] == 1
    assert FakeTicker.calls == ["UUUU"]
    rows = db_session.query(models.Dividend).all()
    assert len(rows) == 1
    assert rows[0].symbol == "UUUU"
    assert rows[0].ex_dividend_date.date() == date(2026, 2, 14)
    assert rows[0].amount == Decimal("2.50")
    assert rows[0].quantity_at_record_date == Decimal("10")


def test_refresh_today_ex_date_trade_entitlement(db_session, monkeypatch) -> None:
    _reset_fake_ticker()
    FakeTicker.series = {
        "AAPL": {"2026-05-15": "0.10"},
        "MSFT": {"2026-05-15": "0.10"},
        "NVDA": {"2026-05-15": "0.10"},
    }
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    # Buy ON ex-date -> earns nothing.
    _seed_tx(
        db_session,
        symbol="AAPL",
        market="US",
        quantity="10",
        trade_date=datetime(2026, 5, 15),
    )
    # Buy the day BEFORE ex-date -> entitled.
    _seed_tx(
        db_session,
        symbol="MSFT",
        market="US",
        quantity="5",
        trade_date=datetime(2026, 5, 14),
    )
    # Buy earlier and sell everything ON ex-date -> still entitled to full quantity.
    _seed_tx(
        db_session,
        symbol="NVDA",
        market="US",
        quantity="8",
        trade_date=datetime(2026, 5, 1),
    )
    _seed_tx(
        db_session,
        symbol="NVDA",
        market="US",
        quantity="8",
        side=models.TransactionType.SELL,
        trade_date=datetime(2026, 5, 15),
    )
    _seed_fx(db_session, date(2026, 5, 15))

    result = foreign_dividend_service.refresh_today(db_session)

    assert result["inserted"] == 2
    by_symbol = {
        r.symbol: r for r in db_session.query(models.Dividend).all()
    }
    assert "AAPL" not in by_symbol
    assert by_symbol["MSFT"].quantity_at_record_date == Decimal("5")
    assert by_symbol["MSFT"].amount == Decimal("0.50")
    assert by_symbol["NVDA"].quantity_at_record_date == Decimal("8")
    assert by_symbol["NVDA"].amount == Decimal("0.80")


def test_refresh_today_fx_lookback_window(db_session, monkeypatch) -> None:
    _reset_fake_ticker()
    FakeTicker.series = {
        "AAPL": {
            "2026-02-14": "0.20",
            "2026-04-20": "0.20",
            "2026-05-15": "0.20",
        }
    }
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="10")
    # 3 days before 2026-02-14 -> used.
    _seed_fx(db_session, date(2026, 2, 11), rate="31.20000000")
    # 8 days before 2026-04-20 -> outside 7-day window -> skipped.
    _seed_fx(db_session, date(2026, 4, 12), rate="30.80000000")
    # Both 2 days before and on 2026-05-15 -> ex-date rate wins.
    _seed_fx(db_session, date(2026, 5, 13), rate="31.10000000")
    _seed_fx(db_session, date(2026, 5, 15), rate="31.90000000")

    result = foreign_dividend_service.refresh_today(db_session)

    assert result["inserted"] == 2
    assert result["skipped"] == 1
    by_date = {
        r.ex_dividend_date.date(): r
        for r in db_session.query(models.Dividend).filter_by(symbol="AAPL").all()
    }
    assert set(by_date.keys()) == {date(2026, 2, 14), date(2026, 5, 15)}
    assert by_date[date(2026, 2, 14)].fx_rate_to_twd == Decimal("31.20000000")
    assert by_date[date(2026, 5, 15)].fx_rate_to_twd == Decimal("31.90000000")


def test_refresh_today_gbp_pence_keeps_pound_fx_rate(db_session, monkeypatch) -> None:
    _reset_fake_ticker()
    FakeTicker.currencies = {"VOD.L": "GBp"}
    FakeTicker.series = {"VOD.L": {"2026-05-15": "4.50"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="VOD", market="LSE", quantity="100")
    _seed_fx(db_session, date(2026, 5, 13), currency="GBP", rate="40.50000000")

    result = foreign_dividend_service.refresh_today(db_session)

    assert result["inserted"] == 1
    rows = db_session.query(models.Dividend).filter_by(symbol="VOD").all()
    assert len(rows) == 1
    assert rows[0].currency == "GBp"
    assert rows[0].fx_rate_to_twd == Decimal("40.50000000")
    assert rows[0].amount == Decimal("450.0000")
    assert rows[0].quantity_at_record_date == Decimal("100")


def test_refresh_today_keeps_manual_row_untouched(db_session, monkeypatch) -> None:
    _reset_fake_ticker()
    FakeTicker.series = {"AAPL": {"2026-05-15": "0.25"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="10")
    ex_dt = datetime(2026, 5, 15, tzinfo=timezone.utc)
    db_session.add(
        models.Dividend(
            symbol="AAPL",
            market="US",
            amount=Decimal("99.99"),
            currency="USD",
            fx_rate_to_twd=Decimal("30.00000000"),
            ex_dividend_date=ex_dt,
            received_date=ex_dt,
            fee=Decimal("0"),
            tax=Decimal("0"),
            source="manual",
        )
    )
    db_session.commit()

    with structlog.testing.capture_logs() as logs:
        result = foreign_dividend_service.refresh_today(db_session)

    assert result["kept"] == 1
    assert result["inserted"] == 0
    assert result["updated"] == 0
    assert result["skipped"] == 0
    done = next(e for e in logs if e["event"] == "quotes.foreign_dividends.done")
    assert (done["kept"], done["inserted"], done["updated"]) == (1, 0, 0)
    rows = db_session.query(models.Dividend).filter_by(symbol="AAPL").all()
    assert len(rows) == 1
    assert rows[0].amount == Decimal("99.99")
    assert rows[0].source == "manual"


def test_refresh_today_reports_stale_yfinance_row_without_deleting(
    db_session, monkeypatch
) -> None:
    _reset_fake_ticker()
    FakeTicker.series = {"AAPL": {"2026-05-15": "0.25"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(
        db_session,
        symbol="AAPL",
        market="US",
        quantity="10",
        trade_date=datetime(2026, 1, 1),
    )
    _seed_tx(
        db_session,
        symbol="AAPL",
        market="US",
        quantity="10",
        side=models.TransactionType.SELL,
        trade_date=datetime(2026, 2, 1),
    )
    ex_dt = datetime(2026, 5, 15, tzinfo=timezone.utc)
    db_session.add(
        models.Dividend(
            symbol="AAPL",
            market="US",
            amount=Decimal("2.50"),
            currency="USD",
            fx_rate_to_twd=Decimal("31.50000000"),
            ex_dividend_date=ex_dt,
            received_date=ex_dt,
            fee=Decimal("0"),
            tax=Decimal("0"),
            source="yfinance",
        )
    )
    db_session.commit()

    result = foreign_dividend_service.refresh_today(db_session)

    assert result["stale"] == 1
    assert result["inserted"] == 0
    assert result["updated"] == 0
    rows = db_session.query(models.Dividend).filter_by(symbol="AAPL").all()
    assert len(rows) == 1
    assert rows[0].amount == Decimal("2.50")
    assert rows[0].source == "yfinance"


def test_refresh_today_sets_and_updates_quantity_at_record_date(
    db_session, monkeypatch
) -> None:
    _reset_fake_ticker()
    FakeTicker.series = {"AAPL": {"2026-05-15": "0.25"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(
        db_session,
        symbol="AAPL",
        market="US",
        quantity="10",
        trade_date=datetime(2026, 1, 1),
    )
    _seed_fx(db_session, date(2026, 5, 15))

    first = foreign_dividend_service.refresh_today(db_session)
    assert first["inserted"] == 1
    row = db_session.query(models.Dividend).filter_by(symbol="AAPL").one()
    assert row.quantity_at_record_date == Decimal("10")
    assert row.amount == Decimal("2.50")

    _seed_tx(
        db_session,
        symbol="AAPL",
        market="US",
        quantity="5",
        trade_date=datetime(2026, 3, 1),
    )
    db_session.commit()

    second = foreign_dividend_service.refresh_today(db_session)
    assert second["inserted"] == 0
    assert second["updated"] == 1
    row = db_session.query(models.Dividend).filter_by(symbol="AAPL").one()
    assert row.quantity_at_record_date == Decimal("15")
    assert row.amount == Decimal("3.75")
    assert row.source == "yfinance"


def test_refresh_today_result_keys_and_done_log(db_session, monkeypatch) -> None:
    _reset_fake_ticker()
    FakeTicker.failures = {"MSFT"}
    FakeTicker.series = {"AAPL": {"2026-05-15": "0.25"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="10")
    _seed_tx(db_session, symbol="MSFT", market="US", quantity="10")
    _seed_fx(db_session, date(2026, 5, 15))

    with structlog.testing.capture_logs() as logs:
        result = foreign_dividend_service.refresh_today(db_session)

    assert set(result.keys()) == {
        "requested",
        "inserted",
        "updated",
        "kept",
        "stale",
        "skipped",
        "errors",
    }
    done_logs = [
        entry
        for entry in logs
        if entry.get("event") == "quotes.foreign_dividends.done"
    ]
    assert len(done_logs) == 1
    done = done_logs[0]
    assert done["requested"] == result["requested"]
    assert done["inserted"] == result["inserted"]
    assert done["updated"] == result["updated"]
    assert done["kept"] == result["kept"]
    assert done["stale"] == result["stale"]
    assert done["skipped"] == result["skipped"]
    assert done["errors"] == len(result["errors"])
    rows = db_session.query(models.Dividend).all()
    assert len(rows) == 1
    assert rows[0].symbol == "AAPL"


def test_failed_ticker_is_rolled_back_and_not_counted(db_session, monkeypatch) -> None:
    """The first row of the series is valid, the second is not: the ticker fails as a whole, so the
    row it had already added is rolled back and must not be reported as inserted."""
    _reset_fake_ticker()
    FakeTicker.series = {
        "AAPL": {"2026-02-14": "0.25", "2026-05-15": "-1"},
        "MSFT": {"2026-05-15": "0.10"},
    }
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="10")
    _seed_tx(db_session, symbol="MSFT", market="US", quantity="10")
    _seed_fx(db_session, date(2026, 2, 14), date(2026, 5, 15))

    with structlog.testing.capture_logs() as logs:
        result = foreign_dividend_service.refresh_today(db_session)

    assert {r.symbol for r in db_session.query(models.Dividend).all()} == {"MSFT"}
    assert result["inserted"] == 1
    assert result["skipped"] == 1
    assert len(result["errors"]) == 1 and result["errors"][0].startswith("AAPL (US)")
    done = next(e for e in logs if e["event"] == "quotes.foreign_dividends.done")
    assert (done["requested"], done["inserted"], done["skipped"], done["errors"]) == (2, 1, 1, 1)


def test_stale_row_is_named_in_the_log(db_session, monkeypatch) -> None:
    _reset_fake_ticker()
    FakeTicker.series = {"AAPL": {"2026-05-15": "0.25"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="10", trade_date=datetime(2026, 5, 15))
    ex_dt = datetime(2026, 5, 15, tzinfo=timezone.utc)
    db_session.add(
        models.Dividend(
            symbol="AAPL", market="US", amount=Decimal("2.50"), currency="USD",
            fx_rate_to_twd=Decimal("31.50000000"), ex_dividend_date=ex_dt, received_date=ex_dt,
            fee=Decimal("0"), tax=Decimal("0"), source="yfinance",
        )
    )
    db_session.commit()

    with structlog.testing.capture_logs() as logs:
        result = foreign_dividend_service.refresh_today(db_session)

    assert result["stale"] == 1
    stale = [e for e in logs if e["event"] == "quotes.foreign_dividends.stale"]
    assert len(stale) == 1
    assert (stale[0]["symbol"], stale[0]["market"], stale[0]["ex_dividend_date"]) == ("AAPL", "US", "2026-05-15")


def test_a_manual_row_without_a_holding_is_not_called_stale(db_session, monkeypatch) -> None:
    _reset_fake_ticker()
    FakeTicker.series = {"AAPL": {"2026-05-15": "0.25"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="10", trade_date=datetime(2026, 5, 15))
    ex_dt = datetime(2026, 5, 15, tzinfo=timezone.utc)
    db_session.add(
        models.Dividend(
            symbol="AAPL", market="US", amount=Decimal("2.50"), currency="USD",
            fx_rate_to_twd=Decimal("31.50000000"), ex_dividend_date=ex_dt, received_date=ex_dt,
            fee=Decimal("0"), tax=Decimal("0"), source="manual",
        )
    )
    db_session.commit()

    result = foreign_dividend_service.refresh_today(db_session)

    assert (result["stale"], result["kept"], result["inserted"], result["updated"]) == (0, 0, 0, 0)


def test_two_rows_on_one_ex_date_are_left_alone(db_session, monkeypatch) -> None:
    _reset_fake_ticker()
    FakeTicker.series = {"AAPL": {"2026-05-15": "0.25"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="10")
    _seed_fx(db_session, date(2026, 5, 15))
    ex_dt = datetime(2026, 5, 15, tzinfo=timezone.utc)
    for amount in ("1.00", "2.00"):
        db_session.add(
            models.Dividend(
                symbol="AAPL", market="US", amount=Decimal(amount), currency="USD",
                fx_rate_to_twd=Decimal("31.50000000"), ex_dividend_date=ex_dt, received_date=ex_dt,
                fee=Decimal("0"), tax=Decimal("0"), source="yfinance",
            )
        )
    db_session.commit()

    result = foreign_dividend_service.refresh_today(db_session)

    assert (result["kept"], result["inserted"], result["updated"]) == (1, 0, 0)
    assert sorted(r.amount for r in db_session.query(models.Dividend).all()) == [Decimal("1.00"), Decimal("2.00")]


def test_day_reads_utc_midnight_and_taipei_midnight_as_the_same_day() -> None:
    taipei = timezone(timedelta(hours=8))
    assert foreign_dividend_service._day(datetime(2026, 5, 15, tzinfo=timezone.utc)) == date(2026, 5, 15)
    assert foreign_dividend_service._day(datetime(2026, 5, 15, tzinfo=taipei)) == date(2026, 5, 15)
    # the same two instants as a session in another time zone would return them
    new_york = timezone(timedelta(hours=-5))
    assert foreign_dividend_service._day(datetime(2026, 5, 15, tzinfo=timezone.utc).astimezone(new_york)) == date(2026, 5, 15)
    assert foreign_dividend_service._day(datetime(2026, 5, 15, tzinfo=taipei).astimezone(new_york)) == date(2026, 5, 15)
    assert foreign_dividend_service._day(datetime(2026, 5, 15)) == date(2026, 5, 15)
    assert foreign_dividend_service._day(date(2026, 5, 15)) == date(2026, 5, 15)


def test_trades_are_read_as_days_and_signed_quantities(db_session) -> None:
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="10", trade_date=datetime(2026, 5, 14))
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="4", side=models.TransactionType.SELL, trade_date=datetime(2026, 5, 20))
    _seed_tx(db_session, symbol="VOD", market="LSE", quantity="7", trade_date=datetime(2026, 5, 1))
    _seed_tx(db_session, symbol="2330", market="TW", quantity="1000", trade_date=datetime(2026, 5, 1))
    db_session.commit()

    trades = foreign_dividend_service._foreign_trades(db_session)

    assert {key: sorted(rows) for key, rows in trades.items()} == {
        ("AAPL", "US"): [(date(2026, 5, 14), Decimal("10")), (date(2026, 5, 20), Decimal("-4"))],
        ("VOD", "LSE"): [(date(2026, 5, 1), Decimal("7"))],
    }
    held = foreign_dividend_service._quantity_held_at
    assert held(trades[("AAPL", "US")], date(2026, 5, 14)) == Decimal("0")
    assert held(trades[("AAPL", "US")], date(2026, 5, 15)) == Decimal("10")
    assert held(trades[("AAPL", "US")], date(2026, 5, 20)) == Decimal("10")
    assert held(trades[("AAPL", "US")], date(2026, 5, 21)) == Decimal("6")


def test_position_sold_before_a_later_split_gets_the_dividend_of_its_own_share_count(db_session, monkeypatch) -> None:
    """yfinance quotes past dividends per share of today's share count. Five shares held over an ex-date
    and sold before a 4-for-1 split earned four times the quoted figure per share."""
    _reset_fake_ticker()
    FakeTicker.series = {"AAPL": {"2026-02-13": "0.05"}}
    FakeTicker.split_series = {"AAPL": {"2026-06-01": "4"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="5", trade_date=datetime(2026, 1, 12))
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="5", side=models.TransactionType.SELL, trade_date=datetime(2026, 3, 20))
    _seed_fx(db_session, date(2026, 2, 13))

    result = foreign_dividend_service.refresh_today(db_session)

    assert result["inserted"] == 1
    row = db_session.query(models.Dividend).one()
    assert row.quantity_at_record_date == Decimal("5")
    assert row.cash_dividend_per_share == Decimal("0.20")
    assert row.amount == Decimal("1.00")


def test_position_held_across_a_split_counts_the_split_shares(db_session, monkeypatch) -> None:
    _reset_fake_ticker()
    # quoted per share of today's count (after the 2-for-1 split of 2026-03-02)
    FakeTicker.series = {"AAPL": {"2026-02-13": "0.10", "2026-03-02": "0.11", "2026-05-15": "0.12"}}
    FakeTicker.split_series = {"AAPL": {"2026-03-02": "2"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="10", trade_date=datetime(2026, 1, 5))
    # bought after the split: already in the new share count
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="4", trade_date=datetime(2026, 4, 1))
    _seed_fx(db_session, date(2026, 2, 13), date(2026, 3, 2), date(2026, 5, 15))

    foreign_dividend_service.refresh_today(db_session)

    rows = {r.ex_dividend_date.date(): r for r in db_session.query(models.Dividend).all()}
    before = rows[date(2026, 2, 13)]
    assert (before.quantity_at_record_date, before.cash_dividend_per_share, before.amount) == (Decimal("10"), Decimal("0.20"), Decimal("2.00"))
    # ex-date on the split day: the holding is already doubled and the quote is per new share
    on_split = rows[date(2026, 3, 2)]
    assert (on_split.quantity_at_record_date, on_split.cash_dividend_per_share, on_split.amount) == (Decimal("20"), Decimal("0.11"), Decimal("2.20"))
    after = rows[date(2026, 5, 15)]
    assert (after.quantity_at_record_date, after.cash_dividend_per_share, after.amount) == (Decimal("24"), Decimal("0.12"), Decimal("2.88"))


def test_reverse_split_and_two_splits_compose() -> None:
    splits = [(date(2026, 3, 2), Decimal("2")), (date(2026, 9, 1), Decimal("0.1"))]
    factor = foreign_dividend_service._split_factor
    assert factor(splits, date(2026, 1, 1)) == Decimal("0.2")
    assert factor(splits, date(2026, 3, 2)) == Decimal("0.1")  # a split on the day itself is already in
    assert factor(splits, date(2026, 1, 1), date(2026, 3, 2)) == Decimal("2")
    assert factor(splits, date(2026, 1, 1), date(2026, 3, 1)) == Decimal("1")
    assert factor([], date(2026, 1, 1)) == Decimal("1")


def test_the_holding_is_read_from_stored_trades_not_the_corporate_action_table(db_session, monkeypatch) -> None:
    """A foreign split row in corporate_actions must not be applied on top of the ticker's own splits."""
    from app.models.corporate_action import CorporateAction

    _reset_fake_ticker()
    FakeTicker.series = {"AAPL": {"2026-05-15": "0.10"}}
    FakeTicker.split_series = {"AAPL": {"2026-03-02": "2"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="10", trade_date=datetime(2026, 1, 5))
    _seed_fx(db_session, date(2026, 5, 15))
    db_session.add(CorporateAction(symbol="AAPL", market="US", effective_date=date(2026, 3, 2), action_type="SPLIT",
                                   ratio=Decimal("2"), source="test", source_event_key="test-aapl-2026-03-02"))
    db_session.commit()

    foreign_dividend_service.refresh_today(db_session)

    row = db_session.query(models.Dividend).one()
    assert (row.quantity_at_record_date, row.amount) == (Decimal("20"), Decimal("2.00"))


def test_reverse_split_leaves_no_residue_on_a_sold_position(db_session, monkeypatch) -> None:
    """11 shares, a 1-for-11 reverse split (the ratio arrives as the float 0.0909…), the one share sold.
    11 x 0.0909… - 1 is 1E-17, not 0: unrounded it wrote a dividend of a fraction of a cent, failed the
    amount check and rolled back the ticker's earlier, earned dividend with it."""
    _reset_fake_ticker()
    FakeTicker.series = {"AAPL": {"2026-02-13": "0.01", "2026-05-15": "1"}}
    FakeTicker.split_series = {"AAPL": {"2026-03-02": 1 / 11}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="11", trade_date=datetime(2026, 1, 5))
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="1", side=models.TransactionType.SELL, trade_date=datetime(2026, 4, 1))
    _seed_fx(db_session, date(2026, 2, 13), date(2026, 5, 15))

    result = foreign_dividend_service.refresh_today(db_session)

    assert result["errors"] == [] and result["skipped"] == 0
    row = db_session.query(models.Dividend).one()
    assert row.ex_dividend_date.date() == date(2026, 2, 13)
    assert row.quantity_at_record_date == Decimal("11")
    held = foreign_dividend_service._quantity_held_at
    splits = [(date(2026, 3, 2), Decimal(str(1 / 11)))]
    assert held([(date(2026, 1, 5), Decimal("11"))], date(2026, 5, 15), splits) == Decimal("1")
    assert held([(date(2026, 1, 5), Decimal("11")), (date(2026, 4, 1), Decimal("-1"))], date(2026, 5, 15), splits) == Decimal("0")


def test_a_dividend_below_the_stored_scale_is_skipped_not_fatal(db_session, monkeypatch) -> None:
    _reset_fake_ticker()
    FakeTicker.series = {"AAPL": {"2026-02-13": "0.00001", "2026-05-15": "0.25"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="1")
    _seed_fx(db_session, date(2026, 2, 13), date(2026, 5, 15))

    with structlog.testing.capture_logs() as logs:
        result = foreign_dividend_service.refresh_today(db_session)

    assert (result["inserted"], result["skipped"], result["errors"]) == (1, 1, [])
    assert db_session.query(models.Dividend).one().ex_dividend_date.date() == date(2026, 5, 15)
    assert [e["reason"] for e in logs if e["event"] == "quotes.foreign_dividends.skip"] == ["zero_amount"]


def test_stored_row_the_feed_no_longer_lists_is_reported(db_session, monkeypatch) -> None:
    """The stale check walks the stored rows, not the feed: a day the feed dropped is seen too."""
    _reset_fake_ticker()
    FakeTicker.series = {"AAPL": {"2026-05-15": "0.25"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="10", trade_date=datetime(2026, 3, 1))
    _seed_fx(db_session, date(2026, 5, 15))
    for day, source in ((date(2026, 2, 13), "yfinance"), (date(2026, 4, 10), "yfinance"), (date(2026, 4, 20), "manual")):
        when = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        db_session.add(
            models.Dividend(
                symbol="AAPL", market="US", amount=Decimal("1.00"), currency="USD",
                fx_rate_to_twd=Decimal("31.50000000"), ex_dividend_date=when, received_date=when,
                fee=Decimal("0"), tax=Decimal("0"), source=source,
            )
        )
    db_session.commit()

    with structlog.testing.capture_logs() as logs:
        result = foreign_dividend_service.refresh_today(db_session)

    stale = sorted((e["ex_dividend_date"], e["reason"]) for e in logs if e["event"] == "quotes.foreign_dividends.stale")
    # 02-13: nothing held before it; 04-10: held, but the feed has no such day; the manual row is not the job's
    assert stale == [("2026-02-13", "no_holding"), ("2026-04-10", "not_in_feed")]
    assert result["stale"] == 2 and result["inserted"] == 1
    assert db_session.query(models.Dividend).count() == 4
    assert {r.amount for r in db_session.query(models.Dividend).filter(models.Dividend.source != "yfinance")} == {Decimal("1.00")}


def test_a_hand_edit_takes_a_fetched_row_over(db_session, monkeypatch) -> None:
    from app.schemas import portfolio as schemas
    from app.services import portfolio_service

    _reset_fake_ticker()
    FakeTicker.series = {"AAPL": {"2026-05-15": "0.25"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="10")
    _seed_fx(db_session, date(2026, 5, 15))
    foreign_dividend_service.refresh_today(db_session)
    row = db_session.query(models.Dividend).one()
    assert (row.source, row.amount) == ("yfinance", Decimal("2.50"))

    # the edit form sends the row back with its source, as the API returned it
    edit = schemas.DividendCreate(
        symbol="AAPL", market="US", amount=Decimal("1.75"), currency="USD", fx_rate_to_twd=Decimal("31.5"),
        ex_dividend_date=datetime(2026, 5, 15, tzinfo=timezone.utc), tax=Decimal("0.75"), source="yfinance",
    )
    portfolio_service.update_dividend(db_session, row.id, edit)
    result = foreign_dividend_service.refresh_today(db_session)

    row = db_session.query(models.Dividend).one()
    assert (row.source, row.amount, row.tax) == ("manual", Decimal("1.75"), Decimal("0.75"))
    assert (result["kept"], result["updated"], result["inserted"]) == (1, 0, 0)


def test_a_dividend_created_by_hand_cannot_claim_the_job_source(db_session, monkeypatch) -> None:
    from app.schemas import portfolio as schemas
    from app.services import portfolio_service

    _reset_fake_ticker()
    FakeTicker.series = {"AAPL": {"2026-05-15": "0.25"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="10")
    _seed_fx(db_session, date(2026, 5, 15))
    created = portfolio_service.create_dividend(db_session, schemas.DividendCreate(
        symbol="AAPL", market="US", amount=Decimal("9.99"), currency="USD", fx_rate_to_twd=Decimal("31.5"),
        ex_dividend_date=datetime(2026, 5, 15, tzinfo=timezone.utc), source="YFinance",
    ))
    assert created.source == "manual"
    kept_source = portfolio_service.create_dividend(db_session, schemas.DividendCreate(
        symbol="MSFT", market="US", amount=Decimal("1.00"), currency="USD", fx_rate_to_twd=Decimal("31.5"),
        ex_dividend_date=datetime(2026, 5, 15, tzinfo=timezone.utc), source="csv",
    ))
    assert kept_source.source == "csv"

    result = foreign_dividend_service.refresh_today(db_session)

    assert db_session.query(models.Dividend).filter_by(symbol="AAPL").one().amount == Decimal("9.99")
    assert result["kept"] == 1


def test_an_empty_feed_reports_no_row_as_dropped(db_session, monkeypatch) -> None:
    """yfinance answers a failed fetch with an empty series: that is not a rewritten history."""
    _reset_fake_ticker()
    FakeTicker.series = {"AAPL": {"2026-05-15": "0.25"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(db_session, symbol="AAPL", market="US", quantity="10")
    _seed_fx(db_session, date(2026, 5, 15))
    foreign_dividend_service.refresh_today(db_session)
    FakeTicker.series = {"AAPL": {}}

    with structlog.testing.capture_logs() as logs:
        result = foreign_dividend_service.refresh_today(db_session)

    assert result["stale"] == 0 and result["errors"] == []
    assert [e for e in logs if e["event"] == "quotes.foreign_dividends.stale"] == []
    assert db_session.query(models.Dividend).count() == 1


def test_eight_decimal_quantity_kept_in_holding_and_dividend_record(
    db_session, monkeypatch
) -> None:
    _reset_fake_ticker()
    FakeTicker.series = {"ACME": {"2025-09-15": "1.00"}}
    monkeypatch.setattr(foreign_dividend_service.yf, "Ticker", FakeTicker)
    _seed_tx(
        db_session,
        symbol="ACME",
        market="US",
        quantity="1.12345678",
        trade_date=datetime(2025, 6, 1, tzinfo=timezone.utc),
    )
    _seed_tx(
        db_session,
        symbol="ACME",
        market="US",
        quantity="0.00000011",
        trade_date=datetime(2025, 7, 1, tzinfo=timezone.utc),
    )
    _seed_fx(db_session, date(2025, 9, 15))

    expected_qty = Decimal("1.12345689")
    held = foreign_dividend_service._quantity_held_at(
        [
            (date(2025, 6, 1), Decimal("1.12345678")),
            (date(2025, 7, 1), Decimal("0.00000011")),
        ],
        date(2025, 9, 15),
    )
    assert held == expected_qty

    result = foreign_dividend_service.refresh_today(db_session)

    assert result["inserted"] == 1
    row = db_session.query(models.Dividend).filter_by(symbol="ACME").one()
    assert row.quantity_at_record_date == expected_qty


def test_split_residue_on_sold_out_position_is_still_exact_zero() -> None:
    # 1-for-11 reverse split arrives as a float; buying 11 pre-split and selling 1 post-split
    # leaves a ~1E-17 Decimal residue before quantization, which must round to exact 0.
    ratio = Decimal(str(1 / 11))
    held = foreign_dividend_service._quantity_held_at(
        [
            (date(2025, 1, 10), Decimal("11")),
            (date(2025, 3, 10), Decimal("-1")),
        ],
        date(2025, 5, 1),
        splits=[(date(2025, 2, 1), ratio)],
    )
    assert held == Decimal("0")
