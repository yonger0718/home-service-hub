"""#652 part 2: split updates keep omitted dates/project on existing members and omitted group metadata.

Rules verified against stored database rows (invented fixtures only):
1. Existing full members on PUT /splits/{group_id} always keep omitted entry_date, entry_time, posted_date and
   project_id regardless of group-level values; sending a new entry_date without posted_date keeps posted_date;
   sent values (including null where allowed) replace/clear, and explicit entry_date: null is refused (422).
2. Group-level entry_date, entry_time, posted_date and project_id default only new members (no id), including
   posted_date defaulting to a new member's own entry_date.
3. Group name, merchant and description on PUT /splits/{group_id}: omitted = keep stored, null = clear, value =
   replace (distinguished via model_fields_set at the HTTP boundary).
4. PUT /entries/{id}/split: anchor follows rule 1, new members follow rule 2, new group metadata comes from body.
5. Keep members, fee/discount children (children_unconfirmed), and direct Python callers (keep_omitted=False) are
   unaffected.
"""

from datetime import date, time
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from app.models import EntryGroup, EntryRewardRule, LedgerEntry
from app.schemas.writes import SplitIn
from app.services import split_service
from tests.split_confirmation import all_rows, confirmed_split_put

DAY_M1 = date(2026, 8, 5)
DAY_M2 = date(2026, 8, 9)
DAY_GROUP = date(2026, 8, 21)
DAY_NEW = date(2026, 8, 25)
POSTED_M1 = date(2026, 8, 12)
POSTED_M2 = date(2026, 8, 14)
POSTED_GROUP = date(2026, 8, 28)
TIME_M1 = time(9, 10)
TIME_M2 = time(14, 20)
TIME_GROUP = time(21, 5)


class World:
    """Synthetic accounts, categories, projects and rule."""

    def __init__(self, seed, db):
        card = seed.account("Test card alpha", is_credit=True, closing_day=15)
        wallet = seed.account("Test wallet beta", opening="10000")
        cat_a = seed.category("Test dining", kind="expense")
        cat_b = seed.category("Test transit", kind="expense")
        proj_a = seed.project("Test project alpha")
        proj_b = seed.project("Test project beta")
        proj_c = seed.project("Test project gamma")
        rule = seed.rule(card, "Test rule alpha")
        db.commit()

        self.card_id = card.id
        self.wallet_id = wallet.id
        self.cat_a_id = cat_a.id
        self.cat_b_id = cat_b.id
        self.proj_a_id = proj_a.id
        self.proj_b_id = proj_b.id
        self.proj_c_id = proj_c.id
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


def row(db, entry_id: int) -> LedgerEntry:
    db.expire_all()
    return db.get(LedgerEntry, entry_id)


def group_row(db, group_id: int) -> EntryGroup:
    db.expire_all()
    return db.get(EntryGroup, group_id)


def links(db, entry_id: int) -> set[int]:
    db.expire_all()
    return set(db.scalars(select(EntryRewardRule.rule_id).where(EntryRewardRule.entry_id == entry_id)))


def children_by_kind(db, parent_id: int) -> dict[str, LedgerEntry]:
    db.expire_all()
    return {c.kind: c for c in db.scalars(select(LedgerEntry).where(LedgerEntry.parent_entry_id == parent_id))}


def _distinct_split(client, w: World) -> tuple[int, int, int]:
    """Two-member split where each member has its own distinct entry_date, entry_time, posted_date and project_id,
    different from the group's values."""
    out = created(client.post("/splits", json={
        "name": "Test group title",
        "merchant": "Test group shop",
        "description": "Test group note",
        "entry_date": DAY_GROUP.isoformat(),
        "entry_time": "21:05",
        "posted_date": POSTED_GROUP.isoformat(),
        "project_id": w.proj_c_id,
        "tags": ["group-tag"],
        "members": [
            {
                "account_id": w.card_id,
                "kind": "expense",
                "amount": "220",
                "entry_date": DAY_M1.isoformat(),
                "entry_time": "09:10",
                "posted_date": POSTED_M1.isoformat(),
                "category_id": w.cat_a_id,
                "project_id": w.proj_a_id,
                "name": "Test item one",
                "merchant": "Test shop one",
                "description": "Test note one",
                "tags": ["tag-one"],
                "reward_rule_ids": [w.rule_id],
            },
            {
                "account_id": w.wallet_id,
                "kind": "expense",
                "amount": "330",
                "entry_date": DAY_M2.isoformat(),
                "entry_time": "14:20",
                "posted_date": POSTED_M2.isoformat(),
                "category_id": w.cat_b_id,
                "project_id": w.proj_b_id,
                "name": "Test item two",
                "merchant": "Test shop two",
                "description": "Test note two",
                "tags": ["tag-two"],
            },
        ],
    }))
    first, second = out["member_ids"]
    return out["group_id"], first, second


