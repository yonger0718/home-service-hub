"""An update keeps the stored `reward_rule_ids` and `tags` when its body does not send them; `[]` clears.

One rule for PUT /entries/{id}, PUT /transfers/{group_id}, the existing full members of PUT /splits/{group_id} and
the converted entry of PUT /entries/{id}/split. Kept rule links the update no longer fits (the entry moved to
another account) answer 422 `reward_rule_ids` and nothing is written. A new split member is as before: the group's
tags and the card's basic rule. Other keepable optional fields follow the same rule (#588; see
`test_update_keeps_omitted_fields.py`).

The kept values are the ones the write replaces: read from the locked row, or (splits) confirmed inside the locks.
Fixtures are fictional."""

import uuid
from datetime import date

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from app.models import EntryRewardRule, LedgerEntry
from app.services import entry_write_service, split_service, transfer_service

DAY = date(2026, 9, 1)
NEXT = date(2026, 9, 2)
SEND_IT = "send reward_rule_ids with the links this entry should have ([] for none)"


class World:
    """Two test cards with a rule each (card 甲 also a second rule and a basic one), and a wallet."""

    def __init__(self, seed, db):
        self.card = seed.account("測試卡甲", is_credit=True, closing_day=15)
        self.other = seed.account("測試卡乙", is_credit=True, closing_day=15)
        self.wallet = seed.account("測試錢包", opening="50000")
        self.rule = seed.rule(self.card, "規則甲")
        self.second = seed.rule(self.card, "規則丙")
        self.foreign = seed.rule(self.other, "規則乙")
        db.commit()
        self.ids = (self.card.id, self.other.id, self.wallet.id)
        self.rules = (self.rule.id, self.second.id, self.foreign.id)


@pytest.fixture
def world(seed, db_session):
    return World(seed, db_session)


def entry_body(account_id, **fields) -> dict:
    body = {"account_id": account_id, "kind": "expense", "amount": "1200", "entry_date": DAY.isoformat()}
    body.update(fields)
    return body


def transfer_body(source_id, target_id, **fields) -> dict:
    body = {"from_account_id": source_id, "to_account_id": target_id, "out_amount": "900",
            "entry_date": DAY.isoformat()}
    body.update(fields)
    return body


def member(account_id, amount, **fields) -> dict:
    body = {"account_id": account_id, "kind": "expense", "amount": amount}
    body.update(fields)
    return body


def split_body(*members, **fields) -> dict:
    body = {"entry_date": DAY.isoformat(), "members": list(members)}
    body.update(fields)
    return body


def links(db, entry_id) -> set[int]:
    db.expire_all()
    return set(db.scalars(select(EntryRewardRule.rule_id).where(EntryRewardRule.entry_id == entry_id)))


def row(db, entry_id) -> LedgerEntry:
    db.expire_all()
    return db.get(LedgerEntry, entry_id)


def state(db) -> tuple:
    """Every ledger row, rule link and accrual as text: equal before and after means nothing was written."""
    db.expire_all()
    return tuple(
        tuple(db.execute(text(f"SELECT t::text FROM {table} t ORDER BY 1")).scalars())
        for table in ("ledger_entry", "entry_reward_rule", "reward_accrual", "entry_group")
    )


def errors(response) -> list[tuple[str, str]]:
    assert response.status_code == 422, response.text
    return [(error["loc"][-1], error["msg"]) for error in response.json()["detail"]]


def created(response) -> dict:
    assert response.status_code == 201, response.text
    return response.json()


def ok(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()


def before_lock(monkeypatch, module, name, change):
    """Run `change` once, in its own committed transaction, just before `module.name` takes its row lock: what
    another request commits between an update's unlocked reads and its lock."""
    real = getattr(module, name)
    pending = [change]

    def locking(*args, **kwargs):
        if pending:
            pending.pop()()
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, locking)


@pytest.fixture
def elsewhere(pg_engine):
    """Run statements in another connection and commit them."""
    factory = sessionmaker(bind=pg_engine, autoflush=False)

    def run(*statements):
        with factory() as other:
            for statement, params in statements:
                other.execute(text(statement), params)
            other.commit()

    return run


@pytest.fixture
def committed(pg_engine):
    """`state` as another connection sees it: the committed rows only, read without touching the test's session."""
    factory = sessionmaker(bind=pg_engine, autoflush=False)

    def read() -> tuple:
        with factory() as other:
            return state(other)

    return read


