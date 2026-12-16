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
