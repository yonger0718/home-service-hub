"""Default basic reward rule on new HTTP entries and split members (#503). Synthetic data only."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

from app.models import EntryRewardRule, LedgerEntry, RewardAccrual, RewardRule
from app.services import entry_write_service, reward_engine, schedule_posting, split_service
from app.services.errors import RETRY, CodedConflictError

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


def test_put_entry_omitting_reward_rule_ids_keeps_links_and_an_empty_list_clears(client, seed, db_session):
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

    body = {"account_id": card.id, "kind": "expense", "amount": "1000", "entry_date": DAY.isoformat()}
    kept = client.put(f"/entries/{entry_id}", json=body)

    assert kept.status_code == 200, kept.text
    assert [rule["id"] for rule in kept.json()["rules"]] == [basic.id]
    assert _links(db_session, entry_id) == {basic.id}
    assert [a.rule_id for a in _accruals(db_session, entry_id)] == [basic.id]

    updated = client.put(f"/entries/{entry_id}", json={**body, "reward_rule_ids": []})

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


def test_put_split_existing_member_keeps_or_clears_and_new_member_gets_basic_rule(client, seed, db_session):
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
                {"id": m0, "account_id": card.id, "kind": "expense", "amount": "600", "reward_rule_ids": []},
                {"id": m1, "account_id": card.id, "kind": "expense", "amount": "400"},
                {"account_id": card.id, "kind": "expense", "amount": "300"},
            ],
        },
    )

    assert updated.status_code == 200, updated.text
    u0, u1, u2 = updated.json()["member_ids"]
    assert (u0, u1) == (m0, m1)
    assert _links(db_session, u0) == set()  # an empty list clears
    assert _links(db_session, u1) == {basic.id}  # an existing member that does not send the field keeps its links
    assert _links(db_session, u2) == {basic.id}
    assert [a.rule_id for a in _accruals(db_session, u2)] == [basic.id]


def test_put_entry_split_anchor_keeps_its_links_and_new_member_gets_basic_rule(client, seed, db_session):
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
    assert _links(db_session, c_anchor) == {basic.id}  # the converted entry did not send the field: links kept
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


# --- one view per request, and the confirmation under the rule locks (review AGENT-748) -----------------


def _entries_of(db, account_id: int) -> list[int]:
    db.expire_all()
    return list(db.scalars(select(LedgerEntry.id).where(LedgerEntry.account_id == account_id)))


def test_split_members_are_resolved_by_one_statement(client, seed, db_session):
    """Two new members on the same card and day read the basic rule once: they can never get different defaults."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    other = seed.account("測試卡二", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    other_basic = seed.rule(other, "基本回饋", is_basic=True)
    db_session.commit()

    statements: list[str] = []
    real = split_service.with_default_split_reward_rules

    def counted(db, payload):
        def record(_conn, _cursor, statement, *_rest):
            if "reward_rule" in statement and "entry_reward_rule" not in statement:
                statements.append(statement)

        engine = db.get_bind()
        event.listen(engine, "before_cursor_execute", record)
        try:
            return real(db, payload)
        finally:
            event.remove(engine, "before_cursor_execute", record)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(split_service, "with_default_split_reward_rules", counted)
        response = client.post(
            "/splits",
            json={
                "entry_date": DAY.isoformat(),
                "members": [
                    {"account_id": card.id, "kind": "expense", "amount": "600"},
                    {"account_id": card.id, "kind": "expense", "amount": "400"},
                    {"account_id": other.id, "kind": "expense", "amount": "100"},
                ],
            },
        )

    assert response.status_code == 201, response.text
    assert len(statements) == 1, statements
    m0, m1, m2 = response.json()["member_ids"]
    assert _links(db_session, m0) == _links(db_session, m1) == {basic.id}
    assert _links(db_session, m2) == {other_basic.id}


