"""Unit tests for the US market-day table and the per-broker trade-day rule."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.services.broker_sync.trade_dates import (
    SOURCE_DATETIME_DATE,
    TRADE_DAY_RULES,
    date_part_before_posting_day,
    trade_day,
)
from app.services.broker_sync.us_market_calendar import (
    COVERED_YEARS,
    CalendarNotCovered,
    is_market_day,
    previous_market_day,
)

# The full-day closures the exchanges published for these years.
CLOSED = {
    2024: ["01-01", "01-15", "02-19", "03-29", "05-27", "06-19", "07-04", "09-02", "11-28", "12-25"],
    2025: ["01-01", "01-09", "01-20", "02-17", "04-18", "05-26", "06-19", "07-04", "09-01", "11-27", "12-25"],
    2026: ["01-01", "01-19", "02-16", "04-03", "05-25", "06-19", "07-03", "09-07", "11-26", "12-25"],
    2027: ["01-01", "01-18", "02-15", "03-26", "05-31", "06-18", "07-05", "09-06", "11-25", "12-24"],
}


@pytest.mark.parametrize("year", sorted(CLOSED))
def test_weekday_closures_of_a_year_are_exactly_the_published_ones(year):
    day, closed = date(year, 1, 1), []
    while day.year == year:
        if day.weekday() < 5 and not is_market_day(day):
            closed.append(day.strftime("%m-%d"))
        day += timedelta(days=1)

    assert closed == CLOSED[year]


def test_weekends_are_closed_and_new_years_day_on_a_saturday_is_not_moved():
    assert not is_market_day(date(2025, 12, 6)) and not is_market_day(date(2025, 12, 7))
    # 2028-01-01 is a Saturday: the Friday before stays open, and so does the Monday after.
    assert is_market_day(date(2027, 12, 31)) and is_market_day(date(2028, 1, 3))
    assert not is_market_day(date(2022, 12, 26))  # Christmas on a Sunday is kept on the Monday


@pytest.mark.parametrize(
    "day, expected",
    [
        (date(2025, 12, 9), date(2025, 12, 8)),       # Tuesday -> Monday
        (date(2025, 12, 8), date(2025, 12, 5)),       # Monday -> Friday
        (date(2025, 12, 7), date(2025, 12, 5)),       # Sunday -> Friday
        (date(2026, 7, 6), date(2026, 7, 2)),       # over the observed holiday and the weekend
        (date(2026, 11, 27), date(2026, 11, 25)),   # over Thanksgiving
        (date(2027, 1, 4), date(2026, 12, 31)),     # over New Year's Day
    ],
)
def test_the_market_day_before(day, expected):
    assert previous_market_day(day) == expected


def test_years_outside_the_table_are_not_guessed():
    for day in (date(min(COVERED_YEARS) - 1, 6, 1), date(max(COVERED_YEARS) + 1, 6, 1)):
        with pytest.raises(CalendarNotCovered):
            is_market_day(day)
    with pytest.raises(CalendarNotCovered):
        previous_market_day(date(min(COVERED_YEARS), 1, 3))  # would have to look into the year before


# ---- the rule ----


@pytest.mark.parametrize(
    "when",
    [
        "2025-12-08T00:00:00Z", "2025-12-08T23:59:59+00:00", "2025-12-08T20:00:00-04:00", "2025-12-08 00:00:00",
        "2025-12-08T00:00", "2025-12-08T00:00:00.000Z", " 2025-12-08T00:00:00Z ",
    ],
)
def test_the_date_part_is_taken_as_written_whatever_the_time_and_zone_say(when):
    found = date_part_before_posting_day(date(2025, 12, 9), when)

    assert (found.day, found.basis, found.problem) == (date(2025, 12, 8), SOURCE_DATETIME_DATE, None)


@pytest.mark.parametrize(
    "posting, when, problem",
    [
        (date(2025, 12, 9), None, "the source gave no transaction datetime"),
        (date(2025, 12, 9), "", "the source gave no transaction datetime"),
        (None, "2025-12-08T00:00:00Z", "the row has no posting date"),
        (date(2025, 12, 9), "08/06/2026", "the transaction datetime is not a date and time"),
        (date(2025, 12, 9), "2026-13-40T00:00:00Z", "the transaction datetime is not a date and time"),
        # A date alone, or a date with something that is no time of day, is not what the checked source sends.
        (date(2025, 12, 9), "2025-12-08", "the transaction datetime is not a date and time"),
        (date(2025, 12, 9), "2025-12-08T", "the transaction datetime is not a date and time"),
        (date(2025, 12, 9), "2025-12-08Tgarbage", "the transaction datetime is not a date and time"),
        (date(2025, 12, 9), "2025-12-08T25:61:00Z", "the transaction datetime is not a date and time"),
        (date(2025, 12, 9), "2025-12-08T00:00:00Z trailing", "the transaction datetime is not a date and time"),
        (date(2025, 12, 9), "2025-12-08T00:00:00+99:99", "the transaction datetime is not a date and time"),
        (date(2025, 12, 9), "2025-12-09T00:00:00Z", "the market day before the posting date 2025-12-09 is 2025-12-08"),
        (date(2025, 12, 9), "2025-12-05T00:00:00Z", "the transaction datetime says 2025-12-05"),
        (date(2025, 12, 8), "2025-12-07T00:00:00Z", "is 2025-12-05"),           # a Sunday is no trade day
        (date(2026, 7, 6), "2026-07-03T00:00:00Z", "is 2026-07-02"),           # nor is a holiday
        (date(2031, 6, 9), "2031-06-06T00:00:00Z", "2031"),                    # outside the table
    ],
)
def test_a_row_the_rule_does_not_explain_gets_no_trade_day(posting, when, problem):
    found = date_part_before_posting_day(posting, when)

    assert found.day is None and found.basis is None
    assert problem in found.problem


@pytest.mark.parametrize("day", [date(2031, 1, 1), date(2031, 1, 2), date(2021, 12, 31), date.min, date.max])
def test_the_day_asked_about_has_to_be_in_the_table_too(day):
    """The first day after the table would otherwise get the last day of the table, and the first date of all
    would fall off the calendar."""
    with pytest.raises(CalendarNotCovered):
        previous_market_day(day)


def test_the_first_market_day_of_the_table_has_no_day_before_it():
    with pytest.raises(CalendarNotCovered):
        previous_market_day(date(2022, 1, 3))
    assert previous_market_day(date(2022, 1, 4)) == date(2022, 1, 3)


def test_the_rule_is_set_for_one_broker_only():
    assert set(TRADE_DAY_RULES) == {"SCHWAB"}
    assert trade_day("SCHWAB", date(2025, 12, 9), "2025-12-08T00:00:00Z").day == date(2025, 12, 8)
    for broker in ("FIRSTRADE", "IB", "TW_CATHAY"):
        found = trade_day(broker, date(2025, 12, 9), "2025-12-08T00:00:00Z")
        assert found.day is None and found.problem == f"no trade-date rule has been checked for {broker}"
