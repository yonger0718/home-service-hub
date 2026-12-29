"""Unit tests for the strict reader of the exchange's daily warrant report.

The fixture has the layout of a real answer (the list of tables, the title, the twenty columns, the dashes of
a warrant that did not trade). Every code, name and number in it is invented. No test asks the network.
"""

from __future__ import annotations

import copy
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.services import twse_warrant_report
from app.services.twse_warrant_report import (
    KIND_CALL,
    KIND_PUT,
    ReportUnusable,
    fetch_warrant_report,
    normalize_name,
    parse_warrant_report,
    roc_day,
)

DAY = date(2025, 8, 28)
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "twse_warrant_report_call.json"


@pytest.fixture()
def answer() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _table(answer: dict) -> dict:
    return answer["tables"][9]


def _parse(answer, day=DAY, kind=KIND_CALL, **kwargs):
    kwargs.setdefault("min_rows", 1)
    return parse_warrant_report(answer, day, kind, **kwargs)


def test_the_report_is_read_column_by_name(answer):
    report = _parse(answer)

    assert (report.day, report.kind, len(report.rows)) == (DAY, KIND_CALL, 4)
    first = report.rows[0]
    assert (first.code, first.name) == ("039901", "虛構甲測試41購01")
    assert (first.open, first.high, first.low, first.close) == (
        Decimal("1.48"), Decimal("1.56"), Decimal("1.44"), Decimal("1.52")
    )
    assert (first.volume, first.turnover) == (1250000, Decimal("1881500"))


def test_a_warrant_that_did_not_trade_has_no_close_and_no_zero(answer):
    idle = _parse(answer).rows[1]

    assert (idle.open, idle.high, idle.low, idle.close) == (None, None, None, None)
    assert idle.volume == 0


def test_bytes_and_text_are_read_alike(answer):
    text = json.dumps(answer, ensure_ascii=False)

    assert _parse(text).rows == _parse(answer).rows
    assert _parse(("\ufeff" + text).encode("utf-8")).rows == _parse(answer).rows


def test_a_day_the_market_did_not_trade_is_the_same_table_without_rows(answer):
    _table(answer)["data"] = []

    assert _parse(answer, min_rows=100).rows == []


def test_the_title_carries_the_day_in_the_roc_calendar():
    assert roc_day(date(2025, 8, 28)) == "114年08月28日"
    assert roc_day(date(2022, 1, 3)) == "111年01月03日"


def test_names_are_compared_without_width_and_space_differences():
    assert normalize_name(" 虛構甲測試４１購０１ ") == normalize_name("虛構甲測試41購01")
    assert normalize_name("虛構甲 a1購01") == "虛構甲A1購01"


def _changed(answer, change) -> dict:
    changed = copy.deepcopy(answer)
    change(changed)
    return changed


@pytest.mark.parametrize(
    "change, reason",
    [
        (lambda a: a.update(stat="很抱歉，沒有符合條件的資料!"), "stat is not OK"),
        (lambda a: a.update(date="20250827"), "the answer is for another date"),
        (lambda a: a.update(type="0999P"), "the answer is for another category"),
        (lambda a: a.update(tables=None), "no tables"),
        (lambda a: a["tables"].pop(9), "no table with the report's columns"),
        (lambda a: _table(a)["fields"].remove("收盤價"), "no table with the report's columns"),
        (lambda a: a["tables"].append(copy.deepcopy(_table(a))), "more than one such table"),
        (lambda a: _table(a).update(title="114年08月27日 每日收盤行情(認購權證(不含牛證))"),
         "the table's title names another day or category"),
        (lambda a: _table(a).update(title="114年08月28日 每日收盤行情(認售權證(不含熊證))"),
         "the table's title names another day or category"),
        (lambda a: _table(a)["fields"].append("收盤價"), "a column is there twice"),
        (lambda a: _table(a).update(data=None), "no rows list"),
        (lambda a: _table(a)["data"][0].pop(), "a row does not have the table's columns"),
        (lambda a: _table(a)["data"][0].__setitem__(1, " "), "a row without a code or a name"),
        (lambda a: _table(a)["data"][1].__setitem__(1, "039901"), "a code or a name is there twice"),
        (lambda a: _table(a)["data"][1].__setitem__(2, "虛構甲測試４１購０１"), "a code or a name is there twice"),
        (lambda a: _table(a)["data"][0].__setitem__(9, "n/a"), "a cell is neither a number nor dashes"),
        (lambda a: _table(a)["data"][0].__setitem__(9, "NaN"), "a cell is neither a number nor dashes"),
        (lambda a: _table(a)["data"][0].__setitem__(3, "12.5"), "a count is not a whole number"),
        (lambda a: _table(a)["data"][0].__setitem__(7, "1.40"), "a high below its low"),
    ],
)
def test_an_answer_that_is_not_the_report_is_refused_with_a_fixed_reason(answer, change, reason):
    with pytest.raises(ReportUnusable) as raised:
        _parse(_changed(answer, change))

    assert str(raised.value) == reason


