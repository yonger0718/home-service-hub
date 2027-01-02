"""#588 / #652: `PUT` updates keep the stored value of omitted optional fields; sent values replace, `null`/`[]` clear.

Applies to PUT /entries/{id}, PUT /transfers/{group_id}, existing full members (with `id`) and group metadata of
PUT /splits/{group_id}, and the converted entry of PUT /entries/{id}/split. Amount group (`amount`,
`original_amount`, `original_currency`, `fx_rate`) is all-or-nothing: kept together when none of the four is sent;
taken from the body as today when any one is sent. Existing split members also keep omitted `entry_date`,
`entry_time`, `posted_date` and `project_id` regardless of group-level values (#652 part 2). New split members,
POST routes, fee/discount children and payloads built in Python keep their existing semantics. Fixtures are
fictional."""

import uuid
from datetime import date, time
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from app.models import Category, EntryGroup, EntryRewardRule, LedgerEntry
from app.schemas.writes import EntryUpdateIn, SplitIn, TransferIn
from app.services import entry_write_service, split_service, transfer_service

DAY = date(2026, 9, 1)
NEXT = date(2026, 9, 2)
POSTED = date(2026, 9, 5)
POSTED_ALT = date(2026, 9, 8)
TIME_A = time(13, 45)
TIME_B = time(19, 15)
INV_A = "AB00000001"
INV_B = "CD00000002"


class World:
    """Synthetic accounts (two TWD cards, one USD card, wallet), categories, projects, counterparties and rules."""

    def __init__(self, seed, db):
        card = seed.account("測試卡甲", is_credit=True, closing_day=15)
        other = seed.account("測試卡乙", is_credit=True, closing_day=15)
        usd = seed.account("測試美金卡", currency="USD", is_credit=True, closing_day=15)
        wallet = seed.account("測試錢包", opening="50000")
        cat_food = seed.category("測試餐飲", kind="expense")
        cat_travel = seed.category("測試交通", kind="expense")
        cat_income = seed.category("測試薪資", kind="income")
        cat_recv = seed.category("測試代墊", kind="receivable")
        cat_tout_a = seed.category("測試轉帳甲", kind="transfer_out")
        cat_tin_a = seed.category("測試轉帳甲", kind="transfer_in")
        cat_tout_b = seed.category("測試轉帳乙", kind="transfer_out")
        cat_tin_b = seed.category("測試轉帳乙", kind="transfer_in")
        proj_a = seed.project("測試專案甲")
        proj_b = seed.project("測試專案乙")
        party_a = seed.counterparty("測試對象甲")
        party_b = seed.counterparty("測試對象乙")
        rule = seed.rule(card, "規則甲")
        seed.fx(DAY, "JPY", "TWD", "0.2163")
        db.commit()

        self.card_id = card.id
        self.other_id = other.id
        self.usd_id = usd.id
        self.wallet_id = wallet.id
        self.cat_food_id = cat_food.id
        self.cat_travel_id = cat_travel.id
        self.cat_income_id = cat_income.id
        self.cat_recv_id = cat_recv.id
        self.cat_tout_a_id = cat_tout_a.id
        self.cat_tin_a_id = cat_tin_a.id
        self.cat_tout_b_id = cat_tout_b.id
        self.cat_tin_b_id = cat_tin_b.id
        self.proj_a_id = proj_a.id
        self.proj_b_id = proj_b.id
        self.party_a_id = party_a.id
        self.party_b_id = party_b.id
        self.rule_id = rule.id


@pytest.fixture
def world(seed, db_session):
    return World(seed, db_session)


def ok(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()


def created(response) -> dict:
    assert response.status_code == 201, response.text
    return response.json()


def errors(response) -> list[tuple[str, str]]:
    assert response.status_code == 422, response.text
    return [(error["loc"][-1], error["msg"]) for error in response.json()["detail"]]


def row(db, entry_id: int) -> LedgerEntry:
    db.expire_all()
    return db.get(LedgerEntry, entry_id)


def links(db, entry_id: int) -> set[int]:
    db.expire_all()
    return set(db.scalars(select(EntryRewardRule.rule_id).where(EntryRewardRule.entry_id == entry_id)))


def state(db) -> tuple:
    """Every ledger row, rule link, accrual and group as text: equal before and after means nothing was written."""
    db.expire_all()
    return tuple(
        tuple(db.execute(text(f"SELECT t::text FROM {table} t ORDER BY 1")).scalars())
        for table in ("ledger_entry", "entry_reward_rule", "reward_accrual", "entry_group")
    )


def before_lock(monkeypatch, module, name, change):
    """Run `change` once, in its own committed transaction, just before `module.name` takes its row lock."""
    real = getattr(module, name)
    pending = [change]

    def locking(*args, **kwargs):
        if pending:
            pending.pop()()
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, locking)


@pytest.fixture
def elsewhere(pg_engine):
    """Execute and commit SQL statements on a separate connection."""
    factory = sessionmaker(bind=pg_engine, autoflush=False)

    def run(*statements):
        with factory() as other:
            for statement, params in statements:
                other.execute(text(statement), params)
            other.commit()

    return run


def full_expense_body(w: World, **over) -> dict:
    body = {
        "account_id": w.card_id,
        "kind": "expense",
        "amount": "1200",
        "entry_date": DAY.isoformat(),
        "entry_time": "13:45",
        "posted_date": POSTED.isoformat(),
        "category_id": w.cat_food_id,
        "project_id": w.proj_a_id,
        "name": "測試晚餐",
        "merchant": "測試商家",
        "description": "測試備註",
        "tags": ["旅行", "報帳"],
        "invoice_number": INV_A,
        "invoice_random": "0001",
        "reward_rule_ids": [w.rule_id],
    }
    body.update(over)
    return body