# A link survives an edit after its rule was disabled or expired (the already-attached exemption of `check_rules`).
# A kept link is such a link: these make 規則甲 one that only an attached entry may still name.
LAPSED = {
    "disabled": "UPDATE reward_rule SET is_enabled = false WHERE id = :id",
    "expired": "UPDATE reward_rule SET ends_on = DATE '2026-08-31' WHERE id = :id",
}


def lapse(db, how, rule_id) -> None:
    db.execute(text(LAPSED[how]), {"id": rule_id})
    db.commit()


def unlink_elsewhere(elsewhere, committed, entry_id, seen: list):
    """What a concurrent `PUT /entries/{id}/reward-rules` with `[]` commits; `seen` gets the rows right after it."""
    def change():
        elsewhere(("DELETE FROM entry_reward_rule WHERE entry_id = :id", {"id": entry_id}))
        seen.append(committed())

    return change


def retried(response, entry_id) -> None:
    """409 `retry`: the answer a caller sends again. Never 422, which would ask it to change its body."""
    assert response.status_code == 409, response.text
    assert response.json()["message"] == f"retry: member {entry_id} changed concurrently"


# --- PUT /entries/{id} -----------------------------------------------------------------------------------------


def purchase(client, w, **fields) -> int:
    card, _, _ = w.ids
    rule, _, _ = w.rules
    return created(client.post("/entries", json=entry_body(
        card, name="測試晚餐", merchant="測試商家", reward_rule_ids=[rule], tags=["旅行", "報帳"], **fields)))["id"]


def test_put_entry_keeps_rules_and_tags_it_does_not_send(client, db_session, world):
    card, _, _ = world.ids
    rule, _, _ = world.rules
    entry_id = purchase(client, world)

    answer = ok(client.put(f"/entries/{entry_id}", json=entry_body(card, amount="1500", name="測試午餐")))

    assert [item["id"] for item in answer["rules"]] == [rule]
    assert links(db_session, entry_id) == {rule}
    stored = row(db_session, entry_id)
    assert (stored.tags, stored.name, str(stored.amount)) == (["旅行", "報帳"], "測試午餐", "-1500.0000")
    assert stored.merchant == "測試商家"  # #588: omitted optional fields also keep their stored value


def test_put_entry_keeps_one_and_replaces_the_other(client, db_session, world):
    card, _, _ = world.ids
    rule, second, _ = world.rules
    entry_id = purchase(client, world)

    ok(client.put(f"/entries/{entry_id}", json=entry_body(card, tags=["家用"])))
    assert (links(db_session, entry_id), row(db_session, entry_id).tags) == ({rule}, ["家用"])

    ok(client.put(f"/entries/{entry_id}", json=entry_body(card, reward_rule_ids=[second])))
    assert (links(db_session, entry_id), row(db_session, entry_id).tags) == ({second}, ["家用"])


def test_put_entry_clears_with_empty_lists(client, db_session, world):
    card, _, _ = world.ids
    entry_id = purchase(client, world)

    answer = ok(client.put(f"/entries/{entry_id}", json=entry_body(card, reward_rule_ids=[], tags=[])))

    assert answer["rules"] == []
    assert links(db_session, entry_id) == set()
    assert row(db_session, entry_id).tags == []


def test_put_entry_whose_kept_rule_is_of_another_account_is_refused_and_writes_nothing(client, db_session, world):
    card, other, _ = world.ids
    rule, _, foreign = world.rules
    entry_id = purchase(client, world)
    before = state(db_session)

    refused = client.put(f"/entries/{entry_id}", json=entry_body(other, name="測試午餐"))

    assert errors(refused) == [("reward_rule_ids", f"rule {rule} does not belong to account {other}; reward_rule_ids "
                                f"was not sent, so the stored rule links would be kept: {SEND_IT}")]
    assert state(db_session) == before

    # the caller decides: no link, or a rule of the new card
    ok(client.put(f"/entries/{entry_id}", json=entry_body(other, reward_rule_ids=[foreign])))
    assert (links(db_session, entry_id), row(db_session, entry_id).account_id) == ({foreign}, other)
    assert row(db_session, entry_id).tags == ["旅行", "報帳"]


