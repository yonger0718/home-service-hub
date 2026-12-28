"""POST /splits/merge and POST /splits/{group_id}/release: put existing entries into one new split group, and take
a split group apart again, by writing the group link only.

Neither route changes an amount, a date, an account, a category, a rule link, an e-invoice link or a child row, and
neither deletes an entry; the release deletes the group row. Each is the undo of the other: the release answers what
a merge needs to build the group again. Every refusal writes nothing. Fixtures are fictional."""

import json
import uuid
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event, func, select, text, update

from app import auth
from app.models import (
    Einvoice, EinvoiceLink, EntryGroup, EntryRewardRule, LedgerEntry, ReconciliationAction, RewardAccrual,
    StatementCoverage,
)
from app.services import coverage_service
from app.services import entry_grouping
from app.services import entry_write_service as ews
from app.services.errors import ALREADY_GROUPED, RETRY, CodedConflictError, NotFoundError
from app.services.reconciliation_actions import engine
from tests.helpers import race
from tests.integration.statement_fixtures import _active, _card, _cases, _line, _submit, run  # noqa: F401

DAY = date(2026, 9, 5)
WRITE = {"Authorization": "Bearer wr-token"}
READ = {"Authorization": "Bearer rd-token"}
# every table a merge or a release could touch besides ledger_entry and entry_group
SIDE_TABLES = {"entry_reward_rule": "entry_id, rule_id", "reward_accrual": "id", "einvoice_link": "invoice_id",
               "statement_coverage": "id", "schedule_instance": "id"}


