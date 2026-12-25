"""Firstrade 匯入 notifier section (OpenSpec add-firstrade-import-batches, D11). Invented numbers only."""
import json
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from notify import debits
from notify.config import NotifyConfig
from notify.dedupe import apply_firstrade
from notify.firstrade import SUMMARY_PATH, FirstradeLine, firstrade_lines
from notify.render import render_daily, render_weekly
from notify.state import SentLine, State, load_state, save_state
from tests.notify.notify_fakes import make_client
from tests.notify.test_cli import (  # noqa: F401 (fixtures)
    cli_env, cli_env_quiet, firstrade_run, firstrade_summary, main,
)
from tests.notify.test_render import _cathay_weekly

TZ = timezone(timedelta(hours=8))
DAY = date(2026, 11, 20)
NOW = datetime(2026, 11, 20, 7, 0, tzinfo=TZ)
UNREADABLE = [FirstradeLine("unreadable", "Firstrade 匯入狀態讀不到")]
WAITING = {"waiting": 1, "rows_new": 3, "rows_held": 1}
REMINDER = {"days": 2, "first_day": "2026-11-09", "last_day": "2026-11-10"}


def cfg(base="http://portfolio", token_file=None):
    return NotifyConfig(api_base="http://api", token_file=Path("t"), hub_base_url="https://hub.example.invalid",
                        discord_target="discord:1", portfolio_base=base, portfolio_token_file=token_file)


def lines(summary, now=NOW):
    client, log = make_client({SUMMARY_PATH: summary})
    out = firstrade_lines(cfg(), now, lambda **kw: client)
    assert [r.url.path for r in log] == [SUMMARY_PATH]
    return out


def texts(**over):
    return [line.text for line in lines(firstrade_summary(DAY, **over))]


# --- the lines ---------------------------------------------------------------------------------------------------


def test_off_without_portfolio_base():
    assert firstrade_lines(cfg(None), NOW, lambda **kw: pytest.fail("no client")) is None


def test_nothing_to_say():
    assert texts() == []


def test_a_waiting_batch_names_batches_new_and_held_rows():
    assert texts(**WAITING) == ["1 批等待確認：新增 3 筆、保留 1 筆"]


def test_every_line():
    out = texts(waiting=2, rows_new=0, rows_flagged=4, rows_held=5, rows_error=6, coverage_gaps=1, mail_reminder=REMINDER,
                last_folder_run=firstrade_run(DAY, result="failed", error_kind="drive_listing", files_skipped=2))
    assert out == [
        "2 批等待確認：新增 0 筆、需要檢查 4 筆、保留 5 筆",
        "1 批與之前的匯入不連續，中間可能缺資料",
        "有 2 天的交易通知信還沒有對應的匯入檔（11/09–11/10）",
        "匯入資料夾有 2 個檔案無法使用，已略過",
        "匯入資料夾上次檢查失敗",
    ]


def test_a_reminder_of_one_day_names_it_once():
    assert texts(mail_reminder={"days": 1, "first_day": "2026-11-09", "last_day": "2026-11-09"}) == [
        "有 1 天的交易通知信還沒有對應的匯入檔（11/09）"]


@pytest.mark.parametrize("finished_at, expected", [
    ("2026-11-18T07:00:00+08:00", []),
    ("2026-11-17T22:59:59.5+00:00", ["匯入資料夾超過兩天沒有檢查"]),
])
def test_a_run_is_missing_after_more_than_two_days(finished_at, expected):
    assert texts(last_folder_run=firstrade_run(DAY, finished_at=finished_at)) == expected


def test_no_run_at_all():
    assert texts(last_folder_run=None) == ["匯入資料夾還沒有檢查過"]


def test_unknown_fields_are_ignored():
    assert texts(more={"a": 1}) == []


@pytest.mark.parametrize("over", [
    {"waiting": "1"}, {"waiting": True}, {"rows_new": -1, "waiting": 1}, {"coverage_gaps": None}, {"mail_reminder": []},
    {"mail_reminder": {**REMINDER, "first_day": "20261109"}}, {"mail_reminder": {"days": 1}},
    {"last_folder_run": firstrade_run(DAY, finished_at="2026-11-20T00:01:00")},
    {"last_folder_run": firstrade_run(DAY, result="<@1>")}, {"last_folder_run": firstrade_run(DAY, files_skipped="2")},
])
def test_a_wrong_shape_is_the_unreadable_line(over):
    assert lines(firstrade_summary(DAY, **over)) == UNREADABLE


@pytest.mark.parametrize("answer", [
    httpx.Response(500, json={}), httpx.Response(200, text="<html>"), {"waiting": 0},
])
def test_an_answer_that_cannot_be_used_is_the_unreadable_line(answer):
    assert lines(answer) == UNREADABLE


def test_token_header_and_unreadable_token_file(tmp_path):
    seen = {}

    def factory(**kw):
        seen.update(kw)
        return make_client({SUMMARY_PATH: firstrade_summary(DAY)})[0]

    token = tmp_path / "token"
    assert firstrade_lines(cfg(token_file=token), NOW, factory) == UNREADABLE and seen == {}
    token.write_text("viewer-test\n")
    assert firstrade_lines(cfg(token_file=token), NOW, factory) == []
    assert seen["headers"] == {"Authorization": "Bearer viewer-test"}


# --- what is sent again ------------------------------------------------------------------------------------------


def _days(*steps):
    """Feed (day offset, lines) one after the other, as sent; the texts let through each time."""
    state, out = State.empty(), []
    for offset, current in steps:
        passed, state = apply_firstrade(current, state, DAY + timedelta(days=offset))
        out.append([line.text for line in passed])
    return out


