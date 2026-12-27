"""Settings CRUD: account validation and flags, shared credit limits, groups, category tree, projects, counterparties."""

import uuid

from decimal import Decimal

import pytest
from sqlalchemy import text

from app import auth
from app.models import Account, Category
from tests.integration.statement_fixtures import run  # noqa: F401  (fixture)


def _account_body(**fields) -> dict:
    body = {"name": "新帳戶", "currency": "TWD"}
    body.update(fields)
    return body


def _error_fields(response) -> set[str]:
    return {str(error["loc"][-1]) for error in response.json()["detail"]}


def _category(client, name, kind="expense", **fields) -> dict:
    response = client.post("/categories", json={"kind": kind, "name": name, **fields})
    assert response.status_code == 201, response.text
    return response.json()


# --- accounts ---------------------------------------------------------------


def test_create_account_returns_detail_and_sets_the_local_flag(client, db_session):
    response = client.post(
        "/accounts", json=_account_body(icon="👛", note="日常", closing_day=25, fx_fee_pct="1.5", fx_fee_rounding="round")
    )

    assert response.status_code == 201
    body = response.json()
    assert (body["name"], body["currency"], body["closing_day"], body["icon"], body["note"]) == (
        "新帳戶", "TWD", 25, "👛", "日常",
    )
    assert body["settings_locally_edited"] is True


def test_credit_only_fields_need_is_credit(client, db_session):
    # Spec: "Credit fields require the credit flag".
    refused = client.post("/accounts", json=_account_body(credit_limit="300000"))
    credit = client.post(
        "/accounts",
        json=_account_body(name="信用卡", is_credit=True, credit_limit="300000", due_rule="fixed_day", due_value=15, closing_day=25),
    )

    assert refused.status_code == 422 and _error_fields(refused) == {"credit_limit"}
    assert credit.status_code == 201
    assert client.post("/accounts", json=_account_body(name="半套", is_credit=True, due_rule="fixed_day")).status_code == 422


def test_closing_day_must_be_1_to_31(client, db_session):
    for day in (0, 32):
        response = client.post("/accounts", json=_account_body(closing_day=day))
        assert response.status_code == 422 and "closing_day" in _error_fields(response)


def test_combined_account_rules(client, db_session, seed):
    x = seed.account("X", is_credit=True)
    y = seed.account("Y", is_credit=True)
    archived = seed.account("舊卡", is_credit=True, is_archived=True)
    db_session.commit()
    x_id, y_id, archived_id = x.id, y.id, archived.id

    def put(account_id, name, **fields):
        return client.put(f"/accounts/{account_id}", json=_account_body(name=name, is_credit=True, **fields))

    self_ref = put(x_id, "X", combined_account_id=x_id)
    to_archived = put(x_id, "X", combined_account_id=archived_id)
    ok = put(x_id, "X", combined_account_id=y_id)
    cycle = put(y_id, "Y", combined_account_id=x_id)  # Spec: "Master account cycle refused".
    not_credit = client.put(f"/accounts/{y_id}", json=_account_body(name="Y", combined_account_id=x_id))

    assert self_ref.status_code == 422 and _error_fields(self_ref) == {"combined_account_id"}
    assert to_archived.status_code == 422 and _error_fields(to_archived) == {"combined_account_id"}
    assert ok.status_code == 200 and ok.json()["combined_account_id"] == y_id
    assert cycle.status_code == 422 and _error_fields(cycle) == {"combined_account_id"}
    assert not_credit.status_code == 422 and _error_fields(not_credit) == {"combined_account_id"}


def test_sub_card_under_an_archived_master_can_still_be_edited(client, db_session, seed):
    master = seed.account("主卡", is_credit=True)
    sub = seed.account("副卡", is_credit=True, combined_account_id=master.id)
    bank = seed.account("銀行")
    db_session.flush()
    sub.auto_pay_account_id = bank.id
    master.is_archived, bank.is_archived = True, True
    db_session.commit()
    sub_id, master_id, bank_id = sub.id, master.id, bank.id

    renamed = client.put(
        f"/accounts/{sub_id}",
        json=_account_body(name="副卡 改名", is_credit=True, combined_account_id=master_id, auto_pay_account_id=bank_id),
    )

    assert renamed.status_code == 200, renamed.text
    assert (renamed.json()["name"], renamed.json()["combined_account_id"]) == ("副卡 改名", master_id)


def test_archived_auto_pay_account_is_refused(client, db_session, seed):
    card = seed.account("信用卡", is_credit=True)
    old_bank = seed.account("舊銀行", is_archived=True)
    db_session.commit()
    card_id, old_bank_id = card.id, old_bank.id

    created = client.post("/accounts", json=_account_body(name="新卡", is_credit=True, auto_pay_account_id=old_bank_id))
    updated = client.put(f"/accounts/{card_id}", json=_account_body(name="信用卡", is_credit=True, auto_pay_account_id=old_bank_id))

    assert created.status_code == 422 and _error_fields(created) == {"auto_pay_account_id"}
    assert updated.status_code == 422 and _error_fields(updated) == {"auto_pay_account_id"}


