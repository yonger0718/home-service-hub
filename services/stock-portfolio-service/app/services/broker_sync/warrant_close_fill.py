"""Daily closes for the Taiwan warrants the ledger held, from the exchange's own daily report.

The daily price job stores every listed security but the warrants (``ALLBUT0999``), and the whole-ledger fill
(:func:`close_fill.fill_ledger_closes`) does the US and LSE symbols. A warrant the ledger held therefore has no
close for its held days, and a snapshot replay leaves it out of those days' value (#604). This fills those days,
and only those:

- TW symbols of the ledger that are warrants (:func:`_classify`): a listed warrant's code, a warrant's name used
  as the symbol, or a row stamped with a warrant ``instrument_type``;
- days on which the ledger held the warrant at the close, counted as the replay counts
  (:func:`close_fill._held_days`), that ``price_history`` has no row for, up to the day before the current day
  in Taipei;
- the close the exchange's report of that day prints for that warrant (``twse_warrant_report``): the call
  report for a call, the put report for a put, both for a code that does not say which.

One request per day and category, shared by every warrant held that day. Of a report only the rows of the held
warrants are kept; nothing else of it is stored.

A warrant is matched on its own day's report: by code when the ledger's symbol is a code, by name (NFKC, no
white space) when it is a name; the row is stored under the ledger's symbol either way, and the ledger is not
changed. Codes and names are given out again after a warrant expires, so one ledger symbol has to be one
(code, name) pair on every day it is found; otherwise nothing is written for it (``identity differs``).

Nothing is estimated. A day the report lists the warrant without a trade has no close and gets no row; the
replay carries the last close forward and says so. A warrant no report lists on any held day is ``not found``
and stays without a price: no close is derived from the trade price.

The check before a symbol is written, whole or not at all: every ledger trade of it is set against the report
of its day. A trade made on the exchange lies within that day's low and high, both ends included, so that is the
test; a trade outside it means the row is another warrant's or the trade is dated on another day. Where the
day's row carries no low and no high (a close someone stored before without them) the test is
``WARRANT_RATIO_LOW <= close / trade price <= WARRANT_RATIO_HIGH``: that is for a stored row with neither end
only. A row of a report always has both (the reader refuses one that does not), and a stored row with one end
is set against nothing. A trade that cannot be set against anything (no price above zero, the warrant not listed
or without a trade that day, the market closed that day, another currency, half a range stored for that day)
stops the symbol's rows as well (``unverifiable``). Adjustment rows (``adjustment_kind IS NOT NULL``)
are no trades, as in the whole-ledger fill.

Add-only and safe to run again, with the read-back of :func:`close_fill._write`: a row that exists is never
changed, and a close someone else stored during the run is what the trade of its day is then checked against.
Each symbol is committed by itself. No replay is started. The log line carries counts only.
"""

from __future__ import annotations

import logging
import math
import re
import time as time_module
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.price_history import PriceHistory
from app.services.portfolio_service import _load_adjusted_transactions
from app.services.twse_warrant_report import (
    KIND_CALL,
    KIND_PUT,
    ReportUnusable,
    WarrantReport,
    WarrantRow,
    normalize_name,
)

from . import close_fill
from .close_fill import (
    LARGE_MOVE_PERCENT,
    NO_CLOSE,
    NO_PRICE,
    OTHER_CURRENCY,
    VERDICT_FAILED,
    VERDICT_NOT_FOUND,
    VERDICT_NOTHING,
    VERDICT_OUT_OF_RANGE,
    VERDICT_UNVERIFIABLE,
    VERDICT_WRITE,
    LargeMove,
    NotFillable,
)

logger = logging.getLogger(__name__)

MARKET = "TW"
CURRENCY = "TWD"
# Not "TWSE": that source means "the whole-market daily report of this date is stored" to the price backfill
# (``networth_backfill_service._existing_price_dates``) and to the futures card's last trading day.
SOURCE = "TWSE-warrant"

DEFAULT_PAUSE = 3.0   # seconds between two requests to the exchange
MAX_REQUESTS = 800    # a run that would ask for more reports than this is refused before the first request