@pytest.fixture
def written(pg_engine):
    """`with written() as sent:` lists every statement sent to the database inside the block, on any connection,
    that is not a SELECT (a `SELECT … FOR UPDATE` is a lock, not a write): `sent == []` = no INSERT / UPDATE /
    DELETE was issued at all, which a table snapshot cannot tell from a write that was rolled back."""

    @contextmanager
    def recording():
        sent: list[str] = []

        def record(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().split(None, 1)[0].upper() != "SELECT":
                sent.append(statement)

        event.listen(pg_engine, "before_cursor_execute", record)
        try:
            yield sent
        finally:
            event.remove(pg_engine, "before_cursor_execute", record)

    return recording


@pytest.fixture
def scoped(monkeypatch):
    monkeypatch.setenv(auth.TOKENS_ENV, "wr:wr-token,rd:rd-token")
    monkeypatch.setenv(auth.SCOPES_ENV, "wr=read,write; rd=read")


def entries(db) -> list[dict]:
    """Every ledger row without the two columns a merge or a release may write on any member."""
    db.expire_all()
    return list(db.scalars(text("SELECT to_jsonb(t) - 'group_id' - 'updated_at' FROM ledger_entry t ORDER BY id")))


def sides(db) -> dict[str, list[str]]:
    db.expire_all()
    return {table: list(db.scalars(text(f"SELECT t::text FROM {table} t ORDER BY {order}")))
            for table, order in SIDE_TABLES.items()}


def groups(db) -> list[tuple]:
    db.expire_all()
    return [(g.id, g.kind, g.name, g.merchant, g.description)
            for g in db.scalars(select(EntryGroup).order_by(EntryGroup.id))]


def group_of(db, entry_id) -> int | None:
    db.expire_all()
    return db.get(LedgerEntry, entry_id).group_id


def merge(client, *ids, **fields):
    return client.post("/splits/merge", json={"entry_ids": list(ids), **fields})


def release(client, group_id):
    return client.post(f"/splits/{group_id}/release")


def refused(response, code: str) -> str:
    """The detail of a 409 that starts with `code`."""
    assert response.status_code == 409, response.text
    got, _, detail = response.json()["message"].partition(": ")
    assert got == code, response.text
    return detail


def two(seed, db, **second):
    card = _card(seed, db)
    a = seed.entry(card, "-300", day=DAY, name="測試午餐", merchant="測試小館")
    b = seed.entry(card, "-120", day=DAY, name="測試飲料", merchant="測試飲料店", **second)
    db.commit()
    return card, a.id, b.id


def invoice_on(db, **target) -> int:
    row = Einvoice(number="ZZ00000042", issue_date=DAY, period="11509", seller_name="測試小館",
                   total_amount=Decimal("420"), status_raw="開立", source_drive_id="drive-fake-1", state="linked")
    db.add(row)
    db.flush()
    db.add(EinvoiceLink(invoice_id=row.id, linked_by="owner", **target))
    db.commit()
    return row.id


# --- merge: the happy path -------------------------------------------------------------------------------------------

def test_merge_writes_the_group_link_and_nothing_else(client, seed, db_session):
    """Two purchases with a rule link and an accrual each, a fee child, a settlement and an e-invoice on one of them:
    after the merge every row is as it was except `group_id` on the two members."""
    card = _card(seed, db_session)
    rule = seed.rule(card, "測試回饋")
    food = seed.category("測試餐飲")
    friend = seed.counterparty("測試友人")
    db_session.commit()
    body = {"account_id": card.id, "kind": "expense", "entry_date": DAY.isoformat(), "reward_rule_ids": [rule.id]}
    a_id = client.post("/entries", json={**body, "amount": "320", "name": "測試超市", "merchant": "測試超市",
                                         "category_id": food.id, "tags": ["測試"],
                                         "fee": {"amount": "5"}}).json()["id"]
    b_id = client.post("/entries", json={**body, "amount": "180", "kind": "receivable", "name": "測試代墊",
                                         "counterparty_id": friend.id}).json()["id"]
    assert client.post(f"/entries/{b_id}/settle", json={"account_id": card.id, "amount": "80",
                                                        "entry_date": DAY.isoformat()}).status_code == 201
    invoice_id = invoice_on(db_session, entry_id=a_id)
    assert db_session.scalar(select(func.count()).select_from(RewardAccrual)) >= 2
    assert db_session.scalar(select(func.count()).select_from(EntryRewardRule)) == 2
    before, side = entries(db_session), sides(db_session)

    response = merge(client, b_id, a_id)

    assert response.status_code == 201, response.text
    out = response.json()
    assert out == {"group_id": out["group_id"], "member_ids": [a_id, b_id], "name": "測試超市", "merchant": "測試超市",
                   "description": None}
    assert groups(db_session) == [(out["group_id"], "split", "測試超市", "測試超市", None)]
    assert (group_of(db_session, a_id), group_of(db_session, b_id)) == (out["group_id"], out["group_id"])
    assert entries(db_session) == before and sides(db_session) == side
    grouped = set(db_session.scalars(select(LedgerEntry.id).where(LedgerEntry.group_id.is_not(None))))
    assert grouped == {a_id, b_id}  # the fee child and the settlement carry no group id
    assert db_session.get(EinvoiceLink, invoice_id).entry_id == a_id


def test_merge_across_accounts(client, seed, db_session):
    card = _card(seed, db_session)
    wallet = seed.account("測試錢包")
    a = seed.entry(card, "-300", day=DAY)
    b = seed.entry(wallet, "-200", day=DAY)
    db_session.commit()

    response = merge(client, a.id, b.id)

    assert response.status_code == 201, response.text
    assert group_of(db_session, a.id) == group_of(db_session, b.id) == response.json()["group_id"]


def test_merge_takes_the_group_fields_it_is_given(client, seed, db_session):
    _, a, b = two(seed, db_session)

    response = merge(client, a, b, name="測試聚餐", merchant=None, description="測試說明")

    out = response.json()
    assert (out["name"], out["merchant"], out["description"]) == ("測試聚餐", None, "測試說明")
    assert groups(db_session) == [(out["group_id"], "split", "測試聚餐", None, "測試說明")]


@pytest.mark.parametrize("apart, ok", [(7, True), (8, False)])
def test_merge_date_span(client, seed, db_session, written, apart, ok):
    card = _card(seed, db_session)
    a = seed.entry(card, "-300", day=DAY)
    b = seed.entry(card, "-120", day=DAY + timedelta(days=apart))
    db_session.commit()
    a_id, b_id = a.id, b.id

    with written() as sent:
        response = merge(client, a_id, b_id)

    if ok:
        assert response.status_code == 201, response.text
    else:
        assert refused(response, "not_mergeable").startswith("date_span: ")
        assert sent == [] and groups(db_session) == []


@pytest.mark.parametrize("count, status", [(1, 422), (2, 201), (50, 201), (51, 422)])
def test_merge_takes_two_to_fifty_entries(client, seed, db_session, written, count, status):
    card = _card(seed, db_session)
    ids = [seed.entry(card, "-10", day=DAY).id for _ in range(count)]
    db_session.commit()

    with written() as sent:
        response = merge(client, *ids)

    assert response.status_code == status, response.text
    if status == 201:
        assert response.json()["member_ids"] == ids
        assert db_session.scalar(select(func.count()).select_from(LedgerEntry).where(
            LedgerEntry.group_id == response.json()["group_id"])) == count
    else:
        assert sent == [] and groups(db_session) == []


def test_merge_refuses_a_repeated_and_an_unknown_id(client, seed, db_session, written):
    _, a, b = two(seed, db_session)

    with written() as sent:
        twice = merge(client, a, a)
        unknown = merge(client, a, b + 1000)

    assert (twice.status_code, unknown.status_code) == (422, 404)
    assert sent == [] and groups(db_session) == []


# --- merge: refusals --------------------------------------------------------------------------------------------------

def _grouped(seed, db, card):
    return seed.entry(card, "-1", day=DAY, group_id=seed.group().id)


def _fee_child(seed, db, card):
    parent = seed.entry(card, "-90", day=DAY)
    return seed.entry(card, "-9", kind="fee", day=DAY, parent_entry_id=parent.id)


def _transfer_leg(seed, db, card):
    other = seed.account("測試轉入戶")
    pair = uuid.uuid4()
    leg = seed.entry(card, "-100", kind="transfer_out", day=DAY, transfer_group_id=pair)
    seed.entry(other, "100", kind="transfer_in", day=DAY, transfer_group_id=pair)
    return leg


def _posted_by_a_schedule(seed, db, card):
    return seed.entry(card, "-90", day=DAY, source="schedule")


def _listed_by_a_posted_period(seed, db, card):
    other = seed.entry(card, "-90", day=DAY)
    definition = seed.definition([seed.line("expense", card, "90")], name="測試訂閱")
    seed.instance(definition, 1, DAY, status="posted", entries=[other])
    return other


def _other_currency(seed, db, card):
    return seed.entry(seed.account("測試美元戶", currency="USD"), "-10", day=DAY)


def _system(kind, amount):
    return lambda seed, db, card: seed.entry(card, amount, kind=kind, day=DAY)


@pytest.mark.parametrize("make, code, detail", [
    (_grouped, "already_grouped", "entry {id} already belongs to group"),
    (_fee_child, "not_mergeable", "child: entry {id}"),
    (_transfer_leg, "not_mergeable", "transfer: entry {id}"),
    (_system("reward", "3"), "not_mergeable", "kind: entry {id} (reward)"),
    (_system("interest", "3"), "not_mergeable", "kind: entry {id} (interest)"),
    (_system("fee", "-3"), "not_mergeable", "kind: entry {id} (fee)"),
    (_system("balance_adjustment", "3"), "not_mergeable", "kind: entry {id} (balance_adjustment)"),
    (_posted_by_a_schedule, "not_mergeable", "scheduled: entry {id}"),
    (_listed_by_a_posted_period, "not_mergeable", "scheduled: entry {id}"),
    (_other_currency, "not_mergeable", "currency: the entries are in TWD, USD"),
], ids=["grouped", "child", "transfer", "reward", "interest", "fee", "balance_adjustment", "schedule_source",
        "posted_period", "currency"])
def test_merge_refuses_and_writes_nothing(client, seed, db_session, written, make, code, detail):
    card = _card(seed, db_session)
    a = seed.entry(card, "-300", day=DAY)
    other = make(seed, db_session, card)
    db_session.commit()
    a_id, other_id = a.id, other.id
    before, side, had = entries(db_session), sides(db_session), groups(db_session)

    with written() as sent:
        response = merge(client, a_id, other_id)

    assert refused(response, code).startswith(detail.format(id=other_id))
    assert sent == []
    assert (entries(db_session), sides(db_session), groups(db_session)) == (before, side, had)
    assert group_of(db_session, a_id) is None


def test_merge_refuses_an_entry_a_statement_line_is_matched_to(client, seed, db_session, run, written):
    """The reconciliation run matched the line by itself: the refusal names the entry, the statement and the line,
    and says that no route or screen releases such a match today."""
    card = _card(seed, db_session)
    a = seed.entry(card, "-300", day=DAY)
    other = seed.entry(card, "-90", day=DAY)
    db_session.commit()
    a_id, other_id, card_id = a.id, other.id, card.id
    stmt, (line,), _ = _submit(db_session, run, card, [_line(1, DAY, "測試商店", 90)])
    assert [c.entry_id for c in _active(db_session, stmt.id)] == [other_id]
    before, side = entries(db_session), sides(db_session)

    with written() as sent:
        response = merge(client, a_id, other_id)

    detail = json.loads(refused(response, "statement_matched"))
    assert detail["matches"] == [{"entry_id": other_id, "group_id": None, "account_id": card_id,
                                  "statement_id": stmt.id, "line_id": line.id, "action_id": None}]
    assert "no release route and no screen today" in detail["how"] and "revert" not in detail["how"]
    assert sent == [] and groups(db_session) == []
    assert (entries(db_session), sides(db_session)) == (before, side)


def test_merge_refuses_an_entry_whose_child_is_matched(client, seed, db_session, run, written):
    card = _card(seed, db_session)
    a = seed.entry(card, "-300", day=DAY)
    parent = seed.entry(card, "-500", day=DAY)
    child = seed.entry(card, "-9", kind="fee", day=DAY, parent_entry_id=parent.id)
    lone = seed.entry(card, "-90", day=DAY)
    db_session.commit()
    a_id, parent_id, child_id = a.id, parent.id, child.id
    stmt, _, _ = _submit(db_session, run, card, [_line(1, DAY, "測試商店", 90)])
    (claim,) = _active(db_session, stmt.id)
    assert claim.entry_id == lone.id
    db_session.execute(update(StatementCoverage).where(StatementCoverage.id == claim.id).values(entry_id=child_id))
    db_session.commit()  # the same shape as a line that holds only the fee child

    with written() as sent:
        response = merge(client, a_id, parent_id)

    detail = json.loads(refused(response, "statement_matched"))
    assert [match["entry_id"] for match in detail["matches"]] == [child_id]
    assert sent == [] and groups(db_session) == []


def test_merge_follows_the_cutover_lock(client, seed, db_session, monkeypatch, written):
    card = _card(seed, db_session)
    a = seed.entry(card, "-300", day=DAY)
    imported = seed.entry(card, "-90", day=DAY, source="moze_backup", moze_id="0000-M1")
    db_session.commit()
    a_id, imported_id = a.id, imported.id

    with written() as sent:
        response = merge(client, a_id, imported_id)

    assert (response.status_code, response.json()["message"]) == (409, "locked_until_cutover")
    assert sent == [] and groups(db_session) == []
    monkeypatch.setenv("ACCOUNTING_IMPORT_LOCKED", "true")
    assert merge(client, a_id, imported_id).status_code == 201


# --- release: the happy path -----------------------------------------------------------------------------------------

def split_form_group(client, seed, db) -> tuple[int, list[int], int]:
    """A split the entry form built (POST /splits): 午餐 220 with a fee child, and a nameless 180 on a wallet."""
    card = _card(seed, db)
    wallet = seed.account("測試錢包")
    db.commit()
    response = client.post("/splits", json={
        "entry_date": DAY.isoformat(), "name": "測試聚餐", "merchant": "測試餐廳", "description": "測試說明",
        "members": [
            {"account_id": card.id, "kind": "expense", "amount": "220", "name": "測試午餐", "merchant": "測試小館",
             "fee": {"amount": "5"}},
            {"account_id": wallet.id, "kind": "expense", "amount": "180"},
        ]})
    assert response.status_code == 201, response.text
    return response.json()["group_id"], response.json()["member_ids"], card.id


def test_release_of_a_split_the_form_built(client, seed, db_session):
    group_id, (first, second), _ = split_form_group(client, seed, db_session)
    rows, side = entries(db_session), sides(db_session)

    response = release(client, group_id)

    assert response.status_code == 200, response.text
    assert response.json() == {"group_id": group_id, "member_ids": [first, second], "name": "測試聚餐",
                               "merchant": "測試餐廳", "description": "測試說明", "remergeable": True}
    assert groups(db_session) == []
    assert db_session.scalar(select(func.count()).select_from(LedgerEntry).where(
        LedgerEntry.group_id.is_not(None))) == 0
    after = entries(db_session)
    assert len(after) == len(rows) == 3  # two members and the fee child: nothing was deleted
    filled = {row["id"]: row for row in after}
    assert (filled[first]["name"], filled[first]["merchant"]) == ("測試午餐", "測試小館")  # kept
    assert (filled[second]["name"], filled[second]["merchant"]) == ("測試聚餐", "測試餐廳")  # blank: the group's
    assert [{**row, "name": None, "merchant": None} for row in after] == \
        [{**row, "name": None, "merchant": None} for row in rows]
    assert sides(db_session) == side


def test_release_is_undone_by_a_merge_of_what_it_answered(client, seed, db_session):
    group_id, members, _ = split_form_group(client, seed, db_session)
    out = release(client, group_id).json()
    rows, side = entries(db_session), sides(db_session)

    again = merge(client, *out["member_ids"], name=out["name"], merchant=out["merchant"],
                  description=out["description"])

    assert again.status_code == 201, again.text
    new_id = again.json()["group_id"]
    assert new_id != group_id and again.json()["member_ids"] == members
    assert groups(db_session) == [(new_id, "split", "測試聚餐", "測試餐廳", "測試說明")]
    assert {group_of(db_session, member) for member in members} == {new_id}
    assert (entries(db_session), sides(db_session)) == (rows, side)


def test_merge_release_merge_restores_everything_but_the_group_id(client, seed, db_session):
    _, a, b = two(seed, db_session)
    first = merge(client, a, b).json()
    rows, side = entries(db_session), sides(db_session)
    shape = [row[1:] for row in groups(db_session)]

    released = release(client, first["group_id"])
    assert released.status_code == 200, released.text
    out = released.json()
    assert (out["member_ids"], out["remergeable"]) == ([a, b], True) and groups(db_session) == []
    assert entries(db_session) == rows  # no blank name or merchant to fill
    second = merge(client, *out["member_ids"], name=out["name"], merchant=out["merchant"],
                   description=out["description"]).json()

    assert second["group_id"] != first["group_id"]
    assert {**second, "group_id": None} == {**first, "group_id": None}
    assert [row[1:] for row in groups(db_session)] == shape
    assert (entries(db_session), sides(db_session)) == (rows, side)
    assert (group_of(db_session, a), group_of(db_session, b)) == (second["group_id"], second["group_id"])


def test_merge_and_release_leave_reward_rows_links_and_accruals_alone(client, seed, db_session):
    """Two purchases with rule links and estimated accruals, one of them with a booked reward row that points at
    it: merged and released, every reward row, link and accrual is as it was."""
    card = _card(seed, db_session)
    first = seed.rule(card, "測試回饋甲")
    second = seed.rule(card, "測試回饋乙")
    db_session.commit()
    body = {"account_id": card.id, "kind": "expense", "entry_date": DAY.isoformat()}
    a_id = client.post("/entries", json={**body, "amount": "1000",
                                         "reward_rule_ids": [first.id, second.id]}).json()["id"]
    b_id = client.post("/entries", json={**body, "amount": "500", "reward_rule_ids": [second.id]}).json()["id"]
    booked = seed.entry(card, "10", kind="reward", day=DAY, reward_source_entry_id=a_id, reward_rule_id=first.id)
    db_session.commit()
    booked_id = booked.id
    assert db_session.scalar(select(func.count()).select_from(RewardAccrual)) == 3
    assert db_session.scalar(select(func.count()).select_from(EntryRewardRule)) == 3
    rows, side = entries(db_session), sides(db_session)

    group_id = merge(client, a_id, b_id).json()["group_id"]
    assert (entries(db_session), sides(db_session)) == (rows, side)
    response = release(client, group_id)

    assert response.status_code == 200, response.text
    assert (entries(db_session), sides(db_session)) == (rows, side)
    reward = db_session.get(LedgerEntry, booked_id)
    assert (reward.reward_source_entry_id, reward.reward_rule_id, reward.group_id) == (a_id, first.id, None)


def test_release_keeps_an_e_invoice_linked_to_a_member(client, seed, db_session):
    _, a, b = two(seed, db_session)
    group_id = merge(client, a, b).json()["group_id"]
    invoice_id = invoice_on(db_session, entry_id=a)

    response = release(client, group_id)

    assert response.status_code == 200, response.text
    assert db_session.get(EinvoiceLink, invoice_id).entry_id == a


def test_release_says_when_a_merge_could_not_build_the_group_again(client, seed, db_session):
    """An imported group may hold two currencies; it is released, and the answer says a merge would refuse it."""
    card = _card(seed, db_session)
    dollars = seed.account("測試美元戶", currency="USD")
    group = seed.group(name="測試旅行")
    a = seed.entry(card, "-300", day=DAY, group_id=group.id)
    b = seed.entry(dollars, "-10", day=DAY, group_id=group.id)
    db_session.commit()
    a_id, b_id = a.id, b.id

    response = release(client, group.id)

    assert response.status_code == 200, response.text
    assert response.json()["remergeable"] is False
    assert refused(merge(client, a_id, b_id), "not_mergeable").startswith("currency: ")


# --- release: refusals ------------------------------------------------------------------------------------------------

def test_release_answers_404_for_other_group_kinds_and_unknown_ids(client, seed, db_session, written):
    card = _card(seed, db_session)
    kinds = {}
    for kind in ("installment", "reward_claim"):
        group = seed.group(kind=kind)
        seed.entry(card, "-100", day=DAY, group_id=group.id)
        seed.entry(card, "-100", day=DAY, group_id=group.id)
        kinds[kind] = group.id
    db_session.commit()
    had = groups(db_session)

    with written() as sent:
        answers = [release(client, group_id).status_code for group_id in (*kinds.values(), 999999)]

    assert answers == [404, 404, 404]
    assert sent == [] and groups(db_session) == had


def test_release_refuses_a_group_a_posted_period_lists(client, seed, db_session, written):
    card = _card(seed, db_session)
    group = seed.group()
    a = seed.entry(card, "-90", day=DAY, group_id=group.id)
    seed.entry(card, "-10", day=DAY, group_id=group.id)
    definition = seed.definition([seed.line("expense", card, "90")], name="測試訂閱")
    seed.instance(definition, 1, DAY, status="posted", entries=[a])
    db_session.commit()
    group_id = group.id

    with written() as sent:
        response = release(client, group_id)

    refused(response, "group_scheduled")
    assert sent == [] and len(groups(db_session)) == 1


@pytest.mark.parametrize("make, detail", [
    (_transfer_leg, "transfer: entry {id}"),
    (_system("reward", "3"), "kind: entry {id} (reward)"),
    (_system("fee", "-3"), "kind: entry {id} (fee)"),
], ids=["transfer", "reward", "fee"])
def test_release_refuses_a_group_holding_a_row_no_merge_takes_back(client, seed, db_session, written, make, detail):
    """Imported groups may hold a transfer leg or a system row. A merge refuses those, so the release would not be
    reversible; the group stays as it is."""
    card = _card(seed, db_session)
    group = seed.group(name="測試匯入組")
    seed.entry(card, "-300", day=DAY, group_id=group.id)
    odd = make(seed, db_session, card)
    odd.group_id = group.id
    db_session.commit()
    group_id, odd_id = group.id, odd.id
    before, had = entries(db_session), groups(db_session)

    with written() as sent:
        response = release(client, group_id)

    assert refused(response, "not_releasable").startswith(detail.format(id=odd_id))
    assert sent == [] and (entries(db_session), groups(db_session)) == (before, had)


def test_release_refuses_a_group_an_e_invoice_is_linked_to(client, seed, db_session, written, monkeypatch):
    monkeypatch.setenv(auth.FEATURE_ENV, "true")  # the e-invoice routes sit behind the reconciliation flag
    _, a, b = two(seed, db_session)
    group_id = merge(client, a, b).json()["group_id"]
    invoice_id = invoice_on(db_session, group_id=group_id)

    with written() as sent:
        response = release(client, group_id)

    detail = json.loads(refused(response, "invoice_linked"))
    assert (detail["group_id"], detail["invoice_id"]) == (group_id, invoice_id)
    assert "/einvoices/{invoice_id}/unlink" in detail["how"] and "解除連結" in detail["how"]
    assert sent == [] and len(groups(db_session)) == 1
    assert db_session.get(EinvoiceLink, invoice_id).group_id == group_id

    assert client.post(f"/einvoices/{invoice_id}/unlink").status_code == 200  # the way the message names
    assert release(client, group_id).status_code == 200


def test_release_after_a_member_got_a_statement_match(client, seed, db_session, run, written):
    """Merged, then the statement arrives and prints one member alone: the run matches that member, and the release
    is refused naming it; the other member's state does not matter."""
    card, a, b = two(seed, db_session)
    card_id = card.id
    group_id = merge(client, a, b).json()["group_id"]
    stmt, (line,), _ = _submit(db_session, run, card, [_line(1, DAY, "測試小館", 300)])
    assert [(c.entry_id, c.group_id) for c in _active(db_session, stmt.id)] == [(a, None)]
    before, side = entries(db_session), sides(db_session)

    with written() as sent:
        response = release(client, group_id)

    detail = json.loads(refused(response, "statement_matched"))
    assert detail["matches"] == [{"entry_id": a, "group_id": None, "account_id": card_id,
                                  "statement_id": stmt.id, "line_id": line.id, "action_id": None}]
    assert "no release route and no screen today" in detail["how"]
    assert sent == [] and len(groups(db_session)) == 1
    assert (entries(db_session), sides(db_session)) == (before, side)
    assert (group_of(db_session, a), group_of(db_session, b)) == (group_id, group_id)


@pytest.fixture
def joined(seed, db_session, run):
    """The reconciliation action 併入拆帳 (`group_entries`) applied to a 300 and a 280 the statement prints as one
    580 line: a split group the line is matched to, and the applied action row."""
    card = _card(seed, db_session)
    a = seed.entry(card, "-300", day=DAY, name="測試晚餐")
    b = seed.entry(card, "-280", day=DAY, name="測試飲料")
    db_session.commit()
    stmt, (line,), _ = _submit(db_session, run, card, [_line(1, DAY, "測試餐廳", 580)])
    (case,) = [c for c in _cases(db_session, stmt.id, "open") if c.line_id == line.id]
    action, _ = engine.apply_action(db_session, case_id=case.id, action="group_entries",
                                    params={"entry_ids": [a.id, b.id]}, actor="owner", label="owner-test")
    db_session.commit()
    return {"card": card.id, "a": a.id, "b": b.id, "statement": stmt.id, "line": line.id, "action": action.id,
            "group": group_of(db_session, a.id), "coverage": list(action.after["coverage_ids"])}


def test_release_of_a_matched_group_names_the_action_to_revert(client, db_session, joined, written):
    """The match was made by an owner action: the refusal carries its id and names the revert route and where the
    app shows it. Reverting that action releases the match (and here also takes the group apart)."""
    s = joined

    with written() as sent:
        response = release(client, s["group"])

    detail = json.loads(refused(response, "statement_matched"))
    assert detail["matches"] == [
        {"entry_id": entry_id, "group_id": s["group"], "account_id": s["card"], "statement_id": s["statement"],
         "line_id": s["line"], "action_id": s["action"]} for entry_id in (s["a"], s["b"])]
    assert "POST /reconciliation/actions/{action_id}/revert" in detail["how"] and "已處理 › 撤銷" in detail["how"]
    assert "no release route" not in detail["how"]
    assert sent == [] and len(groups(db_session)) == 1

    engine.revert_action(db_session, action_id=s["action"], actor="owner", label="owner-test")  # what the route runs
    db_session.commit()
    assert groups(db_session) == [] and _active(db_session, s["statement"]) == []


def test_the_action_undo_is_refused_after_a_manual_release(client, db_session, joined):
    """併入拆帳's own undo, once the group was released by hand (possible after its match went away): the group it
    would take apart is gone, so the revert is refused with a code (409 `snapshot_conflict`: the rows are not as the
    action left them) and nothing changes; the action stays applied."""
    s = joined
    coverage_service.release_rows(db_session, s["coverage"], reason="test")
    db_session.commit()
    assert release(client, s["group"]).status_code == 200
    before, side = entries(db_session), sides(db_session)

    with pytest.raises(CodedConflictError) as refusal:
        engine.revert_action(db_session, action_id=s["action"], actor="owner", label="owner-test")
    db_session.rollback()  # as the route does on a refusal

    assert refusal.value.code == "snapshot_conflict"
    assert (entries(db_session), sides(db_session), groups(db_session)) == (before, side, [])
    assert (group_of(db_session, s["a"]), group_of(db_session, s["b"])) == (None, None)
    assert db_session.get(ReconciliationAction, s["action"]).status == "applied"


def test_release_follows_the_cutover_lock(client, seed, db_session, monkeypatch, written):
    card = _card(seed, db_session)
    group = seed.group(name="測試匯入組", moze_id="0000-G1")
    seed.entry(card, "-300", day=DAY, group_id=group.id, source="moze_backup", moze_id="0000-M1")
    seed.entry(card, "-200", day=DAY, group_id=group.id, source="moze_backup", moze_id="0000-M2")
    db_session.commit()
    group_id = group.id

    with written() as sent:
        response = release(client, group_id)

    assert (response.status_code, response.json()["message"]) == (409, "locked_until_cutover")
    assert sent == [] and len(groups(db_session)) == 1
    monkeypatch.setenv("ACCOUNTING_IMPORT_LOCKED", "true")
    assert release(client, group_id).status_code == 200


# --- a MOZE-era reward row (#509) ------------------------------------------------------------------------------------

def test_a_moze_reward_row_is_neither_merged_nor_released(client, seed, db_session, monkeypatch, written):
    """A purchase MOZE booked a reward for, in one imported group with that reward row. The reward row never enters
    a group through a merge and never leaves one through a release, so `DELETE /entries/{id}` on it (409
    `reward_not_alone` and the delete preview's `group` field) sees the same rows before and after."""
    monkeypatch.setenv("ACCOUNTING_IMPORT_LOCKED", "true")
    card = _card(seed, db_session)
    rule = seed.rule(card, "測試規則")
    group = seed.group(name="測試匯入組", moze_id="0000-G1")
    purchase = seed.entry(card, "-3000", day=DAY, source="moze_backup", moze_id="0000-P1", group_id=group.id)
    db_session.add(EntryRewardRule(entry_id=purchase.id, rule_id=rule.id))
    reward = seed.entry(card, "30", kind="reward", day=DAY, source="moze_backup", moze_id="0000-R1",
                        reward_source_entry_id=purchase.id, reward_rule_id=rule.id, group_id=group.id)
    lone_reward = seed.entry(card, "5", kind="reward", day=DAY, source="moze_backup", moze_id="0000-R2",
                             reward_source_entry_id=purchase.id, reward_rule_id=seed.rule(card, "測試規則乙").id)
    other = seed.entry(card, "-100", day=DAY)
    db_session.commit()
    group_id, reward_id, lone_id, other_id = group.id, reward.id, lone_reward.id, other.id
    before, side, had = entries(db_session), sides(db_session), groups(db_session)

    with written() as sent:
        released = release(client, group_id)
        merged = merge(client, other_id, lone_id)

    assert refused(released, "not_releasable").startswith(f"kind: entry {reward_id} (reward)")
    assert refused(merged, "not_mergeable").startswith(f"kind: entry {lone_id} (reward)")
    assert sent == []
    assert (entries(db_session), sides(db_session), groups(db_session)) == (before, side, had)


# --- scopes ---------------------------------------------------------------------------------------------------------

def test_both_routes_need_the_write_scope(scoped, client, seed, db_session):
    _, a, b = two(seed, db_session)
    body = {"entry_ids": [a, b]}

    assert client.post("/splits/merge", json=body).status_code == 401
    denied = client.post("/splits/merge", json=body, headers=READ)
    assert (denied.status_code, denied.json()["message"]) == (403, "scope")
    merged = client.post("/splits/merge", json=body, headers=WRITE)
    assert merged.status_code == 201, merged.text
    group_id = merged.json()["group_id"]
    denied = client.post(f"/splits/{group_id}/release", headers=READ)
    assert (denied.status_code, denied.json()["message"]) == (403, "scope")
    assert len(groups(db_session)) == 1
    assert client.post(f"/splits/{group_id}/release", headers=WRITE).status_code == 200
    assert groups(db_session) == []


# --- concurrency ----------------------------------------------------------------------------------------------------

def test_two_merges_of_one_entry_one_wins(pg_engine, seed, db_session):
    card = _card(seed, db_session)
    a, b, c = (seed.entry(card, "-10", day=DAY).id for _ in range(3))
    db_session.commit()

    result = race(pg_engine, lambda db: entry_grouping.merge_entries(db, [a, b]),
                  lambda db: entry_grouping.merge_entries(db, [b, c]))

    assert isinstance(result, CodedConflictError) and result.code == ALREADY_GROUPED
    assert len(groups(db_session)) == 1
    assert group_of(db_session, a) == group_of(db_session, b) and group_of(db_session, c) is None


def test_merge_after_a_concurrent_delete_of_an_entry_retries(pg_engine, seed, db_session):
    _, a, b = two(seed, db_session)

    result = race(pg_engine, lambda db: ews.delete_entry(db, a), lambda db: entry_grouping.merge_entries(db, [a, b]))

    assert isinstance(result, CodedConflictError) and result.code == RETRY
    assert groups(db_session) == [] and group_of(db_session, b) is None


def test_merge_after_a_concurrent_match_is_refused(pg_engine, seed, db_session, run):
    """The checks run again under the entry locks: a match that commits while the merge waits for the row is seen.
    The other transaction holds entry b, as reconcile does before it claims, and moves an existing claim onto it."""
    card, a, b = two(seed, db_session)
    seed.entry(card, "-90", day=DAY)
    db_session.commit()
    stmt, _, _ = _submit(db_session, run, card, [_line(1, DAY, "測試商店", 90)])
    (claim,) = _active(db_session, stmt.id)
    claim_id = claim.id

    def claim_b(db):
        db.execute(select(LedgerEntry.id).where(LedgerEntry.id == b).with_for_update())
        db.execute(update(StatementCoverage).where(StatementCoverage.id == claim_id).values(entry_id=b))

    result = race(pg_engine, claim_b, lambda db: entry_grouping.merge_entries(db, [a, b]))

    assert isinstance(result, CodedConflictError) and result.code == "statement_matched"
    assert groups(db_session) == [] and group_of(db_session, a) is None


def test_two_releases_of_one_group_one_wins(pg_engine, seed, db_session):
    _, a, b = two(seed, db_session)
    group_id = entry_grouping.merge_entries(db_session, [a, b]).group_id
    db_session.commit()

    result = race(pg_engine, lambda db: entry_grouping.release_group(db, group_id),
                  lambda db: entry_grouping.release_group(db, group_id))

    assert isinstance(result, NotFoundError)
    assert groups(db_session) == [] and group_of(db_session, a) is None


def test_release_after_a_concurrent_member_delete_retries(pg_engine, seed, db_session):
    card = _card(seed, db_session)
    a, b, c = (seed.entry(card, "-10", day=DAY).id for _ in range(3))
    db_session.commit()
    group_id = entry_grouping.merge_entries(db_session, [a, b, c]).group_id
    db_session.commit()

    result = race(pg_engine, lambda db: ews.delete_entry(db, a), lambda db: entry_grouping.release_group(db, group_id))

    assert isinstance(result, CodedConflictError) and result.code == RETRY
    assert len(groups(db_session)) == 1 and group_of(db_session, b) == group_id
