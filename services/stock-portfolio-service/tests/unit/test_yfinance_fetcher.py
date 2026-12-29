from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pandas as pd
import pytest

from app.models.price_history import PriceHistory
from app.services.quotes import yfinance_fetcher


def _df(
    close: str,
    *,
    open_: str = "1",
    high: str = "2",
    low: str = "1",
    volume: int = 100,
    day: date = date(2026, 6, 5),
) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Open": [Decimal(open_)],
            "High": [Decimal(high)],
            "Low": [Decimal(low)],
            "Close": [Decimal(close)],
            "Volume": [volume],
        },
        index=pd.to_datetime([day]),
    )


class _FakeTicker:
    metadata: dict[str, dict[str, object]] = {}

    def __init__(self, yf_symbol: str) -> None:
        self.yf_symbol = yf_symbol

    def get_history_metadata(self) -> dict[str, object]:
        value = self.metadata[self.yf_symbol]
        if isinstance(value, Exception):
            raise value
        return value


def test_us_ticker_fetched_without_suffix(monkeypatch) -> None:
    seen = []

    def fake_download(tickers, **kwargs):
        seen.extend(tickers)
        return pd.concat({"AAPL": _df("190.50")}, axis=1)

    monkeypatch.setattr(yfinance_fetcher.yf, "download", fake_download)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    _FakeTicker.metadata = {"AAPL": {"currency": "USD", "regularMarketPrice": "190.50"}}

    rows, errors = yfinance_fetcher.fetch([("AAPL", "US")])

    assert seen == ["AAPL"]
    assert errors == []
    assert rows[0].symbol == "AAPL"
    assert rows[0].market == "US"


def test_lse_ticker_fetched_with_l_suffix(monkeypatch) -> None:
    seen = []

    def fake_download(tickers, **kwargs):
        seen.extend(tickers)
        return pd.concat({"VOD.L": _df("8050.0")}, axis=1)

    monkeypatch.setattr(yfinance_fetcher.yf, "download", fake_download)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    _FakeTicker.metadata = {"VOD.L": {"currency": "GBp", "regularMarketPrice": "8050.0"}}

    rows, errors = yfinance_fetcher.fetch([("VOD", "LSE")])

    assert seen == ["VOD.L"]
    assert errors == []
    assert rows[0].currency == "GBp"
    assert rows[0].close == Decimal("8050.0")


def test_lse_ticker_with_existing_suffix_is_not_double_suffixed(monkeypatch) -> None:
    seen = []

    def fake_download(tickers, **kwargs):
        seen.extend(tickers)
        return pd.concat({"VOD.L": _df("8050.0")}, axis=1)

    monkeypatch.setattr(yfinance_fetcher.yf, "download", fake_download)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    _FakeTicker.metadata = {"VOD.L": {"currency": "GBp", "regularMarketPrice": "8050.0"}}

    rows, errors = yfinance_fetcher.fetch([("VOD.L", "LSE")])

    assert seen == ["VOD.L"]
    assert errors == []
    assert rows[0].symbol == "VOD"


def test_get_quotes_reads_latest_price_history(db_session) -> None:
    db_session.add_all(
        [
            PriceHistory(
                symbol="AAPL",
                market="US",
                date=date(2026, 6, 4),
                close=Decimal("190.00"),
                currency="USD",
                source="yfinance",
            ),
            PriceHistory(
                symbol="AAPL",
                market="US",
                date=date(2026, 6, 5),
                close=Decimal("195.50"),
                currency="USD",
                source="yfinance",
            ),
        ]
    )
    db_session.commit()

    quotes = yfinance_fetcher.get_quotes(db_session, [("AAPL", "US")])

    assert quotes[("AAPL", "US")]["close"] == Decimal("195.5000")
    assert quotes[("AAPL", "US")]["currency"] == "USD"


def test_gbp_minor_unit_is_persisted_verbatim(db_session, monkeypatch) -> None:
    def fake_download(tickers, **kwargs):
        return pd.concat({"VOD.L": _df("8050.0")}, axis=1)

    monkeypatch.setattr(yfinance_fetcher.yf, "download", fake_download)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    _FakeTicker.metadata = {"VOD.L": {"currency": "GBp", "regularMarketPrice": "8050.0"}}

    result = yfinance_fetcher.refresh_daily_ohlc(db_session, [("VOD", "LSE")])

    assert result.ok_count == 1
    row = db_session.query(PriceHistory).one()
    assert row.symbol == "VOD"
    assert row.market == "LSE"
    assert row.close == Decimal("8050.0000")
    assert row.currency == "GBp"
    assert row.source == "yfinance"


def test_get_quotes_resolves_both_spellings_to_canonical_key(db_session) -> None:
    db_session.add(
        PriceHistory(
            symbol="VOD",
            market="LSE",
            date=date(2026, 6, 5),
            close=Decimal("8050.0"),
            currency="GBp",
            source="yfinance",
        )
    )
    db_session.commit()

    bare = yfinance_fetcher.get_quotes(db_session, [("VOD", "LSE")])
    suffixed = yfinance_fetcher.get_quotes(db_session, [("VOD.L", "LSE")])

    assert ("VOD", "LSE") in bare and ("VOD", "LSE") in suffixed
    assert bare[("VOD", "LSE")]["close"] == Decimal("8050.0000")
    assert suffixed[("VOD", "LSE")]["close"] == Decimal("8050.0000")
    assert ("VOD.L", "LSE") not in suffixed