def minimal_entry(account_id: int, **over) -> dict:
    body = {"account_id": account_id, "kind": "expense", "entry_date": DAY.isoformat()}
    body.update(over)
    return body


def full_transfer_body(w: World, **over) -> dict:
    body = {
        "from_account_id": w.card_id,
        "to_account_id": w.wallet_id,
        "out_amount": "900",
        "entry_date": DAY.isoformat(),
        "entry_time": "13:45",
        "posted_date": POSTED.isoformat(),
        "category_id": w.cat_tout_a_id,
        "name": "測試儲值",
        "merchant": "測試通路",
        "description": "測試轉帳備註",
        "project_id": w.proj_a_id,
        "tags": ["儲值"],
        "reward_rule_ids": [w.rule_id],
    }
    body.update(over)
    return body


def minimal_transfer(from_id: int, to_id: int, **over) -> dict:
    body = {"from_account_id": from_id, "to_account_id": to_id, "out_amount": "900", "entry_date": DAY.isoformat()}
    body.update(over)
    return body


# --- PUT /entries/{id} -----------------------------------------------------------------------------------------


def test_put_entry_omitted_keeps_every_keepable_field_and_amount_group(client, db_session, world):
    entry_id = created(client.post("/entries", json=full_expense_body(world)))["id"]

    # Send only the three required fields (entry_date moved to NEXT): every optional field and amount stays.
    ok(client.put(f"/entries/{entry_id}", json=minimal_entry(world.card_id, entry_date=NEXT.isoformat())))

    stored = row(db_session, entry_id)
    assert stored.entry_date == NEXT
    assert stored.amount == Decimal("-1200")
    assert (stored.original_amount, stored.original_currency, stored.fx_rate, stored.fx_source) == (None, None, None, None)
    assert (stored.name, stored.merchant, stored.description) == ("測試晚餐", "測試商家", "測試備註")
    assert (stored.category_id, stored.project_id, stored.counterparty_id) == (world.cat_food_id, world.proj_a_id, None)
    assert (stored.entry_time, stored.posted_date) == (TIME_A, POSTED)
    assert (stored.invoice_number, stored.invoice_random) == (INV_A, "0001")
    assert stored.tags == ["旅行", "報帳"]
    assert links(db_session, entry_id) == {world.rule_id}


def test_put_entry_omitted_keeps_counterparty_on_receivable(client, db_session, world):
    entry_id = created(client.post("/entries", json=full_expense_body(
        world, kind="receivable", category_id=world.cat_recv_id, counterparty_id=world.party_a_id,
    )))["id"]

    ok(client.put(f"/entries/{entry_id}", json=minimal_entry(world.card_id, kind="receivable", name="測試改名")))

    stored = row(db_session, entry_id)
    assert (stored.name, stored.counterparty_id, stored.category_id, stored.amount) == (
        "測試改名", world.party_a_id, world.cat_recv_id, Decimal("-1200"),
    )


def test_put_entry_sent_replaces_and_null_clears_every_keepable_field(client, db_session, world):
    entry_id = created(client.post("/entries", json=full_expense_body(world)))["id"]

    # Replace every keepable field with new values.
    ok(client.put(f"/entries/{entry_id}", json={
        "account_id": world.card_id,
        "kind": "expense",
        "amount": "1550",
        "entry_date": NEXT.isoformat(),
        "entry_time": "19:15",
        "posted_date": POSTED_ALT.isoformat(),
        "category_id": world.cat_travel_id,
        "project_id": world.proj_b_id,
        "name": "測試新名",
        "merchant": "測試新商家",
        "description": "測試新備註",
        "tags": ["新標籤"],
        "invoice_number": INV_B,
        "invoice_random": "0099",
        "reward_rule_ids": [],
    }))
    replaced = row(db_session, entry_id)
    assert (replaced.amount, replaced.name, replaced.merchant, replaced.description) == (
        Decimal("-1550"), "測試新名", "測試新商家", "測試新備註",
    )
    assert (replaced.category_id, replaced.project_id, replaced.entry_time, replaced.posted_date) == (
        world.cat_travel_id, world.proj_b_id, TIME_B, POSTED_ALT,
    )
    assert (replaced.invoice_number, replaced.invoice_random, replaced.tags) == (INV_B, "0099", ["新標籤"])
    assert links(db_session, entry_id) == set()

    # Explicit null clears every nullable field (posted_date: null resets to entry_date), [] clears lists.
    ok(client.put(f"/entries/{entry_id}", json={
        "account_id": world.card_id,
        "kind": "expense",
        "entry_date": NEXT.isoformat(),
        "entry_time": None,
        "posted_date": None,
        "category_id": None,
        "project_id": None,
        "name": None,
        "merchant": None,
        "description": None,
        "tags": [],
        "invoice_number": None,
        "invoice_random": None,
        "reward_rule_ids": [],
    }))
    cleared = row(db_session, entry_id)
    assert cleared.amount == Decimal("-1550")  # amount group still omitted -> kept
    assert (cleared.name, cleared.merchant, cleared.description) == (None, None, None)
    assert (cleared.category_id, cleared.project_id, cleared.entry_time, cleared.posted_date) == (None, None, None, NEXT)
    assert (cleared.invoice_number, cleared.invoice_random, cleared.tags) == (None, None, [])