def test_post_entry_basic_rule_demoted_during_the_write_is_refused_for_retry(client, seed, db_session, monkeypatch):
    """The rule was basic when the default was read and is a plain bonus rule by the time the entry is written:
    the write is refused (409 retry) and nothing is kept, instead of linking a rule nobody chose."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    db_session.commit()
    real = entry_write_service.create_entry
    reached = []

    def create_then_demote(db, payload):
        entry_id = real(db, payload)
        db.get(RewardRule, basic.id).is_basic = False
        db.flush()
        reached.append(list(payload.reward_rule_ids))
        return entry_id

    monkeypatch.setattr(entry_write_service, "create_entry", create_then_demote)
    response = client.post(
        "/entries",
        json={"account_id": card.id, "kind": "expense", "amount": "1000", "entry_date": DAY.isoformat()},
    )

    assert reached == [[basic.id]]  # the default had been inferred and the entry written before the refusal
    assert response.status_code == 409, response.text
    assert response.json()["message"].startswith("retry")
    assert _entries_of(db_session, card.id) == []
    assert db_session.get(RewardRule, basic.id).is_basic is True  # the stand-in rule write rolled back with it


def test_post_entry_basic_rule_added_during_the_write_is_refused_for_retry(client, seed, db_session, monkeypatch):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    bonus = seed.rule(card, "加碼回饋", is_basic=False)
    db_session.commit()
    real = entry_write_service.create_entry

    def create_then_promote(db, payload):
        entry_id = real(db, payload)
        db.get(RewardRule, bonus.id).is_basic = True
        db.flush()
        return entry_id

    monkeypatch.setattr(entry_write_service, "create_entry", create_then_promote)
    response = client.post(
        "/entries",
        json={"account_id": card.id, "kind": "expense", "amount": "1000", "entry_date": DAY.isoformat()},
    )

    assert response.status_code == 409, response.text
    assert response.json()["message"].startswith("retry")
    assert _entries_of(db_session, card.id) == []


def test_post_split_basic_rule_demoted_during_the_write_is_refused_for_retry(client, seed, db_session, monkeypatch):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    db_session.commit()
    real = split_service.create_split_result

    def create_then_demote(db, payload):
        result = real(db, payload)
        db.get(RewardRule, basic.id).is_basic = False
        db.flush()
        return result

    monkeypatch.setattr(split_service, "create_split_result", create_then_demote)
    response = client.post(
        "/splits",
        json={
            "entry_date": DAY.isoformat(),
            "members": [
                {"account_id": card.id, "kind": "expense", "amount": "600"},
                {"account_id": card.id, "kind": "expense", "amount": "400"},
            ],
        },
    )

    assert response.status_code == 409, response.text
    assert response.json()["message"].startswith("retry")
    assert _entries_of(db_session, card.id) == []


def test_explicit_rule_ids_skip_the_confirmation(client, seed, db_session, monkeypatch):
    """A caller that named its rules is not second-guessed: a concurrent demotion does not refuse the write."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    db_session.commit()
    real = entry_write_service.create_entry

    def create_then_demote(db, payload):
        entry_id = real(db, payload)
        db.get(RewardRule, basic.id).is_basic = False
        db.flush()
        return entry_id

    monkeypatch.setattr(entry_write_service, "create_entry", create_then_demote)
    response = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "expense",
            "amount": "1000",
            "entry_date": DAY.isoformat(),
            "reward_rule_ids": [basic.id],
        },
    )

    assert response.status_code == 201, response.text
    assert _links(db_session, response.json()["id"]) == {basic.id}


