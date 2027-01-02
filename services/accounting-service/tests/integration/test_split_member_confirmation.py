"""#652: omitted split members require an owner's confirmation of the current preview. Invented data only."""

import json
from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app import auth
from app.models import Account, EntryGroup, EntryRewardRule, LedgerEntry
from app.services import split_service as ss
from tests.helpers import make_protected_member
from tests.split_confirmation import all_rows

DAY = date(2026, 8, 17)
HEADERS = {scope: {"Authorization": f"Bearer 0000-test-{scope}"} for scope in ("admin", "legacy", "write")}


@pytest.fixture
def scoped(monkeypatch):
    monkeypatch.setenv(auth.TOKENS_ENV, ",".join(f"{scope}:0000-test-{scope}" for scope in HEADERS))
    monkeypatch.setenv(auth.SCOPES_ENV, "admin=read,write,admin; legacy=legacy; write=read,write")


def _case(db, seed, tag=""):
    wallet, card = seed.account(f"Test wallet{tag}"), seed.account(f"Test card{tag}")
    group = seed.group(name="Test group", description="Original description")
    kept = seed.entry(wallet, "-71", group_id=group.id, day=DAY, name="Kept item")
    dropped = seed.entry(wallet, "-43", group_id=group.id, day=DAY, name="Removed item")
    fee = seed.entry(card, "-3", kind="fee", parent_entry_id=dropped.id, day=DAY, name="Test fee")
    discount = seed.entry(wallet, "2", kind="discount", parent_entry_id=dropped.id, day=DAY, name="Test discount")
    db.commit()
    body = {"entry_date": DAY.isoformat(), "name": "Changed group", "members": [
        {"id": kept.id, "keep": True, "name": "Changed survivor"},
    ]}
    return f"/splits/{group.id}", body, (dropped.id, fee.id, discount.id)


def _snapshot(db):
    db.expire_all()
    return {model.__tablename__: [dict(row) for row in db.execute(select(model.__table__).order_by(*model.__table__.primary_key)).mappings()]
            for model in (Account, EntryGroup, LedgerEntry, EntryRewardRule)}


def _preview(response):
    assert response.status_code == 409, response.text
    prefix = "members_unconfirmed: "
    assert response.json()["message"].startswith(prefix)
    return json.loads(response.json()["message"][len(prefix):])


def _put(client, url, body, scope="admin", token=None):
    return client.put(url, json=body, headers=HEADERS[scope],
                      params={} if token is None else {"confirm_token": token})


def _preview_token(client, url, body, scope="admin"):
    before = all_rows(client)
    preview = _preview(_put(client, url, body, scope))
    assert all_rows(client) == before, "the unconfirmed preview PUT must write nothing"
    return preview["confirm_token"]


@pytest.mark.parametrize("scope", ["admin", "legacy", "write"])
def test_omission_lists_the_member_and_children_before_any_preparation_or_lock(client, db_session, seed, scoped, monkeypatch, scope):
    url, body, ids = _case(db_session, seed)
    before = _snapshot(db_session)

    def forbidden(*args, **kwargs):
        pytest.fail("an unconfirmed omission must stop before preparation or locking")

    monkeypatch.setattr(ss, "_prepare", forbidden)
    monkeypatch.setattr(ss, "lock_group", forbidden)
    preview = _preview(_put(client, url, body, scope))

    assert len(preview["confirm_token"]) == 64 and preview["changed"] is False
    [member] = preview["members"]
    assert (member["id"], member["entry_date"], member["account_name"], member["amount"], member["name"]) == (
        ids[0], DAY.isoformat(), "Test wallet", "-43.0000", "Removed item")
    assert member["account_id"] == db_session.get(LedgerEntry, ids[0]).account_id
    assert [(row["id"], row["kind"], row["account_name"], row["amount"], row["name"]) for row in member["children"]] == [
        (ids[1], "fee", "Test card", "-3.0000", "Test fee"),
        (ids[2], "discount", "Test wallet", "2.0000", "Test discount"),
    ]
    assert _snapshot(db_session) == before


@pytest.mark.parametrize("scope", ["admin", "legacy"])
def test_owner_confirmation_deletes_the_member_and_both_children(client, db_session, seed, scoped, scope):
    url, body, ids = _case(db_session, seed)
    token = _preview_token(client, url, body, scope)
    response = _put(client, url, body, scope, token)
    assert response.status_code == 200, response.text
    assert response.json()["group_id"] is None
    db_session.expire_all()
    assert all(db_session.get(LedgerEntry, entry_id) is None for entry_id in ids)
    assert db_session.get(LedgerEntry, body["members"][0]["id"]).name == "Changed survivor"