def test_put_entry_fx_amount_group_kept_when_none_sent(client, db_session, world):
    # Online FX entry (fx_source='fx_api', rate 0.2163 -> -389.34 TWD for -1800 JPY).
    entry_id = created(client.post("/entries", json=full_expense_body(
        world, amount=None, original_amount="1800", original_currency="JPY",
    )))["id"]
    before = row(db_session, entry_id)
    assert (before.amount, before.original_amount, before.original_currency, before.fx_rate, before.fx_source) == (
        Decimal("-389.3400"), Decimal("-1800.0000"), "JPY", Decimal("0.2163000000"), "fx_api",
    )

    # Omit all four amount/FX fields and move entry_date to NEXT (no cached FX rate on NEXT; no network allowed).
    ok(client.put(f"/entries/{entry_id}", json=minimal_entry(world.card_id, entry_date=NEXT.isoformat(), name="測試改名")))

    after = row(db_session, entry_id)
    assert (after.amount, after.original_amount, after.original_currency, after.fx_rate, after.fx_source) == (
        Decimal("-389.3400"), Decimal("-1800.0000"), "JPY", Decimal("0.2163000000"), "fx_api",
    )
    assert (after.name, after.merchant, after.category_id) == ("測試改名", "測試商家", world.cat_food_id)


def test_put_entry_fx_amount_group_kept_across_same_currency_account_and_kind_change(client, db_session, world):
    entry_id = created(client.post("/entries", json=full_expense_body(
        world, amount=None, original_amount="1800", original_currency="JPY",
    )))["id"]

    # Move to another TWD card and flip kind to income (clearing category and rules explicitly); omit amount group.
    ok(client.put(f"/entries/{entry_id}", json=minimal_entry(
        world.other_id, kind="income", category_id=None, reward_rule_ids=[],
    )))

    stored = row(db_session, entry_id)
    assert (stored.account_id, stored.kind, stored.currency) == (world.other_id, "income", "TWD")
    assert (stored.amount, stored.original_amount, stored.original_currency, stored.fx_rate, stored.fx_source) == (
        Decimal("389.3400"), Decimal("1800.0000"), "JPY", Decimal("0.2163000000"), "fx_api",
    )


def test_put_entry_partial_amount_group_behaves_as_today(client, db_session, world):
    """Sending ONLY `amount` on an FX entry takes all four amount/FX fields from the body (clearing the FX triple),
    while other omitted keepable fields still keep their stored values."""
    entry_id = created(client.post("/entries", json=full_expense_body(
        world, amount="400", original_amount="1800", original_currency="JPY",
    )))["id"]

    ok(client.put(f"/entries/{entry_id}", json=minimal_entry(world.card_id, amount="500")))

    stored = row(db_session, entry_id)
    assert stored.amount == Decimal("-500.0000")
    assert (stored.original_amount, stored.original_currency, stored.fx_rate, stored.fx_source) == (None, None, None, None)
    # Non-amount omitted fields are still kept.
    assert (stored.name, stored.merchant, stored.category_id, stored.tags) == (
        "測試晚餐", "測試商家", world.cat_food_id, ["旅行", "報帳"],
    )


def test_put_entry_sending_amount_null_on_plain_entry_still_422s_plainly(client, db_session, world):
    entry_id = created(client.post("/entries", json=full_expense_body(world)))["id"]
    before = state(db_session)

    refused = client.put(f"/entries/{entry_id}", json=minimal_entry(world.card_id, amount=None))

    assert errors(refused) == [("amount", "amount is required")]
    assert state(db_session) == before


def test_put_entry_kept_category_mismatch_after_kind_change_is_422_and_writes_nothing(client, db_session, world):
    entry_id = created(client.post("/entries", json=full_expense_body(world)))["id"]
    before = state(db_session)

    refused = client.put(f"/entries/{entry_id}", json=minimal_entry(world.card_id, kind="income"))

    [(field, msg)] = errors(refused)
    assert field == "category_id"
    assert "category_id was not sent" in msg and "null" in msg
    assert state(db_session) == before

    # Caller decides: send null (or an income category) -> succeeds and keeps other omitted fields.
    ok(client.put(f"/entries/{entry_id}", json=minimal_entry(world.card_id, kind="income", category_id=world.cat_income_id)))
    stored = row(db_session, entry_id)
    assert (stored.kind, stored.category_id, stored.amount, stored.name) == (
        "income", world.cat_income_id, Decimal("1200"), "測試晚餐",
    )


def test_put_entry_kept_counterparty_mismatch_is_422_and_writes_nothing(client, db_session, world):
    # receivable -> expense while omitting counterparty_id (stored counterparty forbidden on expense)
    recv_id = created(client.post("/entries", json=full_expense_body(
        world, kind="receivable", category_id=None, counterparty_id=world.party_a_id,
    )))["id"]
    before_recv = state(db_session)

    refused = client.put(f"/entries/{recv_id}", json=minimal_entry(world.card_id, kind="expense"))

    [(field, msg)] = errors(refused)
    assert field == "counterparty_id"
    assert "counterparty_id was not sent" in msg and "null" in msg
    assert state(db_session) == before_recv

    ok(client.put(f"/entries/{recv_id}", json=minimal_entry(world.card_id, kind="expense", counterparty_id=None)))
    assert (row(db_session, recv_id).kind, row(db_session, recv_id).counterparty_id) == ("expense", None)

    # expense -> receivable while omitting counterparty_id (stored None required for receivable)
    exp_id = created(client.post("/entries", json=full_expense_body(world, category_id=None)))["id"]
    before_exp = state(db_session)

    refused_missing = client.put(f"/entries/{exp_id}", json=minimal_entry(world.card_id, kind="receivable"))

    [(field2, msg2)] = errors(refused_missing)
    assert field2 == "counterparty_id" and "counterparty_id was not sent" in msg2
    assert state(db_session) == before_exp


