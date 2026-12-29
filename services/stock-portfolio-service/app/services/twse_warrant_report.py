"""The exchange's daily closing report of one warrant category, read strictly.

``MI_INDEX`` of the Taiwan Stock Exchange answers one category per request (``type``) for one day (``date``):
``0999`` is the call warrants, ``0999P`` the put warrants, bull and bear contracts left out of both. The daily
price job asks for ``ALLBUT0999``, everything but the warrants, so a warrant has no row in ``price_history``
unless something asks for these.

The answer is a JSON object with ``stat``, ``date``, ``type`` and a list of ``tables``. One of the tables carries
the report: a ``title`` (the day in the ROC calendar and the category), ``fields`` and ``data``, one list per
warrant. A day the market did not trade is answered with the same table and no row.

What is read: ``證券代號`` (code), ``證券名稱`` (name), ``開盤價``/``最高價``/``最低價``/``收盤價`` (open, high, low,
close; ``--`` on a day the warrant did not trade), ``成交股數`` (volume, shares) and ``成交金額`` (turnover). The
close is the day's closing price as the exchange prints it; nothing is derived from the bid and ask columns.

Read strictly: anything that is not this shape raises :class:`ReportUnusable` with a fixed reason (no value of
the answer is in the message), so that a changed or a half report is never taken for a day without closes. A row
with a close carries its low and its high with the close (and the open, when printed) between them; a row
without a close carries no price at all. Anything else is refused as a whole: the fill checks every ledger trade
against a day's low and high, and a row with half a range would leave it nothing exact to check against.
"""

from __future__ import annotations

import json
import os
import stat
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import requests

from .twse_client import TLSMode, bootstrap_truststore, get_tls_mode

MI_INDEX_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
TIMEOUT_SEC = 120.0  # the call report of one day is several megabytes

KIND_CALL, KIND_PUT = "call", "put"
REPORT_TYPE = {KIND_CALL: "0999", KIND_PUT: "0999P"}
# What the table's title says for the category.
_TITLE_TOKEN = {KIND_CALL: "認購權證", KIND_PUT: "認售權證"}

_CODE, _NAME, _VOLUME, _TURNOVER = "證券代號", "證券名稱", "成交股數", "成交金額"
_OPEN, _HIGH, _LOW, _CLOSE = "開盤價", "最高價", "最低價", "收盤價"
REQUIRED_FIELDS = (_CODE, _NAME, _VOLUME, _TURNOVER, _OPEN, _HIGH, _LOW, _CLOSE)

# A report of a day the market traded lists thousands of warrants. Fewer rows than this and more than none is
# taken for a part of a report.
MIN_ROWS = 100


class ReportUnusable(Exception):
    """The answer is not the report that was asked for. The message is a fixed reason: no value of the answer."""


@dataclass(frozen=True)
class WarrantRow:
    code: str
    name: str                 # as printed
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None     # None: the warrant is listed and did not trade that day
    volume: int | None
    turnover: Decimal | None


@dataclass(frozen=True)
class WarrantReport:
    day: date
    kind: str
    rows: list[WarrantRow]    # empty: the market did not trade that day


def normalize_name(name: str) -> str:
    """A warrant's name as it is compared: full-width forms folded (NFKC), no white space, Latin letters upper."""
    return "".join(unicodedata.normalize("NFKC", name or "").split()).upper()


def roc_day(day: date) -> str:
    """The day as the report's title prints it: the ROC year (the year less 1911), month and day."""
    return f"{day.year - 1911}年{day.month:02d}月{day.day:02d}日"


def _number(cell: object) -> Decimal | None:
    """A number of the report, or None for the dashes the exchange prints where there is none."""
    text = "" if cell is None else str(cell).strip().replace(",", "")
    if not text or set(text) <= {"-"}:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ReportUnusable("a cell is neither a number nor dashes") from None
    if not value.is_finite():
        raise ReportUnusable("a cell is neither a number nor dashes")
    return value


def _price(cell: object) -> Decimal | None:
    """A price above zero, or None. A printed zero is no price: the table could not hold it, nothing reads it."""
    value = _number(cell)
    return value if value is not None and value > 0 else None


def _whole(cell: object) -> int | None:
    value = _number(cell)
    if value is None:
        return None
    if value != value.to_integral_value() or value < 0:
        raise ReportUnusable("a count is not a whole number")
    return int(value)