# --- Rule 1: Owner's case & existing member omitted date/project retention -------------------------------------


def test_owners_case_put_split_keeps_each_members_dates_and_project_when_only_one_amount_changes(
    client, db_session, world
):
    """THE OWNER'S CASE: members have distinct entry_date / entry_time / posted_date / project_id; PUT sends yet
    another group entry_date / entry_time / posted_date / project_id and changes only one member's amount without
    sending those four fields on either member -> every member keeps its own four stored values; only the amount
    changes (and the untouched member is not even rewritten)."""
    group_id, first, second = _distinct_split(client, world)
    second_updated_before = row(db_session, second).updated_at
    yet_another_date = date(2026, 8, 30)
    yet_another_posted = date(2026, 9, 2)

    ok(client.put(f"/splits/{group_id}", json={
        "entry_date": yet_another_date.isoformat(),
        "entry_time": "18:40",
        "posted_date": yet_another_posted.isoformat(),
        "project_id": world.proj_c_id,
        "members": [
            {"id": first, "account_id": world.card_id, "kind": "expense", "amount": "440"},
            {"id": second, "account_id": world.wallet_id, "kind": "expense", "amount": "330"},
        ],
    }))

    m1, m2 = row(db_session, first), row(db_session, second)
    assert m1.amount == Decimal("-440")
    assert (m1.entry_date, m1.entry_time, m1.posted_date, m1.project_id) == (DAY_M1, TIME_M1, POSTED_M1, world.proj_a_id)
    assert (m1.name, m1.merchant, m1.description, m1.category_id, m1.tags) == (
        "Test item one", "Test shop one", "Test note one", world.cat_a_id, ["tag-one"],
    )
    assert links(db_session, first) == {world.rule_id}

    assert m2.amount == Decimal("-330")
    assert (m2.entry_date, m2.entry_time, m2.posted_date, m2.project_id) == (DAY_M2, TIME_M2, POSTED_M2, world.proj_b_id)
    assert (m2.name, m2.merchant, m2.description, m2.category_id, m2.tags) == (
        "Test item two", "Test shop two", "Test note two", world.cat_b_id, ["tag-two"],
    )
    assert m2.updated_at == second_updated_before

    # Omitted group name / merchant / description were also kept.
    g = group_row(db_session, group_id)
    assert (g.name, g.merchant, g.description) == ("Test group title", "Test group shop", "Test group note")


def test_put_split_existing_member_sending_new_entry_date_only_keeps_posted_date_time_and_project(
    client, db_session, world
):
    group_id, first, second = _distinct_split(client, world)
    moved_date = date(2026, 8, 18)

    ok(client.put(f"/splits/{group_id}", json={
        "entry_date": DAY_GROUP.isoformat(),
        "entry_time": "21:05",
        "posted_date": POSTED_GROUP.isoformat(),
        "project_id": world.proj_c_id,
        "members": [
            {"id": first, "account_id": world.card_id, "kind": "expense", "entry_date": moved_date.isoformat()},
            {"id": second, "account_id": world.wallet_id, "kind": "expense"},
        ],
    }))

    m1, m2 = row(db_session, first), row(db_session, second)
    assert (m1.entry_date, m1.posted_date, m1.entry_time, m1.project_id, m1.amount) == (
        moved_date, POSTED_M1, TIME_M1, world.proj_a_id, Decimal("-220"),
    )
    assert (m2.entry_date, m2.posted_date, m2.entry_time, m2.project_id, m2.amount) == (
        DAY_M2, POSTED_M2, TIME_M2, world.proj_b_id, Decimal("-330"),
    )


