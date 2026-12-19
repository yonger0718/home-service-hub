from dataclasses import replace
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from notify import debits
from notify.finance import Anomaly, BudgetFlag, FinanceReport, build_finance
from notify.digest import AccountCases, CalendarWarning, CaseLine, Gaps, MissingStatement, WeeklyReport
from notify.render import (fmt_amount, render_daily, render_failure, render_weekly, split_blocks, weekday_zh)

GOLDEN = Path(__file__).parent / "golden"
SAMPLE_DAY = date(2026, 11, 5)  # the spec §5.7 sample day (Thursday)
TZ8 = timezone(timedelta(hours=8))


def golden(name: str) -> str:
    return (GOLDEN / name).read_text(encoding="utf-8").rstrip("\n")


def sample_report(fx):
    """The §5.7 world: the default cards plus 外幣戶 B / 海外卡 and a 聯名卡 skip, on Thu 11-05."""
    snap = fx.snapshot(
        today=SAMPLE_DAY,
        statements_for={
            "旅遊卡": [fx.statement_default("旅遊卡", open_case_count=2), fx.statement(
                id=145, account_id=100, total="0", period_end=date(2026, 9, 15), due_date=date(2026, 10, 5))],
            "海外卡": [fx.statement(id=165, account_id=120, total="150", period_end=date(2026, 10, 15),
                                  due_date=date(2026, 11, 6), currency="USD"),
                     fx.statement(id=166, account_id=120, total="0", period_end=date(2026, 9, 15),
                                  due_date=date(2026, 10, 6), currency="USD")]},
        extra_cards=[
            fx.account(id=119, name="外幣戶 B", currency="USD", balance="1200", is_credit=False, closing_day=None,
                       due_rule=None, due_value=None),
            fx.account(id=120, name="海外卡", currency="USD", closing_day=15, due_value=6, auto_pay_account_id=119),
            fx.account(id=110, name="聯名卡", closing_day=None, due_rule=None, due_value=None)],
        audit=[fx.audit_event(id=9, reason="no_link", created_at="2026-11-05T07:00:00+08:00", card_account_id=110,
                              amount="3840")])
    return debits.build_daily(snap, fx.cfg())


def test_daily_matches_spec_sample(fx):
    msgs = render_daily(sample_report(fx), fx.cfg())
    assert msgs == [golden("daily.txt")]


def test_daily_overdue_variants(fx):
    d = date(2026, 11, 12)
    auto = fx.item(155, debit_day=date(2026, 11, 6), unpaid_reason="over_cap", overdue_days=0, in_window=False,
                   paid=Decimal("20000"), open_cases=1)
    note = fx.item(156, card_id=97, card_name="加油卡", amount=Decimal("8.5"), debit_day=date(2026, 11, 12),
                   due=date(2026, 11, 10), note="幣別不同，請自行確認")
    manual = fx.item(157, card_id=93, card_name="黑啤卡", amount=Decimal("4378"), cls="manual", source_id=None,
                     due=date(2026, 11, 2), debit_day=date(2026, 11, 2), overdue_days=10, in_window=False)
    nodue = fx.item(159, card_id=94, card_name="新卡", amount=Decimal("700"), cls="manual", source_id=None,
                    due=None, debit_day=None, in_window=False, note="到期日未辨識")
    rule = fx.item(None, card_id=98, card_name="超市卡", amount=None, cls="manual", source_id=None, from_rule=True,
                   due=date(2026, 11, 2), debit_day=date(2026, 11, 2), overdue_days=10, in_window=False,
                   note="帳單未到")
    rep = fx.report([auto, note, manual, nodue, rule], today=d)
    assert render_daily(rep, fx.cfg()) == [golden("daily_overdue.txt")]


def test_cleared_line_alongside_block(fx):
    rep = sample_report(fx)
    from dataclasses import replace
    rep = replace(rep, cleared=[rep.blocks[0]])
    out = render_daily(rep, fx.cfg())[0]
    assert "餘額 52,300 → 扣款後 −3,900 ⚠ 缺 3,900" in out and "✅ 薪轉戶 A 已補足" in out