def test_get_quotes_batches_multiple_keys_in_one_query(db_session) -> None:
    db_session.add_all(
        [
            PriceHistory(
                symbol="AAPL",
                market="US",
                date=date(2026, 6, 3),
                close=Decimal("180.0"),
                currency="USD",
                source="yfinance",
            ),
            PriceHistory(
                symbol="AAPL",
                market="US",
                date=date(2026, 6, 5),
                close=Decimal("195.5"),
                currency="USD",
                source="yfinance",
            ),
            PriceHistory(
                symbol="MSFT",
                market="US",
                date=date(2026, 6, 4),
                close=Decimal("420.0"),
                currency="USD",
                source="yfinance",
            ),
            PriceHistory(
                symbol="VOD",
                market="LSE",
                date=date(2026, 6, 5),
                close=Decimal("8050.0"),
                currency="GBp",
                source="yfinance",
            ),
        ]
    )
    db_session.commit()

    quotes = yfinance_fetcher.get_quotes(
        db_session, [("AAPL", "US"), ("MSFT", "US"), ("VOD.L", "LSE")]
    )

    assert set(quotes) == {("AAPL", "US"), ("MSFT", "US"), ("VOD", "LSE")}
    assert quotes[("AAPL", "US")]["close"] == Decimal("195.5000")
    assert quotes[("AAPL", "US")]["date"] == date(2026, 6, 5)
    assert quotes[("MSFT", "US")]["close"] == Decimal("420.0000")
    assert quotes[("VOD", "LSE")]["currency"] == "GBp"


def test_missing_currency_skips_ticker_without_writing(db_session, monkeypatch) -> None:
    def fake_download(tickers, **kwargs):
        return pd.concat({"AAPL": _df("190.50")}, axis=1)

    monkeypatch.setattr(yfinance_fetcher.yf, "download", fake_download)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    _FakeTicker.metadata = {"AAPL": {"regularMarketPrice": "190.50"}}

    result = yfinance_fetcher.refresh_daily_ohlc(db_session, [("AAPL", "US")])

    assert result.ok_count == 0
    assert result.skipped_count == 1
    assert "missing currency" in result.errors[0]
    assert db_session.query(PriceHistory).count() == 0


def test_missing_regular_market_price_skips_ticker(monkeypatch) -> None:
    def fake_download(tickers, **kwargs):
        return pd.concat({"AAPL": _df("190.50")}, axis=1)

    monkeypatch.setattr(yfinance_fetcher.yf, "download", fake_download)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    _FakeTicker.metadata = {"AAPL": {"currency": "USD"}}

    rows, errors = yfinance_fetcher.fetch([("AAPL", "US")])

    assert rows == []
    assert "regularMarketPrice" in errors[0]


def test_one_bad_ticker_does_not_abort_siblings(monkeypatch) -> None:
    def fake_download(tickers, **kwargs):
        return pd.concat({"AAPL": _df("190.50"), "ZZZZ": _df("1.0")}, axis=1)

    monkeypatch.setattr(yfinance_fetcher.yf, "download", fake_download)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    _FakeTicker.metadata = {
        "AAPL": {"currency": "USD", "regularMarketPrice": "190.50"},
        "ZZZZ": RuntimeError("not found"),
    }

    rows, errors = yfinance_fetcher.fetch([("AAPL", "US"), ("ZZZZ", "US")])

    assert [row.symbol for row in rows] == ["AAPL"]
    assert len(errors) == 1
    assert "ZZZZ" in errors[0]


def _bars_df(
    bars: list[tuple[date, float, float, float, float, float]],
) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Open": [o for _d, o, _h, _l, _c, _v in bars],
            "High": [h for _d, _o, h, _l, _c, _v in bars],
            "Low": [low for _d, _o, _h, low, _c, _v in bars],
            "Close": [c for _d, _o, _h, _l, c, _v in bars],
            "Volume": [v for _d, _o, _h, _l, _c, v in bars],
        },
        index=pd.to_datetime([d for d, _o, _h, _l, _c, _v in bars]),
    )


def test_empty_close_on_quote_date_filled_from_regular_market_price(monkeypatch) -> None:
    nan = float("nan")
    history = pd.concat(
        {
            "VOD.L": _bars_df(
                [
                    (date(2026, 6, 4), 8000.0, 8040.0, 7990.0, 8020.0, 120000.0),
                    (date(2026, 6, 5), 8030.0, 8090.0, 8010.0, nan, 150000.0),
                ]
            )
        },
        axis=1,
    )
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda *a, **kw: history)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    quote_ts = int(datetime(2026, 6, 5, 15, 35, tzinfo=timezone.utc).timestamp())
    _FakeTicker.metadata = {
        "VOD.L": {
            "currency": "GBp",
            "regularMarketPrice": "8075.5",
            "regularMarketTime": quote_ts,
            "exchangeTimezoneName": "Europe/London",
        }
    }

    rows, errors = yfinance_fetcher.fetch([("VOD", "LSE")])

    assert errors == []
    assert len(rows) == 1
    row = rows[0]
    assert row.date == date(2026, 6, 5)
    assert row.close == Decimal("8075.5")
    assert row.open == Decimal("8030.0")
    assert row.high == Decimal("8090.0")
    assert row.low == Decimal("8010.0")
    assert row.volume == 150000


def test_quote_date_uses_exchange_timezone(monkeypatch) -> None:
    nan = float("nan")
    history = pd.concat(
        {
            "AAPL": _bars_df(
                [
                    (date(2026, 6, 3), 185.0, 188.0, 184.0, 187.0, 1000.0),
                    (date(2026, 6, 4), 188.0, 192.0, 187.5, nan, 1500.0),
                ]
            )
        },
        axis=1,
    )
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda *a, **kw: history)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    # 2026-06-05 01:00 UTC is 2026-06-04 21:00 in America/New_York
    quote_ts = int(datetime(2026, 6, 5, 1, 0, tzinfo=timezone.utc).timestamp())
    _FakeTicker.metadata = {
        "AAPL": {
            "currency": "USD",
            "regularMarketPrice": "191.25",
            "regularMarketTime": quote_ts,
            "exchangeTimezoneName": "America/New_York",
        }
    }

    rows, errors = yfinance_fetcher.fetch([("AAPL", "US")])

    assert errors == []
    assert len(rows) == 1
    assert rows[0].date == date(2026, 6, 4)
    assert rows[0].close == Decimal("191.25")
    assert rows[0].open == Decimal("188.0")