def test_put_entry_kept_fx_on_account_currency_change_is_422_and_writes_nothing(client, db_session, world):
    entry_id = created(client.post("/entries", json=full_expense_body(
        world, amount=None, original_amount="1800", original_currency="JPY", reward_rule_ids=[],
    )))["id"]
    before = state(db_session)

    refused = client.put(f"/entries/{entry_id}", json=minimal_entry(world.usd_id))

    [(field, msg)] = errors(refused)
    assert field == "amount"
    assert "JPY→TWD" in msg and "USD" in msg and "not sent" in msg
    assert state(db_session) == before

    # Caller sends explicit amount for the USD account -> succeeds.
    ok(client.put(f"/entries/{entry_id}", json=minimal_entry(world.usd_id, amount="12.50")))
    stored = row(db_session, entry_id)
    assert (stored.account_id, stored.currency, stored.amount, stored.original_currency) == (
        world.usd_id, "USD", Decimal("-12.5000"), None,
    )


def test_put_entry_keeps_what_the_locked_row_has(client, db_session, world, monkeypatch, elsewhere):
    """Another session commits new name and category_id after the request starts and before `locked_entry`:
    the update keeps the locked row's committed values, not stale pre-lock values."""
    entry_id = created(client.post("/entries", json=full_expense_body(world)))["id"]
    before_lock(monkeypatch, entry_write_service, "locked_entry", lambda: elsewhere(
        ("UPDATE ledger_entry SET name = :n, category_id = :c WHERE id = :id",
         {"n": "併發改名", "c": world.cat_travel_id, "id": entry_id}),
    ))

    ok(client.put(f"/entries/{entry_id}", json=minimal_entry(world.card_id, merchant="測試更新商家")))

    stored = row(db_session, entry_id)
    assert (stored.name, stored.category_id, stored.merchant) == ("併發改名", world.cat_travel_id, "測試更新商家")


def test_put_entry_omitting_fee_child_is_still_409_children_unconfirmed(client, db_session, world):
    entry_id = created(client.post("/entries", json=full_expense_body(world, fee={"amount": "15"})))["id"]

    refused = client.put(f"/entries/{entry_id}", json=minimal_entry(world.card_id, name="測試改名"))

    assert refused.status_code == 409, refused.text
    assert refused.json()["message"].startswith("children_unconfirmed: ")


# --- PUT /transfers/{group_id} ---------------------------------------------------------------------------------


def test_put_transfer_omitted_keeps_every_keepable_field(client, db_session, world):
    out = created(client.post("/transfers", json=full_transfer_body(world)))
    group_id, out_id, in_id = out["transfer_group_id"], out["out_entry_id"], out["in_entry_id"]
    # Give the in leg its own description / posted_date to confirm each leg keeps its own.
    db_session.execute(
        text("UPDATE ledger_entry SET description = :d, posted_date = :p WHERE id = :id"),
        {"d": "入帳獨有備註", "p": POSTED_ALT, "id": in_id},
    )
    db_session.commit()

    ok(client.put(f"/transfers/{group_id}", json=minimal_transfer(
        world.card_id, world.wallet_id, out_amount="950", entry_date=NEXT.isoformat(),
    )))

    out_leg, in_leg = row(db_session, out_id), row(db_session, in_id)
    assert (out_leg.amount, in_leg.amount) == (Decimal("-950"), Decimal("950"))
    assert (out_leg.entry_date, in_leg.entry_date) == (NEXT, NEXT)
    assert (out_leg.entry_time, in_leg.entry_time) == (TIME_A, TIME_A)
    assert (out_leg.posted_date, in_leg.posted_date) == (POSTED, POSTED_ALT)
    assert (out_leg.category_id, in_leg.category_id) == (world.cat_tout_a_id, world.cat_tin_a_id)
    assert (out_leg.name, in_leg.name) == ("測試儲值", "測試儲值")
    assert (out_leg.merchant, in_leg.merchant) == ("測試通路", "測試通路")
    assert (out_leg.description, in_leg.description) == ("測試轉帳備註", "入帳獨有備註")
    assert (out_leg.project_id, in_leg.project_id) == (world.proj_a_id, world.proj_a_id)
    assert (out_leg.tags, in_leg.tags) == (["儲值"], ["儲值"])
    assert links(db_session, out_id) == {world.rule_id}


def test_put_transfer_sent_replaces_and_null_clears(client, db_session, world):
    out = created(client.post("/transfers", json=full_transfer_body(world)))
    group_id, out_id, in_id = out["transfer_group_id"], out["out_entry_id"], out["in_entry_id"]

    ok(client.put(f"/transfers/{group_id}", json={
        "from_account_id": world.card_id,
        "to_account_id": world.wallet_id,
        "out_amount": "950",
        "entry_date": NEXT.isoformat(),
        "entry_time": "19:15",
        "posted_date": POSTED_ALT.isoformat(),
        "category_id": world.cat_tout_b_id,
        "name": "測試新儲值",
        "merchant": "測試新通路",
        "description": "測試新轉帳備註",
        "project_id": world.proj_b_id,
        "tags": ["新轉帳"],
        "reward_rule_ids": [],
    }))
    out_leg, in_leg = row(db_session, out_id), row(db_session, in_id)
    assert (out_leg.category_id, in_leg.category_id) == (world.cat_tout_b_id, world.cat_tin_b_id)
    assert (out_leg.entry_time, out_leg.posted_date, out_leg.project_id) == (TIME_B, POSTED_ALT, world.proj_b_id)
    assert (out_leg.name, out_leg.merchant, out_leg.description, out_leg.tags) == (
        "測試新儲值", "測試新通路", "測試新轉帳備註", ["新轉帳"],
    )

    ok(client.put(f"/transfers/{group_id}", json={
        "from_account_id": world.card_id,
        "to_account_id": world.wallet_id,
        "out_amount": "950",
        "entry_date": NEXT.isoformat(),
        "entry_time": None,
        "posted_date": None,
        "category_id": None,
        "name": None,
        "merchant": None,
        "description": None,
        "project_id": None,
        "tags": [],
        "reward_rule_ids": [],
    }))
    out_leg, in_leg = row(db_session, out_id), row(db_session, in_id)
    assert (out_leg.entry_time, out_leg.posted_date, in_leg.posted_date) == (None, NEXT, NEXT)
    assert (out_leg.category_id, in_leg.category_id, out_leg.project_id, in_leg.project_id) == (None, None, None, None)
    assert (out_leg.name, out_leg.merchant, out_leg.description, out_leg.tags) == (None, None, None, [])