def test_weekly_matches_golden(fx):
    cfg = fx.cfg()
    rep = WeeklyReport(
        today=date(2026, 11, 7),
        open_cases=[AccountCases(76, "旅遊卡", 12, 9, [
            CaseLine(date(2026, 11, 2), Decimal("1280"), "全聯", "只有銀行有", 155),
            CaseLine(None, None, "轉帳", "疑似轉帳", 155)], 10)],
        missing=[MissingStatement(93, "黑啤卡", date(2026, 10, 15), date(2026, 11, 15), 12)],
        skips=[fx.skip(7, card_id=100)],
        gaps=Gaps(["聯名卡"], ["海外卡"], [("旅遊卡", 155)]),
        last_daily_run=None)
    assert render_weekly(rep, cfg) == [golden("weekly.txt")]


def _empty(last):
    return WeeklyReport(today=date(2026, 11, 21), open_cases=[], missing=[], skips=[], gaps=Gaps([], [], []),
                        last_daily_run=last)


def test_weekly_empty_line(fx):
    out = render_weekly(_empty(datetime(2026, 11, 20, 7, 0, tzinfo=TZ8)), fx.cfg())
    assert out == [golden("weekly_empty.txt")]


def test_weekly_empty_without_daily_run(fx):
    (out,) = render_weekly(_empty(None), fx.cfg())
    assert out.endswith("最近一次每日檢查 尚無")


def test_helpers():
    assert fmt_amount(Decimal("48200")) == "48,200" and fmt_amount(Decimal("12.5")) == "12.50"
    assert fmt_amount(Decimal("-3900")) == "−3,900"
    assert weekday_zh(date(2026, 11, 5)) == "（四）" and weekday_zh(date(2026, 11, 8)) == "（日）"
    assert render_failure("API 無法連線") == "❌ 帳務通知失敗：API 無法連線"


def test_split_on_block_boundary():
    blocks = ["a" * 1500, "b" * 1500, "c" * 10]
    out = split_blocks(blocks, limit=2000)
    assert out == ["a" * 1500, "b" * 1500 + "\n\n" + "c" * 10] and all(len(m) <= 2000 for m in out)


def test_oversized_block_is_split_on_lines():
    block = "\n".join(["x" * 100] * 30)   # 3029 chars, no block boundary
    out = split_blocks([block], limit=2000)
    assert len(out) == 2 and all(len(m) <= 2000 for m in out) and "\n".join(out) == block


def test_single_line_over_limit_is_hard_split():
    # a terms finding line can carry a 2048-char URL (final fix A6): no message may exceed the limit
    block = "head\n" + "y" * 4500 + "\ntail"
    out = split_blocks([block], limit=2000)
    assert all(0 < len(m) <= 2000 for m in out)
    assert "".join(m.replace("\n", "") for m in out) == block.replace("\n", "")
    assert out[0] == "head" and out[-1].endswith("\ntail")
    exact = split_blocks(["z" * 4000], limit=2000)
    assert exact == ["z" * 2000, "z" * 2000]


def _cathay_weekly(lines, **kw):
    from dataclasses import replace
    from notify.cathay import CathayLine
    base = _empty(datetime(2026, 11, 20, 7, 0, tzinfo=TZ8))
    return replace(base, cathay=[CathayLine(k, t) for k, t in lines], **kw)


def test_weekly_block_order(fx):
    rep = _cathay_weekly([("cathay:2026-10-27:held", "10/27 對不上 CSV")],
                         skips=[fx.skip(7, card_id=100)], gaps=Gaps(["聯名卡"], [], []))
    (out,) = render_weekly(rep, fx.cfg())
    skip, cathay, gaps = (out.index(s) for s in ("**自動扣繳本週跳過**", "**國泰對帳單待處理**\n• 10/27 對不上 CSV", "**設定缺漏**"))
    assert skip < cathay < gaps and "本週沒有待處理" not in out