def test_an_unchanged_line_is_sent_once_and_a_changed_one_again():
    old, new = [FirstradeLine("mail", "a")], [FirstradeLine("mail", "b")]
    assert _days((0, old), (1, old), (30, old), (31, new), (32, new)) == [["a"], [], [], ["b"], []]


def test_the_waiting_line_is_repeated_every_third_day():
    line = [FirstradeLine("waiting", "w")]
    assert _days(*((n, line) for n in range(8))) == [["w"], [], [], ["w"], [], [], ["w"], []]


def test_a_line_that_went_away_is_news_when_it_comes_back():
    line = [FirstradeLine("run", "failed")]
    assert _days((0, line), (1, []), (2, line)) == [["failed"], [], ["failed"]]


def test_an_unreadable_summary_does_not_forget_what_was_sent():
    line = [FirstradeLine("mail", "a")]
    assert _days((0, line), (1, UNREADABLE), (2, UNREADABLE), (3, line), (4, UNREADABLE)) == [
        ["a"], [UNREADABLE[0].text], [], [], [UNREADABLE[0].text]]


def test_the_input_state_is_not_changed():
    state = State.empty()
    apply_firstrade([FirstradeLine("mail", "a")], state, DAY)
    assert state == State.empty()


def test_state_roundtrip_and_a_file_without_the_section(tmp_path, capsys):
    path = tmp_path / "state.json"
    save_state(path, replace(State.empty(), firstrade_sent={"mail": SentLine("a", DAY)}))
    assert load_state(path).firstrade_sent == {"mail": SentLine("a", DAY)}
    raw = json.loads(path.read_text())
    del raw["firstrade_sent"]
    path.write_text(json.dumps({**raw, "skips_seen": [7]}))
    assert load_state(path).firstrade_sent == {} and load_state(path).skips_seen == {7}
    assert capsys.readouterr().err == ""


# --- render ------------------------------------------------------------------------------------------------------


def test_the_block_stands_alone_in_the_daily_and_the_weekly_message(fx):
    daily = debits.DailyReport(today=DAY, blocks=[], manual=[], skips=[], firstrade=UNREADABLE)
    (out,) = render_daily(daily, fx.cfg())
    assert out.endswith(f"**Firstrade 匯入**\n• {UNREADABLE[0].text}")
    out = "\n\n".join(render_weekly(replace(_cathay_weekly([]), firstrade=UNREADABLE), fx.cfg()))
    assert f"**Firstrade 匯入待處理**\n• {UNREADABLE[0].text}" in out and "本週沒有待處理" not in out


# --- CLI ---------------------------------------------------------------------------------------------------------


def _send(env, day, command="daily"):
    before = len(env.sent)
    assert main([command, "--as-of", day.isoformat(), "--send", "--config", env.cfg]) == 0
    return "\n".join(text for _, text in env.sent[before:])


def test_daily_message_carries_the_block_and_quiet_days_send_nothing(cli_env_quiet):  # noqa: F811
    assert _send(cli_env_quiet, DAY) == ""
    cli_env_quiet.portfolio[SUMMARY_PATH] = firstrade_summary(DAY, **WAITING)
    assert "**Firstrade 匯入**\n• 1 批等待確認：新增 3 筆、保留 1 筆" in _send(cli_env_quiet, DAY)


def test_daily_sends_an_unchanged_state_once_and_the_waiting_line_every_third_day(cli_env_quiet):  # noqa: F811
    env = cli_env_quiet
    sent = []
    for n in range(4):
        day = DAY + timedelta(days=n)
        env.portfolio[SUMMARY_PATH] = firstrade_summary(day, **WAITING, mail_reminder=REMINDER)
        text = _send(env, day)
        assert _send(env, day) == ""  # a second run on the same day
        sent.append(("等待確認" in text, "交易通知信" in text))
    assert sent == [(True, True), (False, False), (False, False), (True, False)]


def test_a_dry_run_does_not_count_as_sent(cli_env_quiet, capsys):  # noqa: F811
    cli_env_quiet.portfolio[SUMMARY_PATH] = firstrade_summary(DAY, mail_reminder=REMINDER)
    assert main(["daily", "--as-of", DAY.isoformat(), "--config", cli_env_quiet.cfg]) == 0
    assert "交易通知信" in capsys.readouterr().out
    assert "交易通知信" in _send(cli_env_quiet, DAY + timedelta(days=1))


def test_an_unreadable_summary_does_not_break_the_daily_message(cli_env):  # noqa: F811
    cli_env.portfolio[SUMMARY_PATH] = httpx.ConnectError("down")
    text = _send(cli_env, date(2026, 11, 3))
    assert "旅遊卡" in text and "**Firstrade 匯入**\n• Firstrade 匯入狀態讀不到" in text


def test_the_weekly_digest_lists_the_open_state_and_leaves_the_daily_record_alone(cli_env_quiet):  # noqa: F811
    cli_env_quiet.portfolio[SUMMARY_PATH] = firstrade_summary(DAY, mail_reminder=REMINDER)
    _send(cli_env_quiet, DAY)
    before = load_state(cli_env_quiet.state_path).firstrade_sent
    cli_env_quiet.portfolio[SUMMARY_PATH] = firstrade_summary(DAY + timedelta(days=1), mail_reminder=REMINDER)
    assert "**Firstrade 匯入待處理**\n• 有 2 天的交易通知信" in _send(cli_env_quiet, DAY + timedelta(days=1), "weekly")
    assert load_state(cli_env_quiet.state_path).firstrade_sent == before