def test_stale_quote_time_does_not_fill_newer_empty_bar(monkeypatch) -> None:
    nan = float("nan")
    history = pd.concat(
        {
            "AAPL": _bars_df(
                [
                    (date(2026, 6, 3), 185.0, 188.0, 184.0, 187.0, 1000.0),
                    (date(2026, 6, 4), 188.0, 192.0, 187.5, nan, 1500.0),
                ]
            )
        },
        axis=1,
    )
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda *a, **kw: history)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    quote_ts = int(datetime(2026, 6, 3, 20, 0, tzinfo=timezone.utc).timestamp())
    _FakeTicker.metadata = {
        "AAPL": {
            "currency": "USD",
            "regularMarketPrice": "191.25",
            "regularMarketTime": quote_ts,
            "exchangeTimezoneName": "America/New_York",
        }
    }

    rows, errors = yfinance_fetcher.fetch([("AAPL", "US")])

    assert errors == []
    assert len(rows) == 1
    assert rows[0].date == date(2026, 6, 3)
    assert rows[0].close == Decimal("187.0")


@pytest.mark.parametrize(
    "extra_meta",
    [
        {"exchangeTimezoneName": "America/New_York"},
        {"regularMarketTime": int(datetime(2026, 6, 4, 20, 0, tzinfo=timezone.utc).timestamp())},
        {
            "regularMarketTime": int(datetime(2026, 6, 4, 20, 0, tzinfo=timezone.utc).timestamp()),
            "exchangeTimezoneName": "Nowhere/Nope",
        },
    ],
)
def test_missing_or_invalid_time_or_timezone_skips_fill_without_error(
    monkeypatch, extra_meta
) -> None:
    nan = float("nan")
    history = pd.concat(
        {
            "AAPL": _bars_df(
                [
                    (date(2026, 6, 3), 185.0, 188.0, 184.0, 187.0, 1000.0),
                    (date(2026, 6, 4), 188.0, 192.0, 187.5, nan, 1500.0),
                ]
            )
        },
        axis=1,
    )
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda *a, **kw: history)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    _FakeTicker.metadata = {
        "AAPL": {
            "currency": "USD",
            "regularMarketPrice": "191.25",
            **extra_meta,
        }
    }

    rows, errors = yfinance_fetcher.fetch([("AAPL", "US")])

    assert errors == []
    assert len(rows) == 1
    assert rows[0].date == date(2026, 6, 3)
    assert rows[0].close == Decimal("187.0")


def test_existing_close_on_quote_date_is_not_overwritten(monkeypatch) -> None:
    history = pd.concat(
        {
            "AAPL": _bars_df(
                [
                    (date(2026, 6, 4), 188.0, 192.0, 187.5, 190.0, 1500.0),
                ]
            )
        },
        axis=1,
    )
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda *a, **kw: history)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    quote_ts = int(datetime(2026, 6, 4, 20, 0, tzinfo=timezone.utc).timestamp())
    _FakeTicker.metadata = {
        "AAPL": {
            "currency": "USD",
            "regularMarketPrice": "195.50",
            "regularMarketTime": quote_ts,
            "exchangeTimezoneName": "America/New_York",
        }
    }

    rows, errors = yfinance_fetcher.fetch([("AAPL", "US")])

    assert errors == []
    assert len(rows) == 1
    assert rows[0].date == date(2026, 6, 4)
    assert rows[0].close == Decimal("190.0")


def test_trailing_all_empty_bar_after_quote_date_is_skipped(monkeypatch) -> None:
    nan = float("nan")
    history = pd.concat(
        {
            "AAPL": _bars_df(
                [
                    (date(2026, 6, 3), 185.0, 188.0, 184.0, 187.0, 1000.0),
                    (date(2026, 6, 4), 188.0, 192.0, 187.5, nan, 1500.0),
                    (date(2026, 6, 5), nan, nan, nan, nan, nan),
                ]
            )
        },
        axis=1,
    )
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda *a, **kw: history)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    quote_ts = int(datetime(2026, 6, 4, 20, 0, tzinfo=timezone.utc).timestamp())
    _FakeTicker.metadata = {
        "AAPL": {
            "currency": "USD",
            "regularMarketPrice": "191.25",
            "regularMarketTime": quote_ts,
            "exchangeTimezoneName": "America/New_York",
        }
    }

    rows, errors = yfinance_fetcher.fetch([("AAPL", "US")])

    assert errors == []
    assert len(rows) == 1
    assert rows[0].date == date(2026, 6, 4)
    assert rows[0].close == Decimal("191.25")
    assert rows[0].open == Decimal("188.0")
    assert rows[0].volume == 1500


def test_regular_market_time_as_aware_datetime_fills_empty_close(monkeypatch) -> None:
    nan = float("nan")
    history = pd.concat(
        {
            "VOD.L": _bars_df(
                [
                    (date(2026, 6, 4), 8000.0, 8040.0, 7990.0, 8020.0, 120000.0),
                    (date(2026, 6, 5), 8030.0, 8090.0, 8010.0, nan, 150000.0),
                ]
            )
        },
        axis=1,
    )
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda *a, **kw: history)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    _FakeTicker.metadata = {
        "VOD.L": {
            "currency": "GBp",
            "regularMarketPrice": "8075.5",
            "regularMarketTime": datetime(2026, 6, 5, 15, 35, tzinfo=timezone.utc),
            "exchangeTimezoneName": "Europe/London",
        }
    }

    rows, errors = yfinance_fetcher.fetch([("VOD", "LSE")])

    assert errors == []
    assert len(rows) == 1
    row = rows[0]
    assert row.date == date(2026, 6, 5)
    assert row.close == Decimal("8075.5")
    assert row.open == Decimal("8030.0")
    assert row.high == Decimal("8090.0")
    assert row.low == Decimal("8010.0")
    assert row.volume == 150000