def test_weekly_unreadable_only(fx):
    (out,) = render_weekly(_cathay_weekly([("cathay:unreadable", "國泰對帳單狀態讀不到")]), fx.cfg())
    assert out.endswith("**國泰對帳單待處理**\n• 國泰對帳單狀態讀不到") and "本週沒有待處理" not in out


def test_daily_cathay_block_after_skips(fx):
    from dataclasses import replace
    from notify.cathay import CathayLine
    rep = replace(sample_report(fx), skips=[fx.skip(7, card_id=100)], cathay=[CathayLine("k", "10/28 對不上 CSV")])
    out = render_daily(rep, fx.cfg())[-1]
    assert out.index("⏭ 自動扣繳跳過") < out.index("**國泰對帳單**\n• 10/28 對不上 CSV")


def test_daily_cathay_only_counts_as_a_block(fx):
    from notify.cathay import CathayLine
    rep = debits.DailyReport(today=date(2026, 11, 3), blocks=[], manual=[], skips=[],
                             cathay=[CathayLine("k", "10/28 對不上 CSV")])
    (out,) = render_daily(rep, fx.cfg())
    assert out.endswith("**國泰對帳單**\n• 10/28 對不上 CSV")


def test_valuation_source_without_a_value_renders_市值暫不可得(fx):
    from dataclasses import replace
    rep = sample_report(fx)
    blank = replace(rep.blocks[0], balance=None, projected=None, shortfall=None)
    out = render_daily(replace(rep, blocks=[blank] + rep.blocks[1:]), fx.cfg())[0]
    head = next(line for line in out.split("\n") if line.startswith("**薪轉戶 A**"))
    assert head == "**薪轉戶 A**  餘額 市值暫不可得" and "扣款後" not in head


# --- #286: _split_lines ---

def test_split_lines_cuts_an_exact_multiple_into_full_pieces():
    from notify.render import _split_lines
    assert _split_lines("x" * 20, 10) == ["x" * 10, "x" * 10]
    assert _split_lines("x" * 25 + "\n\ny", 10) == ["x" * 10, "x" * 10, "xxxxx\n\ny"]
    assert _split_lines("ab\n\n" + "x" * 12 + "\n\ncd", 10) == ["ab\n", "x" * 10, "xx\n\ncd"]


def test_split_lines_never_cuts_inside_a_link_token():
    from notify.render import _split_lines
    link = "<https://b.example/x>"
    assert _split_lines("a" * 20 + link + "ccccc", 30) == ["a" * 20, link + "ccccc"]
    assert _split_lines("a" * 9 + link + " " + link, 30) == ["a" * 9 + link, " " + link]  # a cut between tokens stays
    pieces = _split_lines("、".join(f"卡{i} {link}" for i in range(6)), 40)
    assert all(len(p) <= 40 for p in pieces) and all(p.count("<") == p.count(">") for p in pieces)
    assert "".join(pieces) == "、".join(f"卡{i} {link}" for i in range(6))


def test_split_lines_cuts_a_token_longer_than_a_message_hard():
    from notify.render import _split_lines
    long = "<" + "u" * 50 + ">"
    assert _split_lines(long, 30) == [long[:30], long[30:]]
    # a token that does not fit starts its own piece, so its hard cut falls a whole message in, never near its start
    assert _split_lines("a" + long, 30) == ["a", long[:30], long[30:]]
    assert _split_lines("a" * 25 + "<no closing bracket here", 30) == ["a" * 25, "<no closing bracket here"]


def test_split_lines_never_cuts_a_long_link_inside_its_host():
    from notify.render import LIMIT, _split_lines
    url = "<https://evil.co.example-bank.com/" + "a" * 1990 + ">"
    for pad in (1, 500, 1975, 1985, 1999):
        pieces = _split_lines("9" * pad + " — " + url, LIMIT)
        assert all(0 < len(p) <= LIMIT for p in pieces) and "".join(pieces) == "9" * pad + " — " + url
        (first,) = [p for p in pieces if "<https://" in p]
        assert first.startswith("<https://evil.co.example-bank.com/a"), pad


# --- finance block -------------------------------------------------------------------------------------------