def test_put_entry_with_a_wrong_rule_it_did_send_keeps_the_plain_message(client, db_session, world):
    card, _, _ = world.ids
    _, _, foreign = world.rules
    entry_id = purchase(client, world)

    refused = client.put(f"/entries/{entry_id}", json=entry_body(card, reward_rule_ids=[foreign]))

    assert errors(refused) == [("reward_rule_ids", f"rule {foreign} does not belong to account {card}")]


def test_put_entry_keeps_a_link_whose_rule_was_disabled_since(client, db_session, world):
    """A current link passes a disabled or expired rule when it is sent back; kept, it passes the same way."""
    card, _, _ = world.ids
    rule, _, _ = world.rules
    entry_id = purchase(client, world)
    db_session.execute(text("UPDATE reward_rule SET is_enabled = false WHERE id = :id"), {"id": rule})
    db_session.commit()

    ok(client.put(f"/entries/{entry_id}", json=entry_body(card, entry_date=NEXT.isoformat())))

    assert links(db_session, entry_id) == {rule}
    assert row(db_session, entry_id).entry_date == NEXT


def test_put_entry_keeps_what_the_locked_row_has(client, db_session, world, monkeypatch, elsewhere):
    """Another request changes the links and tags after this update's unlocked reads and before its lock: the
    update keeps what that request wrote, not what was there when it started."""
    card, _, _ = world.ids
    rule, second, _ = world.rules
    entry_id = purchase(client, world)
    before_lock(monkeypatch, entry_write_service, "locked_entry", lambda: elsewhere(
        ("UPDATE entry_reward_rule SET rule_id = :new WHERE entry_id = :id", {"new": second, "id": entry_id}),
        ("UPDATE ledger_entry SET tags = ARRAY['改過'] WHERE id = :id", {"id": entry_id}),
    ))

    ok(client.put(f"/entries/{entry_id}", json=entry_body(card, name="測試午餐")))

    assert links(db_session, entry_id) == {second}
    assert (row(db_session, entry_id).tags, row(db_session, entry_id).name) == (["改過"], "測試午餐")


@pytest.mark.parametrize("how", sorted(LAPSED))
def test_put_entry_whose_lapsed_link_was_removed_before_the_lock_keeps_nothing(client, db_session, world, monkeypatch,
                                                                              elsewhere, committed, how):
    """The kept links and the exemption they pass under are one read of the locked row: a lapsed link another
    request removed meanwhile is simply not kept, and nothing is refused."""
    card, _, _ = world.ids
    rule, _, _ = world.rules
    entry_id = purchase(client, world)
    lapse(db_session, how, rule)
    before_lock(monkeypatch, entry_write_service, "locked_entry",
                unlink_elsewhere(elsewhere, committed, entry_id, []))

    ok(client.put(f"/entries/{entry_id}", json=entry_body(card, amount="1500")))

    assert links(db_session, entry_id) == set()
    assert str(row(db_session, entry_id).amount) == "-1500.0000"


# --- PUT /transfers/{group_id} ---------------------------------------------------------------------------------


def transfer(client, db, w) -> tuple[str, int, int]:
    """A transfer card 甲 → wallet linked to 規則甲; the in leg carries its own tag (an older row, edited apart)."""
    card, _, wallet = w.ids
    rule, _, _ = w.rules
    out = created(client.post("/transfers", json=transfer_body(
        card, wallet, name="測試儲值", reward_rule_ids=[rule], tags=["儲值"])))
    db.execute(text("UPDATE ledger_entry SET tags = ARRAY['入帳'] WHERE id = :id"), {"id": out["in_entry_id"]})
    db.commit()
    return out["transfer_group_id"], out["out_entry_id"], out["in_entry_id"]


def test_put_transfer_keeps_rules_and_each_legs_tags(client, db_session, world):
    card, _, wallet = world.ids
    rule, _, _ = world.rules
    group, out_id, in_id = transfer(client, db_session, world)

    ok(client.put(f"/transfers/{group}", json=transfer_body(card, wallet, out_amount="950", name="測試加值")))

    assert (links(db_session, out_id), links(db_session, in_id)) == ({rule}, set())
    out_leg, in_leg = row(db_session, out_id), row(db_session, in_id)
    assert (out_leg.tags, in_leg.tags) == (["儲值"], ["入帳"])
    assert (out_leg.name, str(out_leg.amount), str(in_leg.amount)) == ("測試加值", "-950.0000", "950.0000")