def parse_warrant_report(
    payload: bytes | str | dict[str, Any], day: date, kind: str, *, min_rows: int | None = None
) -> WarrantReport:
    """Read one answer of ``MI_INDEX`` as the report of ``kind`` for ``day``, or raise :class:`ReportUnusable`.

    ``min_rows``: ``MIN_ROWS`` unless given."""
    min_rows = MIN_ROWS if min_rows is None else min_rows
    if kind not in REPORT_TYPE:
        raise ValueError("unknown warrant category")
    try:
        if isinstance(payload, bytes):
            payload = payload.decode("utf-8-sig")
        data = json.loads(payload) if isinstance(payload, str) else payload
    except (ValueError, UnicodeDecodeError):
        raise ReportUnusable("not JSON") from None
    if not isinstance(data, dict):
        raise ReportUnusable("not a JSON object")
    if data.get("stat") != "OK":
        raise ReportUnusable("stat is not OK")
    if str(data.get("date") or "") != day.strftime("%Y%m%d"):
        raise ReportUnusable("the answer is for another date")
    if str(data.get("type") or "") != REPORT_TYPE[kind]:
        raise ReportUnusable("the answer is for another category")

    tables = data.get("tables")
    if not isinstance(tables, list):
        raise ReportUnusable("no tables")
    found = [
        table for table in tables
        if isinstance(table, dict) and isinstance(table.get("fields"), list)
        and set(REQUIRED_FIELDS) <= {str(field) for field in table["fields"]}
    ]
    if len(found) != 1:
        raise ReportUnusable("no table with the report's columns" if not found else "more than one such table")
    table = found[0]
    title = str(table.get("title") or "")
    if roc_day(day) not in title or _TITLE_TOKEN[kind] not in title:
        raise ReportUnusable("the table's title names another day or category")
    fields = [str(field) for field in table["fields"]]
    if len(set(fields)) != len(fields):
        raise ReportUnusable("a column is there twice")
    at = {name: fields.index(name) for name in REQUIRED_FIELDS}
    source_rows = table.get("data")
    if not isinstance(source_rows, list):
        raise ReportUnusable("no rows list")

    rows: list[WarrantRow] = []
    codes: set[str] = set()
    names: set[str] = set()
    for source in source_rows:
        if not isinstance(source, list) or len(source) != len(fields):
            raise ReportUnusable("a row does not have the table's columns")
        code = str(source[at[_CODE]] or "").strip().upper()
        name = str(source[at[_NAME]] or "").strip()
        if not code or not normalize_name(name):
            raise ReportUnusable("a row without a code or a name")
        if code in codes or normalize_name(name) in names:
            raise ReportUnusable("a code or a name is there twice")
        codes.add(code)
        names.add(normalize_name(name))
        high, low = _price(source[at[_HIGH]]), _price(source[at[_LOW]])
        if high is not None and low is not None and high < low:
            raise ReportUnusable("a high below its low")
        opened, close = _price(source[at[_OPEN]]), _price(source[at[_CLOSE]])
        # A warrant that traded has all four prices, and its open and close lie within its low and high. A row
        # with a close and half a range, or a close outside its range, is not a row of this report: the fill
        # sets every ledger trade against that range, and a missing end would leave nothing to set it against.
        if close is not None and (high is None or low is None):
            raise ReportUnusable("a close without a low and a high")
        if close is None and (high is not None or low is not None or opened is not None):
            raise ReportUnusable("a price without a close")
        if close is not None and not low <= close <= high:
            raise ReportUnusable("a close outside its low and high")
        if opened is not None and not low <= opened <= high:
            raise ReportUnusable("an open outside its low and high")
        rows.append(WarrantRow(
            code=code, name=name, open=opened, high=high, low=low, close=close,
            volume=_whole(source[at[_VOLUME]]), turnover=_number(source[at[_TURNOVER]]),
        ))
    if 0 < len(rows) < min_rows:
        raise ReportUnusable("too few rows for a whole report")
    return WarrantReport(day=day, kind=kind, rows=rows)


