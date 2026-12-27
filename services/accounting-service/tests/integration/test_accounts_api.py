import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text

from app import auth
from app.models import (
    Account, AccountGroup, AccountStatement, Category, EntryGroup, FxRate, LedgerEntry, Preference, Project, RewardRule,
)
from app.services import ledger_service, statement_retire_service
from tests.integration.settlement_fixtures import settlement_bank
from tests.integration.statement_fixtures import SEP, _card, _line, _submit, run  # noqa: F401  (run is a fixture)


def _account(db, name="錢包", currency="TWD", opening="2000", archived=False) -> Account:
    account = Account(name=name, currency=currency, opening_balance=Decimal(opening), is_archived=archived)
    db.add(account)
    db.flush()
    return account


def _entry(db, account, amount, *, seq, kind="expense", day=1, at=time(12, 0), **extra) -> LedgerEntry:
    entry = LedgerEntry(
        account_id=account.id, kind=kind, amount=Decimal(amount), currency=account.currency,
        entry_date=date(2026, 9, day), entry_time=at, source="moze_import", seq=seq, **extra,
    )
    db.add(entry)
    db.flush()
    return entry


def test_accounts_list_shows_computed_balances_sorted_by_group_then_order_then_name(client, db_session):
    cards = AccountGroup(name="信用卡", sort_order=2)
    cash = AccountGroup(name="現金", sort_order=1)
    db_session.add_all([cards, cash])
    db_session.flush()
    wallet = _account(db_session, "錢包", opening="2000")
    wallet.group_id = cash.id
    for seq, amount in enumerate(["-120", "-80.5", "500"], start=1):
        _entry(db_session, wallet, amount, seq=seq)
    jpy = _account(db_session, "去日本的錢", currency="JPY", opening="180000")
    jpy.group_id = cash.id
    jpy.sort_order = 1
    _entry(db_session, jpy, "-1500", seq=10)
    card = _account(db_session, "玉山 UNI", opening="0")
    card.group_id = cards.id
    loose = _account(db_session, "Line Bank", opening="5")
    _account(db_session, "舊帳戶", archived=True)
    db_session.commit()

    response = client.get("/accounts")

    assert response.status_code == 200
    body = response.json()
    assert [(a["name"], a["group_name"]) for a in body] == [
        ("錢包", "現金"), ("去日本的錢", "現金"), ("玉山 UNI", "信用卡"), ("Line Bank", None),
    ]
    assert {k: body[0][k] for k in ("id", "currency", "opening_balance", "balance", "entry_count", "group_id")} == {
        "id": wallet.id, "currency": "TWD", "opening_balance": "2000.0000", "balance": "2299.5000",
        "entry_count": 3, "group_id": cash.id,
    }
    assert (body[1]["balance"], body[1]["entry_count"]) == ("178500.0000", 1)
    assert body[3]["id"] == loose.id
    assert set(body[0]) >= {
        "balance_main", "family_balance", "combined_child_ids", "icon", "logo", "color", "is_archived", "include_in_total", "is_credit", "closing_day", "due_rule",
        "due_value", "credit_limit", "available_credit", "combined_account_id", "credit_sharing_id",
        "auto_pay_account_id", "fx_fee_pct", "fx_fee_rounding", "fx_fee_refundable", "sort_order",
        "settings_locally_edited", "moze_id", "rule_summaries", "cash_equivalent", "balance_alert_below",
        "is_pinned",
    }


def test_include_archived_lists_archived_accounts(client, db_session):
    _account(db_session, "錢包")
    _account(db_session, "舊帳戶", archived=True)
    db_session.commit()

    assert [a["name"] for a in client.get("/accounts").json()] == ["錢包"]
    listed = client.get("/accounts", params={"include_archived": "true"}).json()
    assert sorted((a["name"], a["is_archived"]) for a in listed) == [("舊帳戶", True), ("錢包", False)]


def test_balance_main_uses_the_latest_cached_rate(client, db_session):
    _account(db_session, "錢包", opening="100")
    _account(db_session, "去日本的錢", currency="JPY", opening="10000")
    _account(db_session, "USDT", currency="USDT", opening="5")
    db_session.add_all(
        [
            FxRate(date=date(2026, 9, 1), base="JPY", quote="TWD", rate=Decimal("0.2"), source="test"),
            FxRate(date=date(2026, 9, 30), base="JPY", quote="TWD", rate=Decimal("0.2163"), source="test"),
        ]
    )
    db_session.commit()

    by_name = {a["name"]: a for a in client.get("/accounts").json()}

    assert by_name["錢包"]["balance_main"] == "100.0000"
    assert by_name["去日本的錢"]["balance_main"] == "2163.0000"
    assert by_name["USDT"]["balance_main"] is None


def test_balance_main_follows_the_preference_main_currency(client, db_session):
    db_session.add(Preference(main_currency="JPY"))
    _account(db_session, "錢包", opening="100")
    db_session.add(FxRate(date=date(2026, 9, 30), base="JPY", quote="TWD", rate=Decimal("0.25"), source="test"))
    db_session.commit()

    [wallet] = client.get("/accounts").json()

    assert wallet["balance_main"] == "400.0000"  # inverse of the cached JPY→TWD rate


def test_available_credit_uses_the_shared_limit_set(client, db_session):
    shared = uuid.uuid4()
    card = _account(db_session, "玉山 UNI", opening="0")
    card.is_credit, card.credit_limit, card.credit_sharing_id = True, Decimal("100000"), shared
    sibling = _account(db_session, "玉山 Pi", opening="0")
    sibling.is_credit, sibling.credit_limit, sibling.credit_sharing_id = True, Decimal("100000"), shared
    solo = _account(db_session, "國泰 CUBE", opening="0")
    solo.is_credit, solo.credit_limit = True, Decimal("50000")
    _entry(db_session, card, "-3000", seq=1)
    _entry(db_session, sibling, "-2000", seq=2)
    _entry(db_session, solo, "-700", seq=3)
    db_session.commit()

    by_name = {a["name"]: a for a in client.get("/accounts").json()}

    assert by_name["玉山 UNI"]["available_credit"] == "95000.0000"
    assert by_name["玉山 Pi"]["available_credit"] == "95000.0000"
    assert by_name["國泰 CUBE"]["available_credit"] == "49300.0000"


def _card_row(db, name, balance, *, limit="100000", sharing=None, master=None, archived=False) -> Account:
    """An invented credit card whose opening balance is its whole balance."""
    card = _account(db, name, opening=balance, archived=archived)
    card.is_credit, card.credit_sharing_id = True, sharing
    card.credit_limit = None if limit is None else Decimal(limit)
    card.combined_account_id = master.id if master is not None else None
    db.flush()
    return card


def _available(client) -> dict[str, str | None]:
    """available_credit by name, archived accounts included; list and detail must agree."""
    rows = client.get("/accounts", params={"include_archived": True}).json()
    for row in rows:
        assert client.get(f"/accounts/{row['id']}").json()["available_credit"] == row["available_credit"]
    return {row["name"]: row["available_credit"] for row in rows}


def test_available_credit_is_null_for_a_family_without_a_sharing_group(client, db_session):
    master = _card_row(db_session, "Master", "4000")
    _card_row(db_session, "Child A", "-3000", master=master)
    _card_row(db_session, "Child B", "-1500", master=master)
    _card_row(db_session, "Solo", "-700", limit="50000")
    db_session.commit()

    assert _available(client) == {"Master": None, "Child A": None, "Child B": None, "Solo": "49300.0000"}


def test_available_credit_is_null_for_every_member_of_a_partly_grouped_family(client, db_session):
    shared = uuid.uuid4()
    master = _card_row(db_session, "Master", "4000", sharing=shared)
    _card_row(db_session, "Grouped Child", "-3000", master=master, sharing=shared)
    _card_row(db_session, "Ungrouped Child", "-1500", master=master)
    # In the group but in no family: judged on its own family (none), so its pooled figure stays.
    _card_row(db_session, "Unrelated", "-200", sharing=shared)
    db_session.commit()

    assert _available(client) == {
        "Master": None, "Grouped Child": None, "Ungrouped Child": None, "Unrelated": "100800.0000",
    }