# Where a day's row has no low and high to set a trade against: close / trade price has to be within this. A
# warrant moves with a multiple of its underlying, so half to double is still one warrant on one day; a row that
# is another warrant's, or a price in another unit, is usually further off. The low..high test is the exact one.
WARRANT_RATIO_LOW, WARRANT_RATIO_HIGH = Decimal("0.5"), Decimal("2")

VERDICT_IDENTITY = "identity differs"

# Why nothing is asked for a symbol (printed with ``not found``).
OTHER_EXCHANGE = "other exchange"
BULL_BEAR = "bull/bear contract"
# Why a trade could not be set against a report, besides the reasons of the whole-ledger fill.
NOT_LISTED = "not listed that day"
MARKET_CLOSED = "market closed that day"
NO_RANGE = "half a low..high that day"

# A listed warrant's code on the Taiwan Stock Exchange: six characters, 03 to 08, a digit or a letter last.
# All digits is a call; a letter says call or put depending on the year, so both reports are asked.
_TWSE_CODE = re.compile(r"^0[3-8][0-9]{3}[0-9A-Z]$")
# The same on the Taipei Exchange (70 to 73). Its reports are not asked here.
_TPEX_CODE = re.compile(r"^7[0-3][0-9]{3}[0-9A-Z]$")
_WARRANT_TYPE_TOKENS = ("認購", "認售", "牛證", "熊證")
# ``price_history`` has this many rows of the exchanges' daily reports for a day: the market traded that day.
_TRADING_DAY_ROWS = 100
_EXCHANGE_SOURCES = ("TWSE", "TPEx")
_TAIPEI = ZoneInfo("Asia/Taipei")
_ZERO = Decimal("0")
_THREE_PLACES = Decimal("0.001")
_TWO_PLACES = Decimal("0.01")

_OK, _CLOSED, _FAILED = "ok", "closed", "failed"
_LISTED, _ABSENT, _CONFLICT = "listed", "absent", "conflict"

Key = tuple[str, str]
# (day, kind) -> the report (``twse_warrant_report.fetch_warrant_report``). Raises when it cannot be had.
ReportFetch = Callable[[date, str], WarrantReport]


@dataclass(frozen=True)
class WarrantLine:
    """One warrant of the fill."""

    symbol: str
    market: str
    held_from: date | None
    held_to: date | None
    days_needed: int          # held days without a stored close on which the market traded (or may have)
    days_found: int           # of them: days the report has a close for
    days_without_close: int   # of them: days the report lists the warrant without a trade
    days_not_listed: int      # of them: days the report does not list it
    trades: int               # ledger trades of the symbol, long and short; no adjustment rows
    adjustments: int
    compared: int             # of the trades: set against the report (or the stored row) of their day
    not_compared: int         # of the trades: not set against one; with rows to write, each stops them
    not_compared_first: date | None
    not_compared_reason: str | None
    out_of_range: int         # of the compared: outside the day's low..high (or the ratio, without low and high)
    out_of_range_days: tuple[date, ...]
    ratio_min: Decimal | None  # close / trade price, three places
    ratio_max: Decimal | None
    max_change: Decimal | None
    max_change_from: date | None
    max_change_to: date | None
    changes_over_limit: int
    verdict: str
    written: int
    failure: str | None = None   # with ``failed`` and ``not found``: a fixed reason or an error class, no value
    note: str | None = None
    asked: bool = True           # false: nothing was owed, no report was asked for this symbol
    listed_as: tuple[str, str] | None = None  # the code and the name the reports list it under


@dataclass(frozen=True)
class WarrantCloseFillReport:
    symbols: list[WarrantLine]
    large_moves: list[LargeMove]
    never_held: int             # warrants with trades that were never held at a close: nothing to fill
    not_in_ledger: list[str]    # symbols that were named but have no TW trade in the ledger
    skipped: list[str]
    days_written: int           # dry run: days that would be written
    replay_from: date | None    # the earliest day this run wrote
    dry_run: bool
    reports_asked: int          # one per day and category
    reports_failed: int         # of them: could not be had or read, also after a second try
    days_closed: int            # asked days on which the market did not trade