def test_put_split_existing_member_null_clears_time_project_and_posted_date_like_put_entry(
    client, db_session, world
):
    """Explicit null clears entry_time and project_id to None and resets posted_date to the member's effective
    entry_date, matching PUT /entries/{id}."""
    # Reference behaviour on PUT /entries/{id}.
    ref_id = created(client.post("/entries", json={
        "account_id": world.card_id,
        "kind": "expense",
        "amount": "110",
        "entry_date": DAY_M1.isoformat(),
        "entry_time": "09:10",
        "posted_date": POSTED_M1.isoformat(),
        "project_id": world.proj_a_id,
    }))["id"]
    ok(client.put(f"/entries/{ref_id}", json={
        "account_id": world.card_id,
        "kind": "expense",
        "entry_date": DAY_M1.isoformat(),
        "entry_time": None,
        "posted_date": None,
        "project_id": None,
    }))
    ref = row(db_session, ref_id)
    assert (ref.entry_date, ref.entry_time, ref.posted_date, ref.project_id) == (DAY_M1, None, DAY_M1, None)

    # Same on an existing split member (with different group values in the body).
    group_id, first, second = _distinct_split(client, world)
    ok(client.put(f"/splits/{group_id}", json={
        "entry_date": DAY_GROUP.isoformat(),
        "entry_time": "21:05",
        "posted_date": POSTED_GROUP.isoformat(),
        "project_id": world.proj_c_id,
        "members": [
            {
                "id": first,
                "account_id": world.card_id,
                "kind": "expense",
                "entry_time": None,
                "posted_date": None,
                "project_id": None,
            },
            {"id": second, "account_id": world.wallet_id, "kind": "expense"},
        ],
    }))

    m1, m2 = row(db_session, first), row(db_session, second)
    assert (m1.entry_date, m1.entry_time, m1.posted_date, m1.project_id) == (
        ref.entry_date, ref.entry_time, ref.posted_date, ref.project_id,
    )
    assert m1.amount == Decimal("-220")
    assert (m2.entry_date, m2.entry_time, m2.posted_date, m2.project_id) == (DAY_M2, TIME_M2, POSTED_M2, world.proj_b_id)


def test_put_split_existing_member_explicit_null_entry_date_is_422_and_writes_nothing(client, db_session, world):
    group_id, first, second = _distinct_split(client, world)
    before = all_rows(client)

    refused = client.put(f"/splits/{group_id}", json={
        "entry_date": DAY_GROUP.isoformat(),
        "members": [
            {"id": first, "account_id": world.card_id, "kind": "expense", "entry_date": None},
            {"id": second, "account_id": world.wallet_id, "kind": "expense"},
        ],
    })

    assert refused.status_code == 422, refused.text
    assert [err["loc"] for err in refused.json()["detail"]] == [["members.0.entry_date"]]
    assert all_rows(client) == before


# --- Rule 2: New members still inherit group defaults ----------------------------------------------------------


def test_put_split_new_members_still_inherit_group_defaults_and_own_date_posting(client, db_session, world):
    group_id, first, second = _distinct_split(client, world)

    out = ok(client.put(f"/splits/{group_id}", json={
        "entry_date": DAY_GROUP.isoformat(),
        "entry_time": "21:05",
        "posted_date": POSTED_GROUP.isoformat(),
        "project_id": world.proj_c_id,
        "tags": ["new-group-tag"],
        "members": [
            {"id": first, "account_id": world.card_id, "kind": "expense"},
            {"id": second, "account_id": world.wallet_id, "kind": "expense"},
            {"account_id": world.wallet_id, "kind": "expense", "amount": "110", "name": "New inherited"},
            {
                "account_id": world.wallet_id,
                "kind": "expense",
                "amount": "150",
                "entry_date": DAY_NEW.isoformat(),
                "name": "New own date",
            },
        ],
    }))

    _, _, new_inherited_id, new_own_date_id = out["member_ids"]
    m1, m2 = row(db_session, first), row(db_session, second)
    new_inh, new_own = row(db_session, new_inherited_id), row(db_session, new_own_date_id)

    # Existing members kept their own values.
    assert (m1.entry_date, m1.entry_time, m1.posted_date, m1.project_id, m1.tags) == (
        DAY_M1, TIME_M1, POSTED_M1, world.proj_a_id, ["tag-one"],
    )
    assert (m2.entry_date, m2.entry_time, m2.posted_date, m2.project_id, m2.tags) == (
        DAY_M2, TIME_M2, POSTED_M2, world.proj_b_id, ["tag-two"],
    )
    # New member without dates/project/tags inherited all of them from the group.
    assert (new_inh.entry_date, new_inh.entry_time, new_inh.posted_date, new_inh.project_id, new_inh.tags) == (
        DAY_GROUP, TIME_GROUP, POSTED_GROUP, world.proj_c_id, ["new-group-tag"],
    )
    # New member with its own entry_date defaulted posted_date to its own entry_date (not group posted_date).
    assert (new_own.entry_date, new_own.entry_time, new_own.posted_date, new_own.project_id, new_own.tags) == (
        DAY_NEW, TIME_GROUP, DAY_NEW, world.proj_c_id, ["new-group-tag"],
    )


