"""#585: MOZE-era purchases — no recompute on non-reward edits (Part A) and no silent first engine reward on
reward-relevant edits (Part B). Fixtures are invented."""

from datetime import date
from decimal import Decimal
import json
import uuid

import pytest
from sqlalchemy import event, select, text

from app import auth
from app.models import EntryRewardRule, LedgerEntry, RewardAccrual
from app.services import reward_engine, reward_posting

DAY = date(2026, 3, 5)
DAY2 = date(2026, 3, 10)
BOOKED = date(2026, 4, 1)
WINDOW_TEXT = "2026-02-16..2026-03-15"  # closing_day=15 containing 2026-03-05 and 2026-03-10

ADMIN = {"Authorization": "Bearer adm-token"}
WRITE = {"Authorization": "Bearer wr-token"}
SPA = {"Authorization": "Bearer spa-token"}


@pytest.fixture(autouse=True)
def after_cutover(monkeypatch):
    monkeypatch.setenv("ACCOUNTING_IMPORT_LOCKED", "true")


@pytest.fixture
def scoped(monkeypatch):
    monkeypatch.setenv(auth.TOKENS_ENV, "adm:adm-token,wr:wr-token,spa:spa-token")
    monkeypatch.setenv(auth.SCOPES_ENV, "adm=read,write,admin; wr=read,write; spa=legacy")


def _accruals(db, entry_id: int | None = None) -> list[tuple]:
    db.expire_all()
    q = select(RewardAccrual).order_by(RewardAccrual.id)
    if entry_id is not None:
        q = q.where(RewardAccrual.source_entry_id == entry_id)
    return [(a.source_entry_id, a.rule_id, a.state, a.amount) for a in db.scalars(q)]


def _reward_ids(db) -> list[int]:
    db.expire_all()
    return list(db.scalars(select(LedgerEntry.id).where(LedgerEntry.kind == "reward").order_by(LedgerEntry.id)))


def _moze_reward(seed, account, purchase, rule, amount, moze_id="0000-R1"):
    return seed.entry(
        account, amount, kind="reward", day=BOOKED, source="moze_backup", moze_id=moze_id,
        name="測試回饋", reward_source_entry_id=purchase.id, reward_rule_id=rule.id,
    )


def _body(account_id: int, *rule_ids: int, amount: str = "1000", day: date = DAY, **fields) -> dict:
    out = {
        "account_id": account_id, "kind": "expense", "amount": amount,
        "entry_date": day.isoformat(), "reward_rule_ids": list(rule_ids),
    }
    out.update(fields)
    return out


def _first_reward_detail(response) -> str:
    assert response.status_code == 409, response.text
    code, sep, detail = response.json()["message"].partition(": ")
    assert code == "first_reward_unconfirmed" and sep == ": ", response.text
    assert "\n" not in detail
    return detail


def _preview_body(response) -> dict:
    body = json.loads(_first_reward_detail(response))
    assert set(body) == {"new_items", "adjustments", "total", "first_reward_token"}
    assert body["first_reward_token"]
    assert body["new_items"]
    net = sum((Decimal(item["amount"]) for item in body["new_items"]), Decimal("0"))
    net += sum((Decimal(item["after"]) - Decimal(item["before"]) for item in body["adjustments"]), Decimal("0"))
    assert net == Decimal(body["total"])
    return body


def _parse_first_reward_preview(response) -> tuple[list[tuple[int, int, str, Decimal, str]], Decimal]:
    body = _preview_body(response)
    return [
        (item.get("entry_id", item.get("request_key")), item["rule_id"], item["rule_name"], Decimal(item["amount"]),
         f"{item['window_start']}..{item['window_end']}")
        for item in body["new_items"]
    ], Decimal(body["total"])


def _accrual_rows(db) -> dict[int, tuple]:
    """Detached scalar snapshot including identity, both window boundaries, and amount."""
    db.expire_all()
    return {
        row.id: (row.source_entry_id, row.rule_id, row.window_start.isoformat(), row.window_end.isoformat(),
                 Decimal(row.amount))
        for row in db.scalars(select(RewardAccrual).order_by(RewardAccrual.id))
    }


def _confirm_params(preview):
    return {"confirm_first_reward": "true", "first_reward_token": _preview_body(preview)["first_reward_token"]}


def _assert_preview_matches_rows(body, before, after, *, request_entries=None, allow_zero_entries=()):
    """Compare every new and changed row, resolving request-local identities by submitted member position."""
    request_entries = request_entries or {}
    allowed_zero = set(allow_zero_entries)

    def identity(item):
        if "request_key" in item:
            assert "entry_id" not in item and "accrual_id" not in item
            entry_id = request_entries[item["request_key"]]
        else:
            entry_id = item["entry_id"]
        assert entry_id in {row[0] for row in after.values()}
        return entry_id, item["rule_id"], item["window_start"], item["window_end"]

    new_rows = [row for rid, row in after.items() if rid not in before]
    expected_new = [(*identity(item), Decimal(item["amount"])) for item in body["new_items"]]
    assert any(row[-1] != 0 for row in new_rows)
    assert all(row[-1] != 0 for row in new_rows if row[0] not in allowed_zero)
    assert sorted(expected_new) == sorted(new_rows)
    assert set(before) <= set(after)
    changed = [(rid, *row[:-1], before[rid][-1], row[-1])
               for rid, row in after.items() if rid in before and row != before[rid]]
    expected_changes = [
        (item["accrual_id"], *identity(item), Decimal(item["before"]), Decimal(item["after"]))
        for item in body["adjustments"]
    ]
    assert all(item["accrual_id"] in before and item["accrual_id"] in after for item in body["adjustments"])
    assert sorted(expected_changes) == sorted(changed)
    net = sum((row[-1] for row in new_rows), Decimal("0"))
    net += sum((row[-1] - row[-2] for row in changed), Decimal("0"))
    assert Decimal(body["total"]) == net


_SNAPSHOT_TABLES = {
    "ledger_entry": "id",
    "entry_reward_rule": "entry_id, rule_id",
    "entry_group": "id",
    "reward_accrual": "id",
}


def _db_snapshot(db) -> dict[str, list[str]]:
    """Full row snapshot of every ledger/reward table: equal before and after proves nothing was written."""
    db.expire_all()
    return {
        table: list(db.scalars(text(f"SELECT t::text FROM {table} t ORDER BY {order}")))
        for table, order in _SNAPSHOT_TABLES.items()
    }