@dataclass(frozen=True)
class _Stored:
    close: Decimal
    high: Decimal | None
    low: Decimal | None


@dataclass(frozen=True)
class _Plan:
    key: Key
    match: str                         # what the reports are searched for: the code, or the normalised name
    by_name: bool
    kinds: tuple[str, ...]             # the report categories to ask; none: ``reason`` says why
    reason: str | None
    trades: list[tuple[date, Decimal, str]]   # day, price, currency; no adjustment rows
    adjustments: int
    held: set[date]
    eligible: set[date]                # held days up to the last day taken
    wanted: set[date]                  # of them: weekdays without a stored close
    ask: set[date]                     # days a report is asked for: ``wanted`` and the trade days without a row
    stored: dict[date, _Stored] = field(default_factory=dict)


@dataclass(frozen=True)
class _Answer:
    status: str                        # _OK, _CLOSED (no row: the market did not trade), _FAILED
    reason: str | None = None
    by_code: dict[str, WarrantRow] = field(default_factory=dict)
    by_name: dict[str, WarrantRow] = field(default_factory=dict)


@dataclass(frozen=True)
class _Outcome:
    line: WarrantLine
    to_write: dict[date, dict]


def _quiet_report(day: date, kind: str) -> WarrantReport:
    from app.services import twse_warrant_report  # imported late: it loads requests

    return twse_warrant_report.fetch_warrant_report(day, kind)


# The default source. A name of its own, so that the tests can stand in for it everywhere.
_fetch_report = _quiet_report


def last_day_taken(now: datetime) -> date:
    """The last day a close is taken for: the day before the current day in Taipei, never the current day."""
    return now.astimezone(_TAIPEI).date() - timedelta(days=1)


def _classify(symbol: str, typed: bool, named: bool) -> tuple[tuple[str, ...], bool, str | None] | None:
    """(report categories, matched by name, why nothing is asked), or None when the symbol is no warrant.

    ``typed``: a ledger row of the symbol carries a warrant ``instrument_type``. ``named``: the caller named it.
    """
    if symbol.isascii():
        if _TWSE_CODE.match(symbol):
            return ((KIND_CALL,) if symbol.isdigit() else (KIND_CALL, KIND_PUT)), False, None
        if _TPEX_CODE.match(symbol):
            return (), False, OTHER_EXCHANGE
        return ((KIND_CALL, KIND_PUT), False, None) if typed or named else None
    if "購" in symbol:
        return (KIND_CALL,), True, None
    if "售" in symbol:
        return (KIND_PUT,), True, None
    if "牛" in symbol or "熊" in symbol:
        return (), True, BULL_BEAR
    return ((KIND_CALL, KIND_PUT), True, None) if typed or named else None


def _names(values: Sequence[str] | None) -> list[str]:
    return list(dict.fromkeys(value.strip().upper() for value in values or () if value.strip()))


def _decimal(value: object) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _stored_rows(db: Session, keys: Sequence[Key], first: date, last: date) -> dict[Key, dict[date, _Stored]]:
    stored: dict[Key, dict[date, _Stored]] = defaultdict(dict)
    symbols = sorted({symbol for symbol, _market in keys})
    if not symbols:
        return stored
    for symbol, day, close, high, low in (
        db.query(PriceHistory.symbol, PriceHistory.date, PriceHistory.close, PriceHistory.high, PriceHistory.low)
        .filter(
            PriceHistory.market == MARKET,
            PriceHistory.symbol.in_(symbols),
            PriceHistory.date >= first,
            PriceHistory.date <= last,
        )
        .all()
    ):
        stored[(symbol, MARKET)][day] = _Stored(Decimal(str(close)), _decimal(high), _decimal(low))
    return stored


