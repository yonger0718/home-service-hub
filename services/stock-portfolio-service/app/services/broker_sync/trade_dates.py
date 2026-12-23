"""The trade day of a staged buy or sell, by a rule checked for one broker at a time.

A rule exists only for a broker whose own records were compared with what the source sends. A broker without a
rule gets no trade day at all: its trades wait in review.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime

from .us_market_calendar import CalendarNotCovered, previous_market_day

SOURCE_DATETIME_DATE = "source_datetime_date"

# A date and a time of day, as the source writes them; a date alone or anything after the time is not one.
_DATETIME = re.compile(r"(\d{4}-\d{2}-\d{2})[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})?")


@dataclass(frozen=True)
class TradeDay:
    day: date | None        # None: no trade day; ``problem`` says why
    basis: str | None
    problem: str | None


def _refused(problem: str) -> TradeDay:
    return TradeDay(day=None, basis=None, problem=problem)


def date_part_before_posting_day(posting_date: date | None, transaction_datetime: str | None) -> TradeDay:
    """The date part of the source's datetime, as written, when it is the market day before the posting day.

    The time part is ignored and no time zone is applied: this source sends a date at midnight UTC that is the
    trade day itself. The posting day is taken to be the settlement day, one market day later; a row for which
    that does not hold is not explained by the rule and gets no trade day.
    """
    if posting_date is None:
        return _refused("the row has no posting date")
    if not transaction_datetime:
        return _refused("the source gave no transaction datetime")
    text = transaction_datetime.strip()
    match = _DATETIME.fullmatch(text)
    if match is None:
        return _refused("the transaction datetime is not a date and time")
    try:
        datetime.fromisoformat(text)    # the whole value is a real moment, not only its date part
        day = date.fromisoformat(match.group(1))
    except ValueError:
        return _refused("the transaction datetime is not a date and time")
    try:
        expected = previous_market_day(posting_date)
    except CalendarNotCovered as exc:
        return _refused(str(exc))
    if day != expected:
        return _refused(
            f"the transaction datetime says {day.isoformat()}, the market day before the posting date "
            f"{posting_date.isoformat()} is {expected.isoformat()}"
        )
    return TradeDay(day=day, basis=SOURCE_DATETIME_DATE, problem=None)


# Checked against the broker's own trade confirmations by the owner (2026-12-23): the datetime's date is the
# trade date. That the posting date is the settlement date follows from the one-day cycle and the source's
# documentation; it was not checked on the broker's site, which does not show it.
TRADE_DAY_RULES: dict[str, Callable[[date | None, str | None], TradeDay]] = {
    "SCHWAB": date_part_before_posting_day,
}


def trade_day(broker: str, posting_date: date | None, transaction_datetime: str | None) -> TradeDay:
    rule = TRADE_DAY_RULES.get(broker)
    if rule is None:
        return _refused(f"no trade-date rule has been checked for {broker}")
    return rule(posting_date, transaction_datetime)
