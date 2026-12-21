"""Basic reward rule excluded categories (#507). Synthetic data only."""

from datetime import date
from decimal import Decimal

import threading
import time

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from app.models import Category, EntryRewardRule, LedgerEntry, RewardAccrual, RewardRule
from app.schemas.writes import RewardRuleIn
from app.services import entry_write_service, reward_engine, reward_rule_service, settings_service
from app.services.errors import RETRY, CodedConflictError, ConflictError, ValidationError

DAY = date(2026, 9, 15)


def _rule_body(**fields) -> dict:
    body = {
        "name": "Basic 1%",
        "method": "percent",
        "rate": "1",
        "posting": "after_window",
        "post_month_offset": 1,
        "post_day": 15,
        "is_basic": True,
    }
    body.update(fields)
    return body


def _fields(response) -> set[str]:
    return {str(e["loc"][-1]) for e in response.json()["detail"]}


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


def _entries_of(db, account_id: int) -> list[int]:
    db.expire_all()
    return list(db.scalars(select(LedgerEntry.id).where(LedgerEntry.account_id == account_id)))


# --- 1. Rule API: POST stores sorted & deduplicated and returns on all read endpoints ----------------


def test_post_rule_stores_sorted_deduplicated_excluded_categories_and_returns_everywhere(client, seed, db_session):
    card = seed.account("Test Card", is_credit=True, closing_day=15)
    insurance = seed.category("Insurance", kind="expense")
    taxes = seed.category("Taxes", kind="expense")
    advance = seed.category("Advance", kind="receivable")
    db_session.commit()

    raw_ids = [taxes.id, insurance.id, taxes.id, advance.id, insurance.id]
    expected = sorted({insurance.id, taxes.id, advance.id})

    created = client.post(
        f"/accounts/{card.id}/reward-rules",
        json=_rule_body(excluded_category_ids=raw_ids),
    )
    assert created.status_code == 201, created.text
    rule_id = created.json()["id"]
    assert created.json()["excluded_category_ids"] == expected

    listed = client.get(f"/accounts/{card.id}/reward-rules").json()
    assert [r["excluded_category_ids"] for r in listed if r["id"] == rule_id] == [expected]

    detail = client.get(f"/accounts/{card.id}").json()
    assert [r["excluded_category_ids"] for r in detail["reward_rules"] if r["id"] == rule_id] == [expected]

    overview = client.get("/reward-rules").json()
    card_overview = next(a for a in overview["accounts"] if a["account_id"] == card.id)
    assert [r["excluded_category_ids"] for r in card_overview["rules"] if r["id"] == rule_id] == [expected]


def test_post_rule_absent_or_null_excluded_categories_stores_empty_list(client, seed, db_session):
    card_a = seed.account("Test Card A", is_credit=True)
    card_b = seed.account("Test Card B", is_credit=True)
    db_session.commit()

    absent = client.post(f"/accounts/{card_a.id}/reward-rules", json=_rule_body())
    null = client.post(f"/accounts/{card_b.id}/reward-rules", json=_rule_body(excluded_category_ids=None))

    assert absent.status_code == 201, absent.text
    assert absent.json()["excluded_category_ids"] == []
    assert null.status_code == 201, null.text
    assert null.json()["excluded_category_ids"] == []


# --- 2. Rule API refusals ---------------------------------------------------------------------------


def test_rule_api_refuses_invalid_excluded_category_ids(client, seed, db_session):
    card = seed.account("Test Card", is_credit=True)
    insurance = seed.category("Insurance", kind="expense")
    salary = seed.category("Salary", kind="income")
    transfer = seed.category("Transfer", kind="transfer_out")
    db_session.commit()
    url = f"/accounts/{card.id}/reward-rules"

    non_basic = client.post(url, json=_rule_body(is_basic=False, excluded_category_ids=[insurance.id]))
    assert non_basic.status_code == 422 and "excluded_category_ids" in _fields(non_basic), non_basic.text

    missing = client.post(url, json=_rule_body(excluded_category_ids=[999999]))
    assert missing.status_code == 422 and "excluded_category_ids" in _fields(missing), missing.text

    income = client.post(url, json=_rule_body(excluded_category_ids=[salary.id]))
    assert income.status_code == 422 and "excluded_category_ids" in _fields(income), income.text

    xfer = client.post(url, json=_rule_body(excluded_category_ids=[transfer.id]))
    assert xfer.status_code == 422 and "excluded_category_ids" in _fields(xfer), xfer.text

    too_many = client.post(url, json=_rule_body(excluded_category_ids=list(range(1, 202))))
    assert too_many.status_code == 422 and "excluded_category_ids" in _fields(too_many), too_many.text
    # refused for its length (the schema's cap), before any id is looked up
    assert [e["type"] for e in too_many.json()["detail"]] == ["too_long"]