def test_available_credit_is_null_for_a_family_across_two_groups(client, db_session):
    first, second = uuid.uuid4(), uuid.uuid4()
    master = _card_row(db_session, "Master", "4000", sharing=first)
    _card_row(db_session, "Child A", "-3000", master=master, sharing=first)
    _card_row(db_session, "Child B", "-1500", master=master, sharing=second)
    db_session.commit()

    assert _available(client) == {"Master": None, "Child A": None, "Child B": None}


def test_available_credit_counts_an_archived_child_outside_the_group(client, db_session):
    shared = uuid.uuid4()
    master = _card_row(db_session, "Master", "4000", sharing=shared)
    _card_row(db_session, "Child", "-3000", master=master, sharing=shared)
    archived = _card_row(db_session, "Archived Child", "-900", master=master, archived=True)
    db_session.commit()

    assert _available(client) == {"Master": None, "Child": None, "Archived Child": None}
    # The default list leaves the archived card out; the rule still sees it.
    assert {a["name"]: a["available_credit"] for a in client.get("/accounts").json()} == {"Master": None, "Child": None}

    archived.credit_sharing_id = shared
    db_session.commit()
    assert set(_available(client).values()) == {"100100.0000"}


def test_available_credit_of_a_family_in_one_group_is_pooled_with_an_unrelated_member(client, db_session):
    shared = uuid.uuid4()
    master = _card_row(db_session, "Master", "4000", sharing=shared)
    _card_row(db_session, "Child", "-9000", master=master, sharing=shared)
    db_session.commit()
    assert _available(client) == {"Master": "95000.0000", "Child": "95000.0000"}

    _card_row(db_session, "Unrelated", "-2000", limit="80000", sharing=shared)
    db_session.commit()
    assert _available(client) == {"Master": "93000.0000", "Child": "93000.0000", "Unrelated": "73000.0000"}


def test_available_credit_treats_a_nested_chain_as_one_family(client, db_session):
    shared = uuid.uuid4()
    top = _card_row(db_session, "Top", "1000", sharing=shared)
    middle = _card_row(db_session, "Middle", "-400", master=top, sharing=shared)
    leaf = _card_row(db_session, "Leaf", "-250", master=middle)
    db_session.commit()
    assert _available(client) == {"Top": None, "Middle": None, "Leaf": None}

    leaf.credit_sharing_id = shared
    db_session.commit()
    assert set(_available(client).values()) == {"100350.0000"}


def test_available_credit_survives_a_cycle_of_combined_cards(client, db_session):
    first = _card_row(db_session, "First", "-100")
    second = _card_row(db_session, "Second", "-200", master=first)
    first.combined_account_id = second.id  # writes refuse this; the read must still answer
    _card_row(db_session, "Tail", "-300", master=first)
    db_session.commit()

    assert _available(client) == {"First": None, "Second": None, "Tail": None}


def test_available_credit_without_a_limit_stays_null_in_a_grouped_family(client, db_session):
    shared = uuid.uuid4()
    master = _card_row(db_session, "Master", "4000", sharing=shared)
    _card_row(db_session, "No Limit Child", "-1000", limit=None, master=master, sharing=shared)
    _card_row(db_session, "No Limit Solo", "-10", limit=None)
    db_session.commit()

    assert _available(client) == {"Master": "103000.0000", "No Limit Child": None, "No Limit Solo": None}


def test_family_balance_sums_master_and_children_as_of_date(client, db_session):
    master = _account(db_session, "Bank X Card", opening="0")
    master.is_credit = True
    child_a = _account(db_session, "Card A", opening="0")
    child_a.is_credit, child_a.combined_account_id = True, master.id
    child_b = _account(db_session, "Card B", opening="0")
    child_b.is_credit, child_b.combined_account_id = True, master.id
    solo = _account(db_session, "Solo Card", opening="0")
    solo.is_credit = True

    _entry(db_session, master, "4000", seq=1, kind="transfer_in", day=5)
    _entry(db_session, child_a, "-3000", seq=2, day=10)  # posted on as_of
    _entry(db_session, child_b, "-1500", seq=3, day=3)
    _entry(db_session, child_a, "-900", seq=4, day=12)  # posted after as_of
    _entry(db_session, solo, "-250", seq=5, day=2)
    db_session.commit()

    as_of_by_name = {a["name"]: a for a in client.get("/accounts", params={"as_of": "2026-09-10"}).json()}
    assert as_of_by_name["Bank X Card"]["family_balance"] == "-500.0000"
    assert as_of_by_name["Card A"]["family_balance"] == "-500.0000"
    assert as_of_by_name["Card B"]["family_balance"] == "-500.0000"
    assert as_of_by_name["Solo Card"]["family_balance"] is None

    current_by_name = {a["name"]: a for a in client.get("/accounts").json()}
    assert current_by_name["Bank X Card"]["family_balance"] == "-1400.0000"
    assert current_by_name["Card A"]["family_balance"] == "-1400.0000"
    assert current_by_name["Card B"]["family_balance"] == "-1400.0000"
    assert current_by_name["Solo Card"]["family_balance"] is None

    detail_as_of = client.get(f"/accounts/{child_a.id}", params={"as_of": "2026-09-10"}).json()
    assert detail_as_of["family_balance"] == "-500.0000"
    detail_current = client.get(f"/accounts/{child_a.id}").json()
    assert detail_current["family_balance"] == "-1400.0000"


def test_family_balance_is_null_for_mixed_currency_or_valuation_member(client, db_session):
    master = _account(db_session, "Bank Y Master", currency="TWD", opening="0")
    master.is_credit = True
    usd_child = _account(db_session, "USD Child", currency="USD", opening="0")
    usd_child.is_credit, usd_child.combined_account_id = True, master.id
    _entry(db_session, master, "-1000", seq=1)
    _entry(db_session, usd_child, "-50", seq=2)

    val_master = _account(db_session, "Valuation Master", currency="TWD", opening="0")
    val_child = _account(db_session, "Valuation Child", currency="TWD", opening="0")
    val_child.combined_account_id = val_master.id
    val_child.valuation_source = "brokerage"
    db_session.commit()

    by_name = {a["name"]: a for a in client.get("/accounts").json()}
    assert by_name["Bank Y Master"]["family_balance"] is None
    assert by_name["USD Child"]["family_balance"] is None
    assert by_name["Valuation Master"]["family_balance"] is None
    assert by_name["Valuation Child"]["family_balance"] is None


def test_family_balance_includes_archived_child(client, db_session):
    master = _account(db_session, "Bank Z Master", opening="0")
    master.is_credit = True
    active_child = _account(db_session, "Active Child", opening="0")
    active_child.is_credit, active_child.combined_account_id = True, master.id
    archived_child = _account(db_session, "Archived Child", opening="0", archived=True)
    archived_child.is_credit, archived_child.combined_account_id = True, master.id
    _entry(db_session, master, "2000", seq=1, kind="transfer_in")
    _entry(db_session, active_child, "-1200", seq=2)
    _entry(db_session, archived_child, "-1100", seq=3)
    db_session.commit()

    # Default GET /accounts hides archived rows, yet family_balance still counts the archived child.
    by_name = {a["name"]: a for a in client.get("/accounts").json()}
    assert "Archived Child" not in by_name
    assert by_name["Bank Z Master"]["family_balance"] == "-300.0000"
    assert by_name["Active Child"]["family_balance"] == "-300.0000"

    archived_detail = client.get(f"/accounts/{archived_child.id}").json()
    assert archived_detail["family_balance"] == "-300.0000"


def test_combined_child_ids_name_every_card_billed_on_the_master(client, db_session):
    master = _account(db_session, "Bank W Master", opening="0")
    master.is_credit = True
    active_child = _account(db_session, "Listed Child", opening="0")
    active_child.is_credit, active_child.combined_account_id = True, master.id
    archived_child = _account(db_session, "Archived Child W", opening="0", archived=True)
    archived_child.is_credit, archived_child.combined_account_id = True, master.id
    nested = _account(db_session, "Nested Card", opening="0")
    nested.is_credit, nested.combined_account_id = True, active_child.id
    solo = _account(db_session, "Lone Card", opening="0")
    solo.is_credit = True
    db_session.commit()

    # The default list hides the archived card, yet the master still names it: its purchases are billed there.
    by_name = {a["name"]: a for a in client.get("/accounts").json()}
    assert "Archived Child W" not in by_name
    # Ascending by id, whatever the list order: the archived card comes first by name and second by id.
    assert active_child.id < archived_child.id
    assert by_name["Bank W Master"]["combined_child_ids"] == [active_child.id, archived_child.id]
    # One level, as family_balance: a card combined into a combined card is not a member of the family.
    assert by_name["Listed Child"]["combined_child_ids"] == []
    assert by_name["Nested Card"]["combined_child_ids"] == []
    assert by_name["Lone Card"]["combined_child_ids"] == []

    assert client.get(f"/accounts/{master.id}").json()["combined_child_ids"] == [active_child.id, archived_child.id]