def test_put_transfer_sent_tags_go_to_both_legs_and_empty_lists_clear(client, db_session, world):
    card, _, wallet = world.ids
    rule, _, _ = world.rules
    group, out_id, in_id = transfer(client, db_session, world)

    ok(client.put(f"/transfers/{group}", json=transfer_body(card, wallet, tags=["共用"])))
    assert (row(db_session, out_id).tags, row(db_session, in_id).tags) == (["共用"], ["共用"])
    assert links(db_session, out_id) == {rule}

    ok(client.put(f"/transfers/{group}", json=transfer_body(card, wallet, reward_rule_ids=[], tags=[])))
    assert (row(db_session, out_id).tags, row(db_session, in_id).tags) == ([], [])
    assert links(db_session, out_id) == set()


def test_put_transfer_whose_kept_rule_is_of_another_account_is_refused_and_writes_nothing(client, db_session, world):
    _, other, wallet = world.ids
    rule, _, _ = world.rules
    group, out_id, _ = transfer(client, db_session, world)
    before = state(db_session)

    refused = client.put(f"/transfers/{group}", json=transfer_body(other, wallet, name="測試加值"))

    assert errors(refused) == [("reward_rule_ids", f"rule {rule} does not belong to account {other}; reward_rule_ids "
                                f"was not sent, so the stored rule links would be kept: {SEND_IT}")]
    assert state(db_session) == before

    ok(client.put(f"/transfers/{group}", json=transfer_body(other, wallet, reward_rule_ids=[])))
    assert (links(db_session, out_id), row(db_session, out_id).account_id) == (set(), other)
    assert row(db_session, out_id).tags == ["儲值"]


def test_put_transfer_keeps_what_the_locked_legs_have(client, db_session, world, monkeypatch, elsewhere):
    card, _, wallet = world.ids
    _, second, _ = world.rules
    group, out_id, in_id = transfer(client, db_session, world)
    before_lock(monkeypatch, transfer_service, "_locked_legs", lambda: elsewhere(
        ("UPDATE entry_reward_rule SET rule_id = :new WHERE entry_id = :id", {"new": second, "id": out_id}),
        ("UPDATE ledger_entry SET tags = ARRAY['改過'] WHERE id = :id", {"id": out_id}),
    ))

    ok(client.put(f"/transfers/{group}", json=transfer_body(card, wallet, name="測試加值")))

    assert links(db_session, out_id) == {second}
    assert (row(db_session, out_id).tags, row(db_session, in_id).tags) == (["改過"], ["入帳"])


@pytest.mark.parametrize("how", sorted(LAPSED))
def test_put_transfer_whose_lapsed_link_was_removed_before_the_lock_keeps_nothing(client, db_session, world,
                                                                                 monkeypatch, elsewhere, committed,
                                                                                 how):
    card, _, wallet = world.ids
    rule, _, _ = world.rules
    group, out_id, _ = transfer(client, db_session, world)
    lapse(db_session, how, rule)
    before_lock(monkeypatch, transfer_service, "_locked_legs", unlink_elsewhere(elsewhere, committed, out_id, []))

    ok(client.put(f"/transfers/{group}", json=transfer_body(card, wallet, out_amount="950")))

    assert links(db_session, out_id) == set()
    assert str(row(db_session, out_id).amount) == "-950.0000"


# --- PUT /splits/{group_id} and PUT /entries/{id}/split ----------------------------------------------------------


def split(client, w) -> tuple[int, int, int]:
    """Two members on card 甲: the first linked to 規則甲 and tagged, the second with no link and its own tag."""
    card, _, _ = w.ids
    rule, _, _ = w.rules
    out = created(client.post("/splits", json=split_body(
        member(card, "700", name="測試住宿", reward_rule_ids=[rule], tags=["旅行"]),
        member(card, "300", name="測試早餐", reward_rule_ids=[], tags=["餐飲"]),
        name="測試旅程", tags=["群組"])))
    first, second = out["member_ids"]
    return out["group_id"], first, second


