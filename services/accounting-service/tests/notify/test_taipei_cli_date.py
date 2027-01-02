"""No external IO: notifier dates and finance windows at 00:30 Taipei."""
from datetime import date, datetime, timezone

import pytest

from notify import cli
from notify.api import finance_windows


@pytest.mark.parametrize("command", ["daily", "weekly", "terms"])
def test_default_report_day_is_taipei_at_0030(monkeypatch, command):
    instant = datetime(2027, 3, 31, 16, 30, tzinfo=timezone.utc)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is not None
            return instant.astimezone(tz)

    seen = []
    monkeypatch.setattr(cli, "datetime", FrozenDateTime)
    monkeypatch.setattr(cli, "load_config", lambda *args, **kwargs: object())
    monkeypatch.setattr(cli, "_run", lambda args, cfg, today: seen.append(today))
    monkeypatch.setattr(cli.terms_cmd, "run_terms", lambda args, cfg, today: seen.append(today))
    argv = [command, "--config", "invented-notify.toml", "--dry-run"]
    if command == "terms":
        argv.extend(["--cause", "monthly"])
    assert cli.main(argv) == 0
    assert seen == [date(2027, 4, 1)]
    assert finance_windows(seen[0]) == (
        (date(2027, 3, 25), date(2027, 3, 31)),
        (date(2027, 2, 25), date(2027, 3, 24)),
        (date(2027, 3, 1), date(2027, 3, 31)),
    )