def test_an_archived_combined_card_still_answers_the_bill_reads(client, db_session):
    """The SPA reads a period summary and the payments of every id in `combined_child_ids`, archived or not."""
    master = _account(db_session, "Bank V Master", opening="0")
    master.is_credit = True
    archived_child = _account(db_session, "Archived Child V", opening="0", archived=True)
    archived_child.is_credit, archived_child.combined_account_id = True, master.id
    _entry(db_session, archived_child, "-900", seq=1, day=10)
    _entry(db_session, archived_child, "400", seq=2, kind="transfer_in", day=20)
    db_session.commit()
    period = {"date_from": "2026-09-01", "date_to": "2026-09-30"}

    summary = client.get(f"/accounts/{archived_child.id}/summary", params=period)
    payments = client.get(f"/accounts/{archived_child.id}/entries", params={**period, "kind": "transfer_in", "limit": 100})

    assert summary.status_code == 200
    assert (summary.json()["charges"], summary.json()["currency"]) == ("-900.0000", "TWD")
    assert payments.status_code == 200
    assert [(item["kind"], item["amount"]) for item in payments.json()["items"]] == [("transfer_in", "400.0000")]


def test_family_balance_is_one_level_in_a_three_level_chain(client, db_session):
    top = _account(db_session, "Top Card", opening="0")
    middle = _account(db_session, "Middle Card", opening="0")
    middle.combined_account_id = top.id
    leaf = _account(db_session, "Leaf Card", opening="0")
    leaf.combined_account_id = middle.id
    for account in (top, middle, leaf):
        account.is_credit = True
    _entry(db_session, top, "1000", seq=1, kind="transfer_in")
    _entry(db_session, middle, "-400", seq=2)
    _entry(db_session, leaf, "-250", seq=3)
    db_session.commit()

    # Only a child whose master is not itself combined joins a family: top + middle. The leaf is in none.
    by_name = {a["name"]: a for a in client.get("/accounts").json()}
    assert by_name["Top Card"]["family_balance"] == "600.0000"
    assert by_name["Middle Card"]["family_balance"] == "600.0000"
    assert by_name["Leaf Card"]["family_balance"] is None
    assert client.get(f"/accounts/{leaf.id}").json()["family_balance"] is None


def test_rule_summaries_list_enabled_rules_and_detail_lists_all(client, db_session):
    card = _account(db_session, "玉山 UNI", opening="0")
    card.is_credit = True
    card.note = "主力卡"
    db_session.add_all(
        [
            RewardRule(account_id=card.id, name="國內", method="percent", rate=Decimal("1.0000"), posting="after_window", sort_order=1),
            RewardRule(account_id=card.id, name="海外", method="percent", rate=Decimal("2.5000"), posting="after_window", sort_order=2),
            RewardRule(account_id=card.id, name="舊活動", method="fixed", fixed_amount=Decimal("100"), posting="manual", is_enabled=False, sort_order=3),
        ]
    )
    db_session.commit()

    [listed] = client.get("/accounts").json()
    detail = client.get(f"/accounts/{card.id}").json()
    rules = client.get(f"/accounts/{card.id}/reward-rules").json()

    assert listed["rule_summaries"] == ["國內 1%", "海外 2.5%"]
    assert detail["note"] == "主力卡"
    assert [(r["name"], r["is_enabled"]) for r in detail["reward_rules"]] == [("國內", True), ("海外", True), ("舊活動", False)]
    assert rules == detail["reward_rules"]
    assert rules[0]["window"] == "statement_cycle"


def test_unknown_account_detail_and_rules_are_404(client, db_session):
    assert client.get("/accounts/999").status_code == 404
    assert client.get("/accounts/999/reward-rules").status_code == 404


def test_future_posted_entry_excluded_from_balance_but_listed(client, db_session):
    # Review focus 1: a reward posted next month does not move today's balance, but it is listed in
    # canonical order and its running balance counts it only once it is posted.
    today = date.today()
    wallet = _account(db_session, opening="1000")
    spend = LedgerEntry(account_id=wallet.id, kind="expense", amount=Decimal("-100"), currency="TWD",
                        entry_date=today, entry_time=time(9, 0), source="manual")
    reward = LedgerEntry(account_id=wallet.id, kind="reward", amount=Decimal("30"), currency="TWD",
                         entry_date=today, entry_time=time(9, 0), posted_date=today + timedelta(days=35), source="manual")
    db_session.add_all([spend, reward])
    db_session.commit()

    [account] = client.get("/accounts").json()
    items = client.get(f"/accounts/{wallet.id}/entries").json()["items"]

    assert (account["balance"], account["entry_count"]) == ("900.0000", 2)
    assert ledger_service.account_balance(db_session, wallet.id) == Decimal("900")
    assert ledger_service.account_balance(db_session, wallet.id, today + timedelta(days=35)) == Decimal("930")
    assert [(e["kind"], e["posted_date"], e["running_balance"]) for e in items] == [
        ("reward", (today + timedelta(days=35)).isoformat(), "900.0000"),
        ("expense", today.isoformat(), "900.0000"),
    ]


def test_accounts_as_of_excludes_later_posted_entries(client, db_session):
    wallet = _account(db_session, opening="1000")
    _entry(db_session, wallet, "-100", seq=1, day=1)
    _entry(db_session, wallet, "-40", seq=2, day=10)  # posted after as_of
    _entry(db_session, wallet, "30", seq=3, day=1, kind="reward", posted_date=date(2026, 9, 20))  # dated before, posted after
    db_session.commit()

    [as_of] = client.get("/accounts", params={"as_of": "2026-09-05"}).json()
    [current] = client.get("/accounts").json()

    assert (as_of["balance"], as_of["balance_main"], as_of["entry_count"]) == ("900.0000", "900.0000", 3)
    assert (current["balance"], current["entry_count"]) == ("890.0000", 3)
    assert ledger_service.list_accounts(db_session, as_of=date(2026, 9, 5))[0]["balance"] == Decimal("900")
    assert client.get("/accounts", params={"as_of": "2026-09-31"}).status_code == 422


def test_account_detail_as_of_excludes_later_posted_entries(client, db_session):
    card = _account(db_session, "玉山 UNI", opening="0")
    card.is_credit, card.credit_limit = True, Decimal("50000")
    _entry(db_session, card, "-3000", seq=1, day=1)
    _entry(db_session, card, "-700", seq=2, day=15)  # posted after as_of
    db_session.commit()

    detail = client.get(f"/accounts/{card.id}", params={"as_of": "2026-09-10"}).json()
    current = client.get(f"/accounts/{card.id}").json()

    assert (detail["balance"], detail["available_credit"], detail["entry_count"]) == ("-3000.0000", "47000.0000", 2)
    assert (current["balance"], current["available_credit"], current["entry_count"]) == ("-3700.0000", "46300.0000", 2)
    assert ledger_service.get_account(db_session, card.id, as_of=date(2026, 9, 10))["balance"] == Decimal("-3000")
    assert client.get(f"/accounts/{card.id}", params={"as_of": "not-a-date"}).status_code == 422