# --- 3. PUT carry / clear semantics -----------------------------------------------------------------


def test_put_rule_excluded_categories_carry_and_clear_rules(client, seed, db_session):
    card = seed.account("Test Card", is_credit=True)
    insurance = seed.category("Insurance", kind="expense")
    taxes = seed.category("Taxes", kind="expense")
    db_session.commit()
    url = f"/accounts/{card.id}/reward-rules"

    created = client.post(url, json=_rule_body(excluded_category_ids=[insurance.id, taxes.id]))
    assert created.status_code == 201, created.text
    rule_id = created.json()["id"]
    expected = sorted([insurance.id, taxes.id])

    # PUT without the key while staying basic keeps the stored list.
    kept = client.put(f"{url}/{rule_id}", json=_rule_body(name="Basic Renamed", is_basic=True))
    assert kept.status_code == 200, kept.text
    assert kept.json()["excluded_category_ids"] == expected

    # PUT without the key while making the rule non-basic clears it.
    demoted = client.put(f"{url}/{rule_id}", json=_rule_body(name="Bonus Now", is_basic=False))
    assert demoted.status_code == 200, demoted.text
    assert demoted.json()["excluded_category_ids"] == []

    # Restore exclusions, then PUT with [] clears it.
    restored = client.put(f"{url}/{rule_id}", json=_rule_body(is_basic=True, excluded_category_ids=[insurance.id]))
    assert restored.status_code == 200 and restored.json()["excluded_category_ids"] == [insurance.id]

    cleared_empty = client.put(f"{url}/{rule_id}", json=_rule_body(is_basic=True, excluded_category_ids=[]))
    assert cleared_empty.status_code == 200, cleared_empty.text
    assert cleared_empty.json()["excluded_category_ids"] == []

    # Restore exclusions, then PUT with null clears it.
    restored2 = client.put(f"{url}/{rule_id}", json=_rule_body(is_basic=True, excluded_category_ids=[taxes.id]))
    assert restored2.status_code == 200 and restored2.json()["excluded_category_ids"] == [taxes.id]

    cleared_null = client.put(f"{url}/{rule_id}", json=_rule_body(is_basic=True, excluded_category_ids=None))
    assert cleared_null.status_code == 200, cleared_null.text
    assert cleared_null.json()["excluded_category_ids"] == []


# --- 4–10. POST /entries default behaviour with exclusions -----------------------------------------


def test_post_entry_excluded_category_skips_basic_rule_and_reports_skip(client, seed, db_session):
    card = seed.account("Test Card", is_credit=True, closing_day=15)
    insurance = seed.category("Insurance", kind="expense")
    basic = seed.rule(card, "Basic 1%", is_basic=True, excluded_category_ids=[insurance.id])
    db_session.commit()

    response = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "expense",
            "amount": "1000",
            "entry_date": DAY.isoformat(),
            "category_id": insurance.id,
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["rules"] == []
    assert body["default_rule_skipped"] == {
        "rule_id": basic.id,
        "rule_name": "Basic 1%",
        "category_id": insurance.id,
        "reason": "category_excluded",
    }
    assert _links(db_session, body["id"]) == set()
    assert _accruals(db_session, body["id"]) == []


def test_post_entry_subcategory_of_excluded_main_category_skips_basic_rule(client, seed, db_session):
    card = seed.account("Test Card", is_credit=True, closing_day=15)
    insurance = seed.category("Insurance", kind="expense")
    life = seed.category("Life", kind="expense", parent=insurance)
    basic = seed.rule(card, "Basic 1%", is_basic=True, excluded_category_ids=[insurance.id])
    db_session.commit()

    response = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "expense",
            "amount": "2000",
            "entry_date": DAY.isoformat(),
            "category_id": life.id,
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["rules"] == []
    assert body["default_rule_skipped"] == {
        "rule_id": basic.id,
        "rule_name": "Basic 1%",
        "category_id": life.id,
        "reason": "category_excluded",
    }
    assert _links(db_session, body["id"]) == set()
    assert _accruals(db_session, body["id"]) == []