def test_put_split_existing_members_keep_rules_and_tags_and_a_new_member_is_as_before(client, db_session, seed, world):
    card, _, _ = world.ids
    rule, _, _ = world.rules
    group, first, second = split(client, world)
    basic = seed.rule(world.card, "基本回饋", is_basic=True)
    db_session.commit()

    answer = ok(client.put(f"/splits/{group}", json=split_body(
        member(card, "800", id=first, name="測試住宿"),  # a rewrite: the amount changed
        member(card, "300", id=second, name="測試點心"),  # metadata only
        member(card, "150", name="測試車資"),  # new
        name="測試旅程", tags=["新群組"])))

    kept_first, kept_second, new = answer["member_ids"]
    assert (kept_first, kept_second) == (first, second)
    assert (links(db_session, first), row(db_session, first).tags) == ({rule}, ["旅行"])
    assert str(row(db_session, first).amount) == "-800.0000"
    # no link stays no link (not the card's basic rule), and the group's tags do not replace the member's own
    assert (links(db_session, second), row(db_session, second).tags) == (set(), ["餐飲"])
    assert row(db_session, second).name == "測試點心"
    assert (links(db_session, new), row(db_session, new).tags) == ({basic.id}, ["新群組"])


def test_put_split_member_that_sends_nothing_new_is_left_alone(client, db_session, world):
    """Kept values compare equal to the stored row, so a member that changes nothing is not rewritten."""
    card, _, _ = world.ids
    group, first, second = split(client, world)
    before = state(db_session)

    ok(client.put(f"/splits/{group}", json=split_body(
        member(card, "700", id=first, name="測試住宿"), member(card, "300", id=second, name="測試早餐"),
        name="測試旅程")))

    assert state(db_session) == before


def test_put_split_empty_lists_clear_an_existing_member(client, db_session, world):
    card, _, _ = world.ids
    group, first, second = split(client, world)

    ok(client.put(f"/splits/{group}", json=split_body(
        member(card, "700", id=first, name="測試住宿", reward_rule_ids=[], tags=[]),
        member(card, "300", id=second, name="測試早餐"),
        name="測試旅程", tags=["群組"])))

    assert (links(db_session, first), row(db_session, first).tags) == (set(), [])
    assert row(db_session, second).tags == ["餐飲"]


def test_put_split_whose_kept_rule_is_of_another_account_is_refused_and_writes_nothing(client, db_session, world):
    card, other, _ = world.ids
    rule, _, foreign = world.rules
    group, first, second = split(client, world)
    before = state(db_session)

    refused = client.put(f"/splits/{group}", json=split_body(
        member(card, "300", id=second, name="測試點心"),
        member(other, "700", id=first, name="測試住宿"),
        name="測試旅程"))

    assert errors(refused) == [("members.1.reward_rule_ids", f"rule {rule} does not belong to account {other}; "
                                f"reward_rule_ids was not sent, so the stored rule links would be kept: {SEND_IT}")]
    assert state(db_session) == before

    ok(client.put(f"/splits/{group}", json=split_body(
        member(card, "300", id=second, name="測試早餐"),
        member(other, "700", id=first, name="測試住宿", reward_rule_ids=[foreign]),
        name="測試旅程")))
    assert (links(db_session, first), row(db_session, first).tags) == ({foreign}, ["旅行"])


def test_put_split_retries_when_a_kept_link_moved_before_the_locks(client, db_session, world, monkeypatch, elsewhere):
    """The kept links are read before the locks; inside them they must still be the row's, or nothing is written."""
    card, _, _ = world.ids
    _, second_rule, _ = world.rules
    group, first, second = split(client, world)
    before_lock(monkeypatch, split_service, "lock_group", lambda: elsewhere(
        ("UPDATE entry_reward_rule SET rule_id = :new WHERE entry_id = :id", {"new": second_rule, "id": first}),
    ))

    refused = client.put(f"/splits/{group}", json=split_body(
        member(card, "800", id=first, name="測試住宿"), member(card, "300", id=second, name="測試早餐"),
        name="測試旅程"))

    assert refused.status_code == 409, refused.text
    assert refused.json()["message"].startswith("retry: ")
    assert links(db_session, first) == {second_rule}
    assert str(row(db_session, first).amount) == "-700.0000"