def test_two_basic_rules_on_one_day_refuse_the_default_but_not_an_explicit_choice(client, seed, db_session):
    """`basic_rule_overlap` refuses this state on every rule write; only two racing rule writes can leave it. The
    default then names no winner: 409 `basic_rule_ambiguous`, and the caller sends the rule it means."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    first = seed.rule(card, "基本回饋甲", is_basic=True)
    second = seed.rule(card, "基本回饋乙", is_basic=True)  # the seed writes rows directly, past the overlap check
    db_session.commit()
    body = {"account_id": card.id, "kind": "expense", "amount": "1000", "entry_date": DAY.isoformat()}

    refused = client.post("/entries", json=body)
    assert refused.status_code == 409, refused.text
    assert refused.json()["message"].startswith("basic_rule_ambiguous")
    assert str(first.id) in refused.json()["message"] and str(second.id) in refused.json()["message"]
    assert _entries_of(db_session, card.id) == []

    chosen = client.post("/entries", json={**body, "reward_rule_ids": [second.id]})
    assert chosen.status_code == 201, chosen.text
    assert _links(db_session, chosen.json()["id"]) == {second.id}

    none = client.post("/entries", json={**body, "reward_rule_ids": []})
    assert none.status_code == 201, none.text
    assert _links(db_session, none.json()["id"]) == set()

    income = client.post("/entries", json={**body, "kind": "income"})  # not eligible: never resolved, never refused
    assert income.status_code == 201, income.text


def test_basic_rule_edges_start_and_end_days_are_inclusive(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True, starts_on=date(2026, 9, 10), ends_on=date(2026, 9, 20))
    db_session.commit()

    def links_on(day: str) -> set[int]:
        response = client.post("/entries", json={"account_id": card.id, "kind": "expense", "amount": "100", "entry_date": day})
        assert response.status_code == 201, response.text
        return _links(db_session, response.json()["id"])

    assert links_on("2026-09-09") == set()
    assert links_on("2026-09-10") == {basic.id}
    assert links_on("2026-09-20") == {basic.id}
    assert links_on("2026-09-21") == set()


def test_confirmation_holds_the_inferred_rule_against_rule_writes_until_the_commit(pg_engine, seed, db_session):
    """After the confirmation a rule write (its first step: the rule FOR UPDATE NOWAIT) is refused for retry until
    the entry's transaction ends, so the rule cannot be demoted between the confirmation and the commit."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    db_session.commit()
    factory = sessionmaker(bind=pg_engine, autoflush=False)

    with factory() as writer, factory() as rule_writer:
        chosen = entry_write_service.resolve_default_rules(writer, [(card.id, DAY, None)])
        assert chosen == {(card.id, DAY, None): entry_write_service.DefaultChoice(basic.id, None)}
        entry_write_service.confirm_default_rules(writer, chosen)

        with pytest.raises(CodedConflictError) as refused:
            reward_engine.lock_rules_for_write(rule_writer, {basic.id})
        assert refused.value.code == RETRY
        rule_writer.rollback()

        writer.rollback()
        reward_engine.lock_rules_for_write(rule_writer, {basic.id})  # free again once the entry's transaction ended
        rule_writer.rollback()


def test_put_split_basic_rule_demoted_during_the_write_is_refused_and_the_group_is_unchanged(
    client, seed, db_session, monkeypatch
):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    db_session.commit()
    created = client.post(
        "/splits",
        json={
            "entry_date": DAY.isoformat(),
            "members": [
                {"account_id": card.id, "kind": "expense", "amount": "600", "reward_rule_ids": []},
                {"account_id": card.id, "kind": "expense", "amount": "400", "reward_rule_ids": []},
            ],
        },
    )
    assert created.status_code == 201, created.text
    group_id = created.json()["group_id"]
    m0, m1 = created.json()["member_ids"]
    real = split_service.update_split

    def update_then_demote(db, *args, **kwargs):
        result = real(db, *args, **kwargs)
        db.get(RewardRule, basic.id).is_basic = False
        db.flush()
        return result

    monkeypatch.setattr(split_service, "update_split", update_then_demote)
    response = client.put(
        f"/splits/{group_id}",
        json={
            "entry_date": DAY.isoformat(),
            "members": [{"id": m0, "keep": True}, {"id": m1, "keep": True}, {"account_id": card.id, "kind": "expense", "amount": "300"}],
        },
    )

    assert response.status_code == 409, response.text
    assert response.json()["message"].startswith("retry")
    assert sorted(_entries_of(db_session, card.id)) == sorted([m0, m1])


def test_put_entry_split_basic_rule_demoted_during_the_write_is_refused_and_the_entry_is_unchanged(
    client, seed, db_session, monkeypatch
):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    db_session.commit()
    created = client.post(
        "/entries",
        json={"account_id": card.id, "kind": "expense", "amount": "1000", "entry_date": DAY.isoformat(), "reward_rule_ids": []},
    )
    assert created.status_code == 201, created.text
    anchor_id = created.json()["id"]
    real = split_service.convert_to_split

    def convert_then_demote(db, *args, **kwargs):
        result = real(db, *args, **kwargs)
        db.get(RewardRule, basic.id).is_basic = False
        db.flush()
        return result

    monkeypatch.setattr(split_service, "convert_to_split", convert_then_demote)
    response = client.put(
        f"/entries/{anchor_id}/split",
        json={
            "entry_date": DAY.isoformat(),
            "members": [
                {"id": anchor_id, "account_id": card.id, "kind": "expense", "amount": "600"},
                {"account_id": card.id, "kind": "expense", "amount": "400"},
            ],
        },
    )

    assert response.status_code == 409, response.text
    assert response.json()["message"].startswith("retry")
    assert _entries_of(db_session, card.id) == [anchor_id]
    db_session.expire_all()
    anchor = db_session.get(LedgerEntry, anchor_id)
    assert anchor.group_id is None and abs(anchor.amount) == 1000