def _finance(**overrides):
    base = dict(
        week=(date(2026, 12, 5), date(2026, 12, 11)), month=(date(2026, 12, 1), date(2026, 12, 11)),
        week_expense=Decimal("8200"), week_average=Decimal("7100"), week_income=Decimal("0"),
        anomalies=[Anomaly("娛樂", Decimal("3100"), Decimal("900"))],
        month_expense=Decimal("21400"), month_income=Decimal("60000"), month_net=Decimal("38600"),
        budget_flags=[BudgetFlag("餐飲", 0.62, False)], budgets_on_pace=3, time_progress=0.39,
        debit_count=2, auto_debit_count=2, debit_total=Decimal("12300"), debit_foreign=[],
        scheduled_count=1, scheduled_total=Decimal("15000"), shortfalls=[],
        net_worth=Decimal("1234000"), net_worth_change=Decimal("9800"), net_worth_missing=0, open_cases=4,
        missing_rates=[])
    base.update(overrides)
    return FinanceReport(**base)


def _weekly_with_todo():
    return WeeklyReport(
        today=date(2026, 11, 7),
        open_cases=[AccountCases(76, "旅遊卡", 12, 9, [
            CaseLine(date(2026, 11, 2), Decimal("1280"), "全聯", "只有銀行有", 155),
            CaseLine(None, None, "轉帳", "疑似轉帳", 155)], 10)],
        missing=[MissingStatement(93, "黑啤卡", date(2026, 10, 15), date(2026, 11, 15), 12)],
        skips=[], gaps=Gaps([], [], []), last_daily_run=None)


def _finance_day(**overrides):
    return replace(_empty(datetime(2026, 12, 11, 7, 0, tzinfo=TZ8)), today=date(2026, 12, 12),
                   finance=_finance(**overrides))


def test_weekly_finance_matches_golden(fx):
    assert render_weekly(_finance_day(), fx.cfg()) == [golden("weekly_finance.txt")]


def test_finance_block_precedes_the_todo_blocks(fx):
    base = _weekly_with_todo()
    (plain,) = render_weekly(base, fx.cfg())
    (out,) = render_weekly(replace(base, finance=_finance()), fx.cfg())
    assert out.index("**本週**") < out.index("**對不上的交易**")
    assert out[out.index("**對不上的交易**"):] == plain[plain.index("**對不上的交易**"):]
    assert out.splitlines()[0] == plain.splitlines()[0]


def test_finance_error_prints_the_notice_and_keeps_the_todo(fx):
    base = _weekly_with_todo()
    (plain,) = render_weekly(base, fx.cfg())
    (out,) = render_weekly(replace(base, finance_error=True), fx.cfg())
    assert out.splitlines()[2] == "財務摘要這次無法產生"
    assert out[out.index("**對不上的交易**"):] == plain[plain.index("**對不上的交易**"):]


def test_finance_error_on_a_clean_week_keeps_the_clean_line_after_the_notice(fx):
    rep = replace(_empty(datetime(2026, 11, 20, 7, 0, tzinfo=TZ8)), finance_error=True)
    (out,) = render_weekly(rep, fx.cfg())
    assert out.splitlines()[2] == "財務摘要這次無法產生" and "✅ 本週沒有待處理" in out


def test_finance_wins_over_the_error_flag(fx):
    (out,) = render_weekly(replace(_finance_day(), finance_error=True), fx.cfg())
    assert "**本週**" in out and "無法產生" not in out