def test_put_transfer_out_amount_required_and_in_amount_not_keepable(client, db_session, world):
    out = created(client.post("/transfers", json={
        "from_account_id": world.card_id,
        "to_account_id": world.usd_id,
        "out_amount": "3200",
        "in_amount": "100",
        "entry_date": DAY.isoformat(),
    }))
    group_id = out["transfer_group_id"]
    before = state(db_session)

    no_out = client.put(f"/transfers/{group_id}", json={
        "from_account_id": world.card_id, "to_account_id": world.usd_id,
        "in_amount": "100", "entry_date": DAY.isoformat(),
    })
    no_in = client.put(f"/transfers/{group_id}", json={
        "from_account_id": world.card_id, "to_account_id": world.usd_id,
        "out_amount": "3200", "entry_date": DAY.isoformat(),
    })

    assert no_out.status_code == 422 and any(f == "out_amount" for f, _ in errors(no_out))
    assert errors(no_in) == [("in_amount", "required when the two accounts use different currencies")]
    assert state(db_session) == before


def test_put_transfer_keeps_what_the_locked_legs_have(client, db_session, world, monkeypatch, elsewhere):
    out = created(client.post("/transfers", json=full_transfer_body(world)))
    group_id, out_id, in_id = out["transfer_group_id"], out["out_entry_id"], out["in_entry_id"]
    before_lock(monkeypatch, transfer_service, "_locked_legs", lambda: elsewhere(
        ("UPDATE ledger_entry SET name = :n, category_id = :c WHERE id = :id",
         {"n": "併發轉帳名", "c": world.cat_tout_b_id, "id": out_id}),
        ("UPDATE ledger_entry SET name = :n, category_id = :c WHERE id = :id",
         {"n": "併發轉帳名", "c": world.cat_tin_b_id, "id": in_id}),
    ))

    ok(client.put(f"/transfers/{group_id}", json=minimal_transfer(world.card_id, world.wallet_id, out_amount="950")))

    out_leg, in_leg = row(db_session, out_id), row(db_session, in_id)
    assert (out_leg.name, in_leg.name) == ("併發轉帳名", "併發轉帳名")
    assert (out_leg.category_id, in_leg.category_id) == (world.cat_tout_b_id, world.cat_tin_b_id)


def test_put_transfer_omitted_category_keeps_null_in_leg_after_matching_category_created(
    client, db_session, seed, world
):
    lonely_out = seed.category("測試獨有轉出", kind="transfer_out")
    db_session.commit()
    lonely_out_id = lonely_out.id

    out = created(client.post("/transfers", json=full_transfer_body(world, category_id=lonely_out_id)))
    group_id, out_id, in_id = out["transfer_group_id"], out["out_entry_id"], out["in_entry_id"]
    assert (row(db_session, out_id).category_id, row(db_session, in_id).category_id) == (lonely_out_id, None)

    seed.category("測試獨有轉出", kind="transfer_in")
    db_session.commit()

    ok(client.put(f"/transfers/{group_id}", json=minimal_transfer(world.card_id, world.wallet_id, out_amount="950")))

    out_leg, in_leg = row(db_session, out_id), row(db_session, in_id)
    assert (out_leg.category_id, in_leg.category_id) == (lonely_out_id, None)
    assert (out_leg.amount, in_leg.amount) == (Decimal("-950"), Decimal("950"))


def test_put_transfer_omitted_category_keeps_both_legs_after_category_rename(client, db_session, world):
    # Rename the out category: an omitted-field PUT must keep both stored category ids.
    out_a = created(client.post("/transfers", json=full_transfer_body(world, category_id=world.cat_tout_a_id)))
    group_a, out_a_id, in_a_id = out_a["transfer_group_id"], out_a["out_entry_id"], out_a["in_entry_id"]
    assert (row(db_session, out_a_id).category_id, row(db_session, in_a_id).category_id) == (
        world.cat_tout_a_id, world.cat_tin_a_id,
    )
    db_session.get(Category, world.cat_tout_a_id).name = "測試轉帳甲已改名"
    db_session.commit()

    ok(client.put(f"/transfers/{group_a}", json=minimal_transfer(world.card_id, world.wallet_id, out_amount="950")))

    assert (row(db_session, out_a_id).category_id, row(db_session, in_a_id).category_id) == (
        world.cat_tout_a_id, world.cat_tin_a_id,
    )

    # Rename the same-name in category: an omitted-field PUT must likewise keep both stored category ids.
    out_b = created(client.post("/transfers", json=full_transfer_body(world, category_id=world.cat_tout_b_id)))
    group_b, out_b_id, in_b_id = out_b["transfer_group_id"], out_b["out_entry_id"], out_b["in_entry_id"]
    assert (row(db_session, out_b_id).category_id, row(db_session, in_b_id).category_id) == (
        world.cat_tout_b_id, world.cat_tin_b_id,
    )
    db_session.get(Category, world.cat_tin_b_id).name = "測試轉帳乙入已改名"
    db_session.commit()

    ok(client.put(f"/transfers/{group_b}", json=minimal_transfer(world.card_id, world.wallet_id, out_amount="960")))

    assert (row(db_session, out_b_id).category_id, row(db_session, in_b_id).category_id) == (
        world.cat_tout_b_id, world.cat_tin_b_id,
    )


