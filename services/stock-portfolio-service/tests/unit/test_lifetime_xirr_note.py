"""The remark beside the lifetime XIRR comes from one setting and is passed through as plain text. The sentences
here are invented; the real one is written on the host and never enters the repository."""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest

from app.services import portfolio_service, portfolio_snapshot_service
from app.services.portfolio_service import (
    LIFETIME_XIRR_NOTE_ENV,
    LIFETIME_XIRR_NOTE_MAX_CHARS,
    lifetime_xirr_note,
)

from .test_windowed_xirr import FrozenDate, _buy

NOTE = "示範註記：某券商的期初部位以成本入帳，全期報酬率略為高估。"


def _quote() -> dict[str, dict[str, Decimal | str]]:
    return {
        "0000T1": {
            "symbol": "0000T1",
            "name": "0000T1",
            "current_price": Decimal("12"),
            "yesterday_close": Decimal("11"),
            "time": "13:30:00",
        }
    }


def test_unset_gives_no_note(monkeypatch):
    monkeypatch.delenv(LIFETIME_XIRR_NOTE_ENV, raising=False)
    assert lifetime_xirr_note() is None


@pytest.mark.parametrize("value", ["", "   ", "\t", " \n \r\n "])
def test_empty_or_only_white_space_gives_no_note(monkeypatch, value):
    monkeypatch.setenv(LIFETIME_XIRR_NOTE_ENV, value)
    assert lifetime_xirr_note() is None


def test_a_set_note_is_trimmed_and_given_as_written(monkeypatch):
    monkeypatch.setenv(LIFETIME_XIRR_NOTE_ENV, f"  {NOTE}  ")
    assert lifetime_xirr_note() == NOTE


def test_line_breaks_and_runs_of_white_space_become_one_space(monkeypatch):
    monkeypatch.setenv(LIFETIME_XIRR_NOTE_ENV, "first line\n\n second   line\t end ")
    assert lifetime_xirr_note() == "first line second line end"


def test_markup_is_not_touched_here(monkeypatch):
    # The page prints the note as text; the service neither strips nor escapes anything.
    monkeypatch.setenv(LIFETIME_XIRR_NOTE_ENV, "<b>note</b> & more")
    assert lifetime_xirr_note() == "<b>note</b> & more"


def test_a_note_of_exactly_the_limit_is_kept_whole(monkeypatch):
    text = "字" * LIFETIME_XIRR_NOTE_MAX_CHARS
    monkeypatch.setenv(LIFETIME_XIRR_NOTE_ENV, text)
    assert lifetime_xirr_note() == text


def test_a_longer_note_is_cut_to_the_limit_and_ends_with_an_ellipsis(monkeypatch):
    monkeypatch.setenv(LIFETIME_XIRR_NOTE_ENV, "字" * (LIFETIME_XIRR_NOTE_MAX_CHARS + 1))
    note = lifetime_xirr_note()
    assert note is not None
    assert len(note) == LIFETIME_XIRR_NOTE_MAX_CHARS
    assert note == "字" * (LIFETIME_XIRR_NOTE_MAX_CHARS - 1) + "…"


def test_a_cut_does_not_leave_a_space_before_the_ellipsis(monkeypatch):
    # The 199th character is a space: it goes, the ellipsis follows the word.
    text = "a" * (LIFETIME_XIRR_NOTE_MAX_CHARS - 2) + " " + "b" * 10
    monkeypatch.setenv(LIFETIME_XIRR_NOTE_ENV, text)
    assert lifetime_xirr_note() == "a" * (LIFETIME_XIRR_NOTE_MAX_CHARS - 2) + "…"


@patch("app.services.portfolio_service.get_stock_quotes")
def test_the_summary_carries_the_note(mock_get_quotes, db_session, monkeypatch):
    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", FrozenDate.today)
    monkeypatch.setenv(LIFETIME_XIRR_NOTE_ENV, NOTE)
    mock_get_quotes.return_value = _quote()
    db_session.add(_buy("0000T1", date(2025, 1, 10), qty=100))
    db_session.commit()

    summary = portfolio_service.get_portfolio_summary(db_session)

    assert summary.portfolio_xirr_note == NOTE
    assert summary.model_dump(mode="json")["portfolio_xirr_note"] == NOTE


@patch("app.services.portfolio_service.get_stock_quotes")
def test_the_summary_has_no_note_when_the_setting_is_unset(mock_get_quotes, db_session, monkeypatch):
    monkeypatch.setattr(portfolio_snapshot_service, "_today_tw", FrozenDate.today)
    monkeypatch.delenv(LIFETIME_XIRR_NOTE_ENV, raising=False)
    mock_get_quotes.return_value = _quote()
    db_session.add(_buy("0000T1", date(2025, 1, 10), qty=100))
    db_session.commit()

    summary = portfolio_service.get_portfolio_summary(db_session)

    assert summary.portfolio_xirr_note is None
    assert summary.model_dump(mode="json")["portfolio_xirr_note"] is None


def test_the_route_answers_with_the_note(client, monkeypatch):
    monkeypatch.setenv(LIFETIME_XIRR_NOTE_ENV, NOTE)
    body = client.get("/api/portfolio/summary").json()
    assert body["portfolio_xirr_note"] == NOTE
