from datetime import date
from decimal import Decimal

import pytest

from notify.finance import Anomaly, BudgetFlag, build_finance


def build(fx, *, fin=None, snap=None, cfg=None, last=None, cases=0):
    return build_finance(fin or fx.finance_snapshot(), snap or fx.snapshot(), cfg or fx.cfg(),
                         last_net_worth=last, open_cases=cases)


def spend(fx, week: dict, baseline: dict):
    return fx.finance_snapshot(week=fx.breakdown(week), baseline=fx.breakdown(baseline))


def test_week_totals_and_average(fx):
    rep = build(fx)
    assert rep.week == (date(2026, 10, 27), date(2026, 11, 2))
    assert (rep.week_expense, rep.week_average, rep.week_income) == (Decimal("8200"), Decimal("7100"), Decimal("0"))


def test_anomaly_needs_both_the_ratio_and_the_excess(fx):
    assert build(fx).anomalies == [Anomaly("娛樂", Decimal("3100"), Decimal("900"))]
    # 6 times the usual 100, excess 500 -> listed; excess 490 -> not
    assert build(fx, fin=spend(fx, {"咖啡": "600"}, {"咖啡": "400"})).anomalies == [
        Anomaly("咖啡", Decimal("600"), Decimal("100"))]
    assert build(fx, fin=spend(fx, {"咖啡": "590"}, {"咖啡": "400"})).anomalies == []
    # 1.33 times the usual
    assert build(fx, fin=spend(fx, {"房租": "20000"}, {"房租": "60000"})).anomalies == []


def test_anomaly_without_a_baseline(fx):
    assert build(fx, fin=spend(fx, {"3C": "2400"}, {})).anomalies == [Anomaly("3C", Decimal("2400"), Decimal("0"))]
    assert build(fx, fin=spend(fx, {"雜支": "499"}, {})).anomalies == []
    rep = build(fx, fin=spend(fx, {"雜支": "499"}, {}))
    assert rep.week_average == 0


def test_anomalies_are_capped_at_three_largest_excess_first(fx):
    week = {"甲": "1000", "乙": "2100", "丙": "1600", "丁": "800"}
    base = {k: "400" for k in week}  # usual 100 each: excesses 900, 2,000, 1,500, 700
    assert [a.label for a in build(fx, fin=spend(fx, week, base)).anomalies] == ["乙", "丙", "甲"]


def test_uncategorised_rows_match_by_a_null_key(fx):
    assert build(fx, fin=spend(fx, {"": "3000"}, {"": "11600"})).anomalies == []
    assert build(fx, fin=spend(fx, {"": "3000"}, {})).anomalies == [Anomaly("未分類", Decimal("3000"), Decimal("0"))]


def test_month_on_the_first_reports_the_month_that_ended(fx):
    rep = build(fx, snap=fx.snapshot(today=date(2026, 12, 1)))
    assert rep.week == (date(2026, 11, 24), date(2026, 11, 30))
    assert rep.month == (date(2026, 11, 1), date(2026, 11, 30))
    assert (rep.month_expense, rep.month_income, rep.month_net) == (Decimal("21400"), Decimal("60000"), Decimal("38600"))


def _budgets(fx, *budgets, progress=0.39):
    return fx.finance_snapshot(budgets=fx.budget_status(list(budgets), time_progress=progress))


def test_budget_flags(fx):
    rep = build(fx)
    assert rep.budget_flags == [BudgetFlag("餐飲", 0.62, False)] and rep.budgets_on_pace == 3
    assert rep.time_progress == 0.39
    assert build(fx, fin=_budgets(fx, fx.budget("a", 0.49))).budget_flags == []  # lead exactly 0.10
    assert build(fx, fin=_budgets(fx, fx.budget("a", 0.50))).budget_flags == [BudgetFlag("a", 0.50, False)]
    assert build(fx, fin=_budgets(fx, fx.budget("a", 0.2, over=True))).budget_flags == [BudgetFlag("a", 0.2, True)]
    assert build(fx, cfg=fx.cfg(weekly_budget_lead=0.30)).budget_flags == []


def test_budget_pace_is_compared_in_decimal(fx):
    # exact leads of 0.10 that float subtraction gets wrong in both directions
    for ratio, progress, flagged in ((0.80, 0.70, False), (0.60, 0.50, False), (0.49, 0.39, False),
                                     (0.81, 0.70, True)):
        fin = _budgets(fx, fx.budget("a", ratio), progress=progress)
        assert bool(build(fx, fin=fin).budget_flags) is flagged, (ratio, progress)


def test_no_budgets(fx):
    rep = build(fx, fin=_budgets(fx))
    assert (rep.budget_flags, rep.budgets_on_pace, rep.time_progress) == ([], 0, None)


def test_a_project_budget_is_flagged_only_when_over(fx):
    assert build(fx, fin=_budgets(fx, fx.budget("旅行", 0.80, scope="project"))).budget_flags == []
    rep = build(fx, fin=_budgets(fx, fx.budget("旅行", 0.80, over=True, scope="project")))
    assert rep.budget_flags == [BudgetFlag("旅行", 0.80, True)]
    assert build(fx, fin=_budgets(fx, fx.budget("總預算", 0.80, scope="total"))).budget_flags == [
        BudgetFlag("總預算", 0.80, False)]


def test_next_seven_days(fx):
    rep = build(fx)
    assert (rep.debit_count, rep.auto_debit_count, rep.debit_total, rep.debit_foreign) == (3, 2, Decimal("60578"), [])
    assert rep.month == (date(2026, 11, 1), date(2026, 11, 2))
    assert rep.shortfalls == [("薪轉戶 A", Decimal("3900"))]