def test_put_transfer_explicit_category_pairs_both_legs(client, db_session, seed, world):
    lonely_out = seed.category("測試配對轉出", kind="transfer_out")
    db_session.commit()
    lonely_out_id = lonely_out.id

    out = created(client.post("/transfers", json=full_transfer_body(world, category_id=lonely_out_id)))
    group_id, out_id, in_id = out["transfer_group_id"], out["out_entry_id"], out["in_entry_id"]
    assert (row(db_session, out_id).category_id, row(db_session, in_id).category_id) == (lonely_out_id, None)

    matched_in = seed.category("測試配對轉出", kind="transfer_in")
    db_session.commit()
    matched_in_id = matched_in.id

    ok(client.put(f"/transfers/{group_id}", json=minimal_transfer(
        world.card_id, world.wallet_id, out_amount="950", category_id=lonely_out_id,
    )))
    assert (row(db_session, out_id).category_id, row(db_session, in_id).category_id) == (lonely_out_id, matched_in_id)

    ok(client.put(f"/transfers/{group_id}", json=minimal_transfer(
        world.card_id, world.wallet_id, out_amount="950", category_id=world.cat_tout_b_id,
    )))
    assert (row(db_session, out_id).category_id, row(db_session, in_id).category_id) == (
        world.cat_tout_b_id, world.cat_tin_b_id,
    )

    ok(client.put(f"/transfers/{group_id}", json=minimal_transfer(
        world.card_id, world.wallet_id, out_amount="950", category_id=None,
    )))
    assert (row(db_session, out_id).category_id, row(db_session, in_id).category_id) == (None, None)


def test_put_transfer_kept_invalid_in_leg_category_is_422_and_writes_nothing(client, db_session, world):
    out = created(client.post("/transfers", json=full_transfer_body(world)))
    group_id, out_id, in_id = out["transfer_group_id"], out["out_entry_id"], out["in_entry_id"]
    db_session.execute(
        text("UPDATE ledger_entry SET category_id = :c WHERE id = :id"),
        {"c": world.cat_tout_b_id, "id": in_id},
    )
    db_session.commit()
    before = state(db_session)

    refused = client.put(f"/transfers/{group_id}", json=minimal_transfer(
        world.card_id, world.wallet_id, out_amount="950",
    ))

    [(field, msg)] = errors(refused)
    assert field == "category_id"
    assert "transfer_in" in msg and "category_id was not sent" in msg and "null" in msg
    assert state(db_session) == before

    # Explicit category_id re-pairs both legs and succeeds.
    ok(client.put(f"/transfers/{group_id}", json=minimal_transfer(
        world.card_id, world.wallet_id, out_amount="950", category_id=world.cat_tout_a_id,
    )))
    out_leg, in_leg = row(db_session, out_id), row(db_session, in_id)
    assert (out_leg.category_id, in_leg.category_id) == (world.cat_tout_a_id, world.cat_tin_a_id)
    assert (out_leg.amount, in_leg.amount) == (Decimal("-950"), Decimal("950"))


# --- PUT /splits/{group_id} and PUT /entries/{id}/split --------------------------------------------------------


def _split_fixture(client, w: World) -> tuple[int, int, int]:
    """Two-member split: member 0 is an online-FX expense with every field populated; member 1 is a receivable."""
    out = created(client.post("/splits", json={
        "entry_date": DAY.isoformat(),
        "entry_time": "13:45",
        "posted_date": POSTED.isoformat(),
        "project_id": w.proj_a_id,
        "name": "測試群組",
        "merchant": "測試群組店",
        "description": "測試群組備註",
        "tags": ["群組"],
        "members": [
            {
                "account_id": w.card_id,
                "kind": "expense",
                "amount": None,
                "original_amount": "1800",
                "original_currency": "JPY",
                "category_id": w.cat_food_id,
                "name": "測試成員甲",
                "merchant": "測試成員店",
                "description": "測試成員備註",
                "tags": ["成員甲"],
                "invoice_number": INV_A,
                "invoice_random": "0001",
                "reward_rule_ids": [w.rule_id],
            },
            {
                "account_id": w.wallet_id,
                "kind": "receivable",
                "amount": "300",
                "category_id": w.cat_recv_id,
                "counterparty_id": w.party_a_id,
                "name": "測試成員乙",
                "tags": ["成員乙"],
            },
        ],
    }))
    first, second = out["member_ids"]
    return out["group_id"], first, second


def test_put_split_existing_members_keep_omitted_fields_including_dates_and_project(client, db_session, world):
    group_id, first, second = _split_fixture(client, world)

    # Omit every member-keepable field (including dates/project and all 4 amount fields), while sending different
    # group dates/project and omitting group merchant/description.
    ok(client.put(f"/splits/{group_id}", json={
        "entry_date": NEXT.isoformat(),
        "entry_time": "19:15",
        "posted_date": POSTED_ALT.isoformat(),
        "project_id": world.proj_b_id,
        "name": "測試群組",
        "members": [
            {"id": first, "account_id": world.card_id, "kind": "expense"},
            {"id": second, "account_id": world.wallet_id, "kind": "receivable"},
        ],
    }))

    m0, m1 = row(db_session, first), row(db_session, second)
    # Member 0 kept all member-keepable fields and its online FX amount group (no FX API call).
    assert (m0.amount, m0.original_amount, m0.original_currency, m0.fx_rate, m0.fx_source) == (
        Decimal("-389.3400"), Decimal("-1800.0000"), "JPY", Decimal("0.2163000000"), "fx_api",
    )
    assert (m0.name, m0.merchant, m0.description) == ("測試成員甲", "測試成員店", "測試成員備註")
    assert (m0.category_id, m0.invoice_number, m0.invoice_random, m0.tags) == (
        world.cat_food_id, INV_A, "0001", ["成員甲"],
    )
    assert links(db_session, first) == {world.rule_id}
    # Existing members keep their own stored dates and project regardless of the group body (#652 part 2).
    assert (m0.entry_date, m0.entry_time, m0.posted_date, m0.project_id) == (DAY, TIME_A, POSTED, world.proj_a_id)
    # Member 1 kept its counterparty, category, name, amount, tags and stored dates/project.
    assert (m1.amount, m1.counterparty_id, m1.category_id, m1.name, m1.tags) == (
        Decimal("-300"), world.party_a_id, world.cat_recv_id, "測試成員乙", ["成員乙"],
    )
    assert (m1.entry_date, m1.entry_time, m1.posted_date, m1.project_id) == (DAY, TIME_A, POSTED, world.proj_a_id)
    group = db_session.get(EntryGroup, group_id)
    assert (group.name, group.merchant, group.description) == ("測試群組", "測試群組店", "測試群組備註")