# --- a rule change BEFORE the write validates its links (re-check AGENT-750) ---------------------------------


def _disable_first(monkeypatch, module, name: str, rule_id: int) -> None:
    """Stand-in for a rule write that commits after the default was inferred and before the write reads the rule."""
    real = getattr(module, name)

    def disable_then_write(db, *args, **kwargs):
        db.get(RewardRule, rule_id).is_enabled = False
        db.flush()
        return real(db, *args, **kwargs)

    monkeypatch.setattr(module, name, disable_then_write)


def test_post_entry_basic_rule_disabled_before_the_write_is_a_retry_not_a_422(client, seed, db_session, monkeypatch):
    """The caller sent no `reward_rule_ids`: a 422 naming that field would tell it nothing it can act on."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    db_session.commit()
    _disable_first(monkeypatch, entry_write_service, "create_entry", basic.id)

    response = client.post(
        "/entries",
        json={"account_id": card.id, "kind": "expense", "amount": "1000", "entry_date": DAY.isoformat()},
    )

    assert response.status_code == 409, response.text
    assert response.json()["message"].startswith("retry")
    assert _entries_of(db_session, card.id) == []


def test_post_split_basic_rule_disabled_before_the_write_is_a_retry_not_a_422(client, seed, db_session, monkeypatch):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    db_session.commit()
    _disable_first(monkeypatch, split_service, "create_split_result", basic.id)

    response = client.post(
        "/splits",
        json={
            "entry_date": DAY.isoformat(),
            "members": [
                {"account_id": card.id, "kind": "expense", "amount": "600"},
                {"account_id": card.id, "kind": "expense", "amount": "400"},
            ],
        },
    )

    assert response.status_code == 409, response.text
    assert response.json()["message"].startswith("retry")
    assert _entries_of(db_session, card.id) == []


def test_put_split_basic_rule_disabled_before_the_write_is_a_retry_not_a_422(client, seed, db_session, monkeypatch):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    db_session.commit()
    created = client.post(
        "/splits",
        json={
            "entry_date": DAY.isoformat(),
            "members": [
                {"account_id": card.id, "kind": "expense", "amount": "600", "reward_rule_ids": []},
                {"account_id": card.id, "kind": "expense", "amount": "400", "reward_rule_ids": []},
            ],
        },
    )
    assert created.status_code == 201, created.text
    m0, m1 = created.json()["member_ids"]
    _disable_first(monkeypatch, split_service, "update_split", basic.id)

    response = client.put(
        f"/splits/{created.json()['group_id']}",
        json={
            "entry_date": DAY.isoformat(),
            "members": [
                {"id": m0, "keep": True},
                {"id": m1, "keep": True},
                {"account_id": card.id, "kind": "expense", "amount": "300"},
            ],
        },
    )

    assert response.status_code == 409, response.text
    assert response.json()["message"].startswith("retry")
    assert sorted(_entries_of(db_session, card.id)) == sorted([m0, m1])


def test_put_entry_split_basic_rule_disabled_before_the_write_is_a_retry_not_a_422(
    client, seed, db_session, monkeypatch
):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    db_session.commit()
    created = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "expense",
            "amount": "1000",
            "entry_date": DAY.isoformat(),
            "reward_rule_ids": [],
        },
    )
    assert created.status_code == 201, created.text
    anchor_id = created.json()["id"]
    _disable_first(monkeypatch, split_service, "convert_to_split", basic.id)

    response = client.put(
        f"/entries/{anchor_id}/split",
        json={
            "entry_date": DAY.isoformat(),
            "members": [
                {"id": anchor_id, "account_id": card.id, "kind": "expense", "amount": "600"},
                {"account_id": card.id, "kind": "expense", "amount": "400"},
            ],
        },
    )

    assert response.status_code == 409, response.text
    assert response.json()["message"].startswith("retry")
    assert _entries_of(db_session, card.id) == [anchor_id]


def test_an_invalid_explicit_rule_id_stays_a_422_next_to_an_inferred_default(client, seed, db_session):
    """Nothing changed during the write: the 422 is about the id the caller sent, and it keeps naming that member."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    seed.rule(card, "基本回饋", is_basic=True)
    off = seed.rule(card, "停用加碼", is_basic=False, enabled=False)
    db_session.commit()

    response = client.post(
        "/splits",
        json={
            "entry_date": DAY.isoformat(),
            "members": [
                {"account_id": card.id, "kind": "expense", "amount": "600"},
                {"account_id": card.id, "kind": "expense", "amount": "400", "reward_rule_ids": [off.id]},
            ],
        },
    )

    assert response.status_code == 422, response.text
    assert "members.1.reward_rule_ids" in response.text
    assert _entries_of(db_session, card.id) == []