def _moze_purchase_with_second_rule(seed, db, *, second_rule_kw=None, amount="1000", day=DAY, moze_id="0000-P1"):
    """MOZE-era purchase linked to `old` (with a MOZE reward row) and `second` (never computed, no accrual)."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    old = seed.rule(card, "規則甲", rate=Decimal("1"))
    second = seed.rule(card, "規則乙", **(second_rule_kw or {"rate": Decimal("2")}))
    purchase = seed.entry(card, f"-{amount}", day=day, source="moze_backup", moze_id=moze_id, name="原始名稱")
    db.add_all([
        EntryRewardRule(entry_id=purchase.id, rule_id=old.id),
        EntryRewardRule(entry_id=purchase.id, rule_id=second.id),
    ])
    reward = _moze_reward(seed, card, purchase, old, "10", f"{moze_id}-R")
    db.commit()
    return card, old, second, purchase, reward


# --- Part A: no recompute when no reward-relevant field changed -----------------------------------------------


def test_part_a_non_reward_edit_on_moze_purchase_creates_no_accrual(client, seed, db_session):
    card, old, second, purchase, reward = _moze_purchase_with_second_rule(seed, db_session)
    purchase_id, reward_id, old_id, second_id = purchase.id, reward.id, old.id, second.id

    res = client.put(
        f"/entries/{purchase_id}",
        json=_body(
            card.id, old_id, second_id,
            name="改名稱", merchant="測試商家", description="改備註", tags=["標籤甲"],
        ),
    )

    assert res.status_code == 200, res.text
    assert _accruals(db_session, purchase_id) == []
    assert _reward_ids(db_session) == [reward_id]
    db_session.expire_all()
    saved = db_session.get(LedgerEntry, purchase_id)
    assert (saved.name, saved.merchant, saved.description, saved.tags) == ("改名稱", "測試商家", "改備註", ["標籤甲"])


def test_part_a_project_change_moves_engine_rewards_without_recomputing(client, seed, db_session):
    # (1) MOZE-era purchase with uncomputed second rule: project change -> 200, no new accrual
    card, old, second, purchase, reward = _moze_purchase_with_second_rule(seed, db_session)
    p1, p2 = seed.project("專案甲"), seed.project("專案乙")
    purchase.project_id = p1.id
    reward.project_id = p1.id
    db_session.commit()
    purchase_id, reward_id, old_id, second_id, p1_id, p2_id = (
        purchase.id, reward.id, old.id, second.id, p1.id, p2.id
    )

    res = client.put(
        f"/entries/{purchase_id}",
        json=_body(card.id, old_id, second_id, project_id=p2_id),
    )
    assert res.status_code == 200, res.text
    assert _accruals(db_session, purchase_id) == []
    db_session.expire_all()
    assert db_session.get(LedgerEntry, reward_id).project_id == p1_id  # MOZE rows stay history

    # (2) Normal purchase with a posted engine reward: project change moves its engine reward row to new project
    created = client.post("/entries", json=_body(card.id, old_id, amount="1000", project_id=p1_id))
    assert created.status_code == 201, created.text
    normal_id = created.json()["id"]
    accrual = db_session.scalar(select(RewardAccrual).where(RewardAccrual.source_entry_id == normal_id))
    assert reward_posting.post_accrual(db_session, accrual.id, on=BOOKED) == "posted"
    db_session.commit()
    engine_reward_id = accrual.ledger_entry_id
    assert db_session.get(LedgerEntry, engine_reward_id).project_id == p1_id

    moved = client.put(f"/entries/{normal_id}", json=_body(card.id, old_id, amount="1000", project_id=p2_id))
    assert moved.status_code == 200, moved.text
    db_session.expire_all()
    assert db_session.get(LedgerEntry, engine_reward_id).project_id == p2_id
    assert db_session.get(LedgerEntry, normal_id).review_reason is None


def test_part_a_normal_purchase_amount_change_still_reprices(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    rule = seed.rule(card, "規則甲", rate=Decimal("1"))
    db_session.commit()
    created = client.post("/entries", json=_body(card.id, rule.id, amount="1000"))
    assert created.status_code == 201, created.text
    entry_id = created.json()["id"]
    assert _accruals(db_session, entry_id) == [(entry_id, rule.id, "estimated", Decimal("10.0000"))]

    updated = client.put(f"/entries/{entry_id}", json=_body(card.id, rule.id, amount="2500"))
    assert updated.status_code == 200, updated.text
    assert _accruals(db_session, entry_id) == [(entry_id, rule.id, "estimated", Decimal("25.0000"))]


def test_part_a_financial_key_includes_kind_and_refunds_entry_id(seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    orig = seed.entry(card, "-100", day=DAY, kind="expense")
    entry = seed.entry(card, "-100", day=DAY, kind="expense")
    db_session.flush()
    base = reward_engine.financial_key(entry, [])

    entry.kind = "receivable"
    assert reward_engine.financial_key(entry, []) != base

    entry.kind = "expense"
    assert reward_engine.financial_key(entry, []) == base

    entry.refunds_entry_id = orig.id
    assert reward_engine.financial_key(entry, []) != base


# --- Part B: first engine reward on a MOZE-era purchase needs confirmation ------------------------------------


def test_part_b_reward_relevant_edit_returns_409_and_leaves_row_unchanged_until_confirmed(client, seed, db_session):
    card, old, second, purchase, _ = _moze_purchase_with_second_rule(seed, db_session)
    purchase_id, old_id, second_id = purchase.id, old.id, second.id

    refused = client.put(
        f"/entries/{purchase_id}",
        json=_body(card.id, old_id, second_id, amount="2000", name="新名稱"),
    )
    items, total = _parse_first_reward_preview(refused)
    assert items == [(purchase_id, second_id, "規則乙", Decimal("40"), WINDOW_TEXT)]
    assert total == Decimal("40")

    # Nothing written on 409
    db_session.expire_all()
    stored = db_session.get(LedgerEntry, purchase_id)
    assert (stored.amount, stored.name) == (Decimal("-1000.0000"), "原始名稱")
    assert _accruals(db_session, purchase_id) == []

    # Confirmed call books normally
    confirmed = client.put(
        f"/entries/{purchase_id}",
        params=_confirm_params(refused),
        json=_body(card.id, old_id, second_id, amount="2000", name="新名稱"),
    )
    assert confirmed.status_code == 200, confirmed.text
    db_session.expire_all()
    assert db_session.get(LedgerEntry, purchase_id).amount == Decimal("-2000.0000")
    assert _accruals(db_session, purchase_id) == [(purchase_id, second_id, "estimated", Decimal("40.0000"))]

    # Subsequent edit on the same rule already has an accrual -> no confirmation needed
    later = client.put(
        f"/entries/{purchase_id}",
        json=_body(card.id, old_id, second_id, amount="2500", name="再改"),
    )
    assert later.status_code == 200, later.text
    assert _accruals(db_session, purchase_id) == [(purchase_id, second_id, "estimated", Decimal("50.0000"))]


def test_part_b_confirm_requires_admin_scope(client, seed, db_session, scoped):
    card, old, second, purchase, _ = _moze_purchase_with_second_rule(seed, db_session)
    purchase_id, old_id, second_id = purchase.id, old.id, second.id
    payload = _body(card.id, old_id, second_id, amount="2000")

    # Write-only token gets 409 without param, 403 with confirm param
    preview = client.put(f"/entries/{purchase_id}", headers=WRITE, json=payload)
    assert _first_reward_detail(preview)
    forbidden = client.put(
        f"/entries/{purchase_id}", headers=WRITE, params={"confirm_first_reward": "true"}, json=payload,
    )
    assert forbidden.status_code == 403, forbidden.text
    assert forbidden.json()["message"] == "scope"
    assert _accruals(db_session, purchase_id) == []

    # Admin token confirms
    ok = client.put(
        f"/entries/{purchase_id}", headers=ADMIN, params=_confirm_params(preview), json=payload,
    )
    assert ok.status_code == 200, ok.text
    assert _accruals(db_session, purchase_id) == [(purchase_id, second_id, "estimated", Decimal("40.0000"))]


def test_part_b_all_five_routes_accept_confirm_and_enforce_admin_scope(client, seed, db_session, scoped):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    wallet = seed.account("測試錢包")
    old = seed.rule(card, "規則甲", rate=Decimal("1"))
    second = seed.rule(card, "規則乙", rate=Decimal("2"))
    db_session.commit()
    old_id, second_id = old.id, second.id

    # 1. PUT /entries/{id}/reward-rules
    p_rules = seed.entry(card, "-1000", day=DAY, source="moze_backup", moze_id="0000-R5-1")
    db_session.add(EntryRewardRule(entry_id=p_rules.id, rule_id=old_id))
    _moze_reward(seed, card, p_rules, old, "10", "0000-RR5-1")
    db_session.commit()
    url_rules = f"/entries/{p_rules.id}/reward-rules"
    preview = client.put(url_rules, headers=WRITE, json={"reward_rule_ids": [old_id, second_id]})
    assert _first_reward_detail(preview)
    assert client.put(url_rules, headers=WRITE, params={"confirm_first_reward": "true"},
                      json={"reward_rule_ids": [old_id, second_id]}).status_code == 403
    assert client.put(url_rules, headers=SPA, params=_confirm_params(preview),
                      json={"reward_rule_ids": [old_id, second_id]}).status_code == 200

    # 2. PUT /transfers/{group_id}
    t_body = {"from_account_id": card.id, "to_account_id": wallet.id, "out_amount": "1000",
              "entry_date": DAY.isoformat()}
    created_t = client.post("/transfers", headers=ADMIN, json=t_body).json()
    out_id, t_gid = created_t["out_entry_id"], created_t["transfer_group_id"]
    db_session.add(EntryRewardRule(entry_id=out_id, rule_id=old_id))
    _moze_reward(seed, card, db_session.get(LedgerEntry, out_id), old, "10", "0000-TR5-1")
    db_session.commit()
    t_put = {**t_body, "out_amount": "1500", "reward_rule_ids": [old_id, second_id]}
    preview = client.put(f"/transfers/{t_gid}", headers=WRITE, json=t_put)
    assert _first_reward_detail(preview)
    assert client.put(f"/transfers/{t_gid}", headers=WRITE, params={"confirm_first_reward": "true"},
                      json=t_put).status_code == 403
    assert client.put(f"/transfers/{t_gid}", headers=ADMIN, params=_confirm_params(preview),
                      json=t_put).status_code == 200

    # 3. PUT /splits/{id}
    member = lambda amt, **f: {"account_id": card.id, "kind": "expense", "amount": amt, **f}  # noqa: E731
    created_s = client.post("/splits", headers=ADMIN, json={"entry_date": DAY.isoformat(),
                                                            "members": [member("600"), member("400")]}).json()
    m1, m2, s_gid = created_s["member_ids"][0], created_s["member_ids"][1], created_s["group_id"]
    db_session.add(EntryRewardRule(entry_id=m1, rule_id=old_id))
    _moze_reward(seed, card, db_session.get(LedgerEntry, m1), old, "6", "0000-SR5-1")
    db_session.commit()
    s_put = {"entry_date": DAY.isoformat(),
             "members": [member("700", id=m1, reward_rule_ids=[old_id, second_id]), member("400", id=m2)]}
    preview = client.put(f"/splits/{s_gid}", headers=WRITE, json=s_put)
    assert _first_reward_detail(preview)
    assert client.put(f"/splits/{s_gid}", headers=WRITE, params={"confirm_first_reward": "true"},
                      json=s_put).status_code == 403
    assert client.put(f"/splits/{s_gid}", headers=ADMIN, params=_confirm_params(preview),
                      json=s_put).status_code == 200

    # 4. PUT /entries/{id}/split
    p_conv = seed.entry(card, "-1000", day=DAY, source="moze_backup", moze_id="0000-C5-1")
    db_session.add(EntryRewardRule(entry_id=p_conv.id, rule_id=old_id))
    _moze_reward(seed, card, p_conv, old, "10", "0000-CR5-1")
    db_session.commit()
    c_put = {"entry_date": DAY.isoformat(),
             "members": [member("600", id=p_conv.id, reward_rule_ids=[old_id, second_id]), member("400")]}
    preview = client.put(f"/entries/{p_conv.id}/split", headers=WRITE, json=c_put)
    assert _first_reward_detail(preview)
    assert client.put(f"/entries/{p_conv.id}/split", headers=WRITE, params={"confirm_first_reward": "true"},
                      json=c_put).status_code == 403
    assert client.put(f"/entries/{p_conv.id}/split", headers=ADMIN, params=_confirm_params(preview),
                      json=c_put).status_code == 200


def test_part_b_zero_effect_proceeds_and_creates_no_accrual(client, seed, db_session):
    # Single 0.3 % on 156 = 0.4680 -> total_rounding="round" rounds to 0 -> effect == 0 -> 200 and no accrual
    card, old, small, purchase, _ = _moze_purchase_with_second_rule(
        seed, db_session,
        second_rule_kw={"rate": Decimal("0.3"), "txn_rounding": "keep", "total_rounding": "round"},
        amount="150",
    )
    purchase_id, old_id, small_id = purchase.id, old.id, small.id

    res = client.put(f"/entries/{purchase_id}", json=_body(card.id, old_id, small_id, amount="156"))

    assert res.status_code == 200, res.text
    assert _accruals(db_session, purchase_id) == []
    db_session.expire_all()
    assert db_session.get(LedgerEntry, purchase_id).amount == Decimal("-156.0000")


def test_part_b_window_aggregation_two_fifties_round_half_up_and_floor(client, seed, db_session):
    """Window aggregation case:
    1) Rule: 1% rate, txn_rounding="keep", total_rounding="round" (ROUND_HALF_UP in reward_math).
       Two MOZE-era purchases of 50 in the same statement window:
       - Each has estimate 0.5000.
       - Because reward_math maps "round" to Decimal.ROUND_HALF_UP, the first 50 ALONE rounds 0.5 -> 1, so the
         first edit already sees window delta = 1 -> 409 `first_reward_unconfirmed`!
       - Once the first 50 is confirmed (window total is now 1), editing the second 50 brings the raw sum from
         0.5 to 1.0, whose rounded window total is STILL 1 (delta = 1 - 1 = 0), so the second edit succeeds with
         no accrual created for the second 50.
    2) With total_rounding="floor" (or two 30s with total_rounding="round"), a single purchase alone rounds to 0,
       while a second purchase in the same window pushes the window total from 0 to 1 -> 409!
    """
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    old = seed.rule(card, "規則甲", rate=Decimal("1"))
    round_rule = seed.rule(card, "四捨五入規則", rate=Decimal("1"), txn_rounding="keep", total_rounding="round")
    floor_rule = seed.rule(card, "無條件捨去規則", rate=Decimal("1"), txn_rounding="keep", total_rounding="floor")

    p1 = seed.entry(card, "-40", day=DAY, source="moze_backup", moze_id="0000-W1")
    p2 = seed.entry(card, "-40", day=DAY2, source="moze_backup", moze_id="0000-W2")
    db_session.add_all([
        EntryRewardRule(entry_id=p1.id, rule_id=old.id),
        EntryRewardRule(entry_id=p1.id, rule_id=round_rule.id),
        EntryRewardRule(entry_id=p2.id, rule_id=old.id),
        EntryRewardRule(entry_id=p2.id, rule_id=round_rule.id),
    ])
    _moze_reward(seed, card, p1, old, "1", "0000-WR1")
    _moze_reward(seed, card, p2, old, "1", "0000-WR2")
    db_session.commit()
    p1_id, p2_id, old_id, round_id, floor_id = p1.id, p2.id, old.id, round_rule.id, floor_rule.id

    # First 50 alone with total_rounding="round": ROUND_HALF_UP(0.5) = 1 -> 409
    first_409 = client.put(f"/entries/{p1_id}", json=_body(card.id, old_id, round_id, amount="50", day=DAY))
    items, total = _parse_first_reward_preview(first_409)
    assert items == [(p1_id, round_id, "四捨五入規則", Decimal("1"), WINDOW_TEXT)]
    assert total == Decimal("1")

    # Confirm the first 50 -> window total becomes 1
    assert client.put(
        f"/entries/{p1_id}", params=_confirm_params(first_409),
        json=_body(card.id, old_id, round_id, amount="50", day=DAY),
    ).status_code == 200
    assert _accruals(db_session, p1_id) == [(p1_id, round_id, "estimated", Decimal("1.0000"))]

    # Second 50 in the same window: raw 0.5 + 0.5 = 1.0 -> rounded total still 1 -> delta 0 -> 200, no accrual on p2
    second_ok = client.put(f"/entries/{p2_id}", json=_body(card.id, old_id, round_id, amount="50", day=DAY2))
    assert second_ok.status_code == 200, second_ok.text
    assert _accruals(db_session, p2_id) == []

    # Now test true aggregation jump (0 -> 1) across two entries in the same window:
    # A normal purchase of 50 under floor_rule has estimate=0.5, amount=0 (floor(0.5) = 0).
    normal = client.post("/entries", json=_body(card.id, floor_id, amount="50", day=DAY))
    assert normal.status_code == 201, normal.text
    normal_id = normal.json()["id"]
    assert _accruals(db_session, normal_id) == [(normal_id, floor_id, "estimated", Decimal("0.0000"))]

    # A MOZE-era purchase of 50 in the same window: alone floor(0.5) = 0, together floor(0.5 + 0.5) = 1 -> 409!
    m_floor = seed.entry(card, "-40", day=DAY2, source="moze_backup", moze_id="0000-WF1")
    db_session.add_all([
        EntryRewardRule(entry_id=m_floor.id, rule_id=old_id),
        EntryRewardRule(entry_id=m_floor.id, rule_id=floor_id),
    ])
    _moze_reward(seed, card, m_floor, old, "1", "0000-WRF1")
    db_session.commit()
    m_floor_id = m_floor.id

    agg_409 = client.put(f"/entries/{m_floor_id}", json=_body(card.id, old_id, floor_id, amount="50", day=DAY2))
    items, total = _parse_first_reward_preview(agg_409)
    assert items == [(m_floor_id, floor_id, "無條件捨去規則", Decimal("0.5"), WINDOW_TEXT)]
    adjustment = _preview_body(agg_409)["adjustments"]
    assert len(adjustment) == 1
    assert (adjustment[0]["entry_id"], adjustment[0]["before"], adjustment[0]["after"]) == (normal_id, "0", "0.5")
    assert total == Decimal("1")
    assert _accruals(db_session, m_floor_id) == []

    before_rows = _accrual_rows(db_session)
    # Confirming it books the accrual and recomputes the window total to 1
    agg_ok = client.put(
        f"/entries/{m_floor_id}", params=_confirm_params(agg_409),
        json=_body(card.id, old_id, floor_id, amount="50", day=DAY2),
    )
    assert agg_ok.status_code == 200, agg_ok.text
    _assert_preview_matches_rows(_preview_body(agg_409), before_rows, _accrual_rows(db_session))
    floor_rows = [row for row in _accruals(db_session) if row[1] == floor_id]
    assert len(floor_rows) == 2
    assert sum(row[3] for row in floor_rows) == Decimal("1.0000")


def test_part_b_disabled_linked_rule_behaves_the_same(client, seed, db_session):
    card, old, disabled, purchase, _ = _moze_purchase_with_second_rule(
        seed, db_session, second_rule_kw={"rate": Decimal("2"), "enabled": False},
    )
    purchase_id, old_id, disabled_id = purchase.id, old.id, disabled.id

    # Non-reward edit -> 200, no accrual
    cosmetic = client.put(f"/entries/{purchase_id}", json=_body(card.id, old_id, disabled_id, description="備註"))
    assert cosmetic.status_code == 200, cosmetic.text
    assert _accruals(db_session, purchase_id) == []

    # Reward-relevant edit -> 409 because _desired still prices an already-linked disabled rule
    refused = client.put(f"/entries/{purchase_id}", json=_body(card.id, old_id, disabled_id, amount="1500"))
    assert _preview_body(refused)["new_items"][0]["rule_id"] == disabled_id
    assert _accruals(db_session, purchase_id) == []

    # Confirmed -> books accrual
    ok = client.put(
        f"/entries/{purchase_id}", params=_confirm_params(refused),
        json=_body(card.id, old_id, disabled_id, amount="1500"),
    )
    assert ok.status_code == 200, ok.text
    assert _accruals(db_session, purchase_id) == [(purchase_id, disabled_id, "estimated", Decimal("30.0000"))]


def test_part_b_purchase_without_moze_reward_is_never_asked(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    rule = seed.rule(card, "規則甲", rate=Decimal("2"))
    purchase = seed.entry(card, "-1000", day=DAY, source="moze_backup", moze_id="0000-NOMOZE")
    db_session.commit()
    purchase_id, rule_id = purchase.id, rule.id

    # No MOZE reward rows -> adding a rule creates the first accrual directly without 409
    res = client.put(f"/entries/{purchase_id}/reward-rules", json={"reward_rule_ids": [rule_id]})
    assert res.status_code == 200, res.text
    assert _accruals(db_session, purchase_id) == [(purchase_id, rule_id, "estimated", Decimal("20.0000"))]


def test_part_b_refund_of_moze_purchase_follows_same_rule(client, seed, db_session):
    # (1) MOZE-era purchase linked to second rule with NO accrual -> refunding it sees nonzero clawback -> 409
    card, old, second, purchase, _ = _moze_purchase_with_second_rule(seed, db_session)
    purchase_id, old_id, second_id = purchase.id, old.id, second.id

    refused = client.post(
        f"/entries/{purchase_id}/refund",
        json={"amount": "300", "entry_date": DAY2.isoformat()},
    )
    item = _preview_body(refused)["new_items"][0]
    assert item["rule_id"] == second_id and Decimal(item["amount"]) == Decimal("-6")
    assert item["request_key"] == "refund" and item["entry_date"] == DAY2.isoformat()
    assert "entry_id" not in item and "accrual_id" not in item
    assert _accruals(db_session) == []

    # (2) Refund whose effect rounds to 0 -> 201 and no accrual created
    tiny = seed.rule(card, "微小規則", rate=Decimal("0.3"), txn_rounding="keep", total_rounding="round")
    p_tiny = seed.entry(card, "-1000", day=DAY, source="moze_backup", moze_id="0000-RT1")
    db_session.add_all([
        EntryRewardRule(entry_id=p_tiny.id, rule_id=old_id),
        EntryRewardRule(entry_id=p_tiny.id, rule_id=tiny.id),
    ])
    _moze_reward(seed, card, p_tiny, old, "10", "0000-RTR1")
    db_session.commit()
    p_tiny_id = p_tiny.id
    zero_refund = client.post(
        f"/entries/{p_tiny_id}/refund",
        json={"amount": "100", "entry_date": DAY2.isoformat()},
    )
    assert zero_refund.status_code == 201, zero_refund.text
    assert _accruals(db_session, zero_refund.json()["id"]) == []

    purchase_preview = client.put(f"/entries/{purchase_id}",
                                  json=_body(card.id, old_id, second_id, amount="1200"))

    # (3) Once the purchase itself has an accrual for second_id (confirmed), refunding it works without 409
    confirm = client.put(
        f"/entries/{purchase_id}", params=_confirm_params(purchase_preview),
        json=_body(card.id, old_id, second_id, amount="1200"),
    )
    assert confirm.status_code == 200, confirm.text
    ok_refund = client.post(
        f"/entries/{purchase_id}/refund",
        json={"amount": "300", "entry_date": DAY2.isoformat()},
    )
    assert ok_refund.status_code == 201, ok_refund.text
    refund_id = ok_refund.json()["id"]
    assert _accruals(db_session, refund_id) == [(refund_id, second_id, "estimated", Decimal("-6.0000"))]


def test_part_b_app_token_confirms_and_hermes_token_is_always_refused(client, seed, db_session, monkeypatch):
    """Owner ruling: the confirm is gated like the MOZE reward delete (`require_admin_to_confirm`): the app token
    (legacy scope, as `spa` in production) confirms; the agent token (read, propose, write, as `hermes` in
    production) gets 403 on every confirmable route and nothing is written."""
    monkeypatch.setenv(auth.TOKENS_ENV, "spa:spa-token,agent:agent-token")
    monkeypatch.setenv(auth.SCOPES_ENV, "spa=legacy; agent=read,propose,write")
    app_token, agent = {"Authorization": "Bearer spa-token"}, {"Authorization": "Bearer agent-token"}
    card, old, second, purchase, _ = _moze_purchase_with_second_rule(seed, db_session)
    purchase_id, old_id, second_id, card_id = purchase.id, old.id, second.id, card.id
    confirm = {"confirm_first_reward": "true"}

    def stored_amount():
        db_session.expire_all()
        return db_session.get(LedgerEntry, purchase_id).amount

    before = stored_amount()
    refused = [
        client.put(f"/entries/{purchase_id}", headers=agent, params=confirm,
                   json=_body(card_id, old_id, second_id, amount="2000")),
        client.put(f"/entries/{purchase_id}/reward-rules", headers=agent, params=confirm,
                   json={"reward_rule_ids": [old_id, second_id]}),
    ]
    for res in refused:
        assert res.status_code == 403, res.text
        assert res.json()["message"] == "scope"
    assert stored_amount() == before
    assert _accruals(db_session, purchase_id) == []

    # Without the parameter the agent sees the 409 preview, and nothing is written either.
    preview = client.put(f"/entries/{purchase_id}", headers=agent,
                         json=_body(card_id, old_id, second_id, amount="2000"))
    assert _first_reward_detail(preview)
    confirm = _confirm_params(preview)
    assert stored_amount() == before
    assert _accruals(db_session, purchase_id) == []

    ok = client.put(f"/entries/{purchase_id}", headers=app_token, params=confirm,
                    json=_body(card_id, old_id, second_id, amount="2000"))
    assert ok.status_code == 200, ok.text
    assert [(a[1], a[2]) for a in _accruals(db_session, purchase_id)] == [(second_id, "estimated")]


# --- PR #648 review fixes: whole-request preview & shared-cap single trial ------------------------------------


def test_part_b_split_two_moze_members_collects_all_previews_and_rolls_back(client, seed, db_session):
    """Two MOZE-era split members each gain a different new rule (+10 and +20):
    - 409 lists both members with their rules, amounts, and total 30;
    - nothing is written on 409 (and cancel / no resend leaves every table unchanged);
    - confirm posts exactly 10 and 20, matching the preview."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    old = seed.rule(card, "規則甲", rate=Decimal("1"))
    rule_b = seed.rule(card, "規則乙", rate=Decimal("1"))
    rule_c = seed.rule(card, "規則丙", rate=Decimal("2"))
    db_session.commit()
    old_id, rule_b_id, rule_c_id = old.id, rule_b.id, rule_c.id

    member = lambda amt, **f: {"account_id": card.id, "kind": "expense", "amount": amt, **f}  # noqa: E731
    created = client.post(
        "/splits",
        json={"entry_date": DAY.isoformat(), "members": [member("1000"), member("1000")]},
    ).json()
    gid = created["group_id"]
    m1, m2 = created["member_ids"]
    db_session.add_all([
        EntryRewardRule(entry_id=m1, rule_id=old_id),
        EntryRewardRule(entry_id=m2, rule_id=old_id),
    ])
    _moze_reward(seed, card, db_session.get(LedgerEntry, m1), old, "10", "0000-SM1-R")
    _moze_reward(seed, card, db_session.get(LedgerEntry, m2), old, "10", "0000-SM2-R")
    db_session.commit()

    before = _db_snapshot(db_session)
    assert _accruals(db_session) == []

    put_body = {
        "entry_date": DAY.isoformat(),
        "members": [
            member("1000", id=m1, name="改名甲", reward_rule_ids=[old_id, rule_b_id]),
            member("1000", id=m2, name="改名乙", reward_rule_ids=[old_id, rule_c_id]),
        ],
    }

    # Unconfirmed: 409 lists both members and total 30; nothing written (cancel leaves everything as before)
    refused = client.put(f"/splits/{gid}", json=put_body)
    items, total = _parse_first_reward_preview(refused)
    assert items == [
        (m1, rule_b_id, "規則乙", Decimal("10"), WINDOW_TEXT),
        (m2, rule_c_id, "規則丙", Decimal("20"), WINDOW_TEXT),
    ]
    assert total == Decimal("30")
    assert _db_snapshot(db_session) == before
    assert _accruals(db_session) == []

    # Confirmed: posts exactly what the preview listed (10 and 20)
    before_rows = _accrual_rows(db_session)
    confirmed = client.put(f"/splits/{gid}", params=_confirm_params(refused), json=put_body)
    assert confirmed.status_code == 200, confirmed.text
    _assert_preview_matches_rows(_preview_body(refused), before_rows, _accrual_rows(db_session))
    posted = _accruals(db_session)
    assert posted == [
        (m1, rule_b_id, "estimated", Decimal("10.0000")),
        (m2, rule_c_id, "estimated", Decimal("20.0000")),
    ]
    assert [(e, r, amt) for e, r, _, amt in posted] == [(e, r, amt) for e, r, _, amt, _ in items]
    assert sum((amt for _, _, _, amt in posted), Decimal("0")) == total