def test_entries_text_filter_matches_name_merchant_and_description(client, db_session):
    wallet = _account(db_session, opening="0")
    _entry(db_session, wallet, "-1", seq=1, name="午餐便當")
    _entry(db_session, wallet, "-2", seq=2, merchant="午餐店")
    _entry(db_session, wallet, "-3", seq=3, description="和同事吃午餐")
    _entry(db_session, wallet, "-4", seq=4, name="電費")
    _entry(db_session, wallet, "-5", seq=5, name="100%_off")
    db_session.commit()

    by_text = client.get(f"/accounts/{wallet.id}/entries", params={"q": "午餐"}).json()
    by_literal = client.get(f"/accounts/{wallet.id}/entries", params={"q": "%_"}).json()

    assert [e["amount"] for e in by_text["items"]] == ["-3.0000", "-2.0000", "-1.0000"]
    assert by_text["total"] == 3
    assert [e["amount"] for e in by_literal["items"]] == ["-5.0000"]


def _grouped(db, wallet, kind="split", **group_fields):
    group = EntryGroup(kind=kind, **group_fields)
    db.add(group)
    db.flush()
    return [_entry(db, wallet, amt, seq=seq, group_id=group.id, name="成員") for seq, amt in ((1, "-10"), (2, "-20"))]


def test_entries_text_filter_matches_group_name_merchant_description(client, db_session):
    wallet = _account(db_session, opening="0")
    _grouped(db_session, wallet, name="好市多採買")
    other = _account(db_session, name="另一個", opening="0")
    group = EntryGroup(kind="installment", merchant="全聯", description="週末補貨")
    db_session.add(group)
    db_session.flush()
    _entry(db_session, other, "-7", seq=3, group_id=group.id, name="分期")
    _entry(db_session, other, "-8", seq=4, name="無關")
    db_session.commit()

    def amounts(path, q):
        body = client.get(path, params={"q": q}).json()
        return sorted(e["amount"] for e in body["items"]), body["total"]

    assert amounts("/entries", "好市多") == (["-10.0000", "-20.0000"], 2)
    assert amounts("/entries", "全聯") == (["-7.0000"], 1)
    assert amounts("/entries", "補貨") == (["-7.0000"], 1)
    assert amounts("/entries", "不存在") == ([], 0)
    assert amounts(f"/accounts/{wallet.id}/entries", "好市多") == (["-10.0000", "-20.0000"], 2)
    assert amounts(f"/accounts/{other.id}/entries", "補貨") == (["-7.0000"], 1)
    assert amounts(f"/accounts/{wallet.id}/entries", "補貨") == ([], 0)


def test_entries_text_filter_escapes_wildcards_against_group_fields(client, db_session):
    wallet = _account(db_session, opening="0")
    _grouped(db_session, wallet, name="100%_off")
    group = EntryGroup(kind="split", name="1000 off")
    db_session.add(group)
    db_session.flush()
    _entry(db_session, wallet, "-9", seq=5, group_id=group.id, name="x")
    db_session.commit()

    body = client.get("/entries", params={"q": "%_"}).json()

    assert sorted(e["amount"] for e in body["items"]) == ["-10.0000", "-20.0000"]


def test_entries_newest_first_with_running_balance_category_and_project(client, db_session):
    wallet = _account(db_session, opening="1000")
    food = Category(kind="expense", name="飲食")
    db_session.add(food)
    db_session.flush()
    lunch = Category(kind="expense", parent_id=food.id, name="午餐")
    trip = Project(name="日本行")
    db_session.add_all([lunch, trip])
    db_session.flush()
    first = _entry(db_session, wallet, "-100", seq=1, day=1, category_id=lunch.id, project_id=trip.id, name="便當")
    _entry(db_session, wallet, "-5", seq=2, day=1, kind="fee", parent_entry_id=first.id, category_id=food.id)
    _entry(db_session, wallet, "300", seq=3, day=2, kind="income")
    db_session.commit()

    body = client.get(f"/accounts/{wallet.id}/entries").json()

    assert body["total"] == 3
    assert [(e["amount"], e["running_balance"]) for e in body["items"]] == [
        ("300.0000", "1195.0000"),
        ("-5.0000", "895.0000"),
        ("-100.0000", "900.0000"),
    ]
    oldest = body["items"][-1]
    assert (oldest["category"], oldest["project"], oldest["name"]) == ("飲食/午餐", "日本行", "便當")
    assert body["items"][1]["category"] == "飲食"
    assert body["items"][1]["parent_entry_id"] == oldest["id"]


def test_converted_entry_counts_only_its_account_currency_amount(client, db_session):
    card = _account(db_session, "華航卡", opening="0")
    _entry(
        db_session, card, "-360", seq=1,
        original_amount=Decimal("-1800"), original_currency="JPY", fx_rate=Decimal("0.2"), fx_source="fx_api",
    )
    db_session.commit()

    [account] = client.get("/accounts").json()
    [entry] = client.get(f"/accounts/{card.id}/entries").json()["items"]

    assert account["balance"] == "-360.0000"
    assert (entry["amount"], entry["currency"], entry["running_balance"]) == ("-360.0000", "TWD", "-360.0000")
    assert (entry["original_amount"], entry["original_currency"], entry["fx_rate"], entry["fx_source"]) == (
        "-1800.0000", "JPY", "0.2000000000", "fx_api",
    )


def test_same_minute_entries_paginate_stably(client, db_session):
    wallet = _account(db_session, opening="0")
    for seq in (10, 11, 12):
        _entry(db_session, wallet, f"-{seq}", seq=seq)
    db_session.commit()

    full = [e["id"] for e in client.get(f"/accounts/{wallet.id}/entries").json()["items"]]
    again = [e["id"] for e in client.get(f"/accounts/{wallet.id}/entries").json()["items"]]
    paged = [
        client.get(f"/accounts/{wallet.id}/entries", params={"limit": 1, "offset": offset}).json()["items"][0]["id"]
        for offset in range(3)
    ]
    assert full == again == paged
    assert len(set(paged)) == 3


def test_untimed_entry_sorts_first_in_its_day(client, db_session):
    wallet = _account(db_session, opening="0")
    timed = _entry(db_session, wallet, "-1", seq=1, at=time(8, 0))
    untimed = _entry(db_session, wallet, "-2", seq=2, at=None)
    db_session.commit()

    items = client.get(f"/accounts/{wallet.id}/entries").json()["items"]

    assert [e["id"] for e in items] == [timed.id, untimed.id]  # newest first = reverse canonical
    assert [e["running_balance"] for e in items] == ["-3.0000", "-2.0000"]


def test_filters_do_not_change_running_balance(client, db_session):
    # Review focus: running balance must be the true account balance even on a filtered page.
    wallet = _account(db_session, opening="1000")
    _entry(db_session, wallet, "-100", seq=1, day=1)
    _entry(db_session, wallet, "500", seq=2, day=2, kind="income")
    _entry(db_session, wallet, "-50", seq=3, day=3)
    db_session.commit()

    by_kind = client.get(f"/accounts/{wallet.id}/entries", params={"kind": "expense"}).json()
    by_date = client.get(f"/accounts/{wallet.id}/entries", params={"date_from": "2026-09-02", "date_to": "2026-09-02"}).json()

    assert [(e["amount"], e["running_balance"]) for e in by_kind["items"]] == [("-50.0000", "1350.0000"), ("-100.0000", "900.0000")]
    assert by_kind["total"] == 2
    assert [(e["amount"], e["running_balance"]) for e in by_date["items"]] == [("500.0000", "1400.0000")]


def test_unknown_account_is_404_and_limit_is_capped(client, db_session):
    assert client.get("/accounts/999/entries").status_code == 404
    wallet = _account(db_session)
    db_session.commit()
    assert client.get(f"/accounts/{wallet.id}/entries", params={"limit": 501}).status_code == 422
    assert client.get(f"/accounts/{wallet.id}/entries").json()["limit"] == 50