def test_put_split_existing_member_null_clears_and_partial_amount_clears_fx(client, db_session, world):
    group_id, first, second = _split_fixture(client, world)

    ok(client.put(f"/splits/{group_id}", json={
        "entry_date": DAY.isoformat(),
        "entry_time": "13:45",
        "posted_date": POSTED.isoformat(),
        "project_id": world.proj_a_id,
        "members": [
            {
                "id": first,
                "account_id": world.card_id,
                "kind": "expense",
                "amount": "500",  # partial amount group: clears FX triple as today
                "name": None,
                "merchant": None,
                "description": None,
                "category_id": None,
                "invoice_number": None,
                "invoice_random": None,
                "tags": [],
                "reward_rule_ids": [],
            },
            {"id": second, "account_id": world.wallet_id, "kind": "receivable"},
        ],
    }))

    m0 = row(db_session, first)
    assert (m0.amount, m0.original_amount, m0.original_currency, m0.fx_rate, m0.fx_source) == (
        Decimal("-500.0000"), None, None, None, None,
    )
    assert (m0.name, m0.merchant, m0.description, m0.category_id) == (None, None, None, None)
    assert (m0.invoice_number, m0.invoice_random, m0.tags) == (None, None, [])
    assert links(db_session, first) == set()


def test_put_split_kept_field_mismatch_is_422_and_writes_nothing(client, db_session, world):
    group_id, first, second = _split_fixture(client, world)
    before = state(db_session)

    # 1. kind changed on member 0 with kept expense category
    cat_refused = client.put(f"/splits/{group_id}", json={
        "entry_date": DAY.isoformat(),
        "members": [
            {"id": first, "account_id": world.card_id, "kind": "income"},
            {"id": second, "account_id": world.wallet_id, "kind": "receivable"},
        ],
    })
    [(field, msg)] = errors(cat_refused)
    assert field == "members.0.category_id" and "category_id was not sent" in msg
    assert state(db_session) == before

    # 2. kind changed on member 1 with kept counterparty
    cp_refused = client.put(f"/splits/{group_id}", json={
        "entry_date": DAY.isoformat(),
        "members": [
            {"id": first, "account_id": world.card_id, "kind": "expense"},
            {"id": second, "account_id": world.wallet_id, "kind": "expense", "category_id": None},
        ],
    })
    [(field2, msg2)] = errors(cp_refused)
    assert field2 == "members.1.counterparty_id" and "counterparty_id was not sent" in msg2
    assert state(db_session) == before

    # 3. currency changed on member 0 with kept FX amount group
    fx_refused = client.put(f"/splits/{group_id}", json={
        "entry_date": DAY.isoformat(),
        "members": [
            {"id": first, "account_id": world.usd_id, "kind": "expense", "reward_rule_ids": []},
            {"id": second, "account_id": world.wallet_id, "kind": "receivable"},
        ],
    })
    [(field3, msg3)] = errors(fx_refused)
    assert field3 == "members.0.amount" and "JPY→TWD" in msg3 and "USD" in msg3
    assert state(db_session) == before


def test_put_split_retries_when_a_kept_field_changes_before_the_locks(client, db_session, world, monkeypatch, elsewhere):
    group_id, first, second = _split_fixture(client, world)
    before_lock(monkeypatch, split_service, "lock_group", lambda: elsewhere(
        ("UPDATE ledger_entry SET name = :n WHERE id = :id", {"n": "併發成員名", "id": first}),
    ))

    refused = client.put(f"/splits/{group_id}", json={
        "entry_date": DAY.isoformat(),
        "members": [
            {"id": first, "account_id": world.card_id, "kind": "expense", "merchant": "測試新店"},
            {"id": second, "account_id": world.wallet_id, "kind": "receivable"},
        ],
    })

    assert refused.status_code == 409, refused.text
    assert refused.json()["message"] == f"retry: member {first} changed concurrently"
    assert (row(db_session, first).name, row(db_session, first).merchant) == ("併發成員名", "測試成員店")