def test_currency_frozen_once_entries_exist(client, db_session, seed):
    # Spec: "Currency frozen once entries exist".
    twd = seed.account("台幣帳戶")
    for amount in ("-1", "-2", "-3"):
        seed.entry(twd, amount)
    empty = seed.account("空帳戶")
    db_session.commit()

    frozen = client.put(f"/accounts/{twd.id}", json=_account_body(name="台幣帳戶", currency="JPY"))
    changed = client.put(f"/accounts/{empty.id}", json=_account_body(name="空帳戶", currency="JPY"))

    assert frozen.status_code == 422 and _error_fields(frozen) == {"currency"}
    assert changed.status_code == 200 and changed.json()["currency"] == "JPY"


def test_account_names_stay_unique(client, db_session, seed):
    seed.account("錢包")
    db_session.commit()

    response = client.post("/accounts", json=_account_body(name="錢包"))

    assert response.status_code == 422 and _error_fields(response) == {"name"}


def test_put_sets_the_local_flag_and_reset_clears_it(client, db_session, seed):
    imported = seed.account("MOZE 帳戶", moze_id="acc-9")
    seed.entry(imported, "-5", source="moze_backup", moze_id="rec-1")
    db_session.commit()
    account_id = imported.id

    edited = client.put(f"/accounts/{account_id}", json=_account_body(name="MOZE 帳戶", icon="💳", note="主要"))
    reset = client.post(f"/accounts/{account_id}/reset-settings-flag")

    assert edited.status_code == 200
    assert (edited.json()["icon"], edited.json()["note"], edited.json()["settings_locally_edited"]) == ("💳", "主要", True)
    assert reset.status_code == 200 and reset.json()["settings_locally_edited"] is False
    assert client.post("/accounts/999999/reset-settings-flag").status_code == 404


def test_account_with_entries_cannot_be_deleted(client, db_session, seed):
    # Spec: "Archive instead of delete".
    used = seed.account("用過")
    for _ in range(12):
        seed.entry(used, "-1")
    unused = seed.account("沒用過")
    db_session.commit()
    used_id, unused_id = used.id, unused.id

    refused = client.delete(f"/accounts/{used_id}")

    assert refused.status_code == 409 and "is_archived" in refused.json()["message"]
    assert client.delete(f"/accounts/{unused_id}").status_code == 204
    assert client.get(f"/accounts/{unused_id}").status_code == 404


def test_account_referenced_by_auto_pay_cannot_be_deleted(client, db_session, seed, run):
    # A skipped auto-pay row keeps both accounts referenced (FK RESTRICT): 409, not an IntegrityError 500.
    from datetime import date

    from app.models import StatementAutoPay
    from tests.integration.statement_fixtures import SEP, _card, _line, _submit

    bank = seed.account("扣款戶")
    card = _card(seed, db_session, "卡", auto_pay_account_id=bank.id)
    stmt, _, _ = _submit(db_session, run, card, [_line(1, date(2026, 9, 3), "全聯", 580)], period=SEP,
                         due_date=date(2026, 10, 24))
    db_session.add(StatementAutoPay(statement_id=stmt.id, card_account_id=card.id, pay_account_id=bank.id,
                                    amount=Decimal("580"), due_date=date(2026, 10, 24), pay_date=date(2026, 10, 27),
                                    status="skipped", reason="over_cap", settings_version=1))
    db_session.commit()
    bank_id, card_id = bank.id, card.id

    for account_id in (bank_id, card_id):
        refused = client.delete(f"/accounts/{account_id}")
        assert refused.status_code == 409, refused.text
        assert "auto-pay" in refused.json()["message"] and "is_archived" in refused.json()["message"]
    db_session.expire_all()
    assert db_session.get(Account, card_id).auto_pay_account_id == bank_id  # nothing cleared


# --- shared credit limit (額度共用) -----------------------------------------------


def _card_body(name, **fields) -> dict:
    return _account_body(name=name, is_credit=True, **fields)


def _sharing_ids(db_session, *account_ids) -> list:
    db_session.expire_all()
    return [db_session.get(Account, account_id).credit_sharing_id for account_id in account_ids]


def test_sharing_members_add_an_account_to_the_set(client, db_session, seed):
    shared = uuid.uuid4()
    a = seed.account("A", is_credit=True, credit_sharing_id=shared)
    b = seed.account("B", is_credit=True, credit_sharing_id=shared)
    c = seed.account("C", is_credit=True)
    cash = seed.account("現金")
    db_session.commit()
    a_id, b_id, c_id, cash_id = a.id, b.id, c.id, cash.id

    added = client.put(f"/accounts/{a_id}", json=_card_body("A", credit_sharing_members=[b_id, c_id]))
    refused = [
        client.put(f"/accounts/{a_id}", json=_card_body("A", credit_sharing_members=[a_id])),
        client.put(f"/accounts/{a_id}", json=_card_body("A", credit_sharing_members=[cash_id])),
        client.put(f"/accounts/{a_id}", json=_card_body("A", credit_sharing_members=[999999])),
        client.put(f"/accounts/{cash_id}", json=_account_body(name="現金", credit_sharing_members=[a_id])),
    ]

    assert added.status_code == 200
    assert (added.json()["credit_sharing_id"], added.json()["credit_sharing_members"]) == (str(shared), [b_id, c_id])
    assert _sharing_ids(db_session, a_id, b_id, c_id, cash_id) == [shared, shared, shared, None]
    assert client.get(f"/accounts/{c_id}").json()["credit_sharing_members"] == [a_id, b_id]
    for response in refused:
        assert response.status_code == 422 and _error_fields(response) == {"credit_sharing_members"}