@pytest.mark.parametrize("overrides,expected", [
    (dict(week_average=Decimal("0")), "支出 8,200 · 近 4 週平均 0 · 收入 0"),
    (dict(week_expense=Decimal("6035")), "近 4 週平均 7,100（↓15%）"),
    (dict(week_expense=Decimal("7120")), "近 4 週平均 7,100（持平）"),
    (dict(anomalies=[Anomaly("娛樂", Decimal("3100"), Decimal("900")), Anomaly("3C", Decimal("2400"), Decimal("0"))]),
     "異常：娛樂 3,100（平常約 900）、3C 2,400（平常沒有）"),
    (dict(week_average=Decimal("7162.5")), "近 4 週平均 7,163（↑14%）"),
    (dict(anomalies=[Anomaly("娛樂", Decimal("3100"), Decimal("912.5"))]), "異常：娛樂 3,100（平常約 913）"),
    (dict(anomalies=[Anomaly("娛樂", Decimal("3100"), Decimal("0"))]), "異常：娛樂 3,100（平常沒有）"),
    (dict(week_expense=Decimal("8200.43"), week_income=Decimal("1234.50")), "支出 8,200 · "),
    (dict(week_expense=Decimal("8200.43"), week_income=Decimal("1234.50")), "收入 1,235"),
    (dict(anomalies=[Anomaly("交通", Decimal("4100.12"), Decimal("1300.4"))]), "4,100（平常約 1,300）"),
    (dict(month_expense=Decimal("21400.43"), month_income=Decimal("9000"), month_net=Decimal("-12400.43")),
     "支出 21,400 · 收入 9,000 · 結餘 −12,400"),
    (dict(month_net=Decimal("0.4")), "結餘 +0"),
    (dict(debit_total=Decimal("12300.5")), "卡費 12,301（2 筆）"),
    (dict(scheduled_total=Decimal("15000.49")), "排程 1 筆 15,000"),
    (dict(shortfalls=[("薪轉戶 A", Decimal("3900.5"))]), "不足 3,901"),
    (dict(net_worth=Decimal("1233999.99"), net_worth_change=Decimal("-0.4")),
     "**淨值** 1,234,000（較上次週報 +0）"),
    (dict(month_net=Decimal("-1200")), "結餘 −1,200"),
    (dict(budget_flags=[BudgetFlag("餐飲", 1.04, True), BudgetFlag("娛樂", 0.6, False)], budgets_on_pace=0),
     "預算：餐飲 104% 超支 · 娛樂 60%（月進度 39%）⚠\n"),
    (dict(budget_flags=[BudgetFlag("餐飲", 0.62, False), BudgetFlag("娛樂", 0.55, False)], budgets_on_pace=2),
     "預算：餐飲 62%（月進度 39%）⚠ · 娛樂 55% ⚠ · 其餘 2 項在進度內"),
    (dict(budget_flags=[], budgets_on_pace=4), "預算：4 項皆在進度內"),
    (dict(debit_count=0, auto_debit_count=0, debit_total=Decimal("0"), scheduled_count=0,
          scheduled_total=Decimal("0")), "**未來 7 天**\n沒有扣款\n"),
    (dict(debit_foreign=[("USD", Decimal("120.00"))]), "卡費 12,300（2 筆）· 另 USD 120.00 · 排程"),
    (dict(scheduled_count=2, scheduled_total=Decimal("0")), "· 排程 2 筆 · 扣款帳戶"),
    (dict(debit_count=0, auto_debit_count=0, debit_total=Decimal("0")), "**未來 7 天**\n排程 1 筆 15,000\n"),
    (dict(month=(date(2026, 11, 1), date(2026, 11, 30))), "**本月至今**（至 11/30，不含排除專案）"),
    (dict(budget_flags=[BudgetFlag("餐飲", 0.625, False)]), "餐飲 63%（月進度 39%）"),
    (dict(shortfalls=[("薪轉戶 A", Decimal("3900")), ("證券戶", None)]), "⚠ 薪轉戶 A 不足 3,900 · 證券戶 餘額未知"),
    (dict(net_worth_change=None), "**淨值** 1,234,000\n"),
    (dict(net_worth_change=Decimal("-500")), "（較上次週報 −500）"),
    (dict(open_cases=0, missing_rates=["JPY", "USD"], net_worth_missing=1), "ⓘ 缺匯率 JPY、USD · 淨值不含 1 個帳戶"),
])
def test_finance_line_variants(fx, overrides, expected):
    (out,) = render_weekly(_finance_day(**overrides), fx.cfg())
    assert expected in out