def test_part_b_shared_cap_single_trial_omits_zero_share_and_posts_no_zero_accrual(client, seed, db_session):
    """Shared cap 10, keep mode, empty window:
    (1) two new rules each estimating 10: preview lists only the first rule (+10, total 10); confirm posts only
        that rule (+10) with no 0-amount accrual row;
    (2) two new rules estimating 6 and 10: preview lists 6 and 4 (total 10); confirm posts 6 and 4."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    old = seed.rule(card, "規則甲", rate=Decimal("1"))
    cap_group_full = uuid.uuid4()
    cap_a = seed.rule(
        card, "共享甲", rate=Decimal("1"), total_cap=Decimal("10"),
        txn_rounding="keep", total_rounding="keep", shared_cap_id=cap_group_full,
    )
    cap_b = seed.rule(
        card, "共享乙", rate=Decimal("1"), total_cap=Decimal("10"),
        txn_rounding="keep", total_rounding="keep", shared_cap_id=cap_group_full,
    )
    p1 = seed.entry(card, "-1000", day=DAY, source="moze_backup", moze_id="0000-SC1", name="共享消費甲")
    db_session.add(EntryRewardRule(entry_id=p1.id, rule_id=old.id))
    _moze_reward(seed, card, p1, old, "10", "0000-SCR1")
    db_session.commit()
    p1_id, old_id, cap_a_id, cap_b_id = p1.id, old.id, cap_a.id, cap_b.id

    before = _db_snapshot(db_session)
    refused = client.put(
        f"/entries/{p1_id}/reward-rules",
        json={"reward_rule_ids": [old_id, cap_a_id, cap_b_id]},
    )
    items, total = _parse_first_reward_preview(refused)
    assert items == [(p1_id, cap_a_id, "共享甲", Decimal("10"), WINDOW_TEXT)]
    assert total == Decimal("10")
    assert _db_snapshot(db_session) == before

    before_rows = _accrual_rows(db_session)
    confirmed = client.put(
        f"/entries/{p1_id}/reward-rules",
        params=_confirm_params(refused),
        json={"reward_rule_ids": [old_id, cap_a_id, cap_b_id]},
    )
    assert confirmed.status_code == 200, confirmed.text
    _assert_preview_matches_rows(_preview_body(refused), before_rows, _accrual_rows(db_session))
    posted = _accruals(db_session, p1_id)
    assert posted == [(p1_id, cap_a_id, "estimated", Decimal("10.0000"))]
    assert all(row[3] != 0 for row in posted)

    # (2) Partial shared cap split: 6 + 4 = 10
    cap_group_partial = uuid.uuid4()
    cap_c = seed.rule(
        card, "共享丙", rate=Decimal("0.6"), total_cap=Decimal("10"),
        txn_rounding="keep", total_rounding="keep", shared_cap_id=cap_group_partial,
    )
    cap_d = seed.rule(
        card, "共享丁", rate=Decimal("1"), total_cap=Decimal("10"),
        txn_rounding="keep", total_rounding="keep", shared_cap_id=cap_group_partial,
    )
    p2 = seed.entry(card, "-1000", day=DAY, source="moze_backup", moze_id="0000-SC2", name="共享消費乙")
    db_session.add(EntryRewardRule(entry_id=p2.id, rule_id=old_id))
    _moze_reward(seed, card, p2, old, "10", "0000-SCR2")
    db_session.commit()
    p2_id, cap_c_id, cap_d_id = p2.id, cap_c.id, cap_d.id

    refused_partial = client.put(
        f"/entries/{p2_id}/reward-rules",
        json={"reward_rule_ids": [old_id, cap_c_id, cap_d_id]},
    )
    items_p, total_p = _parse_first_reward_preview(refused_partial)
    assert items_p == [
        (p2_id, cap_c_id, "共享丙", Decimal("6"), WINDOW_TEXT),
        (p2_id, cap_d_id, "共享丁", Decimal("4"), WINDOW_TEXT),
    ]
    assert total_p == Decimal("10")

    before_rows = _accrual_rows(db_session)
    confirmed_partial = client.put(
        f"/entries/{p2_id}/reward-rules",
        params=_confirm_params(refused_partial),
        json={"reward_rule_ids": [old_id, cap_c_id, cap_d_id]},
    )
    assert confirmed_partial.status_code == 200, confirmed_partial.text
    _assert_preview_matches_rows(_preview_body(refused_partial), before_rows, _accrual_rows(db_session))
    posted_p = _accruals(db_session, p2_id)
    assert posted_p == [
        (p2_id, cap_c_id, "estimated", Decimal("6.0000")),
        (p2_id, cap_d_id, "estimated", Decimal("4.0000")),
    ]


def test_part_b_shared_cap_per_rule_rounding_matches_between_preview_and_posted(client, seed, db_session):
    """Per-rule rounding across two rules of one shared-cap group matches exactly between preview and posted:
    (1) total_rounding='round', two rules each estimating 1.6 -> raw 3.2 -> target 3 -> rule A gets 1.6,
        rule B gets 1.4, total 3 (both preview and posted);
    (2) total_rounding='floor', estimates 1.4 and 0.1 -> second rule clamps to 0 and is pruned -> first rule
        recomputes alone to floor(1.4) = 1 (preview 1, posted 1, no 0-amount accrual)."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    old = seed.rule(card, "規則甲", rate=Decimal("1"))
    group_round = uuid.uuid4()
    grp_a = seed.rule(
        card, "群組甲", rate=Decimal("1"),
        txn_rounding="keep", total_rounding="round", shared_cap_id=group_round,
    )
    grp_b = seed.rule(
        card, "群組乙", rate=Decimal("1"),
        txn_rounding="keep", total_rounding="round", shared_cap_id=group_round,
    )
    p1 = seed.entry(card, "-160", day=DAY, source="moze_backup", moze_id="0000-SRD1", name="四捨五入群組")
    db_session.add(EntryRewardRule(entry_id=p1.id, rule_id=old.id))
    _moze_reward(seed, card, p1, old, "2", "0000-SRDR1")
    db_session.commit()
    p1_id, old_id, grp_a_id, grp_b_id = p1.id, old.id, grp_a.id, grp_b.id

    refused = client.put(
        f"/entries/{p1_id}/reward-rules",
        json={"reward_rule_ids": [old_id, grp_a_id, grp_b_id]},
    )
    items, total = _parse_first_reward_preview(refused)
    assert items == [
        (p1_id, grp_a_id, "群組甲", Decimal("1.6"), WINDOW_TEXT),
        (p1_id, grp_b_id, "群組乙", Decimal("1.4"), WINDOW_TEXT),
    ]
    assert total == Decimal("3")

    before_rows = _accrual_rows(db_session)
    confirmed = client.put(
        f"/entries/{p1_id}/reward-rules",
        params=_confirm_params(refused),
        json={"reward_rule_ids": [old_id, grp_a_id, grp_b_id]},
    )
    assert confirmed.status_code == 200, confirmed.text
    _assert_preview_matches_rows(_preview_body(refused), before_rows, _accrual_rows(db_session))
    posted = _accruals(db_session, p1_id)
    assert posted == [
        (p1_id, grp_a_id, "estimated", Decimal("1.6000")),
        (p1_id, grp_b_id, "estimated", Decimal("1.4000")),
    ]
    assert [(e, r, amt) for e, r, _, amt in posted] == [(e, r, amt) for e, r, _, amt, _ in items]
    assert sum((amt for _, _, _, amt in posted), Decimal("0")) == total

    # (2) Clamping to 0 drops the second rule and recomputes the first
    group_floor = uuid.uuid4()
    fl_a = seed.rule(
        card, "捨去甲", rate=Decimal("1.4"),
        txn_rounding="keep", total_rounding="floor", shared_cap_id=group_floor,
    )
    fl_b = seed.rule(
        card, "捨去乙", rate=Decimal("0.1"),
        txn_rounding="keep", total_rounding="floor", shared_cap_id=group_floor,
    )
    p2 = seed.entry(card, "-100", day=DAY, source="moze_backup", moze_id="0000-SRD2", name="捨去群組")
    db_session.add(EntryRewardRule(entry_id=p2.id, rule_id=old_id))
    _moze_reward(seed, card, p2, old, "1", "0000-SRDR2")
    db_session.commit()
    p2_id, fl_a_id, fl_b_id = p2.id, fl_a.id, fl_b.id

    refused_fl = client.put(
        f"/entries/{p2_id}/reward-rules",
        json={"reward_rule_ids": [old_id, fl_a_id, fl_b_id]},
    )
    items_fl, total_fl = _parse_first_reward_preview(refused_fl)
    assert items_fl == [(p2_id, fl_a_id, "捨去甲", Decimal("1"), WINDOW_TEXT)]
    assert total_fl == Decimal("1")

    before_rows = _accrual_rows(db_session)
    confirmed_fl = client.put(
        f"/entries/{p2_id}/reward-rules",
        params=_confirm_params(refused_fl),
        json={"reward_rule_ids": [old_id, fl_a_id, fl_b_id]},
    )
    assert confirmed_fl.status_code == 200, confirmed_fl.text
    _assert_preview_matches_rows(_preview_body(refused_fl), before_rows, _accrual_rows(db_session))
    posted_fl = _accruals(db_session, p2_id)
    assert posted_fl == [(p2_id, fl_a_id, "estimated", Decimal("1.0000"))]
    assert all(row[3] != 0 for row in posted_fl)


