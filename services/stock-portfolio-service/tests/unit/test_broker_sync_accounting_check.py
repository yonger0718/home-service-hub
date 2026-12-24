"""Unit tests for the read-only look at the accounting service. Every figure is invented."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.services.broker_sync import accounting_check
from app.services.broker_sync.accounting_check import Deposit, check_deposits

DEPOSIT = Deposit(staged_id=7, day=date(2025, 12, 4), amount=Decimal("1000.0000"), currency="USD")


@pytest.fixture
def environ(tmp_path):
    token = tmp_path / "token"
    token.write_text("invented-token\n")
    return {
        "BROKER_ACCOUNTING_URL": "http://accounting.invalid/base/",
        "BROKER_ACCOUNTING_TOKEN_FILE": str(token),
        "BROKER_ACCOUNTING_ACCOUNTS": "FIRSTRADE:9019, schwab:9021,broken,IB:x",
    }


def _answer(*entries):
    return lambda _base, _token, _params: [
        {"entry_date": day, "amount": amount, "currency": currency} for day, amount, currency in entries
    ]


def test_nothing_is_asked_without_a_deposit(environ):
    def never(*_args):
        raise AssertionError("no request expected")

    assert check_deposits("SCHWAB", [], environ=environ, fetch=never) == ()


@pytest.mark.parametrize(
    "missing, detail",
    [
        ("BROKER_ACCOUNTING_URL", "address or token file is not set"),
        ("BROKER_ACCOUNTING_TOKEN_FILE", "address or token file is not set"),
        ("BROKER_ACCOUNTING_ACCOUNTS", "no accounting account is named for SCHWAB"),
    ],
)
def test_off_unless_all_three_settings_are_present(environ, missing, detail):
    def never(*_args):
        raise AssertionError("no request expected")

    del environ[missing]

    [line] = check_deposits("SCHWAB", [DEPOSIT], environ=environ, fetch=never)

    assert line.outcome == "not_configured" and detail in line.detail


def test_a_broker_without_an_account_is_not_looked_up(environ):
    [line] = check_deposits("IB", [DEPOSIT], environ=environ, fetch=_answer())

    assert (line.outcome, line.account_id) == ("not_configured", None)


def test_a_transfer_of_the_same_amount_matches_and_the_nearest_day_is_shown(environ):
    fetch = _answer(("2025-12-01", "1000", "USD"), ("2025-12-05", "-1000.00", "USD"), ("2025-12-04", "5", "USD"))

    [line] = check_deposits("SCHWAB", [DEPOSIT], environ=environ, fetch=fetch)

    assert (line.staged_id, line.outcome, line.account_id, line.entry_date, line.difference, line.candidates) == (
        7, "matched", 9021, date(2025, 12, 5), None, 3,
    )


def test_another_amount_is_reported_with_the_difference_and_is_not_a_failure(environ):
    fetch = _answer(("2025-12-03", "985.50", "USD"), ("2025-12-08", "400", "USD"), ("2025-12-04", "31000", "TWD"))

    [line] = check_deposits("SCHWAB", [DEPOSIT], environ=environ, fetch=fetch)

    assert (line.outcome, line.entry_date, line.difference, line.candidates) == (
        "amount_differs", date(2025, 12, 3), Decimal("-14.50"), 2,
    )


def test_no_transfer_near_the_day(environ):
    [line] = check_deposits("SCHWAB", [DEPOSIT], environ=environ, fetch=_answer(("2025-12-04", "9", "TWD")))

    assert (line.outcome, line.candidates) == ("not_found", 0)


def test_the_request_is_a_read_of_transfers_into_the_account_around_the_day(environ):
    seen = []

    def fetch(base, token, params):
        seen.append((base, token, dict(params)))
        return []

    check_deposits("SCHWAB", [DEPOSIT], environ=environ, fetch=fetch)

    assert seen == [(
        "http://accounting.invalid/base/", "invented-token",
        {"account_id": 9021, "kind": "transfer_in", "date_from": "2025-11-29", "date_to": "2025-12-09", "limit": 100},
    )]


def test_a_failed_request_or_an_unreadable_answer_is_reported_and_never_raised(environ):
    def fails(*_args):
        raise ConnectionError("http://accounting.invalid/base/ refused, token invented-token")

    [line] = check_deposits("SCHWAB", [DEPOSIT], environ=environ, fetch=fails)
    assert (line.outcome, line.detail) == ("unavailable", "ConnectionError")  # the message is not passed on

    odd = lambda *_args: [{"entry_date": "soon", "amount": "x", "currency": "USD"}, {"currency": "USD"}]  # noqa: E731
    [line] = check_deposits("SCHWAB", [DEPOSIT], environ=environ, fetch=odd)
    assert line.outcome == "not_found"


def test_a_token_file_that_cannot_be_read_or_is_empty(environ, tmp_path):
    empty = tmp_path / "empty"
    empty.write_text("\n")
    not_text = tmp_path / "not-text"
    not_text.write_bytes(b"\xff\xfe\x00\x80")
    cases = (
        (str(tmp_path / "missing"), "token file: FileNotFoundError"),
        (str(empty), "token file is empty"),
        (str(not_text), "token file: UnicodeDecodeError"),
        (str(tmp_path), "token file: IsADirectoryError"),
    )
    for path, detail in cases:
        environ["BROKER_ACCOUNTING_TOKEN_FILE"] = path
        [line] = check_deposits("SCHWAB", [DEPOSIT], environ=environ, fetch=_answer())
        assert (line.outcome, line.detail) == ("unavailable", detail)


def test_the_http_reader_only_gets_and_sends_the_token_as_a_bearer(monkeypatch):
    calls = []

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"items": [{"id": 1}, "not-an-entry"], "total": 1}

    def get(url, **kwargs):
        calls.append((url, kwargs))
        return Response()

    monkeypatch.setattr(accounting_check.requests, "get", get)
    for verb in ("post", "put", "patch", "delete", "request"):
        monkeypatch.setattr(accounting_check.requests, verb, lambda *a, **k: pytest.fail("only GET is allowed"))

    items = accounting_check._http_fetch("http://accounting.invalid/base/", "invented-token", {"account_id": 9021})

    assert items == [{"id": 1}]
    assert calls == [(
        "http://accounting.invalid/base/entries",
        {"params": {"account_id": 9021}, "headers": {"Authorization": "Bearer invented-token"}, "timeout": 10},
    )]


def test_an_answer_that_is_not_a_list_of_entries_is_refused(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"detail": "no"}

    monkeypatch.setattr(accounting_check.requests, "get", lambda *a, **k: Response())

    with pytest.raises(ValueError):
        accounting_check._http_fetch("http://accounting.invalid", "invented-token", {})