def test_account_summary_totals_entries_posted_in_the_period(client, db_session):
    wallet = _account(db_session, opening="1000")
    other = _account(db_session, "玉山 UNI", opening="0")
    _entry(db_session, wallet, "-100", seq=1, day=1)  # posted before the period
    _entry(db_session, wallet, "-5", seq=2, day=2, kind="fee")
    _entry(db_session, wallet, "3000", seq=3, day=3, kind="income")
    _entry(db_session, wallet, "2", seq=4, day=4, kind="interest")
    _entry(db_session, wallet, "10", seq=5, day=5, kind="discount")
    _entry(db_session, wallet, "30", seq=6, day=1, kind="reward", posted_date=date(2026, 9, 6))  # dated before, posted inside
    _entry(db_session, wallet, "-500", seq=7, day=7, kind="transfer_out")
    _entry(db_session, wallet, "20", seq=8, day=8, kind="refund")
    _entry(db_session, wallet, "-200", seq=9, day=15)
    _entry(db_session, wallet, "-40", seq=10, day=30, posted_date=date(2026, 10, 2))  # posted after the period
    _entry(db_session, other, "-999", seq=11, day=10)
    db_session.commit()

    response = client.get(f"/accounts/{wallet.id}/summary", params={"date_from": "2026-09-02", "date_to": "2026-09-30"})

    assert response.status_code == 200
    assert response.json() == {
        "account_id": wallet.id, "currency": "TWD", "date_from": "2026-09-02", "date_to": "2026-09-30",
        "spend": "-185.0000", "income": "3012.0000", "rewards": "30.0000", "net": "2357.0000",  # the refund cuts spend
        "charges": "2357.0000", "statement_total": None,
        "end_balance": "3257.0000", "count": 8,
    }
    summary = ledger_service.period_summary(db_session, wallet.id, date(2026, 9, 2), date(2026, 9, 30))
    assert summary["end_balance"] == ledger_service.account_balance(db_session, wallet.id, as_of=date(2026, 9, 30))


def test_account_summary_is_independent_of_pagination(client, db_session):
    wallet = _account(db_session, opening="0")
    _entry(db_session, wallet, "-100", seq=1, day=1)
    _entry(db_session, wallet, "-50", seq=2, day=2)
    _entry(db_session, wallet, "400", seq=3, day=3, kind="income")
    db_session.commit()
    period = {"date_from": "2026-09-01", "date_to": "2026-09-30"}

    before = client.get(f"/accounts/{wallet.id}/summary", params=period).json()
    page = client.get(f"/accounts/{wallet.id}/entries", params={**period, "limit": 1}).json()
    after = client.get(f"/accounts/{wallet.id}/summary", params=period).json()

    assert (len(page["items"]), page["total"]) == (1, 3)
    assert after == before
    assert (before["count"], before["spend"], before["income"], before["net"]) == (
        3, "-150.0000", "400.0000", "250.0000",
    )


def test_account_summary_unknown_account_is_404_and_bad_range_is_422(client, db_session):
    wallet = _account(db_session)
    db_session.commit()

    period = {"date_from": "2026-09-01", "date_to": "2026-09-30"}
    assert client.get("/accounts/999/summary", params=period).status_code == 404
    reversed_range = {"date_from": "2026-09-30", "date_to": "2026-09-01"}
    assert client.get(f"/accounts/{wallet.id}/summary", params=reversed_range).status_code == 422
    assert client.get(f"/accounts/{wallet.id}/summary", params={"date_from": "2026-09-01"}).status_code == 422
    empty = client.get(f"/accounts/{wallet.id}/summary", params={"date_from": "2026-09-30", "date_to": "2026-09-30"}).json()
    assert (empty["count"], empty["net"], empty["end_balance"]) == (0, "0", "2000.0000")


def test_account_summary_charges_counts_everything_except_transfer_in(client, db_session, seed):
    card = seed.account("Bank X Card", is_credit=True)
    seed.entry(card, "-5000", kind="expense", day=date(2026, 9, 5))
    seed.entry(card, "-100", kind="fee", day=date(2026, 9, 6))
    seed.entry(card, "300", kind="refund", day=date(2026, 9, 7))
    seed.entry(card, "-1500", kind="receivable", day=date(2026, 9, 8))
    seed.entry(card, "200", kind="reward", day=date(2026, 9, 9))
    seed.entry(card, "-400", kind="transfer_out", day=date(2026, 9, 10))
    seed.entry(card, "30", kind="discount", day=date(2026, 9, 11))
    seed.entry(card, "-70", kind="interest", day=date(2026, 9, 12))
    seed.entry(card, "-10", kind="balance_adjustment", day=date(2026, 9, 13))
    seed.entry(card, "6500", kind="transfer_in", day=date(2026, 9, 25))
    db_session.commit()

    body = client.get(
        f"/accounts/{card.id}/summary", params={"date_from": "2026-09-01", "date_to": "2026-09-30"},
    ).json()

    assert body["spend"] == "-4800.0000"
    assert body["rewards"] == "200.0000"
    assert body["charges"] == "-6550.0000"
    assert body["net"] == "-50.0000"
    assert body["statement_total"] is None


def test_account_summary_statement_total_takes_the_nearest_statement(client, db_session, seed):
    card = seed.account("Card C", is_credit=True)
    db_session.flush()
    for end, total in ((date(2026, 9, 26), "100"), (date(2026, 9, 30), "200")):
        db_session.add(
            AccountStatement(
                account_id=card.id, kind="card", currency=card.currency, period_start=end - timedelta(days=3),
                period_end=end, statement_total=Decimal(total), origin="import", mode="live",
            )
        )
    db_session.commit()

    def total(date_to):
        return client.get(
            f"/accounts/{card.id}/summary", params={"date_from": "2026-09-01", "date_to": date_to},
        ).json()["statement_total"]

    assert total("2026-09-27") == "100.0000"
    assert total("2026-09-29") == "200.0000"
    assert total("2026-09-28") == "200.0000"  # a tie goes to the later statement


def test_account_summary_statement_total_skips_a_failed_first_import(client, db_session, seed, run):
    """A first import is current even when its guardrails fail; its total is no bill until a passing one replaces it."""
    card = _card(seed, db_session, name="Card D")

    def total():
        return client.get(
            f"/accounts/{card.id}/summary", params={"date_from": "2026-09-01", "date_to": "2026-09-30"},
        ).json()["statement_total"]

    lines = [_line(1, date(2026, 9, 10), "Shop A", 580)]
    _, _, failed = _submit(db_session, run, card, lines, period=SEP, total="999")
    assert failed.revision.guardrail_ok is False
    assert failed.statement.current_revision_id == failed.revision.id
    assert total() is None

    _, _, fixed = _submit(db_session, run, card, lines, period=SEP, parser_version="2")
    assert fixed.revision.guardrail_ok is True
    assert fixed.statement.current_revision_id == fixed.revision.id
    assert total() == "580.0000"


def test_account_summary_statement_total(client, db_session, seed, run):
    card = _card(seed, db_session, name="Card A")
    stmt, _, _ = _submit(db_session, run, card, [_line(1, date(2026, 9, 10), "Shop A", 6900)], period=SEP)

    exact = client.get(
        f"/accounts/{card.id}/summary", params={"date_from": "2026-09-01", "date_to": "2026-09-30"},
    ).json()
    assert exact["statement_total"] == "6900.0000"

    # The bank's closing date drifts around the configured closing day: within 5 days either side still matches.
    for near in ("2026-09-25", "2026-09-28", "2026-10-05"):
        body = client.get(f"/accounts/{card.id}/summary", params={"date_from": "2026-09-01", "date_to": near}).json()
        assert body["statement_total"] == "6900.0000", near
    for far in ("2026-09-24", "2026-10-06"):
        body = client.get(f"/accounts/{card.id}/summary", params={"date_from": "2026-09-01", "date_to": far}).json()
        assert body["statement_total"] is None, far

    statement_retire_service.retire_statement(
        db_session, account_id=card.id, statement_id=stmt.id, note="duplicate", label="owner", request_id=None,
    )
    db_session.commit()
    after_retire = client.get(
        f"/accounts/{card.id}/summary", params={"date_from": "2026-09-01", "date_to": "2026-09-30"},
    ).json()
    assert after_retire["statement_total"] is None

    fx_card = _card(seed, db_session, name="Card B", currency="TWD")
    db_session.add(
        AccountStatement(
            account_id=fx_card.id, kind="card", currency="USD", period_start=SEP[0], period_end=SEP[1],
            statement_total=Decimal("250"), origin="import", mode="live",
        )
    )
    db_session.commit()
    other_currency = client.get(
        f"/accounts/{fx_card.id}/summary", params={"date_from": "2026-09-01", "date_to": "2026-09-30"},
    ).json()
    assert other_currency["statement_total"] is None

    bank = seed.account("Bank A", is_credit=False)
    db_session.commit()
    _submit(
        db_session, run, bank, [_line(1, date(2026, 9, 10), "Deposit A", 5000, kind="deposit")],
        kind="bank", period=SEP, opening=0,
    )
    non_credit = client.get(
        f"/accounts/{bank.id}/summary", params={"date_from": "2026-09-01", "date_to": "2026-09-30"},
    ).json()
    assert non_credit["statement_total"] is None