def test_text_that_is_not_json_is_refused():
    for payload in ("<html>busy</html>", b"\xff\xfe", "[]"):
        with pytest.raises(ReportUnusable):
            _parse(payload)


def test_a_few_rows_are_not_taken_for_a_whole_report(answer):
    with pytest.raises(ReportUnusable) as raised:
        parse_warrant_report(answer, DAY, KIND_CALL)

    assert str(raised.value) == "too few rows for a whole report"


def test_a_printed_zero_is_no_price(answer):
    for cell in (6, 7, 8, 9):
        _table(answer)["data"][0][cell] = "0.00"

    first = _parse(answer).rows[0]
    assert (first.open, first.high, first.low, first.close) == (None, None, None, None)


@pytest.mark.parametrize(
    "cell, value, reason",
    [
        (7, "--", "a close without a low and a high"),          # the high is missing
        (8, "--", "a close without a low and a high"),          # the low is missing
        (8, "0.00", "a close without a low and a high"),        # a printed zero is no low
        (9, "--", "a price without a close"),
        (9, "0.00", "a price without a close"),
        (9, "1.60", "a close outside its low and high"),        # above the high of 1.56
        (9, "1.40", "a close outside its low and high"),        # below the low of 1.44
        (6, "1.40", "an open outside its low and high"),
    ],
)
def test_a_row_with_a_close_carries_its_whole_range_or_the_report_is_refused(answer, cell, value, reason):
    """The fill sets a ledger trade against the low and high of its day. A row with a close and half a range
    would leave the trade nothing exact to be set against, so such a report is not read at all."""
    _table(answer)["data"][0][cell] = value

    with pytest.raises(ReportUnusable) as raised:
        _parse(answer)

    assert str(raised.value) == reason


def test_a_close_on_an_end_of_its_range_is_read(answer):
    _table(answer)["data"][0][9] = "1.56"      # the high
    assert _parse(answer).rows[0].close == Decimal("1.56")
    _table(answer)["data"][0][9] = "1.44"      # the low
    assert _parse(answer).rows[0].close == Decimal("1.44")


def test_the_reason_never_carries_a_value_of_the_answer(answer):
    _table(answer)["data"][0][9] = "secret-cell"

    with pytest.raises(ReportUnusable) as raised:
        _parse(answer)

    assert "secret" not in str(raised.value)


def test_an_unknown_category_is_a_programming_error(answer):
    with pytest.raises(ValueError):
        parse_warrant_report(answer, DAY, "bull")


class _Response:
    def __init__(self, content: bytes, status: int = 200):
        self.content = content
        self.status = status

    def raise_for_status(self):
        if self.status >= 400:
            raise twse_warrant_report.requests.HTTPError(f"{self.status}")


def test_the_fetch_asks_for_one_day_and_one_category_and_verifies_tls(answer, monkeypatch):
    calls = []
    answer.update(type="0999P")
    _table(answer).update(title="114年08月28日 每日收盤行情(認售權證(不含熊證))")

    def get(url, **kwargs):
        calls.append((url, kwargs))
        return _Response(json.dumps(answer, ensure_ascii=False).encode("utf-8"))

    monkeypatch.delenv("TWSE_TLS_MODE", raising=False)
    monkeypatch.delenv("TWSE_SSL_VERIFY", raising=False)
    monkeypatch.setattr(twse_warrant_report, "bootstrap_truststore", lambda: None)
    monkeypatch.setattr(twse_warrant_report.requests, "get", get)
    monkeypatch.setattr(twse_warrant_report, "MIN_ROWS", 1)

    report = fetch_warrant_report(DAY, KIND_PUT)

    assert (report.kind, len(report.rows)) == (KIND_PUT, 4)
    [(url, kwargs)] = calls
    assert url == twse_warrant_report.MI_INDEX_URL
    assert kwargs["params"] == {"response": "json", "date": "20250828", "type": "0999P"}
    assert kwargs["verify"] is True and kwargs["timeout"] == twse_warrant_report.TIMEOUT_SEC


def test_the_fetch_raises_on_an_http_error(monkeypatch):
    monkeypatch.setattr(twse_warrant_report, "bootstrap_truststore", lambda: None)
    monkeypatch.setattr(twse_warrant_report.requests, "get", lambda url, **kwargs: _Response(b"", 503))

    with pytest.raises(twse_warrant_report.requests.HTTPError):
        fetch_warrant_report(DAY, KIND_CALL)