def test_an_invalid_explicit_rule_id_on_a_single_entry_stays_a_422(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    seed.rule(card, "基本回饋", is_basic=True)
    off = seed.rule(card, "停用加碼", is_basic=False, enabled=False)
    db_session.commit()

    response = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "expense",
            "amount": "1000",
            "entry_date": DAY.isoformat(),
            "reward_rule_ids": [off.id],
        },
    )

    assert response.status_code == 422, response.text
    assert "reward_rule_ids" in response.text


def test_a_rule_disabled_and_enabled_again_around_the_validation_is_still_a_retry(client, seed, db_session, monkeypatch):
    """Review AGENT-752: by the time the 422 reaches the boundary the rule can look exactly as it did when the
    default was inferred. The field was filled in by the server, so the answer is the retry either way."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    db_session.commit()
    real = entry_write_service.create_entry
    seen = []

    def disabled_only_while_validating(db, payload):
        rule = db.get(RewardRule, basic.id)
        rule.is_enabled = False
        db.flush()
        try:
            return real(db, payload)
        except entry_write_service.ValidationError as exc:
            seen.append(exc.field)
            raise
        finally:
            rule.is_enabled = True
            db.flush()

    monkeypatch.setattr(entry_write_service, "create_entry", disabled_only_while_validating)
    response = client.post(
        "/entries",
        json={"account_id": card.id, "kind": "expense", "amount": "1000", "entry_date": DAY.isoformat()},
    )

    assert seen == ["reward_rule_ids"]
    assert response.status_code == 409, response.text
    assert response.json()["message"].startswith("retry")
    assert _entries_of(db_session, card.id) == []


def test_an_invalid_explicit_rule_id_stays_a_422_even_when_another_members_default_moved(
    client, seed, db_session, monkeypatch
):
    """Review AGENT-752: member 0 sent a disabled rule itself; member 1's inferred basic rule is disabled during
    the write. The first failure is member 0's own id, and it is reported as that."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    off = seed.rule(card, "停用加碼", is_basic=False, enabled=False)
    db_session.commit()
    _disable_first(monkeypatch, split_service, "create_split_result", basic.id)

    response = client.post(
        "/splits",
        json={
            "entry_date": DAY.isoformat(),
            "members": [
                {"account_id": card.id, "kind": "expense", "amount": "600", "reward_rule_ids": [off.id]},
                {"account_id": card.id, "kind": "expense", "amount": "400"},
            ],
        },
    )

    assert response.status_code == 422, response.text
    assert "members.0.reward_rule_ids" in response.text
    assert _entries_of(db_session, card.id) == []


def test_an_inferred_member_failing_first_is_a_retry_whatever_a_later_member_sent(
    client, seed, db_session, monkeypatch
):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    basic = seed.rule(card, "基本回饋", is_basic=True)
    off = seed.rule(card, "停用加碼", is_basic=False, enabled=False)
    db_session.commit()
    _disable_first(monkeypatch, split_service, "create_split_result", basic.id)

    response = client.post(
        "/splits",
        json={
            "entry_date": DAY.isoformat(),
            "members": [
                {"account_id": card.id, "kind": "expense", "amount": "600"},
                {"account_id": card.id, "kind": "expense", "amount": "400", "reward_rule_ids": [off.id]},
            ],
        },
    )

    assert response.status_code == 409, response.text
    assert response.json()["message"].startswith("retry")
    assert _entries_of(db_session, card.id) == []