def _plans(
    db: Session, only: Sequence[str] | None, skip: Sequence[str] | None, now: datetime
) -> tuple[list[_Plan], list[tuple[Key, str]], int, list[str], list[str]]:
    """The plans, the symbols no plan could be made for (with the kind of error), and the counts of the report."""
    rows_of: dict[Key, list] = defaultdict(list)
    typed: set[Key] = set()
    for row in _load_adjusted_transactions(db):
        if (getattr(row, "market", MARKET) or MARKET).upper() != MARKET:
            continue
        key = (row.symbol, MARKET)
        rows_of[key].append(row)
        kind = getattr(getattr(row, "_base", row), "instrument_type", None) or ""
        if any(token in kind for token in _WARRANT_TYPE_TOKENS):
            typed.add(key)

    named = _names(only) if only is not None else []
    not_in_ledger = [symbol for symbol in named if (symbol, MARKET) not in rows_of]
    classes = {}
    for key in rows_of:
        if only is not None and key[0] not in named:
            continue
        found = _classify(key[0], key in typed, key[0] in named)
        if found is not None:
            classes[key] = found
    skipped = [symbol for symbol in _names(skip) if (symbol, MARKET) in classes]
    keys = sorted(key for key in classes if key[0] not in skipped)
    if not keys:
        return [], [], 0, not_in_ledger, skipped

    limit = last_day_taken(now)
    first = min(close_fill._day(row.trade_date) for key in keys for row in rows_of[key])
    last = max(limit, first)
    held = close_fill._held_days(db, keys, first, last)
    stored = _stored_rows(db, keys, first, last)

    plans: list[_Plan] = []
    broken: list[tuple[Key, str]] = []
    never_held = 0
    for key in keys:
        try:
            kinds, by_name, reason = classes[key]
            rows = rows_of[key]
            eligible = {day for day in held[key] if day <= limit}
            if not eligible:
                never_held += 1
                continue
            trades = [
                (close_fill._day(row.trade_date), Decimal(row.price), (row.currency or "").strip().upper())
                for row in rows if not close_fill._is_adjustment(row)
            ]
            wanted = {day for day in eligible if day.weekday() < 5} - set(stored[key])
            ask: set[date] = set()
            if wanted and not reason:
                ask = wanted | {day for day, _price, _currency in trades if day <= limit and day not in stored[key]}
            plans.append(_Plan(
                key=key,
                match=normalize_name(key[0]) if by_name else key[0],
                by_name=by_name,
                kinds=kinds,
                reason=reason,
                trades=trades,
                adjustments=len(rows) - len(trades),
                held=held[key],
                eligible=eligible,
                wanted=wanted,
                ask=ask,
                stored=dict(stored[key]),
            ))
        except Exception as exc:  # noqa: BLE001 - one symbol's rows must not stop the others
            broken.append((key, type(exc).__name__))
    return plans, broken, never_held, not_in_ledger, skipped


def _trading_days(db: Session, days: set[date]) -> set[date]:
    """Of ``days``, those ``price_history`` holds a whole daily report of an exchange for: the market traded."""
    if not days:
        return set()
    rows = (
        db.query(PriceHistory.date, func.count())
        .filter(
            PriceHistory.market == MARKET,
            PriceHistory.source.in_(_EXCHANGE_SOURCES),
            PriceHistory.date >= min(days),
            PriceHistory.date <= max(days),
        )
        .group_by(PriceHistory.date)
        .all()
    )
    return {day for day, count in rows if day in days and count >= _TRADING_DAY_ROWS}


def _ask(
    fetch: ReportFetch, day: date, kind: str, codes: set[str], names: set[str], pause: float,
    sleep: Callable[[float], None],
) -> _Answer:
    """One request, and one more after a pause when the first failed. Of the report only the rows of the held
    warrants are kept."""
    reason = None
    for attempt in (1, 2):
        try:
            report = fetch(day, kind)
            if report.day != day or report.kind != kind:
                raise ReportUnusable("the answer is for another date or category")
            if not report.rows:
                return _Answer(_CLOSED)
            return _Answer(
                _OK,
                by_code={row.code: row for row in report.rows if row.code in codes},
                by_name={
                    normalize_name(row.name): row for row in report.rows if normalize_name(row.name) in names
                },
            )
        except ReportUnusable as exc:
            reason = str(exc)
        except Exception as exc:  # noqa: BLE001 - the message of a transport error may carry the request
            reason = type(exc).__name__
        if attempt == 1:
            sleep(pause)
    return _Answer(_FAILED, reason)