def test_sharing_members_remove_an_account_from_the_set(client, db_session, seed):
    a, b, c = (seed.account(name, is_credit=True) for name in ("A", "B", "C"))
    db_session.commit()
    a_id, b_id, c_id = a.id, b.id, c.id

    created = client.put(f"/accounts/{a_id}", json=_card_body("A", credit_sharing_members=[b_id, c_id]))
    removed = client.put(f"/accounts/{a_id}", json=_card_body("A", credit_sharing_members=[b_id]))

    assert created.status_code == 200 and created.json()["credit_sharing_id"] is not None
    shared = uuid.UUID(created.json()["credit_sharing_id"])
    assert removed.status_code == 200 and removed.json()["credit_sharing_members"] == [b_id]
    assert _sharing_ids(db_session, a_id, b_id, c_id) == [shared, shared, None]
    assert client.get(f"/accounts/{c_id}").json()["credit_sharing_members"] == []
    assert client.get(f"/accounts/{b_id}").json()["credit_sharing_members"] == [a_id]


def test_empty_sharing_members_leave_the_set(client, db_session, seed):
    shared = uuid.uuid4()
    a, b, c = (seed.account(name, is_credit=True, credit_sharing_id=shared) for name in ("A", "B", "C"))
    db_session.commit()
    a_id, b_id, c_id = a.id, b.id, c.id

    left = client.put(f"/accounts/{a_id}", json=_card_body("A", credit_sharing_members=[]))
    untouched = client.put(f"/accounts/{b_id}", json=_card_body("B", credit_sharing_id=str(shared)))

    assert left.status_code == 200
    assert (left.json()["credit_sharing_id"], left.json()["credit_sharing_members"]) == (None, [])
    assert untouched.status_code == 200 and untouched.json()["credit_sharing_members"] == [c_id]
    assert _sharing_ids(db_session, a_id, b_id, c_id) == [None, shared, shared]


def test_sharing_edit_marks_every_touched_account(client, db_session, seed):
    # Plan review round 2: a re-import must keep the local sharing on the members too, not only on the edited card.
    shared = uuid.uuid4()
    a, b, c = (
        seed.account(name, is_credit=True, credit_sharing_id=shared, settings_locally_edited=False)
        for name in ("A", "B", "C")
    )
    d = seed.account("D", is_credit=True, settings_locally_edited=False)
    db_session.commit()
    a_id, b_id, c_id, d_id = a.id, b.id, c.id, d.id

    response = client.put(f"/accounts/{a_id}", json=_card_body("A", credit_sharing_members=[b_id, d_id]))

    assert response.status_code == 200
    assert _sharing_ids(db_session, a_id, b_id, c_id, d_id) == [shared, shared, None, shared]
    flags = [db_session.get(Account, i).settings_locally_edited for i in (a_id, b_id, c_id, d_id)]
    assert flags == [True, False, True, True]  # A edited, B unchanged, C removed, D added


def test_account_detail_keeps_as_of_after_sharing_fields(client, db_session, seed):
    # Plan review round 3: Task 4's router calls get_account(db, account_id, as_of=as_of) on every request.
    shared = uuid.uuid4()
    a = seed.account("A", is_credit=True, credit_sharing_id=shared)
    b = seed.account("B", is_credit=True, credit_sharing_id=shared)
    db_session.commit()
    a_id, b_id = a.id, b.id

    response = client.get(f"/accounts/{a_id}", params={"as_of": "2026-09-01"})

    assert response.status_code == 200
    assert response.json()["credit_sharing_members"] == [b_id]


# --- account groups ------------------------------------------------------------


def test_account_groups_crud_order_and_delete_rule(client, db_session, seed):
    # Spec: "Group with accounts cannot be deleted".
    card = client.post("/account-groups", json={"name": "信用卡"}).json()
    cash = client.post("/account-groups", json={"name": "現金", "sort_order": 1}).json()
    duplicate = client.post("/account-groups", json={"name": "現金"})
    for index in range(3):
        seed.account(f"卡{index}", group_id=card["id"])
    db_session.commit()

    refused = client.delete(f"/account-groups/{card['id']}")
    ordered = client.put("/account-groups/order", json={"ids": [cash["id"], card["id"]]})
    renamed = client.put(f"/account-groups/{cash['id']}", json={"name": "現金與錢包", "sort_order": 0})

    assert duplicate.status_code == 422 and _error_fields(duplicate) == {"name"}
    assert refused.status_code == 409
    assert [group["name"] for group in ordered.json()] == ["現金", "信用卡"]
    assert renamed.status_code == 200 and renamed.json()["name"] == "現金與錢包"
    assert [group["name"] for group in client.get("/account-groups").json()] == ["現金與錢包", "信用卡"]
    assert client.delete(f"/account-groups/{cash['id']}").status_code == 204
    assert client.put("/account-groups/order", json={"ids": [999999]}).status_code == 422