def test_accounts_debts_summary(client, db_session, seed):
    bank = seed.account("薪轉")
    jp = seed.account("日幣", currency="JPY")
    lender = seed.counterparty("範例銀行")
    friend = seed.counterparty("朋友")
    seed.entry(bank, "183000", kind="payable", counterparty_id=lender.id, name="信貸")
    seed.entry(bank, "5000", kind="payable", counterparty_id=friend.id, name="借")
    seed.entry(jp, "100000", kind="payable", counterparty_id=lender.id, name="日圓貸")  # no JPY rate cached
    seed.entry(bank, "-1200", kind="receivable", counterparty_id=friend.id, name="代墊")
    seed.entry(bank, "9000", kind="payable", counterparty_id=friend.id, name="已還", is_closed=True)
    db_session.commit()
    settled = seed.entry(bank, "3000", kind="payable", counterparty_id=friend.id, name="全還")  # fully settled
    seed.entry(bank, "-3000", kind="payable", settles_entry_id=settled.id, is_settlement=True, name="還款")
    partial = seed.entry(bank, "10000", kind="payable", counterparty_id=friend.id, name="還一半")  # open part 6000
    seed.entry(bank, "-4000", kind="payable", settles_entry_id=partial.id, is_settlement=True, name="還款")
    db_session.commit()
    body = client.get("/accounts/debts").json()
    assert body["main_currency"] == "TWD"
    assert body["payables"] == {"open_main": "194000.0000", "count": 4, "unconverted": [{"currency": "JPY", "amount": "100000.0000"}]}
    assert body["receivables"] == {"open_main": "1200.0000", "count": 1, "unconverted": []}


def test_debts_summary_lists_unconverted(client, db_session, seed):
    jp = seed.account("日幣", currency="JPY")
    seed.entry(jp, "100000", kind="payable", counterparty_id=seed.counterparty("x").id, name="日圓貸")
    db_session.commit()
    body = client.get("/accounts/debts").json()
    assert body["payables"]["open_main"] == "0.0000" and body["payables"]["count"] == 1 and body["payables"]["unconverted"][0]["currency"] == "JPY"


def test_debts_summary_converts_with_a_cached_rate(client, db_session, seed):
    jp = seed.account("日幣", currency="JPY")
    seed.entry(jp, "100000", kind="payable", counterparty_id=seed.counterparty("x").id, name="日圓貸")
    seed.fx(date(2026, 9, 30), "JPY", "TWD", "0.2")
    db_session.commit()
    body = client.get("/accounts/debts").json()
    assert body["payables"]["open_main"] == "20000.0000" and body["payables"]["unconverted"] == [] and body["payables"]["count"] == 1


@pytest.fixture
def scoped(monkeypatch):
    monkeypatch.setenv(auth.TOKENS_ENV, "adm:adm-token,wr:wr-token")
    monkeypatch.setenv(auth.SCOPES_ENV, "adm=read,write,admin; wr=read,write")


def test_admin_patch_sets_the_sources(client, db_session, scoped):
    account = _account(db_session, "測試券商")
    db_session.commit()
    admin = {"Authorization": "Bearer adm-token"}
    response = client.patch(f"/accounts/{account.id}", headers=admin, json={"settlement_source": "portfolio:cathay"})
    assert response.status_code == 200, response.text
    assert response.json()["settlement_source"] == "portfolio:cathay"
    body = client.get(f"/accounts/{account.id}", headers=admin).json()
    assert body["settlement_source"] == "portfolio:cathay" and body["valuation_source"] is None
    assert client.patch(f"/accounts/{account.id}", headers=admin, json={"valuation_source": "portfolio:x"}).status_code == 200
    body = client.get(f"/accounts/{account.id}", headers=admin).json()
    assert body["settlement_source"] == "portfolio:cathay" and body["valuation_source"] == "portfolio:x"


def test_patch_sources_needs_admin(client, db_session, scoped):
    account = _account(db_session, "測試券商")
    db_session.commit()
    write = {"Authorization": "Bearer wr-token"}
    assert client.patch(f"/accounts/{account.id}", headers=write, json={"settlement_source": "x"}).status_code == 403


def test_patch_refuses_an_unknown_settlement_source_and_clears_on_empty(client, db_session, scoped):
    account = _account(db_session, "測試券商")
    db_session.commit()
    admin = {"Authorization": "Bearer adm-token"}
    assert client.patch(f"/accounts/{account.id}", headers=admin, json={"settlement_source": "portfolio:cathy"}).status_code == 422
    assert client.patch(f"/accounts/{account.id}", headers=admin, json={"settlement_source": "portfolio:cathay"}).status_code == 200
    response = client.patch(f"/accounts/{account.id}", headers=admin, json={"settlement_source": ""})
    assert response.status_code == 200 and response.json()["settlement_source"] is None


def test_patch_sources_of_an_unknown_account_is_404(client, db_session, scoped):
    account = _account(db_session, "測試券商")
    db_session.commit()
    before = db_session.scalar(select(func.count(Account.id)))
    admin = {"Authorization": "Bearer adm-token"}
    response = client.patch(
        f"/accounts/{account.id + 100000}", headers=admin, json={"settlement_source": "portfolio:cathay"},
    )
    assert response.status_code == 404, response.text
    assert (response.json()["code"], response.json()["message"]) == (404, "account not found")
    assert db_session.scalar(select(func.count(Account.id))) == before


def test_patch_sources_with_an_empty_body_changes_nothing(client, db_session, scoped):
    account = _account(db_session, "測試券商")
    db_session.commit()
    admin = {"Authorization": "Bearer adm-token"}
    setup = client.patch(
        f"/accounts/{account.id}",
        headers=admin,
        json={"settlement_source": "portfolio:cathay", "valuation_source": "portfolio:x"},
    )
    assert setup.status_code == 200, setup.text
    response = client.patch(f"/accounts/{account.id}", headers=admin, json={})
    assert response.status_code == 200, response.text
    assert (response.json()["settlement_source"], response.json()["valuation_source"]) == (
        "portfolio:cathay", "portfolio:x",
    )
    body = client.get(f"/accounts/{account.id}", headers=admin).json()
    assert (body["settlement_source"], body["valuation_source"]) == ("portfolio:cathay", "portfolio:x")


def test_patch_null_clears_one_source_and_keeps_the_other(client, db_session, scoped):
    account = _account(db_session, "測試券商")
    db_session.commit()
    admin = {"Authorization": "Bearer adm-token"}
    setup = client.patch(
        f"/accounts/{account.id}",
        headers=admin,
        json={"settlement_source": "portfolio:cathay", "valuation_source": "portfolio:x"},
    )
    assert setup.status_code == 200, setup.text

    cleared_settlement = client.patch(f"/accounts/{account.id}", headers=admin, json={"settlement_source": None})
    assert cleared_settlement.status_code == 200, cleared_settlement.text
    assert (cleared_settlement.json()["settlement_source"], cleared_settlement.json()["valuation_source"]) == (
        None, "portfolio:x",
    )

    cleared_valuation = client.patch(f"/accounts/{account.id}", headers=admin, json={"valuation_source": None})
    assert cleared_valuation.status_code == 200, cleared_valuation.text
    assert (cleared_valuation.json()["settlement_source"], cleared_valuation.json()["valuation_source"]) == (None, None)
    body = client.get(f"/accounts/{account.id}", headers=admin).json()
    assert (body["settlement_source"], body["valuation_source"]) == (None, None)