def _reports(
    plans: list[_Plan], trading_days: set[date], fetch: ReportFetch, pause: float,
    sleep: Callable[[float], None], progress: Callable[[int, int], None] | None, max_requests: int,
) -> dict[tuple[date, str], _Answer]:
    """Every report the plans need, asked once each, in the order of the days."""
    codes = {plan.match for plan in plans if not plan.by_name}
    names = {plan.match for plan in plans if plan.by_name}
    wanted = sorted({(day, kind) for plan in plans for day in plan.ask for kind in plan.kinds})
    if len(wanted) > max_requests:
        # Printed to the terminal by the command, never logged: the symbols that need the most days. A warrant
        # the ledger never sold is held on every day since, and asks for every one of them.
        most = sorted(plans, key=lambda plan: (-len(plan.ask), plan.key))[:3]
        raise NotFillable(
            f"{len(wanted)} report(s) would be asked for, more than the limit of {max_requests}; leave symbols "
            "out with --skip, name fewer with --only, or raise --max-requests. Most days: "
            + ", ".join(f"{plan.key[0]} ({len(plan.ask)})" for plan in most if plan.ask)
        )
    answers: dict[tuple[date, str], _Answer] = {}
    for index, (day, kind) in enumerate(wanted):
        if index:
            sleep(pause)
        answers[(day, kind)] = _ask(fetch, day, kind, codes, names, pause, sleep)
        if progress is not None:
            progress(index + 1, len(wanted))
    # An empty report says "the market did not trade". It is not believed for a day the stored daily reports,
    # or the other category's report of the same day, say the market traded.
    for (day, kind), answer in list(answers.items()):
        if answer.status != _CLOSED:
            continue
        other = answers.get((day, KIND_PUT if kind == KIND_CALL else KIND_CALL))
        if day in trading_days or (other is not None and other.status == _OK):
            answers[(day, kind)] = _Answer(_FAILED, "an empty report for a day the market traded")
    return answers


def _listing(
    plan: _Plan, answers: dict[tuple[date, str], _Answer], day: date
) -> tuple[str, WarrantRow | None, str | None]:
    """What the reports of ``day`` say about the plan's warrant: (status, its row, why a report failed)."""
    asked = [answers[(day, kind)] for kind in plan.kinds]
    for answer in asked:
        if answer.status == _FAILED:
            return _FAILED, None, answer.reason
    if all(answer.status == _CLOSED for answer in asked):
        return _CLOSED, None, None
    rows = []
    for answer in asked:
        row = (answer.by_name if plan.by_name else answer.by_code).get(plan.match)
        if row is not None:
            rows.append(row)
    if len(rows) > 1:
        return _CONFLICT, None, None
    return (_LISTED, rows[0], None) if rows else (_ABSENT, None, None)


def _values(plan: _Plan, day: date, row: WarrantRow) -> dict:
    """The ``price_history`` row for one day of one warrant: under the ledger's symbol, prices at four places."""
    return {
        "symbol": plan.key[0], "market": MARKET, "date": day, "open": close_fill._price(row.open),
        "high": close_fill._price(row.high), "low": close_fill._price(row.low),
        "close": close_fill._price(row.close), "volume": row.volume, "turnover": row.turnover,
        "currency": CURRENCY, "source": SOURCE,
    }


def _failed_line(key: Key, plan: _Plan | None, failure: str) -> WarrantLine:
    return WarrantLine(
        symbol=key[0], market=key[1],
        held_from=min(plan.eligible) if plan else None, held_to=max(plan.eligible) if plan else None,
        days_needed=len(plan.wanted) if plan else 0, days_found=0, days_without_close=0, days_not_listed=0,
        trades=len(plan.trades) if plan else 0, adjustments=plan.adjustments if plan else 0, compared=0,
        not_compared=0, not_compared_first=None, not_compared_reason=None, out_of_range=0, out_of_range_days=(),
        ratio_min=None, ratio_max=None, max_change=None, max_change_from=None, max_change_to=None,
        changes_over_limit=0, verdict=VERDICT_FAILED, written=0, failure=failure,
    )