# --- categories ------------------------------------------------------------------


def test_category_tree_inherits_icon_and_colour(client, db_session):
    # Spec: "Sub-category inherits icon and colour" and "Same sub-category name under different main categories".
    food = _category(client, "飲食", icon="🍜", color="#f0cd92")
    social = _category(client, "社交", sort_order=1)
    lunch = _category(client, "午餐", parent_id=food["id"])
    _category(client, "午餐", parent_id=social["id"])

    tree = client.get("/categories", params={"kind": "expense"}).json()

    assert (lunch["icon"], lunch["color"]) == ("🍜", "#f0cd92")
    assert [(main["name"], [child["name"] for child in main["children"]]) for main in tree] == [
        ("飲食", ["午餐"]), ("社交", ["午餐"]),
    ]
    assert (tree[0]["children"][0]["icon"], tree[0]["children"][0]["color"]) == ("🍜", "#f0cd92")
    assert (tree[1]["children"][0]["icon"], tree[1]["children"][0]["parent_id"]) == (None, social["id"])
    assert client.get("/categories", params={"kind": "income"}).json() == []


def test_category_write_rules(client, db_session):
    food = _category(client, "飲食")
    lunch = _category(client, "午餐", parent_id=food["id"])

    third_level = client.post("/categories", json={"kind": "expense", "name": "便當", "parent_id": lunch["id"]})
    system_kind = client.post("/categories", json={"kind": "fee", "name": "其他費用"})
    duplicate = client.post("/categories", json={"kind": "expense", "name": "飲食"})
    wrong_parent = client.post("/categories", json={"kind": "income", "name": "獎金", "parent_id": food["id"]})
    hidden = client.put(
        f"/categories/{lunch['id']}", json={"kind": "expense", "name": "午餐", "parent_id": food["id"], "is_hidden": True}
    )
    kind_change = client.put(f"/categories/{lunch['id']}", json={"kind": "income", "name": "午餐"})
    demote_parent = client.put(
        f"/categories/{food['id']}", json={"kind": "expense", "name": "飲食", "parent_id": _category(client, "其他")["id"]}
    )

    assert _error_fields(third_level) == {"parent_id"}
    assert _error_fields(system_kind) == {"kind"}
    assert _error_fields(duplicate) == {"name"}
    assert _error_fields(wrong_parent) == {"parent_id"}
    assert hidden.status_code == 200 and hidden.json()["is_hidden"] is True
    assert _error_fields(kind_change) == {"kind"}
    assert _error_fields(demote_parent) == {"parent_id"}


def test_category_delete_only_when_unused(client, db_session, seed):
    food = _category(client, "飲食")
    lunch = _category(client, "午餐", parent_id=food["id"])
    snack = _category(client, "點心")
    seed.entry(seed.account(), "-100", category_id=lunch["id"])
    db_session.commit()

    assert client.delete(f"/categories/{lunch['id']}").status_code == 409
    assert client.delete(f"/categories/{food['id']}").status_code == 409
    assert client.delete(f"/categories/{snack['id']}").status_code == 204
    assert client.delete(f"/categories/{snack['id']}").status_code == 404


def test_categories_reorder(client, db_session):
    first, second, third = (_category(client, name)["id"] for name in ("甲", "乙", "丙"))

    response = client.put("/categories/order", json={"ids": [third, first, second]})

    assert response.status_code == 200
    assert [main["id"] for main in client.get("/categories", params={"kind": "expense"}).json()] == [third, first, second]
    assert client.put("/categories/order", json={"ids": [999999]}).status_code == 422


# --- projects ----------------------------------------------------------------------


def test_projects_crud_and_delete_rule(client, db_session, seed):
    trip = client.post("/projects", json={"name": "日本行"}).json()
    life = client.post("/projects", json={"name": "生活", "sort_order": 1}).json()
    duplicate = client.post("/projects", json={"name": "生活"})
    archived = client.put(f"/projects/{trip['id']}", json={"name": "日本行", "is_archived": True})
    seed.entry(seed.account(), "-1", project_id=life["id"])
    db_session.commit()

    assert duplicate.status_code == 422 and _error_fields(duplicate) == {"name"}
    assert archived.status_code == 200 and archived.json()["is_archived"] is True
    assert [project["name"] for project in client.get("/projects").json()] == ["生活", "日本行"]
    assert client.delete(f"/projects/{life['id']}").status_code == 409
    assert client.delete(f"/projects/{trip['id']}").status_code == 204