def fetch_warrant_answer(day: date, kind: str) -> bytes:
    """Ask the exchange for one day's report of one category and return the answer as it came. One request; the
    caller paces and retries.

    TLS is verified unless the operator set ``TWSE_TLS_MODE=insecure``, as for the daily price job: a close is
    not stored from an answer whose sender was not checked. A transport error is raised as it is; the caller
    reports its class only.
    """
    bootstrap_truststore()
    response = requests.get(
        MI_INDEX_URL,
        params={"response": "json", "date": day.strftime("%Y%m%d"), "type": REPORT_TYPE[kind]},
        timeout=TIMEOUT_SEC,
        verify=get_tls_mode() != TLSMode.INSECURE,
    )
    response.raise_for_status()
    return response.content


def fetch_warrant_report(day: date, kind: str) -> WarrantReport:
    """One day's report of one category, asked for and read strictly."""
    return parse_warrant_report(fetch_warrant_answer(day, kind), day, kind)


class CacheDirUnusable(ValueError):
    """The directory given for the saved answers cannot be used. The message says why; it names no file."""


# (day, kind) -> the exchange's answer as it came (``fetch_warrant_answer``).
AnswerFetch = Callable[[date, str], bytes]


class ReportCache:
    """The exchange's answers kept in a directory, one file per day and category, and read from there instead of
    asking again.

    What it is for: a dry run and the real run after it ask for the same reports. With the same directory the
    real run reads exactly the answers the dry run judged, and the exchange is asked once instead of twice.

    The rules:

    - An answer is saved only after the strict reader has accepted it, as the bytes that came.
    - A saved answer is read through the same strict reader every time. One that does not pass (cut short,
      edited, for another day) is refused with ``saved answer: <reason>`` and is **not** asked for again by
      itself: the day counts as failed until the file is removed or the run is made with ``refresh``.
    - ``refresh``: no saved answer is read; every report is asked for and the saved file replaced.
    - An answer without rows (a day the market did not trade) is an answer like any other and is saved.

    The files are whole-market public data: nothing in them says what the ledger holds. The directory does show
    which days were asked for, so it is kept to its owner: created with mode 700 when missing, refused when it is
    not a real directory of the current user or when the group or others can reach it, files written with mode
    600 under a temporary name and renamed into place.

    ``from_cache`` and ``fetched`` count the reports answered each way.
    """

    def __init__(
        self, directory: str | os.PathLike, fetch_answer: AnswerFetch | None = None, *, refresh: bool = False
    ) -> None:
        self.directory = Path(directory).expanduser()
        self.fetch_answer = fetch_answer or fetch_warrant_answer
        self.refresh = refresh
        self.from_cache = 0
        self.fetched = 0
        if not os.path.lexists(self.directory):
            try:
                os.makedirs(self.directory, mode=0o700)
                os.chmod(self.directory, 0o700)  # whatever the umask said
            except OSError as exc:
                raise CacheDirUnusable(f"the cache directory cannot be created ({type(exc).__name__})") from None
        info = os.lstat(self.directory)
        if not stat.S_ISDIR(info.st_mode):
            raise CacheDirUnusable("the cache directory is not a directory (a link to one is not taken)")
        if info.st_uid != os.geteuid():
            raise CacheDirUnusable("the cache directory belongs to another user")
        if info.st_mode & 0o077:
            raise CacheDirUnusable("the cache directory is open to the group or to others; chmod 700 it first")

    def path(self, day: date, kind: str) -> Path:
        return self.directory / f"MI_INDEX_{day.strftime('%Y%m%d')}_{REPORT_TYPE[kind]}.json"

    def __call__(self, day: date, kind: str) -> WarrantReport:
        path = self.path(day, kind)
        if not self.refresh and os.path.lexists(path):
            report = self._saved(path, day, kind)
            self.from_cache += 1
            return report
        payload = self.fetch_answer(day, kind)
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        report = parse_warrant_report(payload, day, kind)
        self._save(path, payload)
        self.fetched += 1
        return report

    @staticmethod
    def _saved(path: Path, day: date, kind: str) -> WarrantReport:
        try:
            if not stat.S_ISREG(os.lstat(path).st_mode):
                raise ReportUnusable("saved answer: not a regular file")
            payload = path.read_bytes()
        except OSError:
            raise ReportUnusable("saved answer: cannot be read") from None
        try:
            return parse_warrant_report(payload, day, kind)
        except ReportUnusable as exc:
            raise ReportUnusable(f"saved answer: {exc}") from None

    @staticmethod
    def _save(path: Path, payload: bytes) -> None:
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            os.unlink(temporary)  # left by a run that stopped half way
        except FileNotFoundError:
            pass
        descriptor = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600
        )
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