def test_patch_refuses_a_settlement_source_in_a_currency_the_source_does_not_answer(client, db_session, scoped):
    """PR #234 review finding 1: Phase 1's `portfolio:cathay` feed is TWD only (`SOURCE_CURRENCIES`)."""
    account = _account(db_session, "美股交割", currency="USD")
    db_session.commit()
    admin = {"Authorization": "Bearer adm-token"}
    response = client.patch(f"/accounts/{account.id}", headers=admin, json={"settlement_source": "portfolio:cathay"})
    assert response.status_code == 422, response.text
    (error,) = response.json()["detail"]
    assert error["loc"] == ["settlement_source"] and error["msg"].startswith("currency_mismatch")
    assert client.get(f"/accounts/{account.id}", headers=admin).json()["settlement_source"] is None
    assert client.patch(f"/accounts/{account.id}", headers=admin, json={"settlement_source": None}).status_code == 200
    assert client.patch(f"/accounts/{account.id}", headers=admin, json={"valuation_source": "portfolio:x"}).status_code == 200


def test_put_refuses_a_currency_change_on_a_settlement_bound_account(client, db_session, seed):
    """PR #234 re-check finding 1, at the origin: an account carrying a `settlement_source` or `valuation_source`, or a
    key or value of `settlement.target_accounts`, keeps its currency (409 `currency_locked`), even without entries; a
    plain entry-less account may still change it."""
    bank, target = settlement_bank(seed, db_session)
    valued = seed.account("估值帳戶", valuation_source="portfolio:x")
    plain = seed.account("空帳戶")
    db_session.commit()
    bank_id, target_id, valued_id, plain_id = bank.id, target.id, valued.id, plain.id

    def put(account_id, name):
        return client.put(f"/accounts/{account_id}", json={"name": name, "currency": "USD"})

    for account_id, name in ((bank_id, "交割戶"), (target_id, "證券市值"), (valued_id, "估值帳戶")):
        response = put(account_id, name)
        assert response.status_code == 409, response.text
        assert response.json()["message"].startswith("currency_locked"), response.text
        assert client.get(f"/accounts/{account_id}").json()["currency"] == "TWD"
    assert client.put(f"/accounts/{bank_id}", json={"name": "交割戶改名", "currency": "TWD"}).status_code == 200
    changed = put(plain_id, "空帳戶")
    assert changed.status_code == 200 and changed.json()["currency"] == "USD"


# polish-reward-and-account-settings PR A2: `cash_equivalent` (1 點 = 1 元) on every account read; a PUT without it
# keeps it.
def test_cash_equivalent_defaults_false_and_is_listed(client, db_session):
    created = client.post("/accounts", json={"name": "測試現金點", "currency": "TWD"})
    assert created.status_code == 201, created.text
    assert created.json()["cash_equivalent"] is False
    assert [a["cash_equivalent"] for a in client.get("/accounts").json()] == [False]
    assert client.get(f"/accounts/{created.json()['id']}").json()["cash_equivalent"] is False


def test_put_sets_cash_equivalent(client, db_session):
    account_id = client.post("/accounts", json={"name": "測試現金點", "currency": "TWD"}).json()["id"]
    body = {"name": "測試現金點", "currency": "TWD"}
    on = client.put(f"/accounts/{account_id}", json={**body, "cash_equivalent": True}).json()
    assert on["cash_equivalent"] is True
    assert client.get("/accounts").json()[0]["cash_equivalent"] is True
    off = client.put(f"/accounts/{account_id}", json={**body, "cash_equivalent": False}).json()
    assert off["cash_equivalent"] is False


def test_put_without_the_field_keeps_it(client, db_session):
    account_id = client.post("/accounts", json={"name": "測試現金點", "currency": "TWD"}).json()["id"]
    client.put(f"/accounts/{account_id}", json={"name": "測試現金點", "currency": "TWD", "cash_equivalent": True})
    kept = client.put(f"/accounts/{account_id}", json={"name": "改名", "currency": "TWD"})
    assert kept.status_code == 200, kept.text
    assert (kept.json()["name"], kept.json()["cash_equivalent"]) == ("改名", True)
    created = client.post("/accounts", json={"name": "另一個", "currency": "TWD", "cash_equivalent": True})
    assert created.json()["cash_equivalent"] is True


# add-balance-alerts: `balance_alert_below` (提醒值) on every account read; `>= 0`; a PUT without the key keeps it,
# unless the same PUT changes `is_credit`.
BANK = {"name": "測試活存", "currency": "TWD"}


def _bank_with_alert(client, amount="5000") -> int:
    created = client.post("/accounts", json={**BANK, "balance_alert_below": amount})
    assert created.status_code == 201, created.text
    return created.json()["id"]


def test_balance_alert_defaults_to_null_and_round_trips(client, db_session):
    created = client.post("/accounts", json=BANK)
    assert created.status_code == 201, created.text
    account_id = created.json()["id"]
    assert created.json()["balance_alert_below"] is None

    saved = client.put(f"/accounts/{account_id}", json={**BANK, "balance_alert_below": 5000})
    assert saved.status_code == 200, saved.text
    assert saved.json()["balance_alert_below"] == "5000.0000"
    assert client.get(f"/accounts/{account_id}").json()["balance_alert_below"] == "5000.0000"
    assert [a["balance_alert_below"] for a in client.get("/accounts").json()] == ["5000.0000"]
    assert db_session.get(Account, account_id).balance_alert_below == Decimal("5000.0000")

    zero = client.put(f"/accounts/{account_id}", json={**BANK, "balance_alert_below": "0"})
    assert zero.json()["balance_alert_below"] == "0.0000"
    cleared = client.put(f"/accounts/{account_id}", json={**BANK, "balance_alert_below": None})
    assert cleared.status_code == 200 and cleared.json()["balance_alert_below"] is None


def test_balance_alert_is_accepted_on_create_for_both_kinds(client, db_session):
    assert client.get(f"/accounts/{_bank_with_alert(client, '1200.5')}").json()["balance_alert_below"] == "1200.5000"
    card = client.post("/accounts", json={
        "name": "測試信用卡", "currency": "TWD", "is_credit": True, "credit_limit": "100000", "balance_alert_below": "20000",
    })
    assert card.status_code == 201, card.text
    assert (card.json()["balance_alert_below"], card.json()["available_credit"]) == ("20000.0000", "100000.0000")


@pytest.mark.parametrize("amount", [-1, "-0.0001"])
def test_a_negative_balance_alert_is_rejected_naming_the_field(client, db_session, amount):
    account_id = _bank_with_alert(client)

    for refused in (
        client.put(f"/accounts/{account_id}", json={**BANK, "balance_alert_below": amount}),
        client.post("/accounts", json={"name": "另一個活存", "currency": "TWD", "balance_alert_below": amount}),
    ):
        assert refused.status_code == 422, refused.text
        assert {str(error["loc"][-1]) for error in refused.json()["detail"]} == {"balance_alert_below"}
    assert client.get(f"/accounts/{account_id}").json()["balance_alert_below"] == "5000.0000"
    assert [a["name"] for a in client.get("/accounts").json()] == ["測試活存"]


def test_put_without_the_balance_alert_keeps_it(client, db_session):
    account_id = _bank_with_alert(client)

    renamed = client.put(f"/accounts/{account_id}", json={"name": "改名活存", "currency": "TWD"})

    assert renamed.status_code == 200, renamed.text
    assert (renamed.json()["name"], renamed.json()["balance_alert_below"]) == ("改名活存", "5000.0000")


def test_balance_alert_is_cleared_when_is_credit_changes_without_it(client, db_session):
    account_id = _bank_with_alert(client)

    to_card = client.put(f"/accounts/{account_id}", json={**BANK, "is_credit": True, "credit_limit": "100000"})
    assert to_card.status_code == 200, to_card.text
    assert (to_card.json()["is_credit"], to_card.json()["balance_alert_below"]) == (True, None)

    # the other direction: a card's threshold does not become a bank account's
    client.put(f"/accounts/{account_id}", json={**BANK, "is_credit": True, "balance_alert_below": "20000"})
    to_bank = client.put(f"/accounts/{account_id}", json=BANK)
    assert (to_bank.json()["is_credit"], to_bank.json()["balance_alert_below"]) == (False, None)


def test_balance_alert_set_in_the_request_that_changes_is_credit_is_kept(client, db_session):
    account_id = _bank_with_alert(client)

    to_card = client.put(
        f"/accounts/{account_id}",
        json={**BANK, "is_credit": True, "credit_limit": "100000", "balance_alert_below": "20000"},
    )

    assert to_card.status_code == 200, to_card.text
    assert (to_card.json()["is_credit"], to_card.json()["balance_alert_below"]) == (True, "20000.0000")
    # and an explicit null in such a request clears it, as in any other
    to_bank = client.put(f"/accounts/{account_id}", json={**BANK, "balance_alert_below": None})
    assert (to_bank.json()["is_credit"], to_bank.json()["balance_alert_below"]) == (False, None)