def test_project_exclude_from_reports_round_trip(client):
    created = client.post("/projects", json={"name": "報表外"})
    assert created.status_code == 201 and created.json()["exclude_from_reports"] is False
    project_id = created.json()["id"]
    updated = client.put(f"/projects/{project_id}", json={"name": "報表外", "exclude_from_reports": True})
    assert updated.status_code == 200 and updated.json()["exclude_from_reports"] is True
    listed = {project["id"]: project for project in client.get("/projects").json()}
    assert listed[project_id]["exclude_from_reports"] is True


# --- counterparties ------------------------------------------------------------------


def test_counterparty_open_amounts_per_currency(client, db_session, seed):
    # Spec: "Open amount per counterparty" and "Currencies kept apart".
    card, wallet, yen = seed.account("卡"), seed.account("錢包"), seed.account("日幣", currency="JPY")
    alan, bob = seed.counterparty("Alan"), seed.counterparty("Bob")
    loan = seed.entry(card, "-420", kind="receivable", counterparty_id=alan.id)
    seed.entry(wallet, "200", kind="receivable", counterparty_id=alan.id, settles_entry_id=loan.id, is_settlement=True)
    seed.entry(wallet, "-50", kind="expense")
    db_session.commit()
    alan_id = alan.id

    first = {row["name"]: row for row in client.get("/counterparties").json()}
    seed.entry(yen, "1000", kind="payable", counterparty_id=alan_id)
    db_session.commit()
    second = {row["name"]: row for row in client.get("/counterparties").json()}

    assert first["Alan"]["open_amounts"] == [{"currency": "TWD", "amount": "220.0000"}]
    assert first["Bob"]["open_amounts"] == []
    assert second["Alan"]["open_amounts"] == [
        {"currency": "JPY", "amount": "-1000.0000"}, {"currency": "TWD", "amount": "220.0000"},
    ]


def test_counterparty_open_amounts_leave_out_closed_debts_and_their_settlements(client, db_session, seed):
    wallet, alan = seed.account("錢包"), seed.counterparty("Alan")
    closed = seed.entry(wallet, "-420", kind="receivable", counterparty_id=alan.id)
    closed.is_closed = True
    seed.entry(wallet, "400", kind="receivable", counterparty_id=alan.id, settles_entry_id=closed.id, is_settlement=True)
    seed.entry(wallet, "-100", kind="receivable", counterparty_id=alan.id)
    db_session.commit()

    rows = {row["name"]: row for row in client.get("/counterparties").json()}
    assert rows["Alan"]["open_amounts"] == [{"currency": "TWD", "amount": "100.0000"}]


def test_counterparty_collection_in_another_currency_nets_in_the_debts_currency(client, db_session, seed):
    card, wallet, bea = seed.account("美卡", currency="USD"), seed.account("錢包"), seed.counterparty("Bea")
    debt = seed.entry(card, "-20", kind="receivable", counterparty_id=bea.id)
    seed.entry(wallet, "640", kind="receivable", counterparty_id=bea.id, settles_entry_id=debt.id, is_settlement=True,
               original_amount=Decimal("20"), original_currency="USD")
    db_session.commit()

    rows = {row["name"]: row for row in client.get("/counterparties").json()}
    assert rows["Bea"]["open_amounts"] == []


def test_counterparty_imported_link_across_currencies_without_an_original_amount_regression_guard(
    client, db_session, seed
):
    """Regression guard (already true before the change): a link across currencies carrying no original amount nets
    nothing, and the settlement's own TWD amount stays out of the TWD bucket."""
    card, wallet, bea = seed.account("美卡", currency="USD"), seed.account("錢包"), seed.counterparty("Bea")
    debt = seed.entry(card, "-20", kind="receivable", counterparty_id=bea.id)
    seed.entry(wallet, "100", kind="receivable", counterparty_id=bea.id, settles_entry_id=debt.id, is_settlement=True)
    db_session.commit()

    rows = {row["name"]: row for row in client.get("/counterparties").json()}
    assert rows["Bea"]["open_amounts"] == [{"currency": "USD", "amount": "20.0000"}]


def test_counterparty_mixed_currency_settlements_net_in_the_debts_currency(client, db_session, seed):
    """Coverage guard: expected to pass on the current code (no behaviour change). A USD debt settled partly in USD
    and partly in TWD (stating its USD worth) nets both in USD; an exact total leaves nothing open."""
    card, wallet = seed.account("美卡", currency="USD"), seed.account("錢包")
    cyd, dee = seed.counterparty("Cyd"), seed.counterparty("Dee")
    for who, twd_worth in ((cyd, "15"), (dee, "14")):
        debt = seed.entry(card, "-20", kind="receivable", counterparty_id=who.id)
        seed.entry(card, "5", kind="receivable", counterparty_id=who.id, settles_entry_id=debt.id, is_settlement=True)
        seed.entry(wallet, "480", kind="receivable", counterparty_id=who.id, settles_entry_id=debt.id,
                   is_settlement=True, original_amount=Decimal(twd_worth), original_currency="USD")
    db_session.commit()

    rows = {row["name"]: row for row in client.get("/counterparties").json()}
    assert rows["Cyd"]["open_amounts"] == []
    assert rows["Dee"]["open_amounts"] == [{"currency": "USD", "amount": "1.0000"}]