# --- Rule 3: Group name / merchant / description keep omitted, clear on null, replace on value -----------------


def test_put_split_group_metadata_omitted_kept_null_cleared_value_replaced(client, db_session, world):
    group_id, first, second = _distinct_split(client, world)
    members_body = [
        {"id": first, "account_id": world.card_id, "kind": "expense"},
        {"id": second, "account_id": world.wallet_id, "kind": "expense"},
    ]

    # 1. Omit all three -> all three stay.
    ok(client.put(f"/splits/{group_id}", json={"entry_date": DAY_GROUP.isoformat(), "members": members_body}))
    g = group_row(db_session, group_id)
    assert (g.name, g.merchant, g.description) == ("Test group title", "Test group shop", "Test group note")

    # 2. Replace name, clear merchant with null, omit description -> each follows its rule.
    ok(client.put(f"/splits/{group_id}", json={
        "entry_date": DAY_GROUP.isoformat(),
        "name": "Replaced group title",
        "merchant": None,
        "members": members_body,
    }))
    g = group_row(db_session, group_id)
    assert (g.name, g.merchant, g.description) == ("Replaced group title", None, "Test group note")

    # 3. Clear name and description with null, replace merchant.
    ok(client.put(f"/splits/{group_id}", json={
        "entry_date": DAY_GROUP.isoformat(),
        "name": None,
        "merchant": "Replaced group shop",
        "description": None,
        "members": members_body,
    }))
    g = group_row(db_session, group_id)
    assert (g.name, g.merchant, g.description) == (None, "Replaced group shop", None)


def test_put_split_dissolve_keeps_omitted_group_fields_and_clears_explicit_null(client, db_session, world):
    out = created(client.post("/splits", json={
        "name": "Stored group title",
        "merchant": "Stored group shop",
        "description": "Stored group note",
        "entry_date": DAY_GROUP.isoformat(),
        "members": [
            {"account_id": world.card_id, "kind": "expense", "amount": "110"},
            {"account_id": world.wallet_id, "kind": "expense", "amount": "220"},
        ],
    }))
    group_id = out["group_id"]
    first, _ = out["member_ids"]

    # Dissolve omitting description (kept -> copies "Stored group note"), sending merchant=None (cleared -> stays None),
    # and replacing name.
    res = confirmed_split_put(client, f"/splits/{group_id}", {
        "entry_date": DAY_GROUP.isoformat(),
        "name": "Dissolve title",
        "merchant": None,
        "members": [{"id": first, "keep": True}],
    })
    assert res.status_code == 200, res.text
    assert res.json()["group_id"] is None

    survivor = row(db_session, first)
    assert (survivor.name, survivor.merchant, survivor.description, survivor.group_id) == (
        "Dissolve title", None, "Stored group note", None,
    )
    assert group_row(db_session, group_id) is None


def test_dissolve_with_explicit_null_description_leaves_survivor_description_blank(client, db_session, world):
    out = created(client.post("/splits", json={
        "name": "Stored group title",
        "merchant": "Stored group shop",
        "description": "Stored group note",
        "entry_date": DAY_GROUP.isoformat(),
        "members": [
            {"account_id": world.card_id, "kind": "expense", "amount": "110"},
            {"account_id": world.wallet_id, "kind": "expense", "amount": "220"},
        ],
    }))
    group_id = out["group_id"]
    first, _ = out["member_ids"]

    # Explicit null clears description; omitted name and merchant keep the stored group values.
    res = confirmed_split_put(client, f"/splits/{group_id}", {
        "entry_date": DAY_GROUP.isoformat(),
        "description": None,
        "members": [{"id": first, "keep": True}],
    })
    assert res.status_code == 200, res.text
    assert res.json()["group_id"] is None

    survivor = row(db_session, first)
    assert (survivor.name, survivor.merchant, survivor.description, survivor.group_id) == (
        "Stored group title", "Stored group shop", None, None,
    )
    assert group_row(db_session, group_id) is None


# --- Rule 4: PUT /entries/{id}/split anchor follows rule 1, new member rule 2, new group from body -------------