def _us_session_period(
    start_dt: datetime = datetime(2026, 6, 5, 13, 30, tzinfo=timezone.utc),
    end_dt: datetime = datetime(2026, 6, 5, 20, 0, tzinfo=timezone.utc),
) -> dict[str, dict[str, int]]:
    return {
        "regular": {
            "start": int(start_dt.timestamp()),
            "end": int(end_dt.timestamp()),
        }
    }


def test_open_session_drops_today_bar_and_returns_prior_close(monkeypatch) -> None:
    history = pd.concat(
        {
            "AAPL": _bars_df(
                [
                    (date(2026, 6, 4), 185.0, 189.0, 184.0, 188.25, 1000.0),
                    (date(2026, 6, 5), 189.0, 193.0, 188.5, 192.40, 500.0),
                ]
            )
        },
        axis=1,
    )
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda *a, **kw: history)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    monkeypatch.setattr(
        yfinance_fetcher,
        "_now_epoch",
        lambda: datetime(2026, 6, 5, 15, 0, tzinfo=timezone.utc).timestamp(),
    )
    _FakeTicker.metadata = {
        "AAPL": {
            "currency": "USD",
            "regularMarketPrice": "192.40",
            "exchangeTimezoneName": "America/New_York",
            "currentTradingPeriod": _us_session_period(),
        }
    }

    rows, errors = yfinance_fetcher.fetch([("AAPL", "US")])

    assert errors == []
    assert len(rows) == 1
    assert rows[0].date == date(2026, 6, 4)
    assert rows[0].close == Decimal("188.25")


def test_after_session_end_keeps_today_bar(monkeypatch) -> None:
    history = pd.concat(
        {
            "AAPL": _bars_df(
                [
                    (date(2026, 6, 4), 185.0, 189.0, 184.0, 188.25, 1000.0),
                    (date(2026, 6, 5), 189.0, 193.0, 188.5, 192.40, 1500.0),
                ]
            )
        },
        axis=1,
    )
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda *a, **kw: history)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    monkeypatch.setattr(
        yfinance_fetcher,
        "_now_epoch",
        lambda: datetime(2026, 6, 5, 21, 0, tzinfo=timezone.utc).timestamp(),
    )
    _FakeTicker.metadata = {
        "AAPL": {
            "currency": "USD",
            "regularMarketPrice": "192.40",
            "exchangeTimezoneName": "America/New_York",
            "currentTradingPeriod": _us_session_period(),
        }
    }

    rows, errors = yfinance_fetcher.fetch([("AAPL", "US")])

    assert errors == []
    assert len(rows) == 1
    assert rows[0].date == date(2026, 6, 5)
    assert rows[0].close == Decimal("192.40")


def test_next_session_trading_period_keeps_newest_bar(monkeypatch) -> None:
    history = pd.concat(
        {
            "AAPL": _bars_df(
                [
                    (date(2026, 6, 4), 185.0, 189.0, 184.0, 188.25, 1000.0),
                    (date(2026, 6, 5), 189.0, 193.0, 188.5, 192.40, 1500.0),
                ]
            )
        },
        axis=1,
    )
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda *a, **kw: history)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    monkeypatch.setattr(
        yfinance_fetcher,
        "_now_epoch",
        lambda: datetime(2026, 6, 5, 21, 0, tzinfo=timezone.utc).timestamp(),
    )
    _FakeTicker.metadata = {
        "AAPL": {
            "currency": "USD",
            "regularMarketPrice": "192.40",
            "exchangeTimezoneName": "America/New_York",
            "currentTradingPeriod": _us_session_period(
                start_dt=datetime(2026, 6, 8, 13, 30, tzinfo=timezone.utc),
                end_dt=datetime(2026, 6, 8, 20, 0, tzinfo=timezone.utc),
            ),
        }
    }

    rows, errors = yfinance_fetcher.fetch([("AAPL", "US")])

    assert errors == []
    assert len(rows) == 1
    assert rows[0].date == date(2026, 6, 5)
    assert rows[0].close == Decimal("192.40")


def test_session_open_and_close_boundaries(monkeypatch) -> None:
    history = pd.concat(
        {
            "AAPL": _bars_df(
                [
                    (date(2026, 6, 4), 185.0, 189.0, 184.0, 188.25, 1000.0),
                    (date(2026, 6, 5), 189.0, 193.0, 188.5, 192.40, 1500.0),
                ]
            )
        },
        axis=1,
    )
    start_dt = datetime(2026, 6, 5, 13, 30, tzinfo=timezone.utc)
    end_dt = datetime(2026, 6, 5, 20, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda *a, **kw: history)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    _FakeTicker.metadata = {
        "AAPL": {
            "currency": "USD",
            "regularMarketPrice": "192.40",
            "exchangeTimezoneName": "America/New_York",
            "currentTradingPeriod": _us_session_period(start_dt=start_dt, end_dt=end_dt),
        }
    }

    monkeypatch.setattr(yfinance_fetcher, "_now_epoch", lambda: start_dt.timestamp())
    at_start_rows, at_start_errors = yfinance_fetcher.fetch([("AAPL", "US")])
    assert at_start_errors == []
    assert at_start_rows[0].date == date(2026, 6, 4)

    monkeypatch.setattr(yfinance_fetcher, "_now_epoch", lambda: end_dt.timestamp())
    at_end_rows, at_end_errors = yfinance_fetcher.fetch([("AAPL", "US")])
    assert at_end_errors == []
    assert at_end_rows[0].date == date(2026, 6, 5)