def test_part_b_transfer_moze_out_leg_preview_equals_posted(client, seed, db_session):
    """PUT /transfers/{group_id} with a MOZE-era out leg gaining two shared-cap rules:
    preview lists the real cap-allocated split and total, rolls back cleanly, and confirm posts the same."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    wallet = seed.account("測試錢包")
    old = seed.rule(card, "規則甲", rate=Decimal("1"))
    cap_group = uuid.uuid4()
    r1 = seed.rule(
        card, "轉帳甲", rate=Decimal("1"), total_cap=Decimal("15"),
        txn_rounding="keep", total_rounding="keep", shared_cap_id=cap_group,
    )
    r2 = seed.rule(
        card, "轉帳乙", rate=Decimal("1"), total_cap=Decimal("15"),
        txn_rounding="keep", total_rounding="keep", shared_cap_id=cap_group,
    )
    db_session.commit()
    old_id, r1_id, r2_id = old.id, r1.id, r2.id

    t_body = {
        "from_account_id": card.id, "to_account_id": wallet.id,
        "out_amount": "1000", "entry_date": DAY.isoformat(),
    }
    created = client.post("/transfers", json=t_body).json()
    out_id, t_gid = created["out_entry_id"], created["transfer_group_id"]
    db_session.add(EntryRewardRule(entry_id=out_id, rule_id=old_id))
    _moze_reward(seed, card, db_session.get(LedgerEntry, out_id), old, "10", "0000-TR-PREV")
    db_session.commit()

    before = _db_snapshot(db_session)
    put_body = {**t_body, "out_amount": "1000", "reward_rule_ids": [old_id, r1_id, r2_id]}

    refused = client.put(f"/transfers/{t_gid}", json=put_body)
    items, total = _parse_first_reward_preview(refused)
    assert items == [
        (out_id, r1_id, "轉帳甲", Decimal("10"), WINDOW_TEXT),
        (out_id, r2_id, "轉帳乙", Decimal("5"), WINDOW_TEXT),
    ]
    assert total == Decimal("15")
    assert _db_snapshot(db_session) == before

    before_rows = _accrual_rows(db_session)
    confirmed = client.put(f"/transfers/{t_gid}", params=_confirm_params(refused), json=put_body)
    assert confirmed.status_code == 200, confirmed.text
    _assert_preview_matches_rows(_preview_body(refused), before_rows, _accrual_rows(db_session))
    posted = _accruals(db_session, out_id)
    assert posted == [
        (out_id, r1_id, "estimated", Decimal("10.0000")),
        (out_id, r2_id, "estimated", Decimal("5.0000")),
    ]
    assert [(e, r, amt) for e, r, _, amt in posted] == [(e, r, amt) for e, r, _, amt, _ in items]
    assert sum((amt for _, _, _, amt in posted), Decimal("0")) == total


@pytest.mark.parametrize("new_day,anchor_amount,new_amount,reverse", [
    (DAY, "3", "7", False), (DAY2, "6", "4", False), (DAY2, "6", "4", True),
])
def test_part_b_convert_to_split_evaluates_anchor_after_new_member_shared_cap(
    client, seed, db_session, new_day, anchor_amount, new_amount, reverse,
):
    """PUT /entries/{id}/split collects MOZE-era anchor candidates after inserting the new member so shared-cap
    consumption by the new member is reflected in both the 409 preview and the confirmed posting."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    old = seed.rule(card, "規則甲", rate=Decimal("1"))
    cap_group = uuid.uuid4()
    r1 = seed.rule(
        card, "拆帳甲", rate=Decimal("1"), total_cap=Decimal("10"),
        txn_rounding="keep", total_rounding="keep", shared_cap_id=cap_group,
    )
    r2 = seed.rule(
        card, "拆帳乙", rate=Decimal("1"), total_cap=Decimal("10"),
        txn_rounding="keep", total_rounding="keep", shared_cap_id=cap_group,
    )
    anchor = seed.entry(card, "-1000", day=DAY, source="moze_backup", moze_id="0000-CONV-CAP", name="原消費")
    db_session.add(EntryRewardRule(entry_id=anchor.id, rule_id=old.id))
    _moze_reward(seed, card, anchor, old, "10", "0000-CONV-CAP-R")
    db_session.commit()
    anchor_id, old_id, r1_id, r2_id = anchor.id, old.id, r1.id, r2.id

    before = _db_snapshot(db_session)
    member = lambda amt, **f: {"account_id": card.id, "kind": "expense", "amount": amt, **f}  # noqa: E731
    put_body = {
        "entry_date": DAY.isoformat(),
        "members": [
            member("600", id=anchor_id, reward_rule_ids=[old_id, r1_id]),
            member("700", entry_date=new_day.isoformat(), name="新增測試項目", reward_rule_ids=[r2_id]),
        ],
    }

    if reverse:
        put_body["members"].reverse()
    new_position = 0 if reverse else 1
    key = f"members.{new_position}"
    trial_entries, trial_accruals = [], []

    def entry_inserted(_mapper, _connection, target):
        trial_entries.append(target.id)

    def accrual_inserted(_mapper, _connection, target):
        trial_accruals.append(target.id)

    event.listen(LedgerEntry, "after_insert", entry_inserted)
    event.listen(RewardAccrual, "after_insert", accrual_inserted)
    try:
        refused = client.put(f"/entries/{anchor_id}/split", json=put_body)
    finally:
        event.remove(LedgerEntry, "after_insert", entry_inserted)
        event.remove(RewardAccrual, "after_insert", accrual_inserted)
    preview = _preview_body(refused)
    items, total = _parse_first_reward_preview(refused)
    assert items == [(key, r2_id, "拆帳乙", Decimal(new_amount), WINDOW_TEXT),
                     (anchor_id, r1_id, "拆帳甲", Decimal(anchor_amount), WINDOW_TEXT)]
    assert total == Decimal("10")
    assert preview["adjustments"] == []  # Neither new member nor new accrual is a pre-request row.
    assert preview["new_items"][0] == {
        "request_key": key, "entry_date": new_day.isoformat(), "entry_name": "新增測試項目",
        "rule_id": r2_id, "rule_name": "拆帳乙", "window_start": "2026-02-16",
        "window_end": "2026-03-15", "amount": new_amount,
    }
    assert _db_snapshot(db_session) == before
    assert trial_entries and trial_accruals
    # An edited request is refused even when the cap gives it the same final amount.
    changed_plan = {**put_body, "members": [dict(member) for member in put_body["members"]]}
    changed_plan["members"][new_position]["amount"] = "701"
    changed = client.put(f"/entries/{anchor_id}/split", params=_confirm_params(refused), json=changed_plan)
    assert _first_reward_detail(changed)
    missing = client.put(f"/entries/{anchor_id}/split", params={"confirm_first_reward": "true"}, json=put_body)
    assert _first_reward_detail(missing)
    assert _db_snapshot(db_session) == before
    assert all(db_session.get(LedgerEntry, eid) is None for eid in trial_entries)
    before_rows = _accrual_rows(db_session)
    confirmed = client.put(f"/entries/{anchor_id}/split", params=_confirm_params(refused), json=put_body)
    assert confirmed.status_code == 200, confirmed.text
    member_ids = confirmed.json()["member_ids"]
    new_member_id = member_ids[new_position]
    after_rows = _accrual_rows(db_session)
    assert new_member_id not in trial_entries
    assert not set(trial_accruals) & set(after_rows)
    _assert_preview_matches_rows(preview, before_rows, after_rows,
                                 request_entries={f"members.{i}": mid for i, mid in enumerate(member_ids)})
    for item in preview["new_items"] + preview["adjustments"]:
        if "entry_id" in item:
            assert db_session.get(LedgerEntry, item["entry_id"]) is not None
        if "accrual_id" in item:
            assert db_session.get(RewardAccrual, item["accrual_id"]) is not None
    assert _accruals(db_session, anchor_id) == [(anchor_id, r1_id, "estimated", Decimal(anchor_amount))]
    assert _accruals(db_session, new_member_id) == [(new_member_id, r2_id, "estimated", Decimal(new_amount))]