def test_post_entry_non_excluded_category_attaches_basic_rule(client, seed, db_session):
    card = seed.account("Test Card", is_credit=True, closing_day=15)
    insurance = seed.category("Insurance", kind="expense")
    food = seed.category("Food", kind="expense")
    basic = seed.rule(card, "Basic 1%", is_basic=True, excluded_category_ids=[insurance.id])
    db_session.commit()

    response = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "expense",
            "amount": "500",
            "entry_date": DAY.isoformat(),
            "category_id": food.id,
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert [r["id"] for r in body["rules"]] == [basic.id]
    assert body["default_rule_skipped"] is None
    assert _links(db_session, body["id"]) == {basic.id}
    assert [a.rule_id for a in _accruals(db_session, body["id"])] == [basic.id]


def test_post_entry_explicit_rule_id_overrides_exclusion(client, seed, db_session):
    card = seed.account("Test Card", is_credit=True, closing_day=15)
    insurance = seed.category("Insurance", kind="expense")
    basic = seed.rule(card, "Basic 1%", is_basic=True, excluded_category_ids=[insurance.id])
    db_session.commit()

    response = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "expense",
            "amount": "1000",
            "entry_date": DAY.isoformat(),
            "category_id": insurance.id,
            "reward_rule_ids": [basic.id],
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert [r["id"] for r in body["rules"]] == [basic.id]
    assert body["default_rule_skipped"] is None
    assert _links(db_session, body["id"]) == {basic.id}
    assert [a.rule_id for a in _accruals(db_session, body["id"])] == [basic.id]


def test_post_entry_explicit_empty_reward_rule_ids_does_not_report_skip(client, seed, db_session):
    card = seed.account("Test Card", is_credit=True, closing_day=15)
    insurance = seed.category("Insurance", kind="expense")
    seed.rule(card, "Basic 1%", is_basic=True, excluded_category_ids=[insurance.id])
    db_session.commit()

    response = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "expense",
            "amount": "1000",
            "entry_date": DAY.isoformat(),
            "category_id": insurance.id,
            "reward_rule_ids": [],
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["rules"] == []
    assert body["default_rule_skipped"] is None
    assert _links(db_session, body["id"]) == set()


def test_post_entry_income_kind_is_unaffected(client, seed, db_session):
    card = seed.account("Test Card", is_credit=True, closing_day=15)
    insurance = seed.category("Insurance", kind="expense")
    salary = seed.category("Salary", kind="income")
    seed.rule(card, "Basic 1%", is_basic=True, excluded_category_ids=[insurance.id])
    db_session.commit()

    response = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "income",
            "amount": "3000",
            "entry_date": DAY.isoformat(),
            "category_id": salary.id,
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["rules"] == []
    assert body["default_rule_skipped"] is None


def test_post_entry_ended_excluded_basic_rule_does_not_report_skip(client, seed, db_session):
    card = seed.account("Test Card", is_credit=True, closing_day=15)
    insurance = seed.category("Insurance", kind="expense")
    seed.rule(
        card,
        "Old Basic 1%",
        is_basic=True,
        starts_on=date(2026, 1, 1),
        ends_on=date(2026, 9, 14),
        excluded_category_ids=[insurance.id],
    )
    db_session.commit()

    response = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "expense",
            "amount": "1000",
            "entry_date": DAY.isoformat(),
            "category_id": insurance.id,
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["rules"] == []
    assert body["default_rule_skipped"] is None
    assert _links(db_session, body["id"]) == set()


# --- 11. Splits (POST /splits and PUT /splits/{id}) -------------------------------------------------