def test_session_date_uses_exchange_timezone(monkeypatch) -> None:
    history = pd.concat(
        {
            "AAPL": _bars_df(
                [
                    (date(2026, 6, 4), 185.0, 189.0, 184.0, 188.25, 1000.0),
                    (date(2026, 6, 5), 189.0, 193.0, 188.5, 192.40, 500.0),
                ]
            )
        },
        axis=1,
    )
    # 2026-06-04 22:00 UTC is 2026-06-05 10:00 in Pacific/Auckland (UTC+12)
    start_dt = datetime(2026, 6, 4, 22, 0, tzinfo=timezone.utc)
    end_dt = datetime(2026, 6, 5, 4, 45, tzinfo=timezone.utc)
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda *a, **kw: history)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    monkeypatch.setattr(
        yfinance_fetcher,
        "_now_epoch",
        lambda: datetime(2026, 6, 4, 23, 0, tzinfo=timezone.utc).timestamp(),
    )
    _FakeTicker.metadata = {
        "AAPL": {
            "currency": "USD",
            "regularMarketPrice": "192.40",
            "exchangeTimezoneName": "Pacific/Auckland",
            "currentTradingPeriod": _us_session_period(start_dt=start_dt, end_dt=end_dt),
        }
    }

    rows, errors = yfinance_fetcher.fetch([("AAPL", "US")])

    assert errors == []
    assert len(rows) == 1
    assert rows[0].date == date(2026, 6, 4)
    assert rows[0].close == Decimal("188.25")


def test_open_session_empty_close_today_is_dropped_not_filled(monkeypatch) -> None:
    nan = float("nan")
    history = pd.concat(
        {
            "AAPL": _bars_df(
                [
                    (date(2026, 6, 4), 185.0, 189.0, 184.0, 188.25, 1000.0),
                    (date(2026, 6, 5), 189.0, 193.0, 188.5, nan, 500.0),
                ]
            )
        },
        axis=1,
    )
    now_dt = datetime(2026, 6, 5, 15, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda *a, **kw: history)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    monkeypatch.setattr(yfinance_fetcher, "_now_epoch", lambda: now_dt.timestamp())
    _FakeTicker.metadata = {
        "AAPL": {
            "currency": "USD",
            "regularMarketPrice": "192.40",
            "regularMarketTime": int(now_dt.timestamp()),
            "exchangeTimezoneName": "America/New_York",
            "currentTradingPeriod": _us_session_period(),
        }
    }

    rows, errors = yfinance_fetcher.fetch([("AAPL", "US")])

    assert errors == []
    assert len(rows) == 1
    assert rows[0].date == date(2026, 6, 4)
    assert rows[0].close == Decimal("188.25")


@pytest.mark.parametrize(
    "extra_meta",
    [
        {"exchangeTimezoneName": "America/New_York"},
        {"exchangeTimezoneName": "America/New_York", "currentTradingPeriod": "invalid"},
        {"exchangeTimezoneName": "America/New_York", "currentTradingPeriod": {}},
        {
            "exchangeTimezoneName": "America/New_York",
            "currentTradingPeriod": {
                "regular": {
                    "start": "not-an-epoch",
                    "end": int(datetime(2026, 6, 5, 20, 0, tzinfo=timezone.utc).timestamp()),
                }
            },
        },
        {
            "exchangeTimezoneName": "America/New_York",
            "currentTradingPeriod": _us_session_period(
                start_dt=datetime(2026, 6, 5, 20, 0, tzinfo=timezone.utc),
                end_dt=datetime(2026, 6, 5, 13, 30, tzinfo=timezone.utc),
            ),
        },
        {
            "exchangeTimezoneName": "Nowhere/Nope",
            "currentTradingPeriod": _us_session_period(),
        },
    ],
)
def test_unusable_session_metadata_keeps_newest_bar_without_error(
    monkeypatch, extra_meta
) -> None:
    history = pd.concat(
        {
            "AAPL": _bars_df(
                [
                    (date(2026, 6, 4), 185.0, 189.0, 184.0, 188.25, 1000.0),
                    (date(2026, 6, 5), 189.0, 193.0, 188.5, 192.40, 1500.0),
                ]
            )
        },
        axis=1,
    )
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda *a, **kw: history)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    monkeypatch.setattr(
        yfinance_fetcher,
        "_now_epoch",
        lambda: datetime(2026, 6, 5, 15, 0, tzinfo=timezone.utc).timestamp(),
    )
    _FakeTicker.metadata = {
        "AAPL": {
            "currency": "USD",
            "regularMarketPrice": "192.40",
            **extra_meta,
        }
    }

    rows, errors = yfinance_fetcher.fetch([("AAPL", "US")])

    assert errors == []
    assert len(rows) == 1
    assert rows[0].date == date(2026, 6, 5)
    assert rows[0].close == Decimal("192.40")