def _judge(plan: _Plan, answers: dict[tuple[date, str], _Answer], note: str | None = None) -> _Outcome:
    """The line of one warrant and the rows to write for it (none unless the verdict is ``write``).

    The order of the verdicts. With days a close is owed for: ``not found`` with a reason (another exchange, a
    bull or bear contract: nothing was asked), ``failed`` (a report of an asked day could not be had or read),
    ``not found`` (no report lists the warrant on any asked day), ``identity differs`` (the reports list it
    under more than one code and name, or in both categories on one day). Then ``out of range`` whenever a
    compared trade is outside the range, rows to write or not. Then ``nothing to write`` when there is no row to
    write. Then ``unverifiable`` when a trade could not be compared, and ``write``.
    """
    listings = {day: _listing(plan, answers, day) for day in plan.ask}
    failures = sorted((day, why) for day, (status, _row, why) in listings.items() if status == _FAILED)
    listed = {day: row for day, (status, row, _why) in listings.items() if status == _LISTED}
    identities = {(row.code, normalize_name(row.name)) for row in listed.values()}
    conflict = len(identities) > 1 or any(status == _CONFLICT for status, _row, _why in listings.values())

    needed = {day for day in plan.wanted if day not in listings or listings[day][0] != _CLOSED}
    candidates = {
        day: _values(plan, day, listed[day])
        for day in plan.wanted if day in listed and close_fill._price(listed[day].close) is not None
    }
    without_close = sum(1 for day in plan.wanted if day in listed and day not in candidates)
    not_listed = sum(1 for day in plan.wanted if day in listings and listings[day][0] == _ABSENT)

    ratios: list[Decimal] = []
    without: list[tuple[date, str]] = []
    bad: list[date] = []
    for day, price, currency in plan.trades:
        if not price.is_finite() or price <= 0:
            without.append((day, NO_PRICE))
            continue
        if currency != CURRENCY:
            without.append((day, OTHER_CURRENCY))
            continue
        if day in plan.stored:
            close, high, low = plan.stored[day].close, plan.stored[day].high, plan.stored[day].low
        else:
            status, row, _why = listings.get(day, (_ABSENT, None, None))
            if status in (_FAILED, _CONFLICT):
                continue  # the verdict says so for the whole symbol
            if status == _CLOSED:
                without.append((day, MARKET_CLOSED))
                continue
            if row is None:
                without.append((day, NOT_LISTED if day in listings else NO_CLOSE))
                continue
            if row.close is None:
                without.append((day, NO_CLOSE))
                continue
            if row.high is None or row.low is None:
                # The reader refuses such a row; a report from anywhere else gets no ratio in its place.
                without.append((day, NO_RANGE))
                continue
            close, high, low = row.close, row.high, row.low
        if (high is None) != (low is None):
            # A stored row with one end of its range: the ratio is only for a row that has neither.
            without.append((day, NO_RANGE))
            continue
        ratio = close / price
        ratios.append(ratio)
        if high is not None and low is not None:
            in_range = low <= price <= high
        else:
            in_range = WARRANT_RATIO_LOW <= ratio <= WARRANT_RATIO_HIGH
        if not in_range:
            bad.append(day)
    without.sort()

    failure = None
    if plan.reason is not None and plan.wanted:
        verdict, failure = VERDICT_NOT_FOUND, plan.reason
    elif failures and plan.wanted:
        verdict = VERDICT_FAILED
        first_day, why = failures[0]
        failure = f"{len(failures)} day(s) without a usable report, first {first_day.isoformat()}: {why}"
    elif needed and plan.ask and not identities and not conflict:
        verdict = VERDICT_NOT_FOUND
    elif conflict and plan.ask:
        verdict = VERDICT_IDENTITY
        note = f"{max(len(identities), 2)} different code and name pairs on the asked days"
    elif bad:
        verdict = VERDICT_OUT_OF_RANGE
    elif not candidates:
        verdict = VERDICT_NOTHING
    elif without or not ratios:
        verdict = VERDICT_UNVERIFIABLE
    else:
        verdict = VERDICT_WRITE
    to_write = candidates if verdict == VERDICT_WRITE else {}

    series = {day: (row.close, CURRENCY) for day, row in plan.stored.items()}
    series.update({day: (values["close"], CURRENCY) for day, values in to_write.items()})
    percent, change_from, change_to, over = close_fill._largest_moves(plan, series)

    def three(value: Decimal) -> Decimal:
        return value.quantize(_THREE_PLACES, rounding=ROUND_HALF_UP)

    identity = next(iter(identities)) if len(identities) == 1 else None
    line = WarrantLine(
        symbol=plan.key[0],
        market=plan.key[1],
        held_from=min(plan.eligible),
        held_to=max(plan.eligible),
        days_needed=len(needed),
        days_found=len(candidates),
        days_without_close=without_close,
        days_not_listed=not_listed,
        trades=len(plan.trades),
        adjustments=plan.adjustments,
        compared=len(ratios),
        not_compared=len(without),
        not_compared_first=without[0][0] if without else None,
        not_compared_reason=without[0][1] if without else None,
        out_of_range=len(bad),
        out_of_range_days=tuple(sorted(bad)),
        ratio_min=three(min(ratios)) if ratios else None,
        ratio_max=three(max(ratios)) if ratios else None,
        max_change=None if percent is None else percent.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP),
        max_change_from=change_from,
        max_change_to=change_to,
        changes_over_limit=over,
        verdict=verdict,
        written=len(to_write),
        failure=failure,
        note=note,
        asked=bool(plan.ask),
        listed_as=None if identity is None else (identity[0], listed[min(listed)].name),
    )
    return _Outcome(line=line, to_write=to_write)


