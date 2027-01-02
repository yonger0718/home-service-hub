"""Invented boundary instants: trading buckets keep their UTC date (#653)."""
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app.services import portfolio_service, portfolio_snapshot_service


@pytest.mark.parametrize("timestamp", [
    "2027-03-31T16:00:00+00:00",
    "2027-04-01T00:00:00+08:00",
    "2027-03-31T16:00:00",  # naive stored timestamps follow the existing UTC contract
])
def test_trade_calendar_date_preserves_utc_trading_bucket(timestamp):
    # This helper only buckets TW day trades; foreign rows in that bucket are cleared,
    # never marked as TW day trades. It is not the ledger's Taipei calendar-day helper.
    assert portfolio_service._trade_calendar_date(datetime.fromisoformat(timestamp)) == date(2027, 3, 31)


def test_snapshot_today_at_0030_taipei(monkeypatch):
    instant = datetime(2027, 3, 31, 16, 30, tzinfo=timezone.utc)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is not None
            return instant.astimezone(tz)

    monkeypatch.setattr(portfolio_snapshot_service, "datetime", FrozenDateTime)
    assert instant.astimezone(ZoneInfo("Asia/Taipei")).date() == date(2027, 4, 1)
    assert portfolio_snapshot_service._today_tw() == date(2027, 4, 1)