def test_convert_to_split_keeps_omitted_fields_and_refuses_mismatch(client, db_session, world):
    anchor_id = created(client.post("/entries", json=full_expense_body(
        world, amount=None, original_amount="1800", original_currency="JPY",
    )))["id"]
    before = state(db_session)

    # Kept expense category on kind=income -> 422 members.0.category_id, nothing written.
    refused = client.put(f"/entries/{anchor_id}/split", json={
        "entry_date": DAY.isoformat(),
        "members": [
            {"id": anchor_id, "account_id": world.card_id, "kind": "income"},
            {"account_id": world.wallet_id, "kind": "expense", "amount": "100"},
        ],
    })
    [(field, msg)] = errors(refused)
    assert field == "members.0.category_id" and "category_id was not sent" in msg
    assert state(db_session) == before

    # New member without amount still fails with 422 members.1.amount.
    no_amt = client.put(f"/entries/{anchor_id}/split", json={
        "entry_date": DAY.isoformat(),
        "members": [
            {"id": anchor_id, "account_id": world.card_id, "kind": "expense"},
            {"account_id": world.wallet_id, "kind": "expense"},
        ],
    })
    assert errors(no_amt) == [("members.1.amount", "amount is required")]
    assert state(db_session) == before

    # Valid convert omitting all anchor keepable fields (and its FX amount group).
    converted = ok(client.put(f"/entries/{anchor_id}/split", json={
        "entry_date": DAY.isoformat(),
        "entry_time": "19:15",
        "posted_date": POSTED_ALT.isoformat(),
        "project_id": world.proj_b_id,
        "name": "測試拆帳",
        "members": [
            {"id": anchor_id, "account_id": world.card_id, "kind": "expense"},
            {"account_id": world.wallet_id, "kind": "expense", "amount": "100"},
        ],
    }))
    anchor = row(db_session, anchor_id)
    assert anchor.group_id == converted["group_id"]
    assert (anchor.amount, anchor.original_amount, anchor.original_currency, anchor.fx_rate, anchor.fx_source) == (
        Decimal("-389.3400"), Decimal("-1800.0000"), "JPY", Decimal("0.2163000000"), "fx_api",
    )
    assert (anchor.name, anchor.merchant, anchor.description, anchor.category_id) == (
        "測試晚餐", "測試商家", "測試備註", world.cat_food_id,
    )
    assert (anchor.invoice_number, anchor.invoice_random, anchor.tags) == (INV_A, "0001", ["旅行", "報帳"])
    assert links(db_session, anchor_id) == {world.rule_id}
    assert (anchor.entry_date, anchor.entry_time, anchor.posted_date, anchor.project_id) == (
        DAY, TIME_A, POSTED, world.proj_a_id,
    )
    new_member = row(db_session, converted["member_ids"][1])
    assert (new_member.entry_date, new_member.entry_time, new_member.posted_date, new_member.project_id) == (
        DAY, TIME_B, POSTED_ALT, world.proj_b_id,
    )


# --- payloads built in Python keep their defaults --------------------------------------------------------------


def test_a_payload_built_in_code_still_means_its_defaults(client, db_session, world):
    """Only HTTP routes pass `keep` / `keep_omitted=True`. Direct service calls with payloads built in Python write
    omitted optional fields as their defaults (None / [] / entry_date), never reading kept values."""
    entry_id = created(client.post("/entries", json=full_expense_body(world)))["id"]
    tr = created(client.post("/transfers", json=full_transfer_body(world)))
    group_id, out_id, in_id = tr["transfer_group_id"], tr["out_entry_id"], tr["in_entry_id"]
    split_group, first, second = _split_fixture(client, world)
    anchor_id = created(client.post("/entries", json=full_expense_body(world)))["id"]

    entry_write_service.update_entry(
        db_session, entry_id,
        EntryUpdateIn(account_id=world.card_id, kind="expense", amount=Decimal("800"), entry_date=NEXT),
    )
    transfer_service.update_transfer(
        db_session, uuid.UUID(group_id),
        TransferIn(from_account_id=world.card_id, to_account_id=world.wallet_id,
                   out_amount=Decimal("500"), entry_date=NEXT),
    )
    split_service.update_split(
        db_session, split_group,
        SplitIn(entry_date=NEXT, members=[
            {"id": first, "account_id": world.card_id, "kind": "expense", "amount": "200"},
            {"id": second, "account_id": world.wallet_id, "kind": "expense", "amount": "100"},
        ]),
    )
    split_service.convert_to_split(
        db_session, anchor_id,
        SplitIn(entry_date=NEXT, members=[
            {"id": anchor_id, "account_id": world.card_id, "kind": "expense", "amount": "600"},
            {"account_id": world.wallet_id, "kind": "expense", "amount": "200"},
        ]),
    )
    db_session.commit()

    e = row(db_session, entry_id)
    assert (e.amount, e.name, e.merchant, e.description, e.category_id, e.project_id) == (
        Decimal("-800"), None, None, None, None, None,
    )
    assert (e.entry_time, e.posted_date, e.invoice_number, e.invoice_random, e.tags) == (None, NEXT, None, None, [])
    assert links(db_session, entry_id) == set()

    out_leg, in_leg = row(db_session, out_id), row(db_session, in_id)
    assert (out_leg.name, out_leg.merchant, out_leg.description, out_leg.category_id, out_leg.project_id) == (
        None, None, None, None, None,
    )
    assert (out_leg.entry_time, out_leg.posted_date, in_leg.posted_date, out_leg.tags, in_leg.tags) == (
        None, NEXT, NEXT, [], [],
    )
    assert links(db_session, out_id) == set()

    m0, m1 = row(db_session, first), row(db_session, second)
    assert (m0.amount, m0.original_currency, m0.name, m0.merchant, m0.description, m0.category_id) == (
        Decimal("-200"), None, None, None, None, None,
    )
    assert (m0.invoice_number, m0.invoice_random, m0.tags) == (None, None, [])
    assert links(db_session, first) == set()
    assert (m1.kind, m1.counterparty_id, m1.category_id, m1.name, m1.tags) == ("expense", None, None, None, [])

    a = row(db_session, anchor_id)
    assert (a.amount, a.name, a.merchant, a.description, a.category_id, a.invoice_number, a.invoice_random, a.tags) == (
        Decimal("-600"), None, None, None, None, None, None, [],
    )
    assert links(db_session, anchor_id) == set()