def test_put_split_retries_when_a_kept_link_moved_between_its_two_unlocked_reads(client, db_session, world,
                                                                                 monkeypatch, elsewhere):
    """The kept links and the signature the write is decided on are two reads. A link written between them leaves
    the signature steady inside the locks, and the kept (older) links would be written back over it."""
    card, _, _ = world.ids
    _, second_rule, _ = world.rules
    group, first, second = split(client, world)
    before_lock(monkeypatch, split_service, "_classify_full", lambda: elsewhere(
        ("UPDATE entry_reward_rule SET rule_id = :new WHERE entry_id = :id", {"new": second_rule, "id": first}),
    ))

    refused = client.put(f"/splits/{group}", json=split_body(
        member(card, "700", id=first, name="測試住宿"), member(card, "300", id=second, name="測試早餐"),
        name="測試旅程"))

    assert refused.status_code == 409, refused.text
    assert refused.json()["message"] == f"retry: member {first} changed concurrently"
    assert links(db_session, first) == {second_rule}


@pytest.mark.parametrize("phase", ["_classify_full", "_prepare", "lock_group"])
@pytest.mark.parametrize("how", sorted(LAPSED))
def test_put_split_retries_when_a_lapsed_kept_link_was_removed_meanwhile(client, db_session, world, monkeypatch,
                                                                         elsewhere, committed, how, phase):
    """規則甲 is disabled or expired, so only an entry that links it may name it. The member keeps that link (read
    with the plan) and another request removes it before `phase`. The check of the rewrite must judge "already
    attached" on the read the kept link came from, not on a later one: a later read no longer has the link, and
    would refuse the kept rule with a 422 that asks the caller to change a body that is fine. The answer is 409
    `retry` from inside the locks, and nothing is written."""
    card, _, _ = world.ids
    rule, _, _ = world.rules
    group, first, second = split(client, world)
    lapse(db_session, how, rule)
    seen: list = []
    before_lock(monkeypatch, split_service, phase, unlink_elsewhere(elsewhere, committed, first, seen))

    answer = client.put(f"/splits/{group}", json=split_body(
        member(card, "800", id=first, name="測試住宿"), member(card, "300", id=second, name="測試早餐"),
        name="測試旅程"))

    retried(answer, first)
    assert committed() == seen[0]


@pytest.mark.parametrize("how", sorted(LAPSED))
def test_put_split_keeps_a_lapsed_link_that_nobody_touched(client, db_session, world, how):
    card, _, _ = world.ids
    rule, _, _ = world.rules
    group, first, second = split(client, world)
    lapse(db_session, how, rule)

    ok(client.put(f"/splits/{group}", json=split_body(
        member(card, "800", id=first, name="測試住宿"), member(card, "300", id=second, name="測試早餐"),
        name="測試旅程")))

    assert links(db_session, first) == {rule}
    assert str(row(db_session, first).amount) == "-800.0000"


def test_convert_keeps_the_entrys_rules_and_tags_and_a_new_member_takes_the_groups(client, db_session, world):
    card, _, _ = world.ids
    rule, _, _ = world.rules
    entry_id = purchase(client, world)

    answer = ok(client.put(f"/entries/{entry_id}/split", json=split_body(
        member(card, "900", id=entry_id, name="測試晚餐"), member(card, "300", name="測試飲料", reward_rule_ids=[]),
        name="測試聚餐", tags=["群組"])))

    anchor, new = answer["member_ids"]
    assert anchor == entry_id
    assert (links(db_session, anchor), row(db_session, anchor).tags) == ({rule}, ["旅行", "報帳"])
    assert (links(db_session, new), row(db_session, new).tags) == (set(), ["群組"])


def test_convert_clears_with_empty_lists(client, db_session, world):
    card, _, _ = world.ids
    entry_id = purchase(client, world)

    ok(client.put(f"/entries/{entry_id}/split", json=split_body(
        member(card, "900", id=entry_id, name="測試晚餐", reward_rule_ids=[], tags=[]),
        member(card, "300", name="測試飲料", reward_rule_ids=[]),
        name="測試聚餐")))

    assert (links(db_session, entry_id), row(db_session, entry_id).tags) == (set(), [])


def test_convert_whose_kept_rule_is_of_another_account_is_refused_and_writes_nothing(client, db_session, world):
    card, other, _ = world.ids
    rule, _, _ = world.rules
    entry_id = purchase(client, world)
    before = state(db_session)

    refused = client.put(f"/entries/{entry_id}/split", json=split_body(
        member(other, "900", id=entry_id, name="測試晚餐"), member(card, "300", name="測試飲料", reward_rule_ids=[]),
        name="測試聚餐"))

    assert errors(refused) == [("members.0.reward_rule_ids", f"rule {rule} does not belong to account {other}; "
                                f"reward_rule_ids was not sent, so the stored rule links would be kept: {SEND_IT}")]
    assert state(db_session) == before