def test_balance_alert_does_not_change_available_credit_or_balance(client, db_session):
    card = _account(db_session, "測試信用卡", opening="-30000")
    card.is_credit, card.credit_limit, card.balance_alert_below = True, Decimal("100000"), Decimal("80000")
    db_session.commit()

    body = client.get(f"/accounts/{card.id}").json()

    assert (body["balance"], body["available_credit"], body["balance_alert_below"]) == (
        "-30000.0000", "70000.0000", "80000.0000",
    )


# add-pinned-accounts-categories: `is_pinned` (釘選) on every account read, false by default; only
# `PUT /accounts/{id}/pin` sets it, with `write`, and that write leaves `settings_locally_edited` alone.
PIN_WRITE = {"Authorization": "Bearer wr-token"}


@pytest.fixture
def pin_scoped(monkeypatch):
    monkeypatch.setenv(auth.TOKENS_ENV, "adm:adm-token,wr:wr-token,rd:rd-token")
    monkeypatch.setenv(auth.SCOPES_ENV, "adm=read,write,admin; wr=read,write; rd=read")


def test_account_pin_defaults_to_false_and_round_trips(client, db_session):
    account = _account(db_session, "0000 測試活存")
    other = _account(db_session, "0000 測試錢包")
    db_session.commit()
    assert client.get(f"/accounts/{account.id}").json()["is_pinned"] is False

    pinned = client.put(f"/accounts/{account.id}/pin", json={"pinned": True})
    assert pinned.status_code == 200, pinned.text
    assert (pinned.json()["id"], pinned.json()["is_pinned"]) == (account.id, True)
    assert client.get(f"/accounts/{account.id}").json()["is_pinned"] is True
    assert {a["name"]: a["is_pinned"] for a in client.get("/accounts").json()} == {
        "0000 測試活存": True, "0000 測試錢包": False,
    }
    db_session.expire_all()
    assert (db_session.get(Account, account.id).is_pinned, db_session.get(Account, other.id).is_pinned) == (True, False)

    # the body carries the wanted state, so a repeat changes nothing
    assert client.put(f"/accounts/{account.id}/pin", json={"pinned": True}).json()["is_pinned"] is True
    unpinned = client.put(f"/accounts/{account.id}/pin", json={"pinned": False})
    assert unpinned.status_code == 200 and unpinned.json()["is_pinned"] is False


@pytest.mark.parametrize("locally_edited", [False, True])
def test_account_pin_does_not_touch_the_locally_edited_flag(client, db_session, locally_edited):
    account = _account(db_session, "0000 測試活存")
    account.settings_locally_edited = locally_edited
    db_session.commit()

    for wanted in (True, False):
        body = client.put(f"/accounts/{account.id}/pin", json={"pinned": wanted}).json()
        assert (body["is_pinned"], body["settings_locally_edited"]) == (wanted, locally_edited)
    db_session.expire_all()
    assert db_session.get(Account, account.id).settings_locally_edited is locally_edited


def _whole_row(db, table: str, row_id: int) -> dict:
    return dict(db.execute(text(f"SELECT * FROM {table} WHERE id = :id"), {"id": row_id}).mappings().one())


def test_account_pin_changes_is_pinned_and_no_other_column(client, db_session):
    """The toggle writes one column. `updated_at` (TimestampMixin, `onupdate=now()`) is the one a plain ORM write would
    move, so the row starts with an old, fixed timestamp and the WHOLE row is compared, not a list of chosen fields."""
    group = AccountGroup(name="0000 測試群組", sort_order=1)
    db_session.add(group)
    db_session.flush()
    account = _account(db_session, "0000 測試活存")
    account.group_id, account.note, account.settings_locally_edited, account.moze_id = group.id, "0000 備註", True, "0000-acct"
    db_session.flush()
    old = datetime(2020, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    db_session.execute(
        text("UPDATE account SET created_at = :old, updated_at = :old WHERE id = :id"), {"old": old, "id": account.id})
    db_session.commit()
    before = _whole_row(db_session, "account", account.id)
    assert (before["updated_at"], before["is_pinned"]) == (old, False)

    for wanted in (True, True, False):
        answer = client.put(f"/accounts/{account.id}/pin", json={"pinned": wanted})
        assert answer.status_code == 200 and answer.json()["is_pinned"] is wanted
        db_session.rollback()  # a fresh read, not this session's earlier snapshot
        assert _whole_row(db_session, "account", account.id) == {**before, "is_pinned": wanted}
    # the ordinary account save still moves the timestamp: the pin route is the exception, not the column
    client.put(f"/accounts/{account.id}", json={"name": "0000 改名活存", "currency": "TWD"})
    db_session.rollback()
    assert _whole_row(db_session, "account", account.id)["updated_at"] > old


def test_account_save_keeps_the_pin_and_cannot_set_it(client, db_session):
    account = _account(db_session, "0000 測試活存")
    db_session.commit()
    client.put(f"/accounts/{account.id}/pin", json={"pinned": True})

    saved = client.put(f"/accounts/{account.id}", json={"name": "0000 改名活存", "currency": "TWD"})
    assert saved.status_code == 200 and (saved.json()["name"], saved.json()["is_pinned"]) == ("0000 改名活存", True)
    # `is_pinned` in the account body is not a field of the account write: it is ignored
    again = client.put(f"/accounts/{account.id}", json={"name": "0000 改名活存", "currency": "TWD", "is_pinned": False})
    assert again.status_code == 200 and again.json()["is_pinned"] is True
    created = client.post("/accounts", json={"name": "0000 新帳戶", "currency": "TWD", "is_pinned": True})
    assert created.status_code == 201 and created.json()["is_pinned"] is False


def test_an_archived_account_keeps_its_pin(client, db_session):
    account = _account(db_session, "0000 測試活存")
    db_session.commit()
    client.put(f"/accounts/{account.id}/pin", json={"pinned": True})

    archived = client.put(f"/accounts/{account.id}", json={"name": "0000 測試活存", "currency": "TWD", "is_archived": True})
    assert (archived.json()["is_archived"], archived.json()["is_pinned"]) == (True, True)
    assert client.get("/accounts").json() == []
    assert [a["is_pinned"] for a in client.get("/accounts", params={"include_archived": True}).json()] == [True]


def test_account_pin_of_an_unknown_or_deleted_account_is_404(client, db_session):
    account = _account(db_session, "0000 測試活存")
    db_session.commit()
    assert client.put(f"/accounts/{account.id + 999}/pin", json={"pinned": True}).status_code == 404
    assert client.delete(f"/accounts/{account.id}").status_code == 204
    assert client.put(f"/accounts/{account.id}/pin", json={"pinned": True}).status_code == 404


@pytest.mark.parametrize("body", [{}, {"pinned": None}, {"pinned": "yes"}, {"pinned": 1}, {"pinned": True, "x": 1}])
def test_account_pin_refuses_a_body_that_is_not_one_boolean(client, db_session, body):
    account = _account(db_session, "0000 測試活存")
    db_session.commit()
    assert client.put(f"/accounts/{account.id}/pin", json=body).status_code == 422
    assert client.get(f"/accounts/{account.id}").json()["is_pinned"] is False


def test_account_pin_needs_write_and_read_is_refused(client, db_session, pin_scoped):
    account = _account(db_session, "0000 測試活存")
    db_session.commit()
    read = {"Authorization": "Bearer rd-token"}

    refused = client.put(f"/accounts/{account.id}/pin", headers=read, json={"pinned": True})
    assert refused.status_code == 403 and refused.json()["message"] == "scope"
    assert client.get(f"/accounts/{account.id}", headers=read).json()["is_pinned"] is False
    allowed = client.put(f"/accounts/{account.id}/pin", headers=PIN_WRITE, json={"pinned": True})
    assert allowed.status_code == 200 and allowed.json()["is_pinned"] is True
    assert client.put(f"/accounts/{account.id}/pin", json={"pinned": False}).status_code in (401, 403)
