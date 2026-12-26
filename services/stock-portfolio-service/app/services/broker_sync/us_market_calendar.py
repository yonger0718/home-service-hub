"""Days on which the US stock market is open, for checking a broker's dates against each other.

Used only to check: a trade day read from the source has to be the market day before its posting day. A day this
table gets wrong therefore sends a row to review; it never invents a date.

The table knows the regular closures of the years in ``COVERED_YEARS`` and the unscheduled ones listed below.
Outside those years nothing is assumed: ``CalendarNotCovered`` is raised.
"""

from __future__ import annotations

from datetime import date, timedelta

COVERED_YEARS = range(2022, 2031)

# Good Friday moves with Easter; the dates are listed instead of computed so that they can be read and checked.
_GOOD_FRIDAY = {
    2022: date(2022, 4, 15),
    2023: date(2023, 4, 7),
    2024: date(2024, 3, 29),
    2025: date(2025, 4, 18),
    2026: date(2026, 4, 3),
    2027: date(2027, 3, 26),
    2028: date(2028, 4, 14),
    2029: date(2029, 3, 30),
    2030: date(2030, 4, 19),
}

# Closures no rule gives.
_UNSCHEDULED = frozenset({
    date(2025, 1, 9),   # national day of mourning
})

_MONDAY, _THURSDAY, _SATURDAY, _SUNDAY = 0, 3, 5, 6


class CalendarNotCovered(ValueError):
    """Raised for a day outside the years the table knows; the caller must not guess."""


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    last = date(year, month + 1, 1) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(day: date, *, saturday_moves_to_friday: bool = True) -> date | None:
    """Where a fixed-date holiday is kept: Sunday moves to Monday, Saturday to Friday (or is not kept at all)."""
    if day.weekday() == _SUNDAY:
        return day + timedelta(days=1)
    if day.weekday() == _SATURDAY:
        return day - timedelta(days=1) if saturday_moves_to_friday else None
    return day


def _holidays(year: int) -> frozenset[date]:
    days = {
        # New Year's Day on a Saturday is not kept: the Friday before closes the year's books and stays open.
        _observed(date(year, 1, 1), saturday_moves_to_friday=False),
        _nth_weekday(year, 1, _MONDAY, 3),      # Martin Luther King Jr. Day
        _nth_weekday(year, 2, _MONDAY, 3),      # Washington's Birthday
        _GOOD_FRIDAY[year],
        _last_weekday(year, 5, _MONDAY),        # Memorial Day
        _observed(date(year, 6, 19)),           # Juneteenth
        _observed(date(year, 7, 4)),            # Independence Day
        _nth_weekday(year, 9, _MONDAY, 1),      # Labor Day
        _nth_weekday(year, 11, _THURSDAY, 4),   # Thanksgiving
        _observed(date(year, 12, 25)),          # Christmas
    }
    return frozenset(day for day in days if day is not None)


def is_market_day(day: date) -> bool:
    """Whether the market trades on ``day`` (a shortened session counts)."""
    if day.year not in COVERED_YEARS:
        raise CalendarNotCovered(f"the market calendar does not cover {day.year}")
    if day.weekday() >= _SATURDAY:
        return False
    return day not in _holidays(day.year) and day not in _UNSCHEDULED


def previous_market_day(day: date) -> date:
    """The last market day before ``day``. Both days must be in the years the calendar covers."""
    if day.year not in COVERED_YEARS:
        raise CalendarNotCovered(f"the market calendar does not cover {day.year}")
    current = day - timedelta(days=1)
    while not is_market_day(current):
        current -= timedelta(days=1)
    return current


def next_market_day(day: date) -> date:
    """The first market day after ``day``. Both days must be in the years the calendar covers."""
    current = day + timedelta(days=1)
    while not is_market_day(current):
        current += timedelta(days=1)
    return current