def test_hand_paid_bills_only_print_no_balance_sentence(fx):
    (out,) = render_weekly(_finance_day(auto_debit_count=0, shortfalls=[]), fx.cfg())
    assert "卡費 12,300（2 筆）" in out
    assert not any(word in out for word in ("扣款帳戶", "餘額足夠", "不足", "餘額未知"))


def test_no_anomaly_no_budget_no_trust_lines_are_left_out(fx):
    (out,) = render_weekly(_finance_day(anomalies=[], time_progress=None, open_cases=0), fx.cfg())
    assert "異常" not in out and "預算" not in out and "ⓘ" not in out


def test_server_shaped_amounts_print_as_whole_numbers(fx):
    week = fx.breakdown({"餐飲": "5100.0000", "娛樂": "3100.0000"}, expense="8200.0000", income="0.0000")
    baseline = fx.breakdown({"餐飲": "24800.0000", "娛樂": "3600.0000"}, expense="28400.0000")
    month = fx.breakdown(expense="21400.0000", income="60000.0000")
    snap = fx.snapshot()
    rep = build_finance(fx.finance_snapshot(week=week, baseline=baseline, month=month), snap, fx.cfg(),
                        last_net_worth=None, open_cases=0)
    (out,) = render_weekly(replace(_empty(datetime(2026, 11, 2, 7, 0, tzinfo=TZ8)), today=snap.today, finance=rep),
                           fx.cfg())
    lines = out.splitlines()
    assert "支出 8,200 · 近 4 週平均 7,100（↑15%）· 收入 0" in lines
    assert "異常：娛樂 3,100（平常約 900）" in lines
    assert "支出 21,400 · 收入 60,000 · 結餘 +38,600" in lines


def test_weekly_calendar_warning_upcoming(fx):
    rep = replace(_empty(datetime(2026, 11, 20, 7, 0, tzinfo=TZ8)),
                  calendar=CalendarWarning(last_known_day=date(2027, 12, 31), days_left=45))
    (out,) = render_weekly(rep, fx.cfg())
    expected = (
        "**假日表快到期**\n"
        "• 假日表只到 2027-12-31（剩 45 天），之後無法計算扣款日和交割日。請更新 business_days.py 的假日表。"
    )
    assert out.endswith(expected) and "本週沒有待處理" not in out


def test_weekly_calendar_warning_on_the_last_day(fx):
    """The table still covers its last day: the wording stays 快到期 with 0 days left."""
    rep = replace(_empty(datetime(2026, 11, 20, 7, 0, tzinfo=TZ8)),
                  calendar=CalendarWarning(last_known_day=date(2026, 11, 20), days_left=0))
    (out,) = render_weekly(rep, fx.cfg())
    assert out.endswith("**假日表快到期**\n• 假日表只到 2026-11-20（剩 0 天），之後無法計算扣款日和交割日。"
                        "請更新 business_days.py 的假日表。")


def test_weekly_calendar_warning_expired(fx):
    rep = replace(_empty(datetime(2026, 11, 20, 7, 0, tzinfo=TZ8)),
                  calendar=CalendarWarning(last_known_day=date(2026, 11, 18), days_left=-3))
    (out,) = render_weekly(rep, fx.cfg())
    expected = (
        "**假日表已到期**\n"
        "• 假日表只到 2026-11-18（已過 3 天），扣款日和交割日無法計算。請更新 business_days.py 的假日表。"
    )
    assert out.endswith(expected) and "本週沒有待處理" not in out


def test_weekly_calendar_block_between_futures_and_gaps(fx):
    from notify.sinopac_futures import FuturesLine
    rep = replace(_empty(datetime(2026, 11, 20, 7, 0, tzinfo=TZ8)),
                  futures=[FuturesLine("f", "11/20 收到內容不同的同日對帳單")],
                  calendar=CalendarWarning(last_known_day=date(2027, 12, 31), days_left=30),
                  gaps=Gaps(["聯名卡"], [], []))
    (out,) = render_weekly(rep, fx.cfg())
    futures, calendar, gaps = (out.index(s) for s in ("**永豐期貨對帳單待處理**", "**假日表快到期**", "**設定缺漏**"))
    assert futures < calendar < gaps and "本週沒有待處理" not in out