def test_counterparty_closed_cross_currency_debt_and_its_settlement_stay_out(client, db_session, seed):
    card, wallet, bea = seed.account("美卡", currency="USD"), seed.account("錢包"), seed.counterparty("Bea")
    debt = seed.entry(card, "-20", kind="receivable", counterparty_id=bea.id)
    debt.is_closed = True
    seed.entry(wallet, "640", kind="receivable", counterparty_id=bea.id, settles_entry_id=debt.id, is_settlement=True,
               original_amount=Decimal("20"), original_currency="USD")
    db_session.commit()

    rows = {row["name"]: row for row in client.get("/counterparties").json()}
    assert rows["Bea"]["open_amounts"] == []


def test_counterparty_unlinked_settlement_keeps_its_own_currency(client, db_session, seed):
    card, wallet, bea = seed.account("美卡", currency="USD"), seed.account("錢包"), seed.counterparty("Bea")
    seed.entry(card, "-20", kind="receivable", counterparty_id=bea.id)
    seed.entry(wallet, "300", kind="receivable", counterparty_id=bea.id, is_settlement=True)
    db_session.commit()

    rows = {row["name"]: row for row in client.get("/counterparties").json()}
    assert rows["Bea"]["open_amounts"] == [
        {"currency": "TWD", "amount": "-300.0000"}, {"currency": "USD", "amount": "20.0000"},
    ]


def test_counterparty_open_count_counts_open_debt_originals(client, db_session, seed):
    wallet = seed.account("錢包")
    alan, bob, cy = seed.counterparty("Alan"), seed.counterparty("Bob"), seed.counterparty("Cy")
    # Alan: a netting pair (lent 100, borrowed 100) counts 2 although open_amounts nets to nothing.
    seed.entry(wallet, "-100", kind="receivable", counterparty_id=alan.id)
    seed.entry(wallet, "100", kind="payable", counterparty_id=alan.id)
    # Bob: a fully settled loan, and a closed one with a partial settlement: nothing open.
    settled = seed.entry(wallet, "-300", kind="receivable", counterparty_id=bob.id)
    seed.entry(wallet, "300", kind="receivable", counterparty_id=bob.id, settles_entry_id=settled.id, is_settlement=True)
    closed = seed.entry(wallet, "-420", kind="receivable", counterparty_id=bob.id)
    closed.is_closed = True
    seed.entry(wallet, "400", kind="receivable", counterparty_id=bob.id, settles_entry_id=closed.id, is_settlement=True)
    # Cy: one partly settled loan.
    partly = seed.entry(wallet, "-500", kind="receivable", counterparty_id=cy.id)
    seed.entry(wallet, "200", kind="receivable", counterparty_id=cy.id, settles_entry_id=partly.id, is_settlement=True)
    db_session.commit()

    rows = {row["name"]: row for row in client.get("/counterparties").json()}

    assert (rows["Alan"]["open_count"], rows["Alan"]["open_amounts"]) == (2, [])
    assert rows["Bob"]["open_count"] == 0
    assert rows["Cy"]["open_count"] == 1


def test_counterparty_rename_shows_in_listings_and_delete_rule(client, db_session, seed):
    wallet = seed.account()
    alan, spare = seed.counterparty("Alan"), seed.counterparty("Spare")
    seed.entry(wallet, "-100", kind="receivable", counterparty_id=alan.id)
    db_session.commit()
    wallet_id, alan_id, spare_id = wallet.id, alan.id, spare.id

    renamed = client.put(f"/counterparties/{alan_id}", json={"name": "Alan Chen"})
    [item] = client.get(f"/accounts/{wallet_id}/entries").json()["items"]
    duplicate = client.post("/counterparties", json={"name": "Spare"})
    created = client.post("/counterparties", json={"name": "Carol"})

    assert renamed.status_code == 200 and renamed.json()["name"] == "Alan Chen"
    assert item["counterparty"] == "Alan Chen"
    assert duplicate.status_code == 422 and _error_fields(duplicate) == {"name"}
    assert created.status_code == 201 and created.json()["open_amounts"] == []
    assert client.delete(f"/counterparties/{alan_id}").status_code == 409
    assert client.delete(f"/counterparties/{spare_id}").status_code == 204


def test_sort_order_and_ids_beyond_int32_are_422(client, db_session):
    assert client.post("/projects", json={"name": "大", "sort_order": 2**31}).status_code == 422
    assert client.post("/account-groups", json={"name": "大", "sort_order": -(2**31) - 1}).status_code == 422
    for route in ("/categories/order", "/account-groups/order"):
        reorder = client.put(route, json={"ids": [2**31]})
        assert reorder.status_code == 422, route
        assert any(error["loc"][:2] == ["body", "ids"] for error in reorder.json()["detail"]), route
    assert client.post("/accounts", json=_account_body(group_id=2**31)).status_code == 422