def _stored_on(db: Session, key: Key, days: set[date]) -> dict[date, _Stored]:
    if not days:
        return {}
    rows = (
        db.query(PriceHistory.date, PriceHistory.close, PriceHistory.high, PriceHistory.low)
        .filter(
            PriceHistory.symbol == key[0],
            PriceHistory.market == key[1],
            PriceHistory.date >= min(days),
            PriceHistory.date <= max(days),
        )
        .all()
    )
    return {
        day: _Stored(Decimal(str(close)), _decimal(high), _decimal(low))
        for day, close, high, low in rows if day in days
    }


def _write(
    db: Session, plan: _Plan, answers: dict[tuple[date, str], _Answer], outcome: _Outcome
) -> tuple[_Outcome, set[date]]:
    """Insert one warrant's rows, read back what the table then holds, and commit only when the check still
    passes: :func:`close_fill._write` for this fill. Returns the outcome that holds and the days this run wrote."""
    try:
        inserted = close_fill._insert_missing_rows(db, [outcome.to_write[day] for day in sorted(outcome.to_write)])
        days = set(outcome.to_write) | {day for day, _price, _currency in plan.trades}
        actual = _stored_on(db, plan.key, days)
        ours = {values["date"] for values in inserted}
        stored_now = {day: row for day, row in plan.stored.items() if day not in days}
        stored_now.update({day: row for day, row in actual.items() if day not in ours})
        if stored_now != plan.stored:
            again = replace(plan, stored=stored_now, wanted=plan.wanted - set(stored_now))
            outcome = _judge(again, answers, note="a close stored during the run was kept")
            if outcome.line.verdict != VERDICT_WRITE:
                db.rollback()
                return outcome, set()
            ours &= set(outcome.to_write)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return replace(outcome, line=replace(outcome.line, written=len(ours))), ours