def test_open_session_with_only_today_bar_skips_ticker_without_affecting_sibling(
    monkeypatch,
) -> None:
    history = pd.concat(
        {
            "AAPL": _bars_df(
                [
                    (date(2026, 6, 5), 189.0, 193.0, 188.5, 192.40, 500.0),
                ]
            ),
            "MSFT": _bars_df(
                [
                    (date(2026, 6, 4), 415.0, 422.0, 414.0, 420.50, 1000.0),
                    (date(2026, 6, 5), 421.0, 426.0, 420.0, 425.00, 600.0),
                ]
            ),
        },
        axis=1,
        sort=True,
    )
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda *a, **kw: history)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    monkeypatch.setattr(
        yfinance_fetcher,
        "_now_epoch",
        lambda: datetime(2026, 6, 5, 15, 0, tzinfo=timezone.utc).timestamp(),
    )
    period = _us_session_period()
    _FakeTicker.metadata = {
        "AAPL": {
            "currency": "USD",
            "regularMarketPrice": "192.40",
            "exchangeTimezoneName": "America/New_York",
            "currentTradingPeriod": period,
        },
        "MSFT": {
            "currency": "USD",
            "regularMarketPrice": "425.00",
            "exchangeTimezoneName": "America/New_York",
            "currentTradingPeriod": period,
        },
    }

    rows, errors = yfinance_fetcher.fetch([("AAPL", "US"), ("MSFT", "US")])

    assert [row.symbol for row in rows] == ["MSFT"]
    assert rows[0].date == date(2026, 6, 4)
    assert rows[0].close == Decimal("420.50")
    assert len(errors) == 1
    assert "AAPL" in errors[0]


def test_fetch_history_with_open_session_excludes_today(monkeypatch) -> None:
    history = pd.concat(
        {
            "AAPL": _bars_df(
                [
                    (date(2026, 6, 3), 182.0, 186.0, 181.0, 185.00, 900.0),
                    (date(2026, 6, 4), 185.0, 189.0, 184.0, 188.25, 1000.0),
                    (date(2026, 6, 5), 189.0, 193.0, 188.5, 192.40, 500.0),
                ]
            )
        },
        axis=1,
    )
    monkeypatch.setattr(yfinance_fetcher.yf, "download", lambda *a, **kw: history)
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _FakeTicker)
    monkeypatch.setattr(
        yfinance_fetcher,
        "_now_epoch",
        lambda: datetime(2026, 6, 5, 15, 0, tzinfo=timezone.utc).timestamp(),
    )
    _FakeTicker.metadata = {
        "AAPL": {
            "currency": "USD",
            "exchangeTimezoneName": "America/New_York",
            "currentTradingPeriod": _us_session_period(),
        }
    }

    rows, errors = yfinance_fetcher.fetch_history([("AAPL", "US")], period="5d")

    assert errors == []
    assert [row.date for row in rows] == [date(2026, 6, 3), date(2026, 6, 4)]
    assert [row.close for row in rows] == [Decimal("185.00"), Decimal("188.25")]


def test_drop_unfinished_session_does_not_mutate_input_frame() -> None:
    frame = _bars_df(
        [
            (date(2026, 6, 4), 185.0, 189.0, 184.0, 188.25, 1000.0),
            (date(2026, 6, 5), 189.0, 193.0, 188.5, 192.40, 500.0),
        ]
    )
    meta = {
        "exchangeTimezoneName": "America/New_York",
        "currentTradingPeriod": _us_session_period(),
    }
    now_epoch = datetime(2026, 6, 5, 15, 0, tzinfo=timezone.utc).timestamp()

    filtered = yfinance_fetcher._drop_unfinished_session(frame, meta, now_epoch)

    assert [d.date() for d in filtered.index] == [date(2026, 6, 4)]
    assert [d.date() for d in frame.index] == [date(2026, 6, 4), date(2026, 6, 5)]


# ---- the library's own log lines while a quiet history call runs


def _library_line_is_handled(caplog) -> bool:
    import logging

    caplog.clear()
    logging.getLogger("yfinance").error("library line")
    return any(record.getMessage() == "library line" for record in caplog.records)


@pytest.mark.parametrize("first_out", ["a", "b"])
@pytest.mark.parametrize("failing", [None, "a", "b"])
def test_overlapping_quiet_calls_may_end_in_any_order(caplog, first_out, failing):
    """Two quiet blocks open at once: the library stays muted until the last one ends, whichever ends first and
    whether or not one of them ends with an exception; afterwards its lines are handled again."""
    import logging

    from app.services.quotes import yfinance_fetcher as fetcher

    caplog.set_level(logging.DEBUG)
    library = logging.getLogger("yfinance")
    disabled_before = library.disabled
    blocks = {"a": fetcher._library_log_muted(True), "b": fetcher._library_log_muted(True)}
    assert _library_line_is_handled(caplog)

    blocks["a"].__enter__()
    blocks["b"].__enter__()
    assert not _library_line_is_handled(caplog)

    def leave(name):
        if name == failing:
            error = RuntimeError("boom")
            assert not blocks[name].__exit__(RuntimeError, error, None)  # the exception is not swallowed
        else:
            blocks[name].__exit__(None, None, None)

    second_out = "b" if first_out == "a" else "a"
    leave(first_out)
    assert not _library_line_is_handled(caplog)  # the other block is still open
    leave(second_out)
    assert _library_line_is_handled(caplog)
    assert fetcher._quiet_calls == 0 and library.disabled is disabled_before


def test_a_call_that_is_not_quiet_changes_nothing_about_a_running_quiet_call(caplog):
    import logging

    from app.services.quotes import yfinance_fetcher as fetcher

    caplog.set_level(logging.DEBUG)
    with fetcher._library_log_muted(True):
        with fetcher._library_log_muted(False):
            assert not _library_line_is_handled(caplog)
        assert not _library_line_is_handled(caplog)  # leaving the plain call did not bring the lines back
    assert _library_line_is_handled(caplog)
    with fetcher._library_log_muted(False):
        assert _library_line_is_handled(caplog)


def test_quiet_calls_in_threads_leave_the_count_at_zero():
    import threading

    from app.services.quotes import yfinance_fetcher as fetcher

    def work():
        for _ in range(200):
            with fetcher._library_log_muted(True):
                pass

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert fetcher._quiet_calls == 0


# ---- one symbol's history with its splits (the whole-ledger close fill) ----