def test_convert_to_split_anchor_keeps_dates_and_project_while_new_member_inherits_group(client, db_session, world):
    anchor_id = created(client.post("/entries", json={
        "account_id": world.card_id,
        "kind": "expense",
        "amount": "550",
        "entry_date": DAY_M1.isoformat(),
        "entry_time": "09:10",
        "posted_date": POSTED_M1.isoformat(),
        "category_id": world.cat_a_id,
        "project_id": world.proj_a_id,
        "name": "Anchor item",
        "merchant": "Anchor shop",
        "description": "Anchor note",
        "tags": ["anchor-tag"],
        "reward_rule_ids": [world.rule_id],
    }))["id"]

    # Explicit entry_date: null on the anchor is refused (422) and writes nothing.
    before = all_rows(client)
    bad = client.put(f"/entries/{anchor_id}/split", json={
        "entry_date": DAY_GROUP.isoformat(),
        "members": [
            {"id": anchor_id, "account_id": world.card_id, "kind": "expense", "entry_date": None},
            {"account_id": world.wallet_id, "kind": "expense", "amount": "150"},
        ],
    })
    assert bad.status_code == 422, bad.text
    assert [err["loc"] for err in bad.json()["detail"]] == [["members.0.entry_date"]]
    assert all_rows(client) == before

    converted = ok(client.put(f"/entries/{anchor_id}/split", json={
        "name": "New split title",
        "description": "New split note",
        "entry_date": DAY_GROUP.isoformat(),
        "entry_time": "21:05",
        "posted_date": POSTED_GROUP.isoformat(),
        "project_id": world.proj_c_id,
        "tags": ["split-tag"],
        "members": [
            {"id": anchor_id, "account_id": world.card_id, "kind": "expense", "amount": "400"},
            {"account_id": world.wallet_id, "kind": "expense", "amount": "150", "name": "Second leg"},
        ],
    }))
    group_id = converted["group_id"]
    new_id = converted["member_ids"][1]

    anchor, second = row(db_session, anchor_id), row(db_session, new_id)
    g = group_row(db_session, group_id)
    assert (anchor.group_id, anchor.amount) == (group_id, Decimal("-400"))
    assert (anchor.entry_date, anchor.entry_time, anchor.posted_date, anchor.project_id) == (
        DAY_M1, TIME_M1, POSTED_M1, world.proj_a_id,
    )
    assert (anchor.name, anchor.merchant, anchor.description, anchor.category_id, anchor.tags) == (
        "Anchor item", "Anchor shop", "Anchor note", world.cat_a_id, ["anchor-tag"],
    )
    assert links(db_session, anchor_id) == {world.rule_id}
    assert (second.entry_date, second.entry_time, second.posted_date, second.project_id, second.tags) == (
        DAY_GROUP, TIME_GROUP, POSTED_GROUP, world.proj_c_id, ["split-tag"],
    )
    assert (g.name, g.merchant, g.description) == ("New split title", None, "New split note")


# --- Rule 5: Keep member, fee/discount children, concurrency retry, and Python callers -------------------------