def test_splits_apply_exclusions_per_member_and_report_default_rules_skipped(client, seed, db_session):
    card = seed.account("Test Card", is_credit=True, closing_day=15)
    insurance = seed.category("Insurance", kind="expense")
    food = seed.category("Food", kind="expense")
    basic = seed.rule(card, "Basic 1%", is_basic=True, excluded_category_ids=[insurance.id])
    db_session.commit()

    created = client.post(
        "/splits",
        json={
            "entry_date": DAY.isoformat(),
            "members": [
                {"account_id": card.id, "kind": "expense", "amount": "600", "category_id": insurance.id},
                {"account_id": card.id, "kind": "expense", "amount": "400", "category_id": food.id},
            ],
        },
    )

    assert created.status_code == 201, created.text
    body = created.json()
    m0, m1 = body["member_ids"]
    assert _links(db_session, m0) == set()
    assert _links(db_session, m1) == {basic.id}
    assert body["default_rules_skipped"] == [
        {
            "index": 0,
            "rule_id": basic.id,
            "rule_name": "Basic 1%",
            "category_id": insurance.id,
            "reason": "category_excluded",
        }
    ]

    group_id = body["group_id"]
    updated = client.put(
        f"/splits/{group_id}",
        json={
            "entry_date": DAY.isoformat(),
            "members": [
                {"id": m0, "keep": True},
                {"id": m1, "keep": True},
                {"account_id": card.id, "kind": "expense", "amount": "300", "category_id": insurance.id},
            ],
        },
    )

    assert updated.status_code == 200, updated.text
    ubody = updated.json()
    u2 = ubody["member_ids"][2]
    assert _links(db_session, u2) == set()
    assert ubody["default_rules_skipped"] == [
        {
            "index": 2,
            "rule_id": basic.id,
            "rule_name": "Basic 1%",
            "category_id": insurance.id,
            "reason": "category_excluded",
        }
    ]


def test_converting_an_entry_into_a_split_reports_the_skipped_default_of_a_new_member(client, seed, db_session):
    card = seed.account("Test Card", is_credit=True, closing_day=15)
    insurance = seed.category("Insurance", kind="expense")
    food = seed.category("Food", kind="expense")
    basic = seed.rule(card, "Basic 1%", is_basic=True, excluded_category_ids=[insurance.id])
    db_session.commit()
    anchor = client.post(
        "/entries",
        json={"account_id": card.id, "kind": "expense", "amount": "700", "entry_date": DAY.isoformat(),
              "category_id": food.id},
    )
    assert anchor.status_code == 201, anchor.text
    anchor_id = anchor.json()["id"]
    assert _links(db_session, anchor_id) == {basic.id}

    converted = client.put(
        f"/entries/{anchor_id}/split",
        json={
            "entry_date": DAY.isoformat(),
            "members": [
                {"id": anchor_id, "account_id": card.id, "kind": "expense", "amount": "700", "category_id": food.id,
                 "reward_rule_ids": [basic.id]},
                {"account_id": card.id, "kind": "expense", "amount": "300", "category_id": insurance.id},
            ],
        },
    )

    assert converted.status_code == 200, converted.text
    body = converted.json()
    assert body["member_ids"][0] == anchor_id
    assert _links(db_session, body["member_ids"][1]) == set()
    assert body["default_rules_skipped"] == [
        {"index": 1, "rule_id": basic.id, "rule_name": "Basic 1%", "category_id": insurance.id,
         "reason": "category_excluded"}
    ]


# --- 12. Ambiguity before exclusions ----------------------------------------------------------------


def test_two_basic_rules_on_one_day_still_409_ambiguous_even_when_one_excludes_category(client, seed, db_session):
    card = seed.account("Test Card", is_credit=True, closing_day=15)
    insurance = seed.category("Insurance", kind="expense")
    first = seed.rule(card, "Basic A", is_basic=True, excluded_category_ids=[insurance.id])
    second = seed.rule(card, "Basic B", is_basic=True)
    db_session.commit()

    refused = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "expense",
            "amount": "1000",
            "entry_date": DAY.isoformat(),
            "category_id": insurance.id,
        },
    )

    assert refused.status_code == 409, refused.text
    assert refused.json()["message"].startswith("basic_rule_ambiguous")
    assert str(first.id) in refused.json()["message"] and str(second.id) in refused.json()["message"]
    assert _entries_of(db_session, card.id) == []


# --- 13. confirm_default_rules races ----------------------------------------------------------------


def test_exclusion_added_after_default_inferred_is_refused_for_retry(client, seed, db_session, monkeypatch):
    card = seed.account("Test Card", is_credit=True, closing_day=15)
    insurance = seed.category("Insurance", kind="expense")
    basic = seed.rule(card, "Basic 1%", is_basic=True)
    db_session.commit()
    real = entry_write_service.create_entry

    def create_then_exclude(db, payload):
        entry_id = real(db, payload)
        db.get(RewardRule, basic.id).excluded_category_ids = [insurance.id]
        db.flush()
        return entry_id

    monkeypatch.setattr(entry_write_service, "create_entry", create_then_exclude)
    response = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "expense",
            "amount": "1000",
            "entry_date": DAY.isoformat(),
            "category_id": insurance.id,
        },
    )

    assert response.status_code == 409, response.text
    assert response.json()["message"].startswith("retry")
    assert _entries_of(db_session, card.id) == []