def fill_warrant_closes(
    db: Session,
    *,
    dry_run: bool = False,
    only: Sequence[str] | None = None,
    skip: Sequence[str] | None = None,
    fetch: ReportFetch | None = None,
    now: datetime | None = None,
    pause: float = DEFAULT_PAUSE,
    sleep: Callable[[float], None] = time_module.sleep,
    max_requests: int = MAX_REQUESTS,
    progress: Callable[[int, int], None] | None = None,
) -> WarrantCloseFillReport:
    """Fill the closes of every TW warrant the ledger ever held, or with ``dry_run`` only say what would be
    written. ``only`` names the symbols to do instead of all of them (a named symbol is taken for a warrant
    whatever it looks like); ``skip`` names symbols to leave out. The module's docstring has the rules.

    A dry run asks the exchange for the same reports as a real run: what would be written is only known from
    them. ``progress`` is called after each report with (reports done, reports to ask).
    """
    if not (math.isfinite(pause) and pause >= 0):
        raise ValueError("the pause has to be a finite number of seconds, zero or more")
    if max_requests < 1:
        raise ValueError("the limit of reports has to be one or more")
    now = now or datetime.now(timezone.utc)
    fetch = fetch or _fetch_report
    db.rollback()
    try:
        plans, broken, never_held, not_in_ledger, skipped = _plans(db, only, skip, now)
        trading_days = _trading_days(db, {day for plan in plans for day in plan.ask})
    finally:
        db.rollback()  # nothing was written; no transaction stays open while the exchange is asked

    answers = _reports(plans, trading_days, fetch, pause, sleep, progress, max_requests)

    lines = [_failed_line(key, None, failure) for key, failure in broken]
    large_moves: list[LargeMove] = []
    days_written = 0
    replay_from: date | None = None
    for plan in plans:
        try:
            outcome = _judge(plan, answers)
            written_days = set(outcome.to_write)
            if outcome.to_write and not dry_run:
                outcome, written_days = _write(db, plan, answers, outcome)
        except Exception as exc:  # noqa: BLE001 - one symbol must not stop the others; its message may carry values
            close_fill._rollback_quietly(db)
            lines.append(_failed_line(plan.key, plan, type(exc).__name__))
            continue
        line = outcome.line
        if written_days:
            days_written += len(written_days)
            replay_from = min(written_days) if replay_from is None else min(replay_from, *written_days)
        if line.changes_over_limit:
            large_moves.append(LargeMove(
                symbol=line.symbol, market=line.market, percent=line.max_change, day_from=line.max_change_from,
                day_to=line.max_change_to, others=line.changes_over_limit - 1, split=None,
            ))
        lines.append(line)
    lines.sort(key=lambda line: (line.symbol, line.market))

    asked_days = {day for day, _kind in answers}
    report = WarrantCloseFillReport(
        symbols=lines,
        large_moves=large_moves,
        never_held=never_held,
        not_in_ledger=not_in_ledger,
        skipped=skipped,
        days_written=days_written,
        replay_from=replay_from,
        dry_run=dry_run,
        reports_asked=len(answers),
        reports_failed=sum(1 for answer in answers.values() if answer.status == _FAILED),
        days_closed=sum(
            1 for day in asked_days
            if all(answer.status == _CLOSED for (asked, _kind), answer in answers.items() if asked == day)
        ),
    )
    verdicts = [line.verdict for line in lines]
    logger.info(
        "broker_sync.warrant_closes_filled symbols=%s written=%s out_of_range=%s unverifiable=%s not_found=%s "
        "failed=%s identity_differs=%s large_moves=%s never_held=%s reports=%s reports_failed=%s days_closed=%s "
        "dry_run=%s",
        len(lines), days_written, verdicts.count(VERDICT_OUT_OF_RANGE), verdicts.count(VERDICT_UNVERIFIABLE),
        verdicts.count(VERDICT_NOT_FOUND), verdicts.count(VERDICT_FAILED), verdicts.count(VERDICT_IDENTITY),
        len(large_moves), never_held, report.reports_asked, report.reports_failed, report.days_closed,
        str(dry_run).lower(),
    )
    return report


__all__ = [
    "BULL_BEAR", "DEFAULT_PAUSE", "LARGE_MOVE_PERCENT", "MARKET_CLOSED", "MAX_REQUESTS", "NOT_LISTED", "NO_RANGE",
    "OTHER_EXCHANGE", "SOURCE", "VERDICT_IDENTITY", "WARRANT_RATIO_HIGH", "WARRANT_RATIO_LOW",
    "WarrantCloseFillReport", "WarrantLine", "fill_warrant_closes", "last_day_taken",
]