def test_part_b_keep_cap_previews_new_rows_and_existing_adjustment_separately(client, seed, db_session):
    """Cap 10: new allocations 1 and 5 displace a later existing allocation from 8 to 4; net is 2."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    old = seed.rule(card, "規則甲", rate=Decimal("1"))
    capped = seed.rule(
        card, "上限規則", rate=Decimal("1"), total_cap=Decimal("10"),
        txn_rounding="keep", total_rounding="keep",
    )
    db_session.commit()
    old_id, capped_id = old.id, capped.id
    normal = client.post("/entries", json=_body(card.id, capped_id, amount="800", day=DAY2))
    assert normal.status_code == 201, normal.text
    normal_id = normal.json()["id"]
    assert _accruals(db_session, normal_id) == [(normal_id, capped_id, "estimated", Decimal("8.0000"))]

    def member(amount, **fields):
        return {"account_id": card.id, "kind": "expense", "amount": amount, **fields}

    created = client.post("/splits", json={"entry_date": DAY.isoformat(), "members": [member("100"), member("500")]})
    assert created.status_code == 201, created.text
    gid = created.json()["group_id"]
    m1, m2 = created.json()["member_ids"]
    for mid, ref in [(m1, "0000-KEEP-R1"), (m2, "0000-KEEP-R2")]:
        db_session.add(EntryRewardRule(entry_id=mid, rule_id=old_id))
        _moze_reward(seed, card, db_session.get(LedgerEntry, mid), old, "1", ref)
    db_session.commit()
    payload = {
        "entry_date": DAY.isoformat(),
        "members": [member("100", id=m1, reward_rule_ids=[old_id, capped_id]),
                    member("500", id=m2, reward_rule_ids=[old_id, capped_id])],
    }
    snapshot = _db_snapshot(db_session)
    before = _accrual_rows(db_session)
    refused = client.put(f"/splits/{gid}", json=payload)
    items, total = _parse_first_reward_preview(refused)
    assert items == [(m1, capped_id, "上限規則", Decimal("1"), WINDOW_TEXT),
                     (m2, capped_id, "上限規則", Decimal("5"), WINDOW_TEXT)]
    assert total == Decimal("2")
    adjustments = _preview_body(refused)["adjustments"]
    assert len(adjustments) == 1
    assert (adjustments[0]["entry_id"], adjustments[0]["before"], adjustments[0]["after"]) == (normal_id, "8", "4")
    assert _db_snapshot(db_session) == snapshot
    confirmed = client.put(f"/splits/{gid}", params=_confirm_params(refused), json=payload)
    assert confirmed.status_code == 200, confirmed.text
    _assert_preview_matches_rows(_preview_body(refused), before, _accrual_rows(db_session))


@pytest.mark.parametrize("refund_amount, refund_reward", [("1", None), ("200", Decimal("-2"))])
def test_part_b_refund_preview_matches_each_surviving_source_row(client, seed, db_session, refund_amount, refund_reward):
    """At 1% floor, a refund of 1 is pruned; a refund of 200 has its own preview item and accrual of -2."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    old = seed.rule(card, "規則甲", rate=Decimal("1"))
    floor = seed.rule(card, "逐筆捨去規則", rate=Decimal("1"), txn_rounding="floor", total_rounding="keep")
    purchase = seed.entry(card, "-1000", day=DAY, source="moze_backup", moze_id="0000-REF-FLOOR-P")
    db_session.add(EntryRewardRule(entry_id=purchase.id, rule_id=old.id))
    _moze_reward(seed, card, purchase, old, "10", "0000-REF-FLOOR-R")
    db_session.commit()
    purchase_id, old_id, floor_id = purchase.id, old.id, floor.id
    refund = client.post(f"/entries/{purchase_id}/refund", json={"amount": refund_amount, "entry_date": DAY2.isoformat()})
    assert refund.status_code == 201, refund.text
    refund_id = refund.json()["id"]
    payload = {"reward_rule_ids": [old_id, floor_id]}
    snapshot = _db_snapshot(db_session)
    before = _accrual_rows(db_session)
    refused = client.put(f"/entries/{purchase_id}/reward-rules", json=payload)
    items, total = _parse_first_reward_preview(refused)
    expected_items = [(purchase_id, floor_id, "逐筆捨去規則", Decimal("10"), WINDOW_TEXT)]
    if refund_reward is not None:
        expected_items.append((refund_id, floor_id, "逐筆捨去規則", refund_reward, WINDOW_TEXT))
    assert items == expected_items
    assert total == Decimal("10") + (refund_reward or Decimal("0"))
    assert _preview_body(refused)["adjustments"] == []
    assert _db_snapshot(db_session) == snapshot
    confirmed = client.put(f"/entries/{purchase_id}/reward-rules", params=_confirm_params(refused), json=payload)
    assert confirmed.status_code == 200, confirmed.text
    _assert_preview_matches_rows(_preview_body(refused), before, _accrual_rows(db_session))
    assert _accruals(db_session, purchase_id) == [(purchase_id, floor_id, "estimated", Decimal("10.0000"))]
    assert _accruals(db_session, refund_id) == (
        [] if refund_reward is None else [(refund_id, floor_id, "estimated", refund_reward)]
    )