def test_exclusion_removed_after_default_skipped_is_refused_for_retry(client, seed, db_session, monkeypatch):
    card = seed.account("Test Card", is_credit=True, closing_day=15)
    insurance = seed.category("Insurance", kind="expense")
    basic = seed.rule(card, "Basic 1%", is_basic=True, excluded_category_ids=[insurance.id])
    db_session.commit()
    real = entry_write_service.create_entry

    def create_then_unexclude(db, payload):
        entry_id = real(db, payload)
        db.get(RewardRule, basic.id).excluded_category_ids = []
        db.flush()
        return entry_id

    monkeypatch.setattr(entry_write_service, "create_entry", create_then_unexclude)
    response = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "expense",
            "amount": "1000",
            "entry_date": DAY.isoformat(),
            "category_id": insurance.id,
        },
    )

    assert response.status_code == 409, response.text
    assert response.json()["message"].startswith("retry")
    assert _entries_of(db_session, card.id) == []


def test_skipped_rule_disabled_during_the_write_is_refused_for_retry(client, seed, db_session, monkeypatch):
    """The skip itself moved (the rule stopped being the card's basic rule that day) though no rule is attached
    either way: the answer would name a rule that no longer applies, so the write is retried."""
    card = seed.account("Test Card", is_credit=True, closing_day=15)
    insurance = seed.category("Insurance", kind="expense")
    basic = seed.rule(card, "Basic 1%", is_basic=True, excluded_category_ids=[insurance.id])
    db_session.commit()
    real = entry_write_service.create_entry

    def create_then_disable(db, payload):
        entry_id = real(db, payload)
        db.get(RewardRule, basic.id).is_enabled = False
        db.flush()
        return entry_id

    monkeypatch.setattr(entry_write_service, "create_entry", create_then_disable)
    response = client.post(
        "/entries",
        json={
            "account_id": card.id,
            "kind": "expense",
            "amount": "1000",
            "entry_date": DAY.isoformat(),
            "category_id": insurance.id,
        },
    )

    assert response.status_code == 409, response.text
    assert response.json()["message"].startswith("retry")
    assert _entries_of(db_session, card.id) == []


def test_confirmation_holds_skipped_rule_against_rule_writes_until_commit(pg_engine, seed, db_session):
    card = seed.account("Test Card", is_credit=True, closing_day=15)
    insurance = seed.category("Insurance", kind="expense")
    basic = seed.rule(card, "Basic 1%", is_basic=True, excluded_category_ids=[insurance.id])
    db_session.commit()
    factory = sessionmaker(bind=pg_engine, autoflush=False)

    with factory() as writer, factory() as rule_writer:
        chosen = entry_write_service.resolve_default_rules(writer, [(card.id, DAY, insurance.id)])
        assert chosen == {(card.id, DAY, insurance.id): entry_write_service.DefaultChoice(None, basic.id)}
        entry_write_service.confirm_default_rules(writer, chosen)

        with pytest.raises(CodedConflictError) as refused:
            reward_engine.lock_rules_for_write(rule_writer, {basic.id})
        assert refused.value.code == RETRY
        rule_writer.rollback()

        writer.rollback()
        reward_engine.lock_rules_for_write(rule_writer, {basic.id})
        rule_writer.rollback()


# --- 14. Category delete refusal --------------------------------------------------------------------


def test_delete_category_refused_while_excluded_by_reward_rule_then_succeeds(client, seed, db_session):
    card = seed.account("Test Card", is_credit=True)
    insurance = seed.category("Insurance", kind="expense")
    basic = seed.rule(card, "Basic 1%", is_basic=True, excluded_category_ids=[insurance.id])
    db_session.commit()

    refused = client.delete(f"/categories/{insurance.id}")
    assert refused.status_code == 409, refused.text
    assert refused.json()["message"] == "category is excluded by 1 reward rules; remove it from them first"

    cleared = client.put(
        f"/accounts/{card.id}/reward-rules/{basic.id}",
        json=_rule_body(excluded_category_ids=[]),
    )
    assert cleared.status_code == 200, cleared.text

    deleted = client.delete(f"/categories/{insurance.id}")
    assert deleted.status_code == 204, deleted.text


# --- 15. Category delete against a rule write in flight ---------------------------------------------
# The list has no foreign key: the two writes are kept apart by row locks on the category.


