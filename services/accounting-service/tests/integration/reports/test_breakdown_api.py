"""GET /reports/breakdown: totals, rows per dimension, splits, compare, excluded projects, the 200-row fold."""

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.models import Account, LedgerEntry
from tests.helpers import make_entry

OCTOBER = {"date_from": "2026-10-01", "date_to": "2026-10-31"}
SEPTEMBER = {"date_from": "2026-09-01", "date_to": "2026-09-30"}


def _breakdown(client, **params) -> dict:
    response = client.get("/reports/breakdown", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _rows(body) -> dict:
    return {row["key"]: row for row in body["rows"]}


def test_totals_match_month_summary_exactly(client, ledger):
    summary = client.get("/entries/summary", params={"month": "2026-10"}).json()
    body = _breakdown(client, **OCTOBER, group_by="category")

    assert Decimal(summary["expense"]) == -Decimal(body["totals"]["expense"])
    assert Decimal(body["totals"]["expense"]) == Decimal("29175.4684")
    assert Decimal(body["totals"]["income"]) == Decimal("52000")
    assert Decimal(body["totals"]["net"]) == Decimal("52000") - Decimal("29175.4684")
    assert body["totals"]["count"] == 13
    # Each (root, currency) converts on its own, so Σ rows drifts from the currency-only total by rounding.
    row_sum = sum(Decimal(row["amount"]) for row in body["rows"])
    assert row_sum == Decimal("29175.4685")
    assert abs(row_sum - Decimal(body["totals"]["expense"])) < Decimal("0.001")
    assert summary["missing_rates"] == ["JPY"] and body["missing_rates"] == ["JPY"]
    assert (body["currency"], body["date_from"], body["date_to"]) == ("TWD", "2026-10-01", "2026-10-31")
    assert body["compare"] is None and body["overlapping"] is False
    rows = _rows(body)
    assert [row["key"] for row in body["rows"]] == [str(ledger.transport), str(ledger.food), str(ledger.shopping), None]
    assert (rows[str(ledger.food)]["label"], rows[str(ledger.food)]["color"]) == ("餐飲", "#ff8800")
    assert (rows[None]["label"], rows[None]["color"], Decimal(rows[None]["amount"])) == ("", None, Decimal("15"))
    assert rows[str(ledger.food)]["splits"] is None and Decimal(rows[str(ledger.food)]["median"]) == 450


def test_expense_rows_exclude_income_only_categories(client, ledger):
    expense = _breakdown(client, **OCTOBER, group_by="category")
    income = _breakdown(client, **OCTOBER, group_by="category", metric="income")

    assert str(ledger.salary) not in _rows(expense)
    assert Decimal(expense["totals"]["income"]) == Decimal("52000")
    assert [(row["key"], row["label"], Decimal(row["amount"]), row["count"]) for row in income["rows"]] == [
        (str(ledger.salary), "薪資", Decimal("52000"), 1),
    ]
    assert Decimal(income["rows"][0]["refund"]) == 0


def test_group_by_week_keys_are_mondays(client, ledger):
    body = _breakdown(client, date_from="2026-10-05", date_to="2026-10-18", group_by="week")

    assert [row["key"] for row in body["rows"]] == ["2026-10-05", "2026-10-12"]
    assert [row["label"] for row in body["rows"]] == ["2026-10-05", "2026-10-12"]
    # 120 + 95 + 600 in the first week, 1590 + 130 + 450 in the second
    assert [Decimal(row["amount"]) for row in body["rows"]] == [Decimal("815"), Decimal("2170")]


def test_refund_nets_its_category(client, ledger):
    body = _breakdown(client, **OCTOBER, group_by="category")
    shopping = _rows(body)[str(ledger.shopping)]

    assert Decimal(shopping["amount"]) == Decimal("1100.0000")
    assert Decimal(shopping["refund"]) == Decimal("490.0000")
    assert shopping["count"] == 2
    assert Decimal(body["totals"]["refund"]) == Decimal("490.0000")


def test_group_by_merchant_null_row(client, ledger):
    body = _breakdown(client, **OCTOBER, group_by="merchant")
    rows = _rows(body)

    assert (Decimal(rows[None]["amount"]), rows[None]["count"], rows[None]["label"]) == (Decimal("690"), 4, "")
    assert [key for key in rows if key is None] == [None]
    assert (rows["無印良品"]["label"], Decimal(rows["無印良品"]["amount"])) == ("無印良品", Decimal("1100"))


def test_split_by_subcategory_sums_to_row(client, ledger):
    body = _breakdown(client, date_from="2026-09-01", date_to="2026-10-31", group_by="month",
                      split_by="subcategory", category_id=ledger.food)

    assert [row["key"] for row in body["rows"]] == ["2026-09", "2026-10"]
    for row in body["rows"]:
        assert {split["label"] for split in row["splits"]} == {"晚餐", "午餐"}
        assert sum(Decimal(split["amount"]) for split in row["splits"]) == Decimal(row["amount"])
        assert sum(split["count"] for split in row["splits"]) == row["count"]
    october = {split["key"]: split for split in body["rows"][1]["splits"]}
    assert Decimal(october[str(ledger.dinner)]["amount"]) == Decimal("3910")
    assert Decimal(october[str(ledger.lunch)]["amount"]) == Decimal("345") + Decimal("1421.4057")
    assert [split["key"] for split in body["rows"][1]["splits"]] == [str(ledger.dinner), str(ledger.lunch)]


def test_compare_last_year(client, ledger):
    body = _breakdown(client, **OCTOBER, group_by="category", compare="last_year")

    assert (body["compare"]["date_from"], body["compare"]["date_to"]) == ("2025-10-01", "2025-10-31")
    totals = body["compare"]["totals"]
    assert Decimal(totals["expense"]) == Decimal("670")
    assert Decimal(totals["income"]) == Decimal("50000")
    assert Decimal(totals["net"]) == Decimal("49330")
    assert (totals["count"], Decimal(totals["refund"])) == (3, 0)
    rows = _rows(body)
    assert Decimal(rows[str(ledger.food)]["compare_amount"]) == Decimal("670")
    assert rows[str(ledger.transport)]["compare_amount"] is None
    assert rows[str(ledger.shopping)]["compare_amount"] is None
    assert rows[None]["compare_amount"] is None


def test_compare_previous_whole_month(client, ledger):
    body = _breakdown(client, **OCTOBER, group_by="category", compare="previous")

    assert (body["compare"]["date_from"], body["compare"]["date_to"]) == ("2026-09-01", "2026-09-30")
    # 380 + 110 + 100 − 300 + 3000
    assert Decimal(body["compare"]["totals"]["expense"]) == Decimal("3290")
    assert Decimal(_rows(body)[str(ledger.transport)]["compare_amount"]) == Decimal("-200")


def test_compare_previous_first_anchored_partial_range_uses_the_same_days(client, db_session, ledger):
    """polish-accounting-reports D2: 3/1–3/10 compares 2/1–2/10, not the 10 days before 3/1."""
    wallet = db_session.get(Account, ledger.wallet)
    make_entry(db_session, wallet, "-100", entry_date=date(2026, 2, 5))  # inside 2/1–2/10
    make_entry(db_session, wallet, "-999", entry_date=date(2026, 2, 25))  # inside the old day-count window 2/19–2/28
    make_entry(db_session, wallet, "-50", entry_date=date(2026, 3, 3))
    db_session.commit()

    body = _breakdown(client, date_from="2026-03-01", date_to="2026-03-10", group_by="category", compare="previous")

    assert (body["compare"]["date_from"], body["compare"]["date_to"]) == ("2026-02-01", "2026-02-10")
    assert Decimal(body["compare"]["totals"]["expense"]) == Decimal("100")
    assert body["compare"]["totals"]["count"] == 1
    assert Decimal(body["totals"]["expense"]) == Decimal("50")


def test_compare_months_pair_by_position(client, db_session, ledger):
    wallet = db_session.get(Account, ledger.wallet)
    make_entry(db_session, wallet, "-1000", entry_date=date(2026, 7, 10))
    make_entry(db_session, wallet, "-2000", entry_date=date(2026, 8, 10))
    db_session.commit()

    body = _breakdown(client, date_from="2026-09-01", date_to="2026-10-31", group_by="month", compare="previous")

    assert (body["compare"]["date_from"], body["compare"]["date_to"]) == ("2026-07-01", "2026-08-31")
    rows = _rows(body)
    assert Decimal(rows["2026-09"]["amount"]) == 3290
    assert Decimal(rows["2026-09"]["compare_amount"]) == 1000
    assert Decimal(rows["2026-10"]["compare_amount"]) == 2000


def test_compare_weeks_pair_by_position(client, ledger):
    # current weeks from Monday 09-28: 09-28, 10-05, 10-12, 10-19, 10-26; September's from 08-31: 08-31 (no spend),
    # 09-07 (380), 09-14 (110 + 100), 09-21 (the 300 refund), 09-28 (3000) — the 09-28 key appears in both windows
    rows = _rows(_breakdown(client, **OCTOBER, group_by="week", compare="previous"))

    assert rows["2026-09-28"]["compare_amount"] is None
    assert Decimal(rows["2026-10-05"]["compare_amount"]) == 380
    assert Decimal(rows["2026-10-12"]["compare_amount"]) == 210
    assert Decimal(rows["2026-10-19"]["compare_amount"]) == -300


def test_compare_last_year_days_pair_by_position(client, db_session, ledger):
    wallet = db_session.get(Account, ledger.wallet)
    make_entry(db_session, wallet, "-70", entry_date=date(2025, 10, 3))
    make_entry(db_session, wallet, "-40", entry_date=date(2025, 10, 6))
    db_session.commit()

    body = _breakdown(client, date_from="2026-10-03", date_to="2026-10-06", group_by="day", compare="last_year")

    rows = _rows(body)
    assert list(rows) == ["2026-10-03", "2026-10-04", "2026-10-06"]
    assert Decimal(rows["2026-10-03"]["compare_amount"]) == 70
    assert rows["2026-10-04"]["compare_amount"] is None
    assert Decimal(rows["2026-10-06"]["compare_amount"]) == 40


def test_compare_weekday_matches_by_key(client, ledger):
    # 2025-10: 晚餐 520 on Saturday 10-11, 午餐 150 on Monday 10-20, salary on Sunday 10-05
    rows = _rows(_breakdown(client, **OCTOBER, group_by="weekday", compare="last_year"))

    assert Decimal(rows["6"]["compare_amount"]) == 520
    assert rows["7"]["compare_amount"] is None


def test_merchant_of_a_split_group_keys_its_members(client, db_session, ledger):
    before = _rows(_breakdown(client, **OCTOBER, group_by="merchant"))[None]
    members = [{"account_id": ledger.wallet, "kind": "expense", "amount": amount, "category_id": ledger.dinner}
               for amount in ("300", "200")]
    created = client.post("/splits", json={"entry_date": "2026-10-25", "members": members, "name": "聚餐",
                                           "merchant": "饗食天堂"})
    assert created.status_code == 201, created.text
    member_ids = created.json()["member_ids"]
    assert db_session.scalars(select(LedgerEntry.merchant).where(LedgerEntry.id.in_(member_ids))).all() == [None, None]

    rows = _rows(_breakdown(client, **OCTOBER, group_by="merchant"))
    filtered = _breakdown(client, **OCTOBER, group_by="merchant", merchant="饗食")

    feast = rows["饗食天堂"]
    assert (Decimal(feast["amount"]), feast["count"], feast["label"]) == (500, 2, "饗食天堂")
    assert (Decimal(feast["min"]), Decimal(feast["max"])) == (200, 300)
    assert (rows[None]["count"], rows[None]["amount"]) == (before["count"], before["amount"])
    assert [(row["key"], Decimal(row["amount"]), row["count"]) for row in filtered["rows"]] == [("饗食天堂", 500, 2)]


def test_invalid_split_422(client, ledger):
    same = client.get("/reports/breakdown", params={**OCTOBER, "group_by": "tag", "split_by": "tag"})
    reversed_dates = client.get("/reports/breakdown", params={
        "date_from": "2026-10-31", "date_to": "2026-10-01", "group_by": "category"})
    unknown = client.get("/reports/breakdown", params={**OCTOBER, "group_by": "colour"})

    assert (same.status_code, reversed_dates.status_code, unknown.status_code) == (422, 422, 422)


def test_excluded_project_left_out_unless_flagged(client, ledger):
    before = Decimal(_breakdown(client, **OCTOBER, group_by="category")["totals"]["expense"])
    response = client.put(f"/projects/{ledger.trip}", json={"name": "東京旅行", "exclude_from_reports": True})
    assert response.status_code == 200, response.text

    excluded = _breakdown(client, **OCTOBER, group_by="category")
    flagged = _breakdown(client, **OCTOBER, group_by="category", include_excluded_projects="true")
    only_trip = _breakdown(client, **OCTOBER, group_by="project", project_id=ledger.trip,
                           include_excluded_projects="true")

    assert before - Decimal(excluded["totals"]["expense"]) == Decimal("24860")
    assert Decimal(flagged["totals"]["expense"]) == before
    assert [(row["key"], row["label"], row["color"], Decimal(row["amount"])) for row in only_trip["rows"]] == [
        (str(ledger.trip), "東京旅行", None, Decimal("24860")),
    ]
    assert Decimal(only_trip["totals"]["expense"]) == Decimal("24860")


def test_weekday_filter(client, ledger):
    body = _breakdown(client, **OCTOBER, group_by="day", weekday=[6, 7])
    by_weekday = _breakdown(client, **OCTOBER, group_by="weekday", weekday=[6, 7])

    assert [row["key"] for row in body["rows"]] == ["2026-10-03", "2026-10-04", "2026-10-10", "2026-10-17"]
    assert all(date.fromisoformat(row["key"]).isoweekday() in (6, 7) for row in body["rows"])
    # 2860 + 22000 + 600 + 450 (the JPY row on 10-04 has no rate)
    assert Decimal(body["totals"]["expense"]) == Decimal("25910")
    assert [(row["key"], row["label"], Decimal(row["amount"])) for row in by_weekday["rows"]] == [
        ("6", "6", Decimal("3910")), ("7", "7", Decimal("22000")),
    ]


def _one_off_merchants(db_session, ledger, prefix: str, count: int, amounts) -> None:
    wallet = db_session.get(Account, ledger.wallet)
    for i in range(1, count + 1):
        for amount in amounts(i):
            make_entry(db_session, wallet, str(-amount), merchant=f"{prefix}{i:03d}", entry_date=date(2026, 10, 16))
    db_session.commit()


def test_fold_over_200_merchants(client, db_session, ledger):
    _one_off_merchants(db_session, ledger, "攤位", 205, lambda i: [i])

    body = _breakdown(client, **OCTOBER, group_by="merchant", merchant="攤位")

    assert len(body["rows"]) == 201
    assert [row["key"] for row in body["rows"][:3]] == ["攤位205", "攤位204", "攤位203"]
    assert body["rows"][199]["key"] == "攤位006"
    other = body["rows"][-1]
    assert (other["key"], other["label"], other["color"], other["count"]) == ("__other__", "__other__", None, 5)
    assert Decimal(other["amount"]) == Decimal("15")  # 1 + 2 + 3 + 4 + 5
    assert Decimal(other["avg"]) == Decimal(other["amount"]) / 5
    assert other["median"] is None and other["first_date"] is None
    assert Decimal(body["totals"]["expense"]) == Decimal(205 * 206 // 2)


def test_metric_count(client, ledger):
    body = _breakdown(client, **OCTOBER, group_by="category", metric="count")

    for row in body["rows"]:
        assert row["amount"] == str(row["count"])
        assert row["avg"] == "1"
        assert Decimal(row["refund"]) == 0
    assert {row["key"]: row["count"] for row in body["rows"]} == {
        str(ledger.food): 7, str(ledger.transport): 2, str(ledger.shopping): 2, str(ledger.salary): 1, None: 1,
    }
    assert [row["key"] for row in body["rows"]][:1] == [str(ledger.food)]
    totals = body["totals"]
    assert (Decimal(totals["expense"]), Decimal(totals["income"]), Decimal(totals["refund"]), totals["count"]) == (
        Decimal("29175.4684"), Decimal("52000"), Decimal("490"), 13,
    )


def test_avg_present_above_50_groups(client, db_session, ledger):
    # 小吃001…小吃051: 10 and i, plus 1 more for every third merchant (a three-entry average that needs rounding)
    _one_off_merchants(db_session, ledger, "小吃", 51, lambda i: [10, i] + ([1] if i % 3 == 0 else []))

    body = _breakdown(client, **OCTOBER, group_by="merchant", merchant="小吃")

    assert len(body["rows"]) == 51
    for row in body["rows"]:
        expected = (Decimal(row["amount"]) / row["count"]).quantize(Decimal("0.0001"))
        assert Decimal(row["avg"]) == expected
        assert row["median"] is None
    assert _rows(body)["小吃001"]["avg"] == "5.5000"
    assert _rows(body)["小吃003"]["avg"] == "4.6667"  # 14 / 3


def test_refund_larger_than_spend_stays_signed(client, ledger):
    body = _breakdown(client, **SEPTEMBER, group_by="category")
    transport = _rows(body)[str(ledger.transport)]

    assert transport["amount"] == "-200.0000"
    assert Decimal(transport["refund"]) == Decimal("300")
    assert transport["count"] == 2


def test_inverted_amount_range_422(client, ledger):
    """#254: amount_min > amount_max is refused instead of answering an empty report; equal bounds stay valid."""
    inverted = client.get("/reports/breakdown", params={**OCTOBER, "group_by": "category",
                                                        "amount_min": "-100", "amount_max": "-500"})
    assert inverted.status_code == 422
    assert "amount_min must not exceed amount_max" in inverted.text
    equal = client.get("/reports/breakdown", params={**OCTOBER, "group_by": "category",
                                                     "amount_min": "-100", "amount_max": "-100"})
    assert equal.status_code == 200


def test_metric_count_follows_requested_metric(client, ledger):
    expense = _breakdown(client, **OCTOBER, group_by="category", metric="expense")
    income = _breakdown(client, **OCTOBER, group_by="category", metric="income")
    net = _breakdown(client, **OCTOBER, group_by="category", metric="net")
    count = _breakdown(client, **OCTOBER, group_by="category", metric="count")

    assert expense["totals"]["count"] == 13
    assert expense["totals"]["metric_count"] == 12
    assert expense["totals"]["metric_count"] == sum(row["count"] for row in expense["rows"])

    assert income["totals"]["count"] == 13
    assert income["totals"]["metric_count"] == 1
    assert income["totals"]["metric_count"] == sum(row["count"] for row in income["rows"])

    assert net["totals"]["count"] == 13
    assert net["totals"]["metric_count"] == net["totals"]["count"]

    assert count["totals"]["count"] == 13
    assert count["totals"]["metric_count"] == count["totals"]["count"]


def test_metric_count_counts_multi_tag_entry_once(client, ledger):
    body = _breakdown(client, **OCTOBER, group_by="tag", metric="expense")
    row_count = sum(row["count"] for row in body["rows"])

    assert body["overlapping"] is True
    assert body["totals"]["metric_count"] == 12
    assert row_count == 13
    assert row_count > body["totals"]["metric_count"]


def test_compare_totals_carry_own_metric_count(client, ledger):
    expense = _breakdown(client, **OCTOBER, group_by="category", metric="expense", compare="last_year")
    income = _breakdown(client, **OCTOBER, group_by="category", metric="income", compare="last_year")

    assert expense["totals"]["metric_count"] == 12
    assert expense["compare"]["totals"]["count"] == 3
    assert expense["compare"]["totals"]["metric_count"] == 2

    assert income["totals"]["metric_count"] == 1
    assert income["compare"]["totals"]["count"] == 3
    assert income["compare"]["totals"]["metric_count"] == 1