def test_deleting_an_account_flags_the_accounts_whose_links_it_clears(client, db_session, seed):
    master = seed.account("主卡", is_credit=True)
    sub = seed.account("副卡", is_credit=True, combined_account_id=master.id)
    payer = seed.account("自動扣繳", is_credit=True, auto_pay_account_id=master.id)
    bystander = seed.account("無關")
    db_session.commit()
    ids = (sub.id, payer.id, bystander.id)

    assert client.delete(f"/accounts/{master.id}").status_code == 204

    db_session.expire_all()
    flags = [db_session.get(Account, account_id).settings_locally_edited for account_id in ids]
    assert flags == [True, True, False]


def test_a_row_missing_from_the_reread_listing_is_404_not_500(client, db_session, monkeypatch):
    from app.services import settings_service

    monkeypatch.setattr(settings_service, "list_groups", lambda db: [])  # e.g. deleted concurrently after the commit

    response = client.post("/account-groups", json={"name": "銀行"})

    assert response.status_code == 404


def test_account_logo_round_trips_and_clears_when_omitted(client, db_session):
    created = client.post("/accounts", json=_account_body(logo="cathay-united")).json()
    assert created["logo"] == "cathay-united"
    assert client.get("/accounts").json()[0]["logo"] == "cathay-united"
    body = _account_body()  # no logo key
    assert client.put(f"/accounts/{created['id']}", json=body).json()["logo"] is None


@pytest.mark.parametrize("bad", ["Cathay", "cathay_united", "a" * 33, ""])
def test_account_logo_must_be_a_slug(client, db_session, bad):
    assert client.post("/accounts", json=_account_body(logo=bad)).status_code == 422


def test_account_logo_put_rejects_a_bad_slug(client, db_session):
    created = client.post("/accounts", json=_account_body(logo="cathay-united")).json()
    response = client.put(f"/accounts/{created['id']}", json=_account_body(logo="Bad Slug!"))
    assert response.status_code == 422
    assert client.get("/accounts").json()[0]["logo"] == "cathay-united"


# --- category pins (add-pinned-accounts-categories) ---------------------------
# `is_pinned` (釘選) on every category read, false by default; only `PUT /categories/{id}/pin` sets it. It takes
# `write` (every other category write stays `admin`): a display mark, undone by the same call.


@pytest.fixture
def pin_scoped(monkeypatch):
    monkeypatch.setenv(auth.TOKENS_ENV, "adm:adm-token,boss:boss-token,wr:wr-token,rd:rd-token")
    monkeypatch.setenv(auth.SCOPES_ENV, "adm=read,write,admin; boss=admin; wr=read,write; rd=read")


def test_category_pin_defaults_to_false_and_round_trips_for_main_and_sub(client, db_session):
    main = _category(client, "0000 測試主分類")
    child = _category(client, "0000 測試子分類", parent_id=main["id"])
    sibling = _category(client, "0000 另一子分類", parent_id=main["id"])
    assert (main["is_pinned"], child["is_pinned"]) == (False, False)

    pinned_child = client.put(f"/categories/{child['id']}/pin", json={"pinned": True})
    assert pinned_child.status_code == 200, pinned_child.text
    assert (pinned_child.json()["id"], pinned_child.json()["is_pinned"]) == (child["id"], True)
    [tree] = client.get("/categories", params={"kind": "expense"}).json()
    assert tree["is_pinned"] is False  # pinning a sub-category does not pin its parent
    assert {c["id"]: c["is_pinned"] for c in tree["children"]} == {child["id"]: True, sibling["id"]: False}

    pinned_main = client.put(f"/categories/{main['id']}/pin", json={"pinned": True})
    assert pinned_main.status_code == 200 and pinned_main.json()["is_pinned"] is True
    assert {c["id"]: c["is_pinned"] for c in pinned_main.json()["children"]} == {child["id"]: True, sibling["id"]: False}

    # the body carries the wanted state, so a repeat changes nothing
    assert client.put(f"/categories/{main['id']}/pin", json={"pinned": True}).json()["is_pinned"] is True
    assert client.put(f"/categories/{main['id']}/pin", json={"pinned": False}).json()["is_pinned"] is False
    assert db_session.get(Category, child["id"]).is_pinned is True