def test_category_delete_waits_for_a_rule_write_listing_it_and_is_then_refused(pg_engine, seed, db_session):
    card = seed.account("Test Card", is_credit=True)
    insurance = seed.category("Insurance", kind="expense")
    basic = seed.rule(card, "Basic 1%", is_basic=True)
    db_session.commit()
    factory = sessionmaker(bind=pg_engine, autoflush=False)
    outcome: dict = {}

    with factory() as rule_writer, factory() as deleter:
        deleter.execute(text("SET lock_timeout = '10s'"))  # a regression that deadlocks fails instead of hanging

        def delete():
            try:
                settings_service.delete_category(deleter, insurance.id)
                outcome["deleted"] = True
            except Exception as exc:  # surfaced by the assertions below
                outcome["error"] = exc

        reward_rule_service.update(
            rule_writer, card.id, basic.id, RewardRuleIn(**_rule_body(excluded_category_ids=[insurance.id]))
        )
        worker = threading.Thread(target=delete)
        worker.start()
        worker.join(0.5)
        assert worker.is_alive()  # the delete waits for the rule write, whose list it cannot see yet
        rule_writer.commit()
        worker.join(10)
        assert not worker.is_alive()
        assert "deleted" not in outcome
        assert isinstance(outcome.get("error"), ConflictError), outcome
        assert str(outcome["error"]) == "category is excluded by 1 reward rules; remove it from them first"
        deleter.rollback()

    db_session.expire_all()
    assert db_session.get(Category, insurance.id) is not None
    assert db_session.get(RewardRule, basic.id).excluded_category_ids == [insurance.id]


def test_rule_write_listing_a_category_under_delete_is_refused_for_retry_then_as_unknown(pg_engine, seed, db_session):
    card = seed.account("Test Card", is_credit=True)
    insurance = seed.category("Insurance", kind="expense")
    basic = seed.rule(card, "Basic 1%", is_basic=True)
    db_session.commit()
    card_id, rule_id, category_id = card.id, basic.id, insurance.id  # the category row is gone by the end
    factory = sessionmaker(bind=pg_engine, autoflush=False)
    payload = RewardRuleIn(**_rule_body(excluded_category_ids=[category_id]))

    with factory() as deleter, factory() as rule_writer:
        rule_writer.execute(text("SET lock_timeout = '10s'"))  # a regression that waits fails instead of hanging
        rule_writer.commit()
        settings_service.delete_category(deleter, category_id)  # not committed yet

        started = time.monotonic()
        with pytest.raises(CodedConflictError) as busy:  # a rule writer never waits
            reward_rule_service.update(rule_writer, card_id, rule_id, payload)
        assert busy.value.code == RETRY
        assert time.monotonic() - started < 5  # refused at once, not after the lock timeout
        rule_writer.rollback()

        deleter.commit()
        with pytest.raises(ValidationError) as unknown:
            reward_rule_service.update(rule_writer, card_id, rule_id, payload)
        assert unknown.value.field == "excluded_category_ids"
        rule_writer.rollback()

    db_session.expunge_all()
    assert db_session.get(Category, category_id) is None
    assert db_session.get(RewardRule, rule_id).excluded_category_ids == []


def test_two_rule_writes_excluding_the_same_category_do_not_block_each_other(pg_engine, seed, db_session):
    """The category lock is a shared one (FOR KEY SHARE): rules of different cards may name the same category in
    writes that overlap, and a rule may be saved again while another write holding the category is still open."""
    card_a = seed.account("Test Card A", is_credit=True)
    card_b = seed.account("Test Card B", is_credit=True)
    insurance = seed.category("Insurance", kind="expense")
    basic_a = seed.rule(card_a, "Basic 1%", is_basic=True)
    basic_b = seed.rule(card_b, "Basic 1%", is_basic=True)
    db_session.commit()
    factory = sessionmaker(bind=pg_engine, autoflush=False)
    payload = RewardRuleIn(**_rule_body(excluded_category_ids=[insurance.id]))

    with factory() as first, factory() as second:
        reward_rule_service.update(first, card_a.id, basic_a.id, payload)
        reward_rule_service.update(second, card_b.id, basic_b.id, payload)  # first is still open
        second.commit()
        first.commit()

    db_session.expire_all()
    assert db_session.get(RewardRule, basic_a.id).excluded_category_ids == [insurance.id]
    assert db_session.get(RewardRule, basic_b.id).excluded_category_ids == [insurance.id]