class _HistoryTicker:
    """A ticker whose ``history`` answers from a table; every value is invented."""

    frames: dict[str, object] = {}
    metadata: dict[str, dict[str, object]] = {}
    calls: list[tuple[str, dict]] = []

    def __init__(self, yf_symbol: str) -> None:
        self.yf_symbol = yf_symbol

    def history(self, **kwargs):
        type(self).calls.append((self.yf_symbol, kwargs))
        value = type(self).frames[self.yf_symbol]
        if isinstance(value, Exception):
            raise value
        return value

    def get_history_metadata(self) -> dict[str, object]:
        return type(self).metadata[self.yf_symbol]


def _history_frame(rows: list[tuple]) -> pd.DataFrame:
    """Rows of (day, close, adjusted close, dividend, split): the columns ``history(actions=True)`` answers with."""
    return pd.DataFrame(
        {
            "Open": [close for _day, close, *_rest in rows],
            "High": [close + 1 for _day, close, *_rest in rows],
            "Low": [close - 1 for _day, close, *_rest in rows],
            "Close": [close for _day, close, *_rest in rows],
            "Adj Close": [adjusted for _day, _close, adjusted, *_rest in rows],
            "Volume": [1200 for _row in rows],
            "Dividends": [dividend for *_first, dividend, _split in rows],
            "Stock Splits": [split for *_first, split in rows],
        },
        index=pd.to_datetime([day for day, *_rest in rows]),
    )


@pytest.fixture()
def history_ticker(monkeypatch):
    _HistoryTicker.frames, _HistoryTicker.metadata, _HistoryTicker.calls = {}, {}, []
    monkeypatch.setattr(yfinance_fetcher.yf, "Ticker", _HistoryTicker)
    return _HistoryTicker


def test_history_with_splits_reads_the_close_never_the_adjusted_close(history_ticker) -> None:
    # A symbol that pays a dividend: the adjusted close of the days before the payment is lower than the close.
    history_ticker.frames["ZZZT"] = _history_frame([
        (date(2025, 9, 2), 50.25, 49.80, 0.0, 0.0),
        (date(2025, 9, 3), 50.75, 50.30, 0.0, 0.0),
        (date(2025, 9, 4), 50.5, 50.5, 0.45, 0.0),
    ])
    history_ticker.metadata["ZZZT"] = {"currency": "USD"}

    history = yfinance_fetcher.fetch_history_with_splits("zzzt", "us", "3mo")

    assert [(row.date, row.close) for row in history.rows] == [
        (date(2025, 9, 2), Decimal("50.25")), (date(2025, 9, 3), Decimal("50.75")), (date(2025, 9, 4), Decimal("50.5")),
    ]
    assert {(row.symbol, row.market, row.currency) for row in history.rows} == {("ZZZT", "US", "USD")}
    assert history.splits == []
    # One request: daily bars, not adjusted, with the actions, and an unknown ticker raised instead of logged.
    assert history_ticker.calls == [
        ("ZZZT", {"period": "3mo", "interval": "1d", "auto_adjust": False, "actions": True, "raise_errors": True})
    ]


def test_history_with_splits_lists_the_splits_of_the_period(history_ticker) -> None:
    history_ticker.frames["ZZZT.L"] = _history_frame([
        (date(2025, 9, 2), 30.5, 30.5, 0.0, 0.0),
        (date(2025, 9, 3), 31.0, 31.0, 0.0, 3.0),   # three new shares for one
        (date(2025, 9, 4), 155.0, 155.0, 0.0, 0.2),  # then one new share for five
    ])
    history_ticker.metadata["ZZZT.L"] = {"currency": "GBp"}

    history = yfinance_fetcher.fetch_history_with_splits("ZZZT", "LSE", "1mo")

    assert history.splits == [(date(2025, 9, 3), Decimal("3.0")), (date(2025, 9, 4), Decimal("0.2"))]
    assert {row.currency for row in history.rows} == {"GBp"}
    assert history_ticker.calls[0][0] == "ZZZT.L"


def test_history_with_splits_keeps_a_split_of_the_session_it_drops(history_ticker, monkeypatch) -> None:
    """The bar of a session that is still open is not a close, but a split dated on it changes every earlier day."""
    session_start = datetime(2025, 9, 4, 13, 30, tzinfo=timezone.utc)
    history_ticker.frames["ZZZT"] = _history_frame([
        (date(2025, 9, 3), 31.0, 31.0, 0.0, 0.0),
        (date(2025, 9, 4), 15.5, 15.5, 0.0, 2.0),
    ])
    history_ticker.metadata["ZZZT"] = {
        "currency": "USD",
        "exchangeTimezoneName": "America/New_York",
        "currentTradingPeriod": {
            "regular": {"start": session_start.timestamp(), "end": session_start.timestamp() + 6.5 * 3600}
        },
    }
    monkeypatch.setattr(yfinance_fetcher, "_now_epoch", lambda: session_start.timestamp() + 3600)

    history = yfinance_fetcher.fetch_history_with_splits("ZZZT", "US")

    assert [row.date for row in history.rows] == [date(2025, 9, 3)]
    assert history.splits == [(date(2025, 9, 4), Decimal("2.0"))]


def test_history_with_splits_answers_none_for_a_symbol_the_source_does_not_know(history_ticker) -> None:
    from yfinance.exceptions import YFPricesMissingError

    history_ticker.frames["QQQXZZ"] = YFPricesMissingError("QQQXZZ", "")
    history_ticker.frames["WWWTZZ"] = pd.DataFrame()

    assert yfinance_fetcher.fetch_history_with_splits("QQQXZZ", "US") is None
    assert yfinance_fetcher.fetch_history_with_splits("WWWTZZ", "US") is None