@pytest.mark.parametrize("convert", [True, False], ids=["convert", "update-split"])
@pytest.mark.parametrize("change_window", [False, True], ids=["original-preview", "stale-preview"])
def test_part_b_new_member_key_and_preexisting_adjustment_share_cap(
    client, seed, db_session, convert, change_window,
):
    """Final new items are anchor 6 and member 1; only the pre-request accrual adjusts from 8 to 3."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    old = seed.rule(card, "規則甲", rate=Decimal("1"))
    capped = seed.rule(card, "上限規則", rate=Decimal("1"), total_cap=Decimal("10"),
                       txn_rounding="keep", total_rounding="keep")
    card_id, old_id, capped_id = card.id, old.id, capped.id
    db_session.commit()
    normal = client.post("/entries", json=_body(card_id, capped_id, amount="800", day=date(2026, 3, 12)))
    assert normal.status_code == 201, normal.text
    normal_id = normal.json()["id"]

    def member(amount, **fields):
        return {"account_id": card_id, "kind": "expense", "amount": amount, **fields}

    if convert:
        created = client.post("/entries", json=_body(card_id, amount="1000"))
        assert created.status_code == 201, created.text
        anchor_id = created.json()["id"]
        kept_members = []
        url = f"/entries/{anchor_id}/split"
    else:
        created = client.post("/splits", json={"entry_date": DAY.isoformat(),
                                             "members": [member("1000"), member("200")]})
        assert created.status_code == 201, created.text
        anchor_id, kept_id = created.json()["member_ids"]
        kept_members = [{"id": kept_id, "keep": True}]
        url = f"/splits/{created.json()['group_id']}"
    db_session.add(EntryRewardRule(entry_id=anchor_id, rule_id=old_id))
    _moze_reward(seed, card, db_session.get(LedgerEntry, anchor_id), old, "10", "0000-NEW-EXISTING-R")
    db_session.commit()
    payload = {"entry_date": DAY.isoformat(), "members": [
        member("600", id=anchor_id, reward_rule_ids=[old_id, capped_id]), *kept_members,
        member("100", entry_date=DAY2.isoformat(), reward_rule_ids=[capped_id]),
    ]}
    snapshot, before = _db_snapshot(db_session), _accrual_rows(db_session)
    refused = client.put(url, json=payload)
    preview = _preview_body(refused)
    request_key = f"members.{len(payload['members']) - 1}"
    assert [(item.get("entry_id", item.get("request_key")), item["amount"]) for item in preview["new_items"]] == [
        (request_key, "1"), (anchor_id, "6"),
    ]
    adjustment, = preview["adjustments"]
    assert adjustment["entry_id"] == normal_id
    assert adjustment["accrual_id"] in before
    assert (adjustment["before"], adjustment["after"], preview["total"]) == ("8", "3", "2")
    assert _db_snapshot(db_session) == snapshot

    current_preview, current_body, current_before = refused, preview, before
    if change_window:
        # A real allocation change between preview and confirm returns a fresh preview with a new token.
        updated = client.put(f"/entries/{normal_id}",
                             json=_body(card_id, capped_id, amount="700", day=date(2026, 3, 12)))
        assert updated.status_code == 200, updated.text
        changed_snapshot = _db_snapshot(db_session)
        current_before = _accrual_rows(db_session)
        current_preview = client.put(url, params=_confirm_params(refused), json=payload)
        current_body = _preview_body(current_preview)
        assert current_body["first_reward_token"] != preview["first_reward_token"]
        assert current_body["adjustments"][0]["before"] == "7"
        assert _db_snapshot(db_session) == changed_snapshot
    confirmed = client.put(url, params=_confirm_params(current_preview), json=payload)
    assert confirmed.status_code == 200, confirmed.text
    members = confirmed.json()["member_ids"]
    _assert_preview_matches_rows(current_body, current_before, _accrual_rows(db_session),
                                 request_entries={f"members.{i}": mid for i, mid in enumerate(members)})
    for item in current_body["new_items"] + current_body["adjustments"]:
        if "entry_id" in item:
            assert db_session.get(LedgerEntry, item["entry_id"]) is not None
        if "accrual_id" in item:
            assert db_session.get(RewardAccrual, item["accrual_id"]) is not None


def test_part_b_confirm_refuses_when_guarded_plan_disappears(client, seed, db_session):
    """A cap filled between preview and confirm prunes all candidates; the old token cannot confirm that plan."""
    card, old, capped, purchase, _ = _moze_purchase_with_second_rule(
        seed, db_session, second_rule_kw={"rate": Decimal("2"), "total_cap": Decimal("20"),
                                          "txn_rounding": "keep", "total_rounding": "keep"},
    )
    card_id, purchase_id, old_id, capped_id = card.id, purchase.id, old.id, capped.id
    payload = _body(card_id, old_id, capped_id, amount="1200")
    refused = client.put(f"/entries/{purchase_id}", json=payload)
    assert _preview_body(refused)["total"] == "20"
    normal = client.post("/entries", json=_body(card_id, capped_id, amount="3000", day=DAY2))
    assert normal.status_code == 201, normal.text
    snapshot = _db_snapshot(db_session)
    stale = client.put(f"/entries/{purchase_id}", params=_confirm_params(refused), json=payload)
    assert _first_reward_detail(stale)
    assert _db_snapshot(db_session) == snapshot
    assert _accruals(db_session, purchase_id) == []


def test_split_member_confirmation_precedes_first_reward_and_both_tokens_replay(client, seed, db_session):
    """Both refusals preserve every table; adding the reward token preserves member confirmation."""
    from tests.split_confirmation import all_rows

    card = seed.account("Dual confirmation card", is_credit=True, closing_day=15)
    old = seed.rule(card, "Imported reward rule", rate=Decimal("1"))
    added = seed.rule(card, "First engine rule", rate=Decimal("2"))
    card_id, old_id, added_id = card.id, old.id, added.id
    db_session.commit()
    member = lambda amount, **fields: {  # noqa: E731
        "account_id": card_id, "kind": "expense", "amount": amount, **fields,
    }
    created = client.post("/splits", json={
        "entry_date": DAY.isoformat(), "members": [member("700"), member("230"), member("140")],
    })
    assert created.status_code == 201, created.text
    group_id = created.json()["group_id"]
    target, survivor, omitted = created.json()["member_ids"]
    db_session.add(EntryRewardRule(entry_id=target, rule_id=old_id))
    _moze_reward(seed, card, db_session.get(LedgerEntry, target), old, "7", "0000-DUAL-R")
    db_session.commit()
    body = {"entry_date": DAY.isoformat(), "members": [
        member("700", id=target, reward_rule_ids=[old_id, added_id]),
        {"id": survivor, "keep": True},
    ]}
    url = f"/splits/{group_id}"
    before = all_rows(client)
    before_accruals = _accrual_rows(db_session)
    first = client.put(url, json=body)
    assert first.status_code == 409, first.text
    prefix = "members_unconfirmed: "
    assert first.json()["message"].startswith(prefix), first.text
    members = json.loads(first.json()["message"][len(prefix):])
    assert [row["id"] for row in members["members"]] == [omitted]
    assert all_rows(client) == before

    member_params = {"confirm_token": members["confirm_token"]}
    second = client.put(url, json=body, params=member_params)
    reward_preview = _preview_body(second)
    assert all_rows(client) == before
    assert _accrual_rows(db_session) == before_accruals

    third = client.put(url, json=body, params={**member_params, **_confirm_params(second)})
    assert third.status_code == 200, third.text
    assert third.json()["member_ids"] == [target, survivor]
    _assert_preview_matches_rows(reward_preview, before_accruals, _accrual_rows(db_session))
    assert db_session.get(LedgerEntry, omitted) is None


def test_part_b_mixed_split_existing_ordinary_zero_row_confirms_and_matches_preview(client, seed, db_session):
    """Existing MOZE member gains +10 (with a zero-floor MOZE candidate pruned) while an existing ordinary member
    gains an independent 1% per-txn floor accrual of 0 on spend 1: preview carries both stored rows, confirms to
    200, and matches the stored reward accruals row by row."""
    card = seed.account("Mixed split card", is_credit=True, closing_day=15)
    old = seed.rule(card, "Imported reward rule", rate=Decimal("1"))
    moze_rule = seed.rule(card, "MOZE new rule", rate=Decimal("1"))
    moze_zero_rule = seed.rule(card, "MOZE zero floor", rate=Decimal("0.05"), txn_rounding="floor", total_rounding="keep")
    floor_rule = seed.rule(card, "Ordinary floor rule", rate=Decimal("1"), txn_rounding="floor", total_rounding="keep")
    card_id, old_id, moze_rule_id, moze_zero_rule_id, floor_rule_id = (
        card.id, old.id, moze_rule.id, moze_zero_rule.id, floor_rule.id,
    )
    db_session.commit()

    def member(amount, **fields):
        return {"account_id": card_id, "kind": "expense", "amount": amount, **fields}

    created = client.post(
        "/splits",
        json={"entry_date": DAY.isoformat(), "members": [member("1000"), member("1")]},
    )
    assert created.status_code == 201, created.text
    group_id = created.json()["group_id"]
    moze_id, ordinary_id = created.json()["member_ids"]
    db_session.add(EntryRewardRule(entry_id=moze_id, rule_id=old_id))
    _moze_reward(seed, card, db_session.get(LedgerEntry, moze_id), old, "10", "0000-MIXED-R")
    db_session.commit()

    put_body = {
        "entry_date": DAY.isoformat(),
        "members": [
            member("1000", id=moze_id, reward_rule_ids=[old_id, moze_rule_id, moze_zero_rule_id]),
            member("1", id=ordinary_id, reward_rule_ids=[floor_rule_id]),
        ],
    }
    snapshot = _db_snapshot(db_session)
    before = _accrual_rows(db_session)

    refused = client.put(f"/splits/{group_id}", json=put_body)
    preview = _preview_body(refused)
    items, total = _parse_first_reward_preview(refused)
    assert items == [
        (moze_id, moze_rule_id, "MOZE new rule", Decimal("10"), WINDOW_TEXT),
        (ordinary_id, floor_rule_id, "Ordinary floor rule", Decimal("0"), WINDOW_TEXT),
    ]
    assert preview["adjustments"] == []
    assert total == Decimal("10")
    assert all("entry_id" in item and "request_key" not in item for item in preview["new_items"])
    assert any(Decimal(item["amount"]) != 0 for item in preview["new_items"])
    assert _db_snapshot(db_session) == snapshot

    confirmed = client.put(f"/splits/{group_id}", params=_confirm_params(refused), json=put_body)
    assert confirmed.status_code == 200, confirmed.text
    _assert_preview_matches_rows(preview, before, _accrual_rows(db_session), allow_zero_entries={ordinary_id})
    assert _accruals(db_session, moze_id) == [(moze_id, moze_rule_id, "estimated", Decimal("10.0000"))]
    assert _accruals(db_session, ordinary_id) == [(ordinary_id, floor_rule_id, "estimated", Decimal("0.0000"))]
