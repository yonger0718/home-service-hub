"""Default basic reward rule on new HTTP entries and split members (#503). Synthetic data only."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models import EntryRewardRule, LedgerEntry, RewardAccrual
from app.services import schedule_posting

DAY = date(2026, 9, 15)


def _accruals(db, entry_id: int) -> list[RewardAccrual]:
    db.expire_all()
    return list(
        db.scalars(
            select(RewardAccrual)
            .where(RewardAccrual.source_entry_id == entry_id)
            .order_by(RewardAccrual.id)
        )
    )


def _links(db, entry_id: int) -> set[int]:
    db.expire_all()
    return set(db.scalars(select(EntryRewardRule.rule_id).where(EntryRewardRule.entry_id == entry_id)))


def test_post_entry_omitting_reward_rule_ids_attaches_active_basic_rule(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True, starts_on=date(2026, 1, 1), ends_on=date(2026, 12, 31))
    seed.rule(card, "加碼回饋", is_basic=False)
    db_session.commit()

    response = client.post(
        "/entries",
        json={"account_id": card.id, "kind": "expense", "amount": "1000", "entry_date": DAY.isoformat()},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    entry_id = body["id"]
    assert [r["id"] for r in body["rules"]] == [basic.id]
    assert _links(db_session, entry_id) == {basic.id}
    assert [(a.rule_id, a.state, a.amount) for a in _accruals(db_session, entry_id)] == [
        (basic.id, "estimated", Decimal("10.0000")),
    ]


def test_post_entry_explicit_empty_reward_rule_ids_attaches_none(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    seed.rule(card, "基本回饋", is_basic=True)
    db_session.commit()

    response = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "expense",
            "amount": "1000",
            "entry_date": DAY.isoformat(),
            "reward_rule_ids": [],
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["rules"] == []
    assert _links(db_session, body["id"]) == set()
    assert _accruals(db_session, body["id"]) == []


def test_post_entry_explicit_non_basic_rule_keeps_only_that_rule(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    seed.rule(card, "基本回饋", is_basic=True)
    bonus = seed.rule(card, "加碼回饋", is_basic=False)
    db_session.commit()

    response = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "expense",
            "amount": "1000",
            "entry_date": DAY.isoformat(),
            "reward_rule_ids": [bonus.id],
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert [r["id"] for r in body["rules"]] == [bonus.id]
    assert _links(db_session, body["id"]) == {bonus.id}
    assert [a.rule_id for a in _accruals(db_session, body["id"])] == [bonus.id]


@pytest.mark.parametrize(
    "rule_kwargs",
    [
        {"enabled": False, "starts_on": None, "ends_on": None},
        {"enabled": True, "starts_on": date(2026, 9, 16), "ends_on": None},
        {"enabled": True, "starts_on": None, "ends_on": date(2026, 9, 14)},
    ],
    ids=["disabled", "not_started", "ended"],
)
def test_post_entry_inactive_basic_rule_attaches_none(client, seed, db_session, rule_kwargs):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    seed.rule(card, "基本回饋", is_basic=True, **rule_kwargs)
    db_session.commit()

    response = client.post(
        "/entries",
        json={"account_id": card.id, "kind": "expense", "amount": "500", "entry_date": DAY.isoformat()},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["rules"] == []
    assert _links(db_session, body["id"]) == set()
    assert _accruals(db_session, body["id"]) == []


def test_post_entry_open_ended_basic_rule_attaches(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True, starts_on=None, ends_on=None)
    db_session.commit()

    response = client.post(
        "/entries",
        json={"account_id": card.id, "kind": "expense", "amount": "500", "entry_date": DAY.isoformat()},
    )

    assert response.status_code == 201, response.text
    assert [r["id"] for r in response.json()["rules"]] == [basic.id]


def test_post_entry_default_takes_the_basic_rule_not_an_older_bonus_rule(client, seed, db_session):
    """The bonus rule is older (lower id) than the basic one: the default is the basic rule, never "the first rule"."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    seed.rule(card, "加碼回饋", is_basic=False)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    db_session.commit()

    response = client.post(
        "/entries",
        json={"account_id": card.id, "kind": "expense", "amount": "1000", "entry_date": DAY.isoformat()},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert [r["id"] for r in body["rules"]] == [basic.id]
    assert _links(db_session, body["id"]) == {basic.id}


def test_post_entry_account_with_only_a_bonus_rule_attaches_none(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    seed.rule(card, "加碼回饋", is_basic=False)
    db_session.commit()

    response = client.post(
        "/entries",
        json={"account_id": card.id, "kind": "expense", "amount": "1000", "entry_date": DAY.isoformat()},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["rules"] == []
    assert _links(db_session, body["id"]) == set()
    assert _accruals(db_session, body["id"]) == []


def test_post_entry_account_without_rules_attaches_none(client, seed, db_session):
    wallet = seed.account("測試錢包")
    db_session.commit()

    response = client.post(
        "/entries",
        json={"account_id": wallet.id, "kind": "expense", "amount": "200", "entry_date": DAY.isoformat()},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["rules"] == []
    assert _links(db_session, body["id"]) == set()


def test_post_entry_receivable_attaches_basic_rule_while_income_and_payable_do_not(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    cp = seed.counterparty("測試朋友")
    db_session.commit()

    receivable = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "receivable",
            "amount": "1000",
            "entry_date": DAY.isoformat(),
            "counterparty_id": cp.id,
        },
    )
    income = client.post(
        "/entries",
        json={"account_id": card.id, "kind": "income", "amount": "1000", "entry_date": DAY.isoformat()},
    )
    payable = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "payable",
            "amount": "1000",
            "entry_date": DAY.isoformat(),
            "counterparty_id": cp.id,
        },
    )

    assert receivable.status_code == 201, receivable.text
    assert [r["id"] for r in receivable.json()["rules"]] == [basic.id]
    assert [a.rule_id for a in _accruals(db_session, receivable.json()["id"])] == [basic.id]

    assert income.status_code == 201, income.text
    assert income.json()["rules"] == []
    assert _accruals(db_session, income.json()["id"]) == []

    assert payable.status_code == 201, payable.text
    assert payable.json()["rules"] == []
    assert _accruals(db_session, payable.json()["id"]) == []


def test_put_entry_omitting_reward_rule_ids_clears_links(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    db_session.commit()

    created = client.post(
        "/entries",
        json={"account_id": card.id, "kind": "expense", "amount": "1000", "entry_date": DAY.isoformat()},
    )
    assert created.status_code == 201, created.text
    entry_id = created.json()["id"]
    assert _links(db_session, entry_id) == {basic.id}

    updated = client.put(
        f"/entries/{entry_id}",
        json={"account_id": card.id, "kind": "expense", "amount": "1000", "entry_date": DAY.isoformat()},
    )

    assert updated.status_code == 200, updated.text
    assert updated.json()["rules"] == []
    assert _links(db_session, entry_id) == set()
    assert _accruals(db_session, entry_id) == []


def test_post_split_defaults_new_members_and_preserves_group_inheritance(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True, starts_on=date(2026, 9, 1), ends_on=date(2026, 9, 30))
    project = seed.project("測試專案")
    db_session.commit()

    response = client.post(
        "/splits",
        json={
            "entry_date": DAY.isoformat(),
            "project_id": project.id,
            "tags": ["共攤"],
            "members": [
                {"account_id": card.id, "kind": "expense", "amount": "600"},
                {"account_id": card.id, "kind": "expense", "amount": "400"},
                {"account_id": card.id, "kind": "expense", "amount": "200", "reward_rule_ids": []},
                {"account_id": card.id, "kind": "expense", "amount": "100", "entry_date": "2026-10-05"},
            ],
        },
    )

    assert response.status_code == 201, response.text
    m0, m1, m2, m3 = response.json()["member_ids"]
    assert _links(db_session, m0) == {basic.id}
    assert _links(db_session, m1) == {basic.id}
    assert _links(db_session, m2) == set()
    assert _links(db_session, m3) == set()
    assert [a.rule_id for a in _accruals(db_session, m0)] == [basic.id]
    assert [a.rule_id for a in _accruals(db_session, m1)] == [basic.id]
    assert _accruals(db_session, m2) == []
    assert _accruals(db_session, m3) == []

    # Group-field inheritance in member_payload still sees omitted fields as unset.
    db_session.expire_all()
    row0 = db_session.get(LedgerEntry, m0)
    assert (row0.entry_date, row0.project_id, row0.tags) == (DAY, project.id, ["共攤"])


def test_put_split_existing_member_clears_and_new_member_gets_basic_rule(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    db_session.commit()

    created = client.post(
        "/splits",
        json={
            "entry_date": DAY.isoformat(),
            "members": [
                {"account_id": card.id, "kind": "expense", "amount": "600"},
                {"account_id": card.id, "kind": "expense", "amount": "400"},
            ],
        },
    )
    assert created.status_code == 201, created.text
    group_id = created.json()["group_id"]
    m0, m1 = created.json()["member_ids"]
    assert _links(db_session, m0) == {basic.id}
    assert _links(db_session, m1) == {basic.id}

    updated = client.put(
        f"/splits/{group_id}",
        json={
            "entry_date": DAY.isoformat(),
            "members": [
                {"id": m0, "account_id": card.id, "kind": "expense", "amount": "600"},
                {"id": m1, "account_id": card.id, "kind": "expense", "amount": "400", "reward_rule_ids": [basic.id]},
                {"account_id": card.id, "kind": "expense", "amount": "300"},
            ],
        },
    )

    assert updated.status_code == 200, updated.text
    u0, u1, u2 = updated.json()["member_ids"]
    assert (u0, u1) == (m0, m1)
    assert _links(db_session, u0) == set()
    assert _links(db_session, u1) == {basic.id}
    assert _links(db_session, u2) == {basic.id}
    assert [a.rule_id for a in _accruals(db_session, u2)] == [basic.id]


def test_put_entry_split_anchor_clears_and_new_member_gets_basic_rule(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    db_session.commit()

    created = client.post(
        "/entries",
        json={"account_id": card.id, "kind": "expense", "amount": "1000", "entry_date": DAY.isoformat()},
    )
    assert created.status_code == 201, created.text
    anchor_id = created.json()["id"]
    assert _links(db_session, anchor_id) == {basic.id}

    converted = client.put(
        f"/entries/{anchor_id}/split",
        json={
            "entry_date": DAY.isoformat(),
            "members": [
                {"id": anchor_id, "account_id": card.id, "kind": "expense", "amount": "600"},
                {"account_id": card.id, "kind": "expense", "amount": "400"},
            ],
        },
    )

    assert converted.status_code == 200, converted.text
    c_anchor, c_new = converted.json()["member_ids"]
    assert c_anchor == anchor_id
    assert _links(db_session, c_anchor) == set()
    assert _links(db_session, c_new) == {basic.id}
    assert [a.rule_id for a in _accruals(db_session, c_new)] == [basic.id]


def test_children_transfer_refund_and_settlement_do_not_get_basic_rule(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    wallet = seed.account("測試錢包")
    basic = seed.rule(card, "基本回饋", is_basic=True)
    cp = seed.counterparty("測試朋友")
    db_session.commit()

    expense = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "expense",
            "amount": "1000",
            "entry_date": DAY.isoformat(),
            "fee": {"amount": "15"},
            "discount": {"amount": "10"},
        },
    )
    assert expense.status_code == 201, expense.text
    exp_body = expense.json()
    assert [r["id"] for r in exp_body["rules"]] == [basic.id]
    for child in exp_body["children"]:
        assert _links(db_session, child["id"]) == set()

    transfer = client.post(
        "/transfers",
        json={
            "from_account_id": card.id,
            "to_account_id": wallet.id,
            "out_amount": "500",
            "entry_date": DAY.isoformat(),
        },
    )
    assert transfer.status_code == 201, transfer.text
    assert _links(db_session, transfer.json()["out_entry_id"]) == set()
    assert _links(db_session, transfer.json()["in_entry_id"]) == set()

    refund = client.post(
        f"/entries/{exp_body['id']}/refund",
        json={"amount": "200", "entry_date": DAY.isoformat()},
    )
    assert refund.status_code == 201, refund.text
    assert _links(db_session, refund.json()["id"]) == set()

    receivable = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "receivable",
            "amount": "300",
            "entry_date": DAY.isoformat(),
            "counterparty_id": cp.id,
        },
    )
    assert receivable.status_code == 201, receivable.text
    settlement = client.post(
        f"/entries/{receivable.json()['id']}/settle",
        json={"account_id": card.id, "amount": "300", "entry_date": DAY.isoformat()},
    )
    assert settlement.status_code == 201, settlement.text
    assert _links(db_session, settlement.json()["id"]) == set()


def test_schedule_post_does_not_attach_basic_rule(db_session, seed, today):
    today(DAY)
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    seed.rule(card, "基本回饋", is_basic=True)
    definition = seed.definition([seed.line("expense", card, "300")], name="測試月費", anchor=DAY)
    instance = seed.instance(definition, 1, DAY)
    db_session.commit()

    result = schedule_posting.post_instance(db_session, instance.id, actor="owner")
    db_session.commit()

    assert result.outcome == "posted"
    (entry_id,) = result.entry_ids
    assert _links(db_session, entry_id) == set()
    assert _accruals(db_session, entry_id) == []