@pytest.mark.parametrize("token", ["wrong", "", "a" * 64])
def test_wrong_tokens_write_nothing_and_return_the_current_preview(client, db_session, seed, scoped, token):
    url, body, ids = _case(db_session, seed)
    before = _snapshot(db_session)
    preview = _preview(_put(client, url, body, token=token))
    assert [row["id"] for row in preview["members"]] == [ids[0]]
    assert preview["changed"] is True
    assert _snapshot(db_session) == before


@pytest.mark.parametrize("change", ["member", "child", "added_child", "removed_child", "empty_set", "extra_member", "different_set"])
def test_stale_tokens_require_the_current_list(client, db_session, seed, scoped, change):
    url, body, ids = _case(db_session, seed)
    token = _preview_token(client, url, body)
    dropped = db_session.get(LedgerEntry, ids[0])
    if change in ("member", "child"):
        db_session.get(LedgerEntry, ids[0] if change == "member" else ids[1]).name = "Changed since preview"
    elif change in ("added_child", "extra_member"):
        seed.entry(db_session.get(Account, dropped.account_id), "-5", kind="fee" if change == "added_child" else "expense",
                   parent_entry_id=dropped.id if change == "added_child" else None,
                   group_id=None if change == "added_child" else dropped.group_id, day=DAY)
    elif change == "different_set":
        body["members"] = [{"account_id": dropped.account_id, "kind": "expense", "amount": "17"},
                           {"account_id": dropped.account_id, "kind": "expense", "amount": "23"}]
    elif change == "removed_child":
        db_session.delete(db_session.get(LedgerEntry, ids[1]))
    else:
        body["members"].append({"id": dropped.id, "keep": True})
    db_session.commit()
    before = _snapshot(db_session)
    preview = _preview(_put(client, url, body, token=token))
    assert preview["confirm_token"] != token and preview["changed"] is True
    assert bool(preview["members"]) == (change != "empty_set")
    assert _snapshot(db_session) == before


def test_write_scope_cannot_confirm_even_with_the_correct_token(client, db_session, seed, scoped):
    url, body, _ = _case(db_session, seed)
    token = _preview_token(client, url, body, "write")
    before = _snapshot(db_session)
    for confirmed in (token, "wrong", ""):
        response = _put(client, url, body, "write", confirmed)
        assert (response.status_code, response.json()["message"]) == (403, "scope")
        assert _snapshot(db_session) == before


def test_member_locked_precedes_the_preview_even_with_a_token(client, db_session, seed, scoped):
    url, body, ids = _case(db_session, seed)
    dropped = db_session.get(LedgerEntry, ids[0])
    make_protected_member(seed, "settled_original", db_session.get(Account, dropped.account_id), dropped.group_id)
    db_session.commit()
    before = _snapshot(db_session)
    for token in (None, "wrong"):
        response = _put(client, url, body, token=token)
        assert response.status_code == 409 and response.json()["message"].startswith("member_locked")
        assert _snapshot(db_session) == before


def test_changed_child_between_preview_and_lock_cannot_be_deleted(client, pg_engine, db_session, seed, scoped, monkeypatch):
    url, body, ids = _case(db_session, seed)
    token = _preview_token(client, url, body)
    original = ss._prepare

    def change_child(db, members, http_get):
        original(db, members, http_get)
        with sessionmaker(bind=pg_engine)() as other:
            other.get(LedgerEntry, ids[1]).name = "Concurrent fee edit"
            other.commit()

    monkeypatch.setattr(ss, "_prepare", change_child)
    before = _snapshot(db_session)
    preview = _preview(_put(client, url, body, token=token))
    assert preview["members"][0]["children"][0]["name"] == "Concurrent fee edit"
    after = _snapshot(db_session)
    # The only difference is the other transaction's edit, never this request's group/survivor/deletion changes.
    fee_before = next(row for row in before["ledger_entry"] if row["id"] == ids[1])
    fee_after = next(row for row in after["ledger_entry"] if row["id"] == ids[1])
    assert {key for key in fee_before if fee_before[key] != fee_after[key]} <= {"name", "updated_at"}
    fee_before.update(fee_after)
    assert after == before


def test_a_token_cannot_confirm_another_group(client, db_session, seed, scoped):
    first_url, first_body, _ = _case(db_session, seed)
    second_url, second_body, ids = _case(db_session, seed, tag=" 2")
    token = _preview_token(client, first_url, first_body)
    before = _snapshot(db_session)
    preview = _preview(_put(client, second_url, second_body, token=token))
    assert [row["id"] for row in preview["members"]] == [ids[0]]
    assert preview["confirm_token"] != token
    assert _snapshot(db_session) == before