def test_debit_total_takes_the_full_auto_bill_and_the_outstanding_manual_one(fx):
    snap = fx.snapshot(payments={
        100: [fx.entry(account_id=100, kind="transfer_in", amount="40000", entry_date=date(2026, 10, 20))],
        93: [fx.entry(account_id=93, kind="transfer_in", amount="1378", entry_date=date(2026, 10, 20))]})
    assert build(fx, snap=snap).debit_total == Decimal("59200")  # 48,200 + (4,378 − 1,378) + 8,000


def test_foreign_card_debit_is_not_added_to_the_total(fx):
    snap = fx.snapshot(
        extra_cards=[fx.account(id=120, name="海外卡", currency="USD", closing_day=15, due_rule="fixed_day", due_value=5)],
        statements_for={"海外卡": [fx.statement(account_id=120, currency="USD", total="120.00",
                                                 period_end=date(2026, 10, 15), due_date=date(2026, 11, 5))]})
    rep = build(fx, snap=snap)
    assert (rep.debit_count, rep.debit_total, rep.debit_foreign) == (4, Decimal("60578"), [("USD", Decimal("120.00"))])


def test_scheduled_instances(fx):
    d = date
    pending = [
        fx.instance(lines=[fx.line(76, "-15000")], due_date=d(2026, 11, 5)),
        fx.instance(lines=[fx.line(76, "-5000", "transfer_out", to_account_id=100)], due_date=d(2026, 11, 6)),
        fx.instance(lines=[fx.line(76, "-3000", "receivable")], due_date=d(2026, 11, 6)),
        fx.instance(lines=[fx.line(76, "-2000", "repayment"), fx.line(76, "-150", "interest")],
                    due_date=d(2026, 11, 7)),
        fx.instance(lines=[fx.line(76, "-900")], due_date=d(2026, 11, 10)),
        fx.instance(lines=[fx.line(76, "-20", currency="USD")], due_date=d(2026, 11, 4)),
    ]
    rep = build(fx, snap=fx.snapshot(pending=pending))
    assert (rep.scheduled_count, rep.scheduled_total) == (3, Decimal("17150"))


def test_net_worth(fx):
    snap = fx.snapshot(source_overrides={
        100: {"balance": "-10000", "balance_main": "-10000"},
        97: {"include_in_total": False, "balance_main": "999999"},
        93: {"balance_main": None}})
    rep = build(fx, snap=snap)
    assert (rep.net_worth, rep.net_worth_missing, rep.net_worth_change) == (Decimal("42300"), 1, None)
    assert build(fx, snap=snap, last=Decimal("40000")).net_worth_change == Decimal("2300")


def test_trust_inputs(fx):
    fin = fx.finance_snapshot(week=fx.breakdown({"餐飲": "5100"}, missing_rates=["USD"]),
                              month=fx.breakdown(expense="1", missing_rates=["JPY", "USD"]))
    rep = build(fx, fin=fin, cases=4)
    assert rep.open_cases == 4 and rep.missing_rates == ["JPY", "USD"]


@pytest.mark.parametrize("bad", ["NaN", "Infinity"])
def test_a_non_finite_total_is_a_value_error(fx, bad):
    fin = fx.finance_snapshot(week=fx.breakdown({"餐飲": "5100"}, expense=bad))
    with pytest.raises(ValueError):
        build(fx, fin=fin)


def test_missing_rates_are_text(fx):
    fin = fx.finance_snapshot(week=fx.breakdown({"餐飲": "5100"}, missing_rates=[840, "JPY"]))
    assert build(fx, fin=fin).missing_rates == ["840", "JPY"]


@pytest.mark.parametrize("bad", ["NaN", "Infinity"])
def test_a_non_finite_ratio_on_an_over_project_budget_is_a_value_error(fx, bad):
    project = {**fx.budget("旅行", 1.2, over=True, scope="project"), "ratio": bad}
    with pytest.raises(ValueError):
        build(fx, fin=_budgets(fx, project))


@pytest.mark.parametrize("bad", ["NaN", "Infinity"])
def test_a_non_finite_time_progress_is_a_value_error(fx, bad):
    with pytest.raises(ValueError):
        build(fx, fin=_budgets(fx, fx.budget("旅行", 0.2, scope="project"), progress=bad))


def test_a_refund_only_baseline_counts_as_no_baseline(fx):
    week = {"旅遊": "600", "甲": "2100", "乙": "1600", "丙": "1100"}
    base = {"旅遊": "-20000", "甲": "400", "乙": "400", "丙": "400"}  # excesses: 旅遊 600, others 2,000 / 1,500 / 1,000
    found = build(fx, fin=spend(fx, week, base)).anomalies
    assert [a.label for a in found] == ["甲", "乙", "丙"]
    assert build(fx, fin=spend(fx, {"旅遊": "600"}, {"旅遊": "-20000"})).anomalies == [
        Anomaly("旅遊", Decimal("600"), Decimal("0"))]


def test_anomaly_at_exactly_one_and_a_half_times(fx):
    # usual 2,000: the excess is far above the minimum either way, so only the ratio decides
    assert [a.label for a in build(fx, fin=spend(fx, {"房租": "3000"}, {"房租": "8000"})).anomalies] == ["房租"]
    assert build(fx, fin=spend(fx, {"房租": "2999"}, {"房租": "8000"})).anomalies == []