def test_keep_member_and_fee_discount_children_are_unaffected(client, db_session, world):
    out = created(client.post("/splits", json={
        "name": "Test group title",
        "entry_date": DAY_GROUP.isoformat(),
        "members": [
            {
                "account_id": world.card_id,
                "kind": "expense",
                "amount": "220",
                "entry_date": DAY_M1.isoformat(),
                "entry_time": "09:10",
                "posted_date": POSTED_M1.isoformat(),
                "project_id": world.proj_a_id,
                "fee": {"amount": "15", "name": "Test fee"},
                "discount": {"amount": "7", "name": "Test discount"},
            },
            {
                "account_id": world.wallet_id,
                "kind": "expense",
                "amount": "330",
                "entry_date": DAY_M2.isoformat(),
                "entry_time": "14:20",
                "posted_date": POSTED_M2.isoformat(),
                "project_id": world.proj_b_id,
                "name": "Kept member",
                "tags": ["keep-tag"],
            },
        ],
    }))
    group_id = out["group_id"]
    first, second = out["member_ids"]
    children_before = children_by_kind(db_session, first)
    fee_id, discount_id = children_before["fee"].id, children_before["discount"].id
    before = all_rows(client)

    # Omitting fee/discount on the full member still triggers 409 children_unconfirmed and writes nothing.
    refused = client.put(f"/splits/{group_id}", json={
        "entry_date": DAY_NEW.isoformat(),
        "members": [
            {"id": first, "account_id": world.card_id, "kind": "expense", "amount": "250"},
            {"id": second, "keep": True, "name": "Kept renamed"},
        ],
    })
    assert refused.status_code == 409, refused.text
    assert refused.json()["message"].startswith("children_unconfirmed: ")
    assert all_rows(client) == before

    # Sending fee/discount back succeeds; full member keeps its dates/project, children stay on those dates,
    # and the keep member updates only the sent field while keeping its stored dates/project/tags.
    ok(client.put(f"/splits/{group_id}", json={
        "entry_date": DAY_NEW.isoformat(),
        "entry_time": "18:40",
        "posted_date": POSTED_GROUP.isoformat(),
        "project_id": world.proj_c_id,
        "members": [
            {
                "id": first,
                "account_id": world.card_id,
                "kind": "expense",
                "amount": "250",
                "fee": {"amount": "15", "name": "Test fee"},
                "discount": {"amount": "7", "name": "Test discount"},
            },
            {"id": second, "keep": True, "name": "Kept renamed"},
        ],
    }))

    m1, m2 = row(db_session, first), row(db_session, second)
    assert (m1.amount, m1.entry_date, m1.entry_time, m1.posted_date, m1.project_id) == (
        Decimal("-250"), DAY_M1, TIME_M1, POSTED_M1, world.proj_a_id,
    )
    children_after = children_by_kind(db_session, first)
    assert (children_after["fee"].id, children_after["fee"].entry_date, children_after["fee"].posted_date) == (
        fee_id, DAY_M1, POSTED_M1,
    )
    assert (
        children_after["discount"].id, children_after["discount"].entry_date, children_after["discount"].posted_date,
    ) == (discount_id, DAY_M1, POSTED_M1)
    assert (m2.name, m2.amount, m2.entry_date, m2.entry_time, m2.posted_date, m2.project_id, m2.tags) == (
        "Kept renamed", Decimal("-330"), DAY_M2, TIME_M2, POSTED_M2, world.proj_b_id, ["keep-tag"],
    )


def test_put_split_retries_when_kept_date_moves_before_locks(client, db_session, world, monkeypatch, pg_engine):
    group_id, first, second = _distinct_split(client, world)
    moved_elsewhere = date(2026, 8, 19)
    real_lock = split_service.lock_group
    ran = []

    def lock_after_concurrent_edit(db, gid, **kwargs):
        if not ran:
            ran.append(True)
            with sessionmaker(bind=pg_engine, autoflush=False)() as other:
                other.execute(
                    text("UPDATE ledger_entry SET posted_date = :d WHERE id = :id"),
                    {"d": moved_elsewhere, "id": first},
                )
                other.commit()
        return real_lock(db, gid, **kwargs)

    monkeypatch.setattr(split_service, "lock_group", lock_after_concurrent_edit)

    refused = client.put(f"/splits/{group_id}", json={
        "entry_date": DAY_GROUP.isoformat(),
        "members": [
            {"id": first, "account_id": world.card_id, "kind": "expense", "amount": "440"},
            {"id": second, "account_id": world.wallet_id, "kind": "expense"},
        ],
    })

    assert refused.status_code == 409, refused.text
    assert refused.json()["message"].startswith("retry: ")
    m1 = row(db_session, first)
    assert (m1.posted_date, m1.amount) == (moved_elsewhere, Decimal("-220"))


def test_python_caller_with_keep_omitted_false_keeps_group_defaults(client, db_session, world):
    group_id, first, second = _distinct_split(client, world)

    split_service.update_split(
        db_session,
        group_id,
        SplitIn(
            entry_date=DAY_GROUP,
            entry_time=TIME_GROUP,
            posted_date=POSTED_GROUP,
            project_id=world.proj_c_id,
            members=[
                {"id": first, "account_id": world.card_id, "kind": "expense", "amount": "440"},
                {"id": second, "account_id": world.wallet_id, "kind": "expense", "amount": "330"},
            ],
        ),
    )
    db_session.commit()

    m1, m2 = row(db_session, first), row(db_session, second)
    g = group_row(db_session, group_id)
    assert (m1.entry_date, m1.entry_time, m1.posted_date, m1.project_id) == (
        DAY_GROUP, TIME_GROUP, POSTED_GROUP, world.proj_c_id,
    )
    assert (m2.entry_date, m2.entry_time, m2.posted_date, m2.project_id) == (
        DAY_GROUP, TIME_GROUP, POSTED_GROUP, world.proj_c_id,
    )
    assert (g.name, g.merchant, g.description) == (None, None, None)