def test_history_with_splits_passes_any_other_failure_on(history_ticker) -> None:
    from yfinance.exceptions import YFPricesMissingError

    history_ticker.frames["ZZZT"] = ConnectionError("no route")
    # The library reports an HTTP error status with the class it uses for a symbol without prices.
    history_ticker.frames["QQQXZZ"] = YFPricesMissingError("QQQXZZ", " (period=1mo)(Yahoo status_code = 502)")

    with pytest.raises(ConnectionError):
        yfinance_fetcher.fetch_history_with_splits("ZZZT", "US")
    with pytest.raises(YFPricesMissingError):
        yfinance_fetcher.fetch_history_with_splits("QQQXZZ", "US")
    with pytest.raises(ValueError):
        yfinance_fetcher.fetch_history_with_splits("2330", "TW")


def test_history_with_splits_needs_a_currency(history_ticker) -> None:
    history_ticker.frames["ZZZT"] = _history_frame([(date(2025, 9, 3), 31.0, 31.0, 0.0, 0.0)])
    history_ticker.metadata["ZZZT"] = {}

    with pytest.raises(ValueError):
        yfinance_fetcher.fetch_history_with_splits("ZZZT", "US")


def test_history_with_splits_reads_the_exchange_s_day_from_a_bar_stamped_in_another_zone(history_ticker) -> None:
    """Midnight in London in summer is 23:00 UTC of the day before."""
    frame = _history_frame([
        (date(2025, 9, 2), 30.5, 30.5, 0.0, 0.0),
        (date(2025, 9, 3), 31.0, 31.0, 0.0, 2.0),
    ])
    frame.index = pd.DatetimeIndex(["2025-09-01 23:00", "2025-09-02 23:00"], tz="UTC")
    history_ticker.frames["ZZZT.L"] = frame
    history_ticker.metadata["ZZZT.L"] = {"currency": "GBp"}

    history = yfinance_fetcher.fetch_history_with_splits("ZZZT", "LSE")

    assert [row.date for row in history.rows] == [date(2025, 9, 2), date(2025, 9, 3)]
    assert history.splits == [(date(2025, 9, 3), Decimal("2.0"))]


def test_history_with_splits_keeps_the_day_of_a_bar_stamped_in_the_exchange_s_zone(history_ticker) -> None:
    frame = _history_frame([(date(2025, 9, 2), 30.5, 30.5, 0.0, 0.0), (date(2025, 9, 3), 31.0, 31.0, 0.0, 0.0)])
    frame.index = pd.DatetimeIndex(["2025-09-02 00:00", "2025-09-03 00:00"], tz="America/New_York")
    history_ticker.frames["ZZZT"] = frame
    history_ticker.metadata["ZZZT"] = {"currency": "USD"}

    history = yfinance_fetcher.fetch_history_with_splits("ZZZT", "US")

    assert [row.date for row in history.rows] == [date(2025, 9, 2), date(2025, 9, 3)]


def test_history_with_splits_takes_a_value_that_is_not_finite_as_missing(history_ticker) -> None:
    frame = _history_frame([
        (date(2025, 9, 2), 30.5, 30.5, 0.0, 0.0),
        (date(2025, 9, 3), float("inf"), 31.0, 0.0, 0.0),
        (date(2025, 9, 4), float("nan"), 31.0, 0.0, 0.0),
        (date(2025, 9, 5), 31.5, 31.5, 0.0, 0.0),
    ])
    frame["Volume"] = [1200.0, 1200.0, 1200.0, float("inf")]
    frame.loc[frame.index[3], "High"] = float("-inf")
    history_ticker.frames["ZZZT"] = frame
    history_ticker.metadata["ZZZT"] = {"currency": "USD"}

    history = yfinance_fetcher.fetch_history_with_splits("ZZZT", "US")

    assert [(row.date, row.close) for row in history.rows] == [
        (date(2025, 9, 2), Decimal("30.5")), (date(2025, 9, 5), Decimal("31.5")),
    ]
    assert (history.rows[0].volume, history.rows[1].volume, history.rows[1].high) == (1200, None, None)


@pytest.mark.parametrize("rows, reason", [
    # The same split there twice: its ratio must never be multiplied twice.
    ([(date(2025, 9, 2), 30.5, 30.5, 0.0, 2.0), (date(2025, 9, 2), 30.5, 30.5, 0.0, 2.0)], "duplicate split date"),
    ([(date(2025, 9, 2), 30.5, 30.5, 0.0, 2.0), (date(2025, 9, 2), 30.5, 30.5, 0.0, 3.0)], "duplicate split date"),
    ([(date(2025, 9, 2), 30.5, 30.5, 0.0, 0.0), (date(2025, 9, 2), 30.75, 30.75, 0.0, 0.0)], "duplicate bar date"),
    ([(date(2025, 9, 2), 30.5, 30.5, 0.0, float("inf"))], "split ratio"),
    # "No number" is not "no split": only the 0 the library fills ordinary days with is.
    ([(date(2025, 9, 2), 30.5, 30.5, 0.0, float("nan"))], "split ratio"),
    ([(date(2025, 9, 2), 30.5, 30.5, 0.0, 0.0), (date(2025, 9, 3), 31.0, 31.0, 0.0, float("nan")),
      (date(2025, 9, 4), 31.5, 31.5, 0.0, 0.0)], "split ratio"),
    ([(date(2025, 9, 2), 30.5, 30.5, 0.0, -2.0)], "split ratio"),
])
def test_history_with_splits_refuses_an_answer_that_reads_two_ways(history_ticker, rows, reason) -> None:
    history_ticker.frames["ZZZT"] = _history_frame(rows)
    history_ticker.metadata["ZZZT"] = {"currency": "USD"}

    with pytest.raises(yfinance_fetcher.AmbiguousHistory, match=reason):
        yfinance_fetcher.fetch_history_with_splits("ZZZT", "US")