def test_convert_retries_when_a_kept_tag_moved_before_the_lock(client, db_session, world, monkeypatch, elsewhere):
    card, _, _ = world.ids
    entry_id = purchase(client, world)
    before_lock(monkeypatch, split_service, "locked_entry", lambda: elsewhere(
        ("UPDATE ledger_entry SET tags = ARRAY['改過'] WHERE id = :id", {"id": entry_id}),
    ))

    refused = client.put(f"/entries/{entry_id}/split", json=split_body(
        member(card, "900", id=entry_id, name="測試晚餐"), member(card, "300", name="測試飲料", reward_rule_ids=[]),
        name="測試聚餐"))

    assert refused.status_code == 409, refused.text
    assert refused.json()["message"].startswith("retry: ")
    stored = row(db_session, entry_id)
    assert (stored.tags, stored.group_id, str(stored.amount)) == (["改過"], None, "-1200.0000")


@pytest.mark.parametrize("phase", ["_prepare", "locked_entry"])
@pytest.mark.parametrize("how", sorted(LAPSED))
def test_convert_retries_when_a_lapsed_kept_link_was_removed_meanwhile(client, db_session, world, monkeypatch,
                                                                       elsewhere, committed, how, phase):
    """As for the split update: the converted entry keeps a link whose rule lapsed, another request removes the
    link before `phase`, and the answer is 409 `retry`, not a 422 about the rule. No group is created."""
    card, _, _ = world.ids
    rule, _, _ = world.rules
    entry_id = purchase(client, world)
    lapse(db_session, how, rule)
    seen: list = []
    before_lock(monkeypatch, split_service, phase, unlink_elsewhere(elsewhere, committed, entry_id, seen))

    answer = client.put(f"/entries/{entry_id}/split", json=split_body(
        member(card, "900", id=entry_id, name="測試晚餐"), member(card, "300", name="測試飲料", reward_rule_ids=[]),
        name="測試聚餐"))

    retried(answer, entry_id)
    assert committed() == seen[0]
    assert row(db_session, entry_id).group_id is None


@pytest.mark.parametrize("how", sorted(LAPSED))
def test_convert_keeps_a_lapsed_link_that_nobody_touched(client, db_session, world, how):
    card, _, _ = world.ids
    rule, _, _ = world.rules
    entry_id = purchase(client, world)
    lapse(db_session, how, rule)

    ok(client.put(f"/entries/{entry_id}/split", json=split_body(
        member(card, "900", id=entry_id, name="測試晚餐"), member(card, "300", name="測試飲料", reward_rule_ids=[]),
        name="測試聚餐")))

    assert links(db_session, entry_id) == {rule}


# --- callers inside the service keep their meaning ---------------------------------------------------------------


def test_a_payload_built_in_code_still_means_its_defaults(db_session, world, client):
    """`keep` is the HTTP route's: `update_entry` / `update_transfer` / `update_split` called without it write the
    payload as it is, so a field its constructor was not given is `[]`."""
    from app.schemas.writes import EntryUpdateIn, SplitIn, TransferIn

    card, _, wallet = world.ids
    entry_id = purchase(client, world)
    group, out_id, in_id = transfer(client, db_session, world)
    split_group, first, second = split(client, world)

    entry_write_service.update_entry(db_session, entry_id, EntryUpdateIn(**entry_body(card)))
    transfer_service.update_transfer(db_session, uuid.UUID(group), TransferIn(**transfer_body(card, wallet)))
    split_service.update_split(db_session, split_group, SplitIn(**split_body(
        member(card, "700", id=first, name="測試住宿"), member(card, "300", id=second, name="測試早餐"),
        name="測試旅程", tags=["群組"])))
    db_session.commit()

    assert (links(db_session, entry_id), row(db_session, entry_id).tags) == (set(), [])
    assert (links(db_session, out_id), row(db_session, out_id).tags, row(db_session, in_id).tags) == (set(), [], [])
    assert (links(db_session, first), row(db_session, first).tags) == (set(), ["群組"])
    assert row(db_session, second).tags == ["群組"]