def test_category_pin_changes_is_pinned_and_no_other_column(client, db_session):
    """Whole-row comparison for a main category and a sub-category that carry every optional value. `category` has no
    timestamp column, so there is no clock to move here; the comparison still guards every other column."""
    account = Account(name="0000 測試活存", currency="TWD", opening_balance=Decimal("0"))
    db_session.add(account)
    db_session.commit()
    main = _category(client, "0000 測試主分類", icon="🍜", color="#f08c3a", default_account_id=account.id)
    child = _category(client, "0000 測試子分類", parent_id=main["id"], is_hidden=True)

    def rows() -> dict:
        db_session.rollback()  # a fresh read, not this session's earlier snapshot
        found = db_session.execute(
            text("SELECT * FROM category WHERE id IN (:a, :b) ORDER BY id"), {"a": main["id"], "b": child["id"]})
        return {row["id"]: dict(row) for row in found.mappings()}

    before = rows()
    assert len(before) == 2 and not any(row["is_pinned"] for row in before.values())
    for target, other in ((child["id"], main["id"]), (main["id"], child["id"])):
        start = rows()
        for wanted in (True, True, False):
            assert client.put(f"/categories/{target}/pin", json={"pinned": wanted}).json()["is_pinned"] is wanted
            assert rows() == {other: start[other], target: {**start[target], "is_pinned": wanted}}
    assert rows() == before


def test_category_pin_stays_inside_its_own_kind(client, db_session):
    expense = _category(client, "0000 同名分類", kind="expense")
    income = _category(client, "0000 同名分類", kind="income")

    client.put(f"/categories/{expense['id']}/pin", json={"pinned": True})

    assert [c["is_pinned"] for c in client.get("/categories", params={"kind": "expense"}).json()] == [True]
    assert [c["is_pinned"] for c in client.get("/categories", params={"kind": "income"}).json()] == [False]
    assert db_session.get(Category, income["id"]).is_pinned is False


def test_category_save_reorder_and_hide_keep_the_pin_and_cannot_set_it(client, db_session):
    first = _category(client, "0000 測試分類甲")
    second = _category(client, "0000 測試分類乙", sort_order=1)
    client.put(f"/categories/{first['id']}/pin", json={"pinned": True})

    # `is_pinned` is not a field of the category write: it is ignored there, on create as on save
    saved = client.put(
        f"/categories/{first['id']}",
        json={"kind": "expense", "name": "0000 改名分類", "is_hidden": True, "is_pinned": False},
    )
    assert saved.status_code == 200
    assert (saved.json()["name"], saved.json()["is_hidden"], saved.json()["is_pinned"]) == ("0000 改名分類", True, True)
    created = client.post("/categories", json={"kind": "expense", "name": "0000 新分類", "is_pinned": True})
    assert created.status_code == 201 and created.json()["is_pinned"] is False

    reordered = client.put("/categories/order", json={"ids": [second["id"], first["id"]]})
    assert [(c["id"], c["is_pinned"]) for c in reordered.json()] == [(second["id"], False), (first["id"], True)]
    tree = client.get("/categories", params={"kind": "expense"}).json()
    assert {c["id"]: c["is_pinned"] for c in tree}[first["id"]] is True


def test_category_pin_of_an_unknown_or_deleted_category_is_404(client, db_session):
    category = _category(client, "0000 測試分類")
    assert client.put(f"/categories/{category['id'] + 999}/pin", json={"pinned": True}).status_code == 404
    assert client.delete(f"/categories/{category['id']}").status_code == 204
    assert client.put(f"/categories/{category['id']}/pin", json={"pinned": True}).status_code == 404


@pytest.mark.parametrize("body", [{}, {"pinned": None}, {"pinned": "yes"}, {"pinned": 1}, {"pinned": True, "x": 1}])
def test_category_pin_refuses_a_body_that_is_not_one_boolean(client, db_session, body):
    category = _category(client, "0000 測試分類")
    assert client.put(f"/categories/{category['id']}/pin", json=body).status_code == 422
    assert db_session.get(Category, category["id"]).is_pinned is False


def test_category_pin_takes_write_while_other_category_writes_stay_admin(client, db_session, pin_scoped):
    admin, boss = {"Authorization": "Bearer adm-token"}, {"Authorization": "Bearer boss-token"}
    write, read = {"Authorization": "Bearer wr-token"}, {"Authorization": "Bearer rd-token"}
    created = client.post("/categories", headers=admin, json={"kind": "expense", "name": "0000 測試分類"})
    assert created.status_code == 201, created.text
    category_id = created.json()["id"]

    refused = client.put(f"/categories/{category_id}/pin", headers=read, json={"pinned": True})
    assert refused.status_code == 403 and refused.json()["message"] == "scope"
    assert client.put(f"/categories/{category_id}/pin", json={"pinned": True}).status_code in (401, 403)
    assert db_session.get(Category, category_id).is_pinned is False

    allowed = client.put(f"/categories/{category_id}/pin", headers=write, json={"pinned": True})
    assert allowed.status_code == 200 and allowed.json()["is_pinned"] is True
    # `admin` without `write` may pin too, as it may every other category write
    assert client.put(f"/categories/{category_id}/pin", headers=boss, json={"pinned": False}).json()["is_pinned"] is False

    # the rest of the category writes did not open up
    body = {"kind": "expense", "name": "0000 改名分類"}
    assert client.put(f"/categories/{category_id}", headers=write, json=body).status_code == 403
    assert client.post("/categories", headers=write, json=body).status_code == 403
    assert client.put("/categories/order", headers=write, json={"ids": [category_id]}).status_code == 403
    assert client.delete(f"/categories/{category_id}", headers=write).status_code == 403
