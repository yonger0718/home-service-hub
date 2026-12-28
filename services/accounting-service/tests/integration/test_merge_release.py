"""POST /splits/merge and POST /splits/{group_id}/release: put existing entries into one new split group, and take
a split group apart again, by writing the group link only.

Neither route changes an amount, a date, an account, a category, a rule link, an e-invoice link or a child row, and
neither deletes an entry; the release deletes the group row. Each is the undo of the other: the release answers what
a merge needs to build the group again. Every refusal writes nothing.

A statement match stands in the way of both. A match the owner or the policy made is refused (`statement_matched`).
A match the reconciliation run made by itself is previewed (409 `matches_unconfirmed`) and, with
`?release_matches=true`, released in the same transaction as the group write; the next run matches again.
Fixtures are fictional."""

import hashlib
import json
import logging
import uuid
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete, event, func, select, text, update
from sqlalchemy.orm import sessionmaker

from app import auth
from app.models import (
    AccountStatement, Einvoice, EinvoiceLink, EntryGroup, EntryRewardRule, LedgerEntry, ReconciliationAction,
    RewardAccrual, StatementCoverage,
)
from app.services import coverage_service
from app.services import entry_grouping
from app.services import entry_write_service as ews
from app.services import reconciliation_service as rec
from app.services.errors import ALREADY_GROUPED, RETRY, CodedConflictError, NotFoundError
from app.services.reconciliation_actions import engine
from tests.helpers import race
from tests.integration.statement_fixtures import OCT, _active, _card, _cases, _line, _submit, run  # noqa: F401

DAY = date(2026, 9, 5)
OWNER = {"Authorization": "Bearer ow-token"}  # read, write, admin
WRITE = {"Authorization": "Bearer wr-token"}  # read, write: what an agent token holds at most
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
    monkeypatch.setenv(auth.TOKENS_ENV, "ow:ow-token,wr:wr-token,rd:rd-token")
    monkeypatch.setenv(auth.SCOPES_ENV, "ow=read,write,admin; wr=read,write; rd=read")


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


STATE_TABLES = {"ledger_entry": "id", "entry_group": "id", "account_statement": "id", "reconciliation_case": "id",
                "reconciliation_action": "id", "coverage_dirty": "id", **SIDE_TABLES}
CONFIRM = {"release_matches": "true"}


def state(db) -> dict[str, list[str]]:
    """Every row of every table a merge, a release or the release of a match writes, as text: equal before and
    after = nothing is left of the attempt."""
    db.expire_all()
    return {table: list(db.scalars(text(f"SELECT t::text FROM {table} t ORDER BY {order}")))
            for table, order in STATE_TABLES.items()}


ANY_CODE = "0" * 64  # shaped like a confirmation code, the code of nothing


def code(op: str, target, rows=(), fill=()) -> str:
    """The confirmation code as the spec words it, computed here and not by the service: SHA-256 of the compact,
    key-sorted JSON of the operation, its target, the sorted `[statement, line, entry, group]` rows (0 for an
    absent id) and the sorted `[entry, fields]` of a release's `would_fill`."""
    canonical = json.dumps({"v": 1, "op": op, "target": target, "rows": sorted(list(row) for row in rows),
                            "fill": sorted([entry_id, sorted(fields)] for entry_id, fields in fill)},
                           separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


def confirming(code: str | None) -> dict:
    """The query of a confirming call that carries `code` (None: the parameter is left out)."""
    return CONFIRM if code is None else {**CONFIRM, "confirm_token": code}


def confirmed_call(client, url, **request):
    """What the app does: ask; when the answer is the preview, confirm it with the preview's code. When the plain
    call already went through there was nothing to confirm, and its answer is returned. Any other answer is asked
    again as a confirming call (with a code of nothing), so a refusal is shown to hold for the confirmation too."""
    asked = client.post(url, **request)
    if asked.status_code < 300:
        return asked
    code = ANY_CODE
    if asked.status_code == 409 and asked.json()["message"].startswith("matches_unconfirmed: "):
        code = json.loads(asked.json()["message"].partition(": ")[2])["confirm_token"]
    return client.post(url, params=confirming(code), **request)


def merge(client, *ids, confirmed=False, **fields):
    request = {"json": {"entry_ids": list(ids), **fields}}
    return confirmed_call(client, "/splits/merge", **request) if confirmed else client.post("/splits/merge", **request)


def release(client, group_id, confirmed=False):
    url = f"/splits/{group_id}/release"
    return confirmed_call(client, url) if confirmed else client.post(url)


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
                   "description": None, "released_matches": []}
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
                               "merchant": "測試餐廳", "description": "測試說明", "remergeable": True,
                               "filled": [{"entry_id": second, "fields": ["name", "merchant"]}],
                               "released_matches": []}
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


@pytest.mark.parametrize("confirmed", [False, True])
def test_release_of_a_group_an_owner_action_matched_names_the_action(client, db_session, joined, written, confirmed):
    """The match was made by an owner action: the refusal carries its id and names the revert route and where the
    app shows it, with or without the confirmation (which releases automatic matches only). Reverting that action
    releases the match (and here also takes the group apart)."""
    s = joined
    before = state(db_session)

    with written() as sent:
        response = release(client, s["group"], confirmed)

    detail = json.loads(refused(response, "statement_matched"))
    assert detail["matches"] == [
        {"entry_id": entry_id, "group_id": s["group"], "account_id": s["card"], "statement_id": s["statement"],
         "line_id": s["line"], "action_id": s["action"]} for entry_id in (s["a"], s["b"])]
    assert detail["also_automatic"] == 0
    assert "POST /reconciliation/actions/{action_id}/revert" in detail["how"]
    assert "提醒中心 › 待處理 › 已處理 › 撤銷" in detail["how"] and "cannot be found" not in detail["how"]
    assert sent == [] and state(db_session) == before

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


# --- automatic statement matches: preview, confirmation, release -------------------------------------------------

def unconfirmed(response) -> dict:
    """The preview a 409 `matches_unconfirmed` carries."""
    return json.loads(refused(response, "matches_unconfirmed"))


def coverage(db) -> list[tuple]:
    db.expire_all()
    return [(c.entry_id, c.group_id, c.line_id, c.status, c.stale_reason)
            for c in db.scalars(select(StatementCoverage).order_by(StatementCoverage.id))]


def header(db, statement_id) -> tuple:
    db.expire_all()
    statement = db.get(AccountStatement, statement_id)
    return statement.needs_recheck, statement.matched_count


def rescan(db, statement_id):
    """The next reconciliation batch, for one statement (a new session in production: nothing cached)."""
    db.expire_all()
    assert statement_id in rec.pending_statement_ids(db)
    rec.reconcile(db, statement_id)
    db.commit()


@pytest.fixture
def matched_alone(seed, db_session, run):
    """A 300 nothing is matched to and a 90 the reconciliation run matched to a statement line by itself."""
    card = _card(seed, db_session)
    a = seed.entry(card, "-300", day=DAY)
    other = seed.entry(card, "-90", day=DAY)
    db_session.commit()
    stmt, (line,), _ = _submit(db_session, run, card, [_line(1, DAY, "測試商店", 90)])
    assert [(c.entry_id, c.match_kind) for c in _active(db_session, stmt.id)] == [(other.id, "auto")]
    return {"card": card.id, "a": a.id, "other": other.id, "statement": stmt.id, "line": line.id}


def test_merge_of_an_automatically_matched_entry_asks_first(client, db_session, matched_alone, written):
    """Without the confirmation: 409 with the preview the server computed, and nothing is written or released."""
    s = matched_alone
    before = state(db_session)

    with written() as sent:
        response = merge(client, s["a"], s["other"])

    assert unconfirmed(response) == {
        "count": 1,
        "matches": [{"statement_id": s["statement"], "account_id": s["card"], "statement_date": "2026-09-30",
                     "statement_status": "open",
                     "line_id": s["line"], "line_date": DAY.isoformat(), "amount": "-90.0000", "currency": "TWD",
                     "group_level": False, "back_to_inbox": False, "no_group_hint": False, "outside_period": False,
                     "reads_as_group": False,
                     "rows": [{"entry_id": s["other"], "group_id": None, "child": None}]}],
        "rematch_may_differ": True, "back_to_inbox": 0, "no_group_hint": 0, "confirmed_statements": 0,
        "outside_period": 0, "reads_as_group": 0, "would_fill": [], "confirm": "release_matches",
        "confirm_token": code("merge", sorted([s["a"], s["other"]]), [(s["statement"], s["line"], s["other"], 0)]),
        "changed": False}
    assert sent == [] and state(db_session) == before


def test_confirmed_merge_releases_the_match_and_the_next_run_matches_again(client, db_session, matched_alone):
    s = matched_alone
    open_before = [case.id for case in _cases(db_session, s["statement"], "open")]

    response = merge(client, s["a"], s["other"], confirmed=True)

    assert response.status_code == 201, response.text
    out = response.json()
    assert out["released_matches"] == [{"entry_id": s["other"], "group_id": None, "account_id": s["card"],
                                        "statement_id": s["statement"], "line_id": s["line"]}]
    assert coverage(db_session) == [(s["other"], None, s["line"], "stale", "split:merge")]
    assert header(db_session, s["statement"]) == (True, 0)  # flagged for the next batch, counts taken again
    assert (group_of(db_session, s["a"]), group_of(db_session, s["other"])) == (out["group_id"], out["group_id"])

    rescan(db_session, s["statement"])

    assert [(c.entry_id, c.group_id) for c in _active(db_session, s["statement"])] == [(s["other"], None)]
    assert header(db_session, s["statement"]) == (False, 1)
    assert [case.id for case in _cases(db_session, s["statement"], "open")] == open_before  # no new case


def test_a_matched_child_is_previewed_and_released_with_its_parent_merge(client, seed, db_session, run, written):
    """A line that holds only the fee child of an entry: the child's match is in the preview and is released."""
    card = _card(seed, db_session)
    a = seed.entry(card, "-300", day=DAY)
    parent = seed.entry(card, "-500", day=DAY)
    child = seed.entry(card, "-9", kind="fee", day=DAY, parent_entry_id=parent.id)
    lone = seed.entry(card, "-90", day=DAY)
    db_session.commit()
    a_id, parent_id, child_id, card_id = a.id, parent.id, child.id, card.id
    stmt, (line,), _ = _submit(db_session, run, card, [_line(1, DAY, "測試商店", 90)])
    (claim,) = _active(db_session, stmt.id)
    assert claim.entry_id == lone.id
    db_session.execute(update(StatementCoverage).where(StatementCoverage.id == claim.id).values(entry_id=child_id))
    db_session.commit()  # the same shape as a line that holds only the fee child
    before = state(db_session)

    with written() as sent:
        preview = unconfirmed(merge(client, a_id, parent_id))

    assert [match["rows"] for match in preview["matches"]] == \
        [[{"entry_id": child_id, "group_id": None, "child": "fee"}]]
    assert sent == [] and state(db_session) == before

    response = merge(client, a_id, parent_id, confirmed=True)

    assert response.status_code == 201, response.text
    assert response.json()["released_matches"] == [{"entry_id": child_id, "group_id": None, "account_id": card_id,
                                                    "statement_id": stmt.id, "line_id": line.id}]
    assert coverage(db_session) == [(child_id, None, line.id, "stale", "split:merge")]


def test_release_after_a_member_got_a_statement_match(client, seed, db_session, run, written):
    """Merged, then the statement arrives and prints one member alone: the run matches that member. The release
    asks first (a member-level match: that line can be matched to the member again), then releases it."""
    card, a, b = two(seed, db_session)
    card_id = card.id
    group_id = merge(client, a, b).json()["group_id"]
    db_session.expire_all()
    stmt, (line,), _ = _submit(db_session, run, card, [_line(1, DAY, "測試小館", 300)])
    assert [(c.entry_id, c.group_id) for c in _active(db_session, stmt.id)] == [(a, None)]
    before = state(db_session)

    with written() as sent:
        preview = unconfirmed(release(client, group_id))

    assert preview == {
        "count": 1,
        "matches": [{"statement_id": stmt.id, "account_id": card_id, "statement_date": "2026-09-30",
                     "statement_status": "open",
                     "line_id": line.id, "line_date": DAY.isoformat(), "amount": "-300.0000", "currency": "TWD",
                     "group_level": False, "back_to_inbox": False, "no_group_hint": False, "outside_period": False,
                     "reads_as_group": False,
                     "rows": [{"entry_id": a, "group_id": None, "child": None}]}],
        "rematch_may_differ": True, "back_to_inbox": 0, "no_group_hint": 0, "confirmed_statements": 0,
        "outside_period": 0, "reads_as_group": 0, "would_fill": [], "confirm": "release_matches",
        "confirm_token": code("release", group_id, [(stmt.id, line.id, a, 0)]), "changed": False}
    assert sent == [] and state(db_session) == before

    response = release(client, group_id, confirmed=True)

    assert response.status_code == 200, response.text
    assert response.json()["released_matches"] == [{"entry_id": a, "group_id": None, "account_id": card_id,
                                                    "statement_id": stmt.id, "line_id": line.id}]
    assert groups(db_session) == [] and coverage(db_session) == [(a, None, line.id, "stale", "split:release")]
    rescan(db_session, stmt.id)
    assert [(c.entry_id, c.group_id) for c in _active(db_session, stmt.id)] == [(a, None)]


@pytest.fixture
def printed_whole(client, seed, db_session, run):
    """A 300 and a 280 merged by hand; the statement prints them as one 580 line, and the run matches that line to
    the group as a whole."""
    card = _card(seed, db_session)
    a = seed.entry(card, "-300", day=DAY, name="測試晚餐")
    b = seed.entry(card, "-280", day=DAY, name="測試飲料")
    db_session.commit()
    a_id, b_id, card_id = a.id, b.id, card.id
    group_id = merge(client, a_id, b_id).json()["group_id"]
    db_session.expire_all()  # the merge ran in the request's session
    stmt, (line,), _ = _submit(db_session, run, card, [_line(1, DAY, "測試餐廳", 580)])
    assert [(c.entry_id, c.group_id, c.match_kind) for c in _active(db_session, stmt.id)] == \
        [(a_id, group_id, "auto"), (b_id, group_id, "auto")]
    return {"card": card_id, "a": a_id, "b": b_id, "group": group_id, "statement": stmt.id, "line": line.id}


def test_release_of_a_group_printed_as_one_line_asks_first(client, db_session, printed_whole, written):
    s = printed_whole
    before = state(db_session)

    with written() as sent:
        response = release(client, s["group"])

    assert unconfirmed(response) == {
        "count": 1,
        "matches": [{"statement_id": s["statement"], "account_id": s["card"], "statement_date": "2026-09-30",
                     "statement_status": "open",
                     "line_id": s["line"], "line_date": DAY.isoformat(), "amount": "-580.0000", "currency": "TWD",
                     "group_level": True, "back_to_inbox": True, "no_group_hint": False, "outside_period": False,
                     "reads_as_group": False,
                     "rows": [{"entry_id": s["a"], "group_id": s["group"], "child": None},
                              {"entry_id": s["b"], "group_id": s["group"], "child": None}]}],
        "rematch_may_differ": True, "back_to_inbox": 1, "no_group_hint": 0, "confirmed_statements": 0,
        "outside_period": 0, "reads_as_group": 0, "would_fill": [], "confirm": "release_matches",
        "confirm_token": code("release", s["group"], [(s["statement"], s["line"], s["a"], s["group"]),
                                                      (s["statement"], s["line"], s["b"], s["group"])]),
        "changed": False}
    assert sent == [] and state(db_session) == before


@pytest.mark.parametrize("dirty", [False, True], ids=["dirty_off", "dirty_on"])
def test_confirmed_release_of_a_group_printed_as_one_line_sends_the_line_back_to_the_inbox(
        client, db_session, printed_whole, request, dirty):
    """The line was matched to the group as a whole. After the release no single record equals it: the next run
    opens it as unmatched and offers the two records as a set again, and lists each record as in the ledger only.
    With dirty tracking on, the sweep of that run finds the match already released and opens no further case."""
    if dirty:
        request.getfixturevalue("dirty_on")
    s = printed_whole

    response = release(client, s["group"], confirmed=True)

    assert response.status_code == 200, response.text
    assert response.json()["released_matches"] == [
        {"entry_id": entry_id, "group_id": s["group"], "account_id": s["card"], "statement_id": s["statement"],
         "line_id": s["line"]} for entry_id in (s["a"], s["b"])]
    assert groups(db_session) == []
    assert coverage(db_session) == [(s["a"], None, s["line"], "stale", "split:release"),
                                    (s["b"], None, s["line"], "stale", "split:release")]  # group_id: SET NULL
    assert header(db_session, s["statement"]) == (True, 0)
    assert _cases(db_session, s["statement"], "open") == []  # no scan ran inside the request

    rescan(db_session, s["statement"])

    assert _active(db_session, s["statement"]) == []
    opened = _cases(db_session, s["statement"], "open")
    assert sorted((c.kind, c.line_id, c.entry_id) for c in opened) == [
        ("entry_unmatched", None, s["a"]), ("entry_unmatched", None, s["b"]), ("line_unmatched", s["line"], None)]
    (case,) = [c for c in opened if c.line_id == s["line"]]
    assert case.context.get("hint") == "group_candidates"
    assert case.candidates[0]["entry_ids"] == [s["a"], s["b"]]
    assert header(db_session, s["statement"])[0] is False


def test_a_group_line_matched_to_one_record_is_not_promised_to_the_inbox(client, db_session, printed_whole):
    """The inbox is promised only for a line matched to two or more records of the group: a line that holds one
    (the group read without a member the statement prints as its own line) can be matched to that record again."""
    s = printed_whole
    db_session.execute(delete(StatementCoverage).where(StatementCoverage.entry_id == s["b"]))
    db_session.commit()  # the same shape as a reading of the group without b

    preview = unconfirmed(release(client, s["group"]))

    assert [(m["group_level"], m["back_to_inbox"], m["rows"]) for m in preview["matches"]] == \
        [(True, False, [{"entry_id": s["a"], "group_id": s["group"], "child": None}])]
    assert preview["back_to_inbox"] == 0


def test_a_released_group_match_comes_back_after_a_merge_and_the_next_run(client, db_session, printed_whole):
    """Releasing a match is not undone by the reverse action. The merge restores the group; the match returns only
    when the next run finds it again, which it does here."""
    s = printed_whole
    out = release(client, s["group"], confirmed=True).json()
    rescan(db_session, s["statement"])

    again = merge(client, *out["member_ids"], name=out["name"], merchant=out["merchant"],
                  description=out["description"])

    assert again.status_code == 201, again.text
    assert again.json()["released_matches"] == [] and _active(db_session, s["statement"]) == []
    db_session.execute(update(AccountStatement).where(AccountStatement.id == s["statement"])
                       .values(needs_recheck=True))  # e.g. the next revision or the owner's 重新對帳
    rec.reconcile(db_session, s["statement"])
    db_session.commit()
    group_id = again.json()["group_id"]
    assert [(c.entry_id, c.group_id) for c in _active(db_session, s["statement"])] == \
        [(s["a"], group_id), (s["b"], group_id)]


def owned(db, entry_id) -> None:
    """Turn the entry's automatic match into one the owner made (no action row holds it)."""
    db.execute(update(StatementCoverage).where(StatementCoverage.entry_id == entry_id).values(match_kind="manual"))
    db.commit()


@pytest.fixture
def two_matched(seed, db_session, run):
    """Two entries on two cards, each matched by the run to a line of its own statement."""
    card, other_card = _card(seed, db_session), _card(seed, db_session, "測試卡乙")
    x = seed.entry(card, "-300", day=DAY)
    y = seed.entry(other_card, "-90", day=DAY)
    db_session.commit()
    first, (line_x,), _ = _submit(db_session, run, card, [_line(1, DAY, "測試小館", 300)])
    second, (line_y,), _ = _submit(db_session, run, other_card, [_line(1, DAY, "測試商店", 90)])
    assert [c.entry_id for c in _active(db_session, first.id)] == [x.id]
    assert [c.entry_id for c in _active(db_session, second.id)] == [y.id]
    return {"x": x.id, "y": y.id, "first": first.id, "second": second.id, "line_x": line_x.id, "line_y": line_y.id,
            "card": card.id, "other_card": other_card.id}


@pytest.mark.parametrize("confirmed", [False, True])
def test_an_owner_match_among_automatic_ones_refuses_the_whole_call(client, db_session, two_matched, written,
                                                                     confirmed):
    """One automatic match and one the owner made: nothing is released, confirmed or not, and no preview is
    offered. The refusal names the owner's match and counts the automatic one."""
    s = two_matched
    owned(db_session, s["y"])
    before = state(db_session)

    with written() as sent:
        response = merge(client, s["x"], s["y"], confirmed=confirmed)

    detail = json.loads(refused(response, "statement_matched"))
    assert detail["matches"] == [{"entry_id": s["y"], "group_id": None, "account_id": s["other_card"],
                                  "statement_id": s["second"], "line_id": s["line_y"], "action_id": None}]
    assert detail["also_automatic"] == 1
    assert "cannot be found" in detail["how"] and "revert" not in detail["how"]
    assert sent == [] and state(db_session) == before


def test_confirmed_merge_releases_matches_on_two_statements(client, db_session, two_matched):
    s = two_matched
    assert unconfirmed(merge(client, s["x"], s["y"]))["count"] == 2

    response = merge(client, s["x"], s["y"], confirmed=True)

    assert response.status_code == 201, response.text
    assert response.json()["released_matches"] == [
        {"entry_id": s["x"], "group_id": None, "account_id": s["card"], "statement_id": s["first"],
         "line_id": s["line_x"]},
        {"entry_id": s["y"], "group_id": None, "account_id": s["other_card"], "statement_id": s["second"],
         "line_id": s["line_y"]}]
    assert [row[3:] for row in coverage(db_session)] == [("stale", "split:merge")] * 2
    assert (header(db_session, s["first"]), header(db_session, s["second"])) == ((True, 0), (True, 0))


# The confirmed call reads the matches again under its locks and acts on what is there then, not on the preview.

def test_a_match_gone_since_the_preview_is_not_an_error(client, db_session, matched_alone):
    s = matched_alone
    assert unconfirmed(merge(client, s["a"], s["other"]))["count"] == 1
    coverage_service.release_rows(db_session, [c.id for c in _active(db_session, s["statement"])], reason="test")
    db_session.commit()

    response = merge(client, s["a"], s["other"], confirmed=True)

    assert response.status_code == 201, response.text
    assert response.json()["released_matches"] == []
    assert header(db_session, s["statement"])[0] is False  # nothing released, nothing flagged


def test_a_match_added_since_the_preview_is_released_too_and_named(client, seed, db_session, run):
    card, other_card = _card(seed, db_session), _card(seed, db_session, "測試卡乙")
    x = seed.entry(card, "-300", day=DAY)
    y = seed.entry(other_card, "-90", day=DAY)
    db_session.commit()
    x_id, y_id, card_id, other_id = x.id, y.id, card.id, other_card.id
    first, (line_x,), _ = _submit(db_session, run, card, [_line(1, DAY, "測試小館", 300)])
    assert unconfirmed(merge(client, x_id, y_id))["count"] == 1
    second, (line_y,), _ = _submit(db_session, run, other_card, [_line(1, DAY, "測試商店", 90)])  # after the preview
    assert [c.entry_id for c in _active(db_session, second.id)] == [y_id]

    response = merge(client, x_id, y_id, confirmed=True)

    assert response.status_code == 201, response.text
    assert response.json()["released_matches"] == [
        {"entry_id": x_id, "group_id": None, "account_id": card_id, "statement_id": first.id, "line_id": line_x.id},
        {"entry_id": y_id, "group_id": None, "account_id": other_id, "statement_id": second.id,
         "line_id": line_y.id}]
    assert (header(db_session, first.id), header(db_session, second.id)) == ((True, 0), (True, 0))


def test_a_match_the_owner_took_over_since_the_preview_refuses_the_confirmed_call(client, db_session,
                                                                                  matched_alone, written):
    s = matched_alone
    assert unconfirmed(merge(client, s["a"], s["other"]))["count"] == 1
    owned(db_session, s["other"])
    before = state(db_session)

    with written() as sent:
        response = merge(client, s["a"], s["other"], confirmed=True)

    refused(response, "statement_matched")
    assert sent == [] and state(db_session) == before


# One transaction: a failure after the matches are released, or after the group is written, leaves nothing.

def _boom(*args, **kwargs):
    raise RuntimeError("injected failure")


@pytest.mark.parametrize("route, point", [
    ("merge", "after_release"), ("merge", "after_group_write"),
    ("release", "after_release"), ("release", "after_group_write"),
])
def test_a_failure_after_the_matches_are_released_writes_nothing(client, seed, db_session, run, written,
                                                                 monkeypatch, request, route, point):
    """`after_release`: the coverage rows are already stale and the statement not yet recounted when the failure
    comes, before the group is touched. `after_group_write`: every statement of the request has been sent and the
    failure comes before the commit. Either way the statements reached the database (the listener saw them) and
    none of them survives."""
    if route == "merge":
        s = request.getfixturevalue("matched_alone")
        call = lambda: merge(client, s["a"], s["other"], confirmed=True)  # noqa: E731
        group_statement = "INSERT INTO entry_group"
    else:
        s = request.getfixturevalue("printed_whole")
        call = lambda: release(client, s["group"], confirmed=True)  # noqa: E731
        group_statement = "DELETE FROM entry_group"
    before = state(db_session)
    if point == "after_release":
        monkeypatch.setattr(coverage_service, "_recount", _boom)
    else:
        monkeypatch.setattr(entry_grouping, "Merged" if route == "merge" else "Released", _boom)

    with written() as sent:
        try:
            response = call()
        except RuntimeError:
            response = None

    assert response is None or response.status_code == 500
    assert any(statement.startswith("UPDATE statement_coverage") for statement in sent)  # the release was sent
    assert any(statement.startswith(group_statement) for statement in sent) is (point == "after_group_write")
    monkeypatch.undo()
    assert state(db_session) == before  # the matches are still active, the group as it was, no statement flagged
    assert {c.status for c in db_session.scalars(select(StatementCoverage))} == {"active"}
    assert header(db_session, s["statement"])[0] is False


def test_a_statement_being_reconciled_makes_the_confirmed_call_retry(client, db_session, pg_engine, matched_alone,
                                                                     written):
    """The statement rows are taken NOWAIT: while another transaction holds one (a reconcile, a revision, an
    action), the confirmed call answers 409 `retry` at once and writes nothing; the preview needs no such lock."""
    s = matched_alone
    before = state(db_session)
    holder = sessionmaker(bind=pg_engine)()
    try:
        holder.execute(select(AccountStatement.id).where(AccountStatement.id == s["statement"]).with_for_update())

        with written() as sent:
            preview = merge(client, s["a"], s["other"])
            response = merge(client, s["a"], s["other"], confirmed=True)
    finally:
        holder.rollback()
        holder.close()

    assert unconfirmed(preview)["count"] == 1
    assert refused(response, "retry").startswith("a statement of these matches is being reconciled")
    assert [statement for statement in sent if not statement.startswith(("SAVEPOINT", "ROLLBACK TO", "RELEASE"))] == []
    assert state(db_session) == before
    assert merge(client, s["a"], s["other"], confirmed=True).status_code == 201


def test_every_released_match_is_logged_with_ids_and_the_caller_label(client, db_session, printed_whole, scoped,
                                                                      caplog, monkeypatch):
    from app.routers import splits as splits_router

    s = printed_whole
    monkeypatch.setattr(splits_router.logger, "disabled", False)  # alembic's fileConfig disables earlier loggers

    with caplog.at_level(logging.INFO, logger="app.routers.splits"):
        asked = client.post(f"/splits/{s['group']}/release", headers=OWNER)  # the preview: no log line
        response = client.post(f"/splits/{s['group']}/release", headers=OWNER,
                               params=confirming(unconfirmed(asked)["confirm_token"]))

    assert response.status_code == 200, response.text
    lines = [record.getMessage() for record in caplog.records if record.name == "app.routers.splits"]
    assert lines == [
        f"statement match released: by=release entry={entry_id} group={s['group']} statement={s['statement']} "
        f"line={s['line']} label=ow" for entry_id in (s["a"], s["b"])]
    assert not any("580" in line for line in lines)  # ids only: no amount, no name


def test_the_confirmation_needs_no_more_than_the_route_itself(scoped, client, db_session, matched_alone):
    """The route is the owner's as a whole, so the confirming parameter asks for nothing further."""
    s = matched_alone
    body = {"entry_ids": [s["a"], s["other"]]}

    token = unconfirmed(client.post("/splits/merge", json=body, headers=OWNER))["confirm_token"]
    for headers in (READ, WRITE):
        denied = client.post("/splits/merge", json=body, params=confirming(token), headers=headers)
        assert (denied.status_code, denied.json()["message"]) == (403, "scope")
    assert client.post("/splits/merge", json=body, params=confirming(token), headers=OWNER).status_code == 201


def test_a_group_match_on_a_historical_statement_does_not_go_to_the_inbox(client, seed, db_session, run):
    """A statement before the account's live date writes no cases: the preview does not promise an inbox item."""
    card = _card(seed, db_session, live=False)
    a = seed.entry(card, "-300", day=DAY)
    b = seed.entry(card, "-280", day=DAY)
    db_session.commit()
    a_id, b_id = a.id, b.id
    group_id = merge(client, a_id, b_id).json()["group_id"]
    db_session.expire_all()
    stmt, _, _ = _submit(db_session, run, card, [_line(1, DAY, "測試餐廳", 580)])
    assert stmt.mode == "historical"
    assert [(c.entry_id, c.group_id) for c in _active(db_session, stmt.id)] == [(a_id, group_id), (b_id, group_id)]

    preview = unconfirmed(release(client, group_id))

    assert (preview["matches"][0]["group_level"], preview["matches"][0]["back_to_inbox"]) == (True, False)
    assert preview["back_to_inbox"] == 0
    assert release(client, group_id, confirmed=True).status_code == 200
    assert header(db_session, stmt.id) == (True, 0)
    rescan(db_session, stmt.id)
    assert _cases(db_session, stmt.id, "open") == []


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

def test_both_routes_need_the_admin_scope(scoped, client, seed, db_session):
    _, a, b = two(seed, db_session)
    body = {"entry_ids": [a, b]}

    assert client.post("/splits/merge", json=body).status_code == 401
    for headers in (READ, WRITE):
        denied = client.post("/splits/merge", json=body, headers=headers)
        assert (denied.status_code, denied.json()["message"]) == (403, "scope")
    merged = client.post("/splits/merge", json=body, headers=OWNER)
    assert merged.status_code == 201, merged.text
    group_id = merged.json()["group_id"]
    for headers in (READ, WRITE):
        denied = client.post(f"/splits/{group_id}/release", headers=headers)
        assert (denied.status_code, denied.json()["message"]) == (403, "scope")
    assert len(groups(db_session)) == 1
    assert client.post(f"/splits/{group_id}/release", headers=OWNER).status_code == 200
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


def test_merge_sees_a_match_that_commits_while_it_waits(pg_engine, seed, db_session, run):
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

    assert isinstance(result, CodedConflictError) and result.code == "matches_unconfirmed"
    assert groups(db_session) == [] and group_of(db_session, a) is None


def test_a_confirmed_merge_asks_again_when_a_match_on_another_statement_lands_while_it_waits(pg_engine, seed,
                                                                                            db_session, run):
    """The confirmed call takes the statement rows of the matches it read before any entry lock. A match on a
    statement it does not hold, committed while it waited for an entry, is not in the list the owner confirmed:
    409 `matches_unconfirmed` with both matches, a new code and `changed`, nothing written or released."""
    card, a, b = two(seed, db_session)
    other_card = _card(seed, db_session, "測試卡乙")
    seed.entry(other_card, "-90", day=DAY)
    db_session.commit()
    first, _, _ = _submit(db_session, run, card, [_line(1, DAY, "測試小館", 300)])  # the run matches entry a
    second, _, _ = _submit(db_session, run, other_card, [_line(1, DAY, "測試商店", 90)])
    assert [c.entry_id for c in _active(db_session, first.id)] == [a]
    (claim,) = _active(db_session, second.id)
    claim_id, other_line = claim.id, claim.line_id
    (seen,) = _active(db_session, first.id)
    previewed = code("merge", [a, b], [(first.id, seen.line_id, a, 0)])
    before = state(db_session)

    def claim_b(db):
        db.execute(select(LedgerEntry.id).where(LedgerEntry.id == b).with_for_update())
        db.execute(update(StatementCoverage).where(StatementCoverage.id == claim_id).values(entry_id=b))

    result = race(pg_engine, claim_b, lambda db: entry_grouping.merge_entries(
        db, [a, b], release_matches=True, confirm_token=previewed))

    assert isinstance(result, CodedConflictError) and result.code == "matches_unconfirmed"
    preview = json.loads(str(result)[len("matches_unconfirmed: "):])
    assert (preview["changed"], preview["count"]) == (True, 2)
    assert preview["confirm_token"] == code("merge", [a, b], [(first.id, seen.line_id, a, 0),
                                                              (second.id, other_line, b, 0)]) != previewed
    after = state(db_session)
    assert {k: v for k, v in after.items() if k != "statement_coverage"} == \
        {k: v for k, v in before.items() if k != "statement_coverage"}  # only the other transaction's claim moved
    assert [c.status for c in db_session.scalars(select(StatementCoverage).order_by(StatementCoverage.id))] == \
        ["active", "active"]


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


# --- a match that lands while the call waits: on a member, and on a fee child (review round 1, F1) ------------------
# A match can sit on a fee / discount child alone, and the child's row is not the member's: both routes lock the
# children after the members and before the read of the matches that decides the call.

def late(seed, db, run, route: str, target: str, held: bool) -> dict:
    """Two records (merged first for the release route), a fee child of the second, and a 90 the run matched to a
    statement line. `held`: the statement also prints a line the run matched to the first record (by itself, also
    inside the group, which the statement does not print whole), so the confirmed call holds that statement.
    `claim` is the other transaction: it holds the
    target row (the second record, or its child), as reconcile and the actions do before they claim, and moves
    the 90's match onto it."""
    card = _card(seed, db)
    first = seed.entry(card, "-300", day=DAY, name="測試晚餐")
    second = seed.entry(card, "-280", day=DAY, name="測試飲料")
    lone = seed.entry(card, "-90", day=DAY)
    db.commit()
    ids, lone_id, card_id = [first.id, second.id], lone.id, card.id
    group_id = None
    if route == "release":
        group_id = entry_grouping.merge_entries(db, ids).group_id
        db.commit()
    printed = [_line(1, DAY, "測試商店", 90)]
    if held:
        printed.append(_line(2, DAY, "測試餐廳", 300))
    stmt, lines, _ = _submit(db, run, card, printed)
    statement_id, line_ids = stmt.id, [line.id for line in lines]
    there = [(c.line_id, c.entry_id, c.group_id, c.match_kind) for c in _active(db, statement_id)]
    earlier = [(line_ids[1], ids[0], None, "auto")] if held else []
    assert sorted(there) == sorted([(line_ids[0], lone_id, None, "auto"), *earlier])
    child = seed.entry(card, "-9", kind="fee", day=DAY, parent_entry_id=ids[1])
    db.commit()
    target_id = child.id if target == "child" else ids[1]
    claim_id = db.scalar(select(StatementCoverage.id).where(StatementCoverage.entry_id == lone_id))

    def claim(match_kind="auto"):
        def run_claim(other):
            other.execute(select(LedgerEntry.id).where(LedgerEntry.id == target_id).with_for_update())
            other.execute(update(StatementCoverage).where(StatementCoverage.id == claim_id).values(
                entry_id=target_id, match_kind=match_kind, role="child" if target == "child" else "principal"))
        return run_claim

    def call(confirmed, token=None):
        asked = {"release_matches": confirmed, "confirm_token": token}
        if route == "release":
            return lambda other: entry_grouping.release_group(other, group_id, **asked)
        return lambda other: entry_grouping.merge_entries(other, ids, **asked)

    def code_of(*matched):
        """The code of this merge / release for the `(entry, line)` matches given."""
        rows = [(statement_id, line_id, entry_id, 0) for entry_id, line_id in matched]
        return code("release", group_id, rows) if route == "release" else code("merge", ids, rows)

    return {"ids": ids, "group": group_id, "target": target_id, "statement": statement_id, "card": card_id,
            "line": line_ids[0], "earlier": [(entry_id, line_id) for line_id, entry_id, _, _ in earlier],
            "claim": claim, "call": call, "code": code_of}


def grouped(db, s) -> bool:
    """The group as the call would leave it: written by a merge, gone after a release."""
    found = {group_of(db, entry_id) for entry_id in s["ids"]}
    return found != {None} if s["group"] is None else found == {None}


ROUTES_AND_TARGETS = [(route, target) for route in ("merge", "release") for target in ("member", "child")]


@pytest.mark.parametrize("route,target", ROUTES_AND_TARGETS)
def test_an_unconfirmed_call_previews_a_match_that_lands_while_it_waits(pg_engine, seed, db_session, run, route,
                                                                        target):
    s = late(seed, db_session, run, route, target, held=False)
    before = state(db_session)

    result = race(pg_engine, s["claim"](), s["call"](False))

    assert isinstance(result, CodedConflictError) and result.code == "matches_unconfirmed"
    preview = json.loads(str(result)[len("matches_unconfirmed: "):])
    assert [match["rows"] for match in preview["matches"]] == \
        [[{"entry_id": s["target"], "group_id": None, "child": "fee" if target == "child" else None}]]
    after = state(db_session)
    assert {k: v for k, v in after.items() if k != "statement_coverage"} == \
        {k: v for k, v in before.items() if k != "statement_coverage"}  # only the other transaction's claim moved
    assert not grouped(db_session, s)


@pytest.mark.parametrize("route,target", ROUTES_AND_TARGETS)
def test_a_confirmed_call_asks_again_on_a_late_match_of_a_statement_it_does_not_hold(pg_engine, seed, db_session,
                                                                                    run, route, target):
    """Nothing was matched when the call read first (it confirms the empty list), so it holds no statement: the
    match that landed meanwhile is not the list it confirmed. It is listed with a new code and `changed`, not
    released, and the call does not succeed past it either."""
    s = late(seed, db_session, run, route, target, held=False)

    result = race(pg_engine, s["claim"](), s["call"](True, s["code"]()))

    assert isinstance(result, CodedConflictError) and result.code == "matches_unconfirmed"
    preview = json.loads(str(result)[len("matches_unconfirmed: "):])
    assert (preview["changed"], preview["confirm_token"]) == (True, s["code"]((s["target"], s["line"])))
    assert [match["rows"] for match in preview["matches"]] == \
        [[{"entry_id": s["target"], "group_id": None, "child": "fee" if target == "child" else None}]]
    assert not grouped(db_session, s)
    assert [(c.entry_id, c.status) for c in db_session.scalars(select(StatementCoverage))] == \
        [(s["target"], "active")]


@pytest.mark.parametrize("route,target", ROUTES_AND_TARGETS)
def test_a_confirmed_call_releases_nothing_when_a_late_match_joins_the_list(pg_engine, seed, db_session, run,
                                                                           route, target):
    """The late match is on the statement the call already holds for the matches it read, so the call could
    release it. It was not in the list the owner confirmed: nothing is released, also not the match that was
    previewed, and the answer is the list as it is now with its code. Confirming that list releases both and the
    answer (which the route logs line by line) names both. No active match is left on a member or a child."""
    s = late(seed, db_session, run, route, target, held=True)
    before = {k: v for k, v in state(db_session).items() if k != "statement_coverage"}

    result = race(pg_engine, s["claim"](), s["call"](True, s["code"](*s["earlier"])))

    assert isinstance(result, CodedConflictError) and result.code == "matches_unconfirmed"
    preview = json.loads(str(result)[len("matches_unconfirmed: "):])
    assert (preview["changed"], preview["count"]) == (True, 2)
    assert preview["confirm_token"] == s["code"]((s["target"], s["line"]), *s["earlier"])
    assert {k: v for k, v in state(db_session).items() if k != "statement_coverage"} == before
    assert len(_active(db_session, s["statement"])) == 2 and not grouped(db_session, s)

    answer = s["call"](True, preview["confirm_token"])(db_session)
    db_session.commit()

    named = sorted((match["entry_id"], match["line_id"]) for match in answer.released_matches)
    assert named == sorted([(s["target"], s["line"]), *s["earlier"]])
    assert {match["statement_id"] for match in answer.released_matches} == {s["statement"]}
    assert grouped(db_session, s)
    assert _active(db_session, s["statement"]) == []
    assert header(db_session, s["statement"]) == (True, 0)


@pytest.mark.parametrize("route,target", ROUTES_AND_TARGETS)
def test_a_late_owner_match_refuses_the_confirmed_call(pg_engine, seed, db_session, run, route, target):
    """The match that landed is the owner's: nothing is released, also not the automatic matches read before."""
    s = late(seed, db_session, run, route, target, held=True)

    result = race(pg_engine, s["claim"]("manual"), s["call"](True, s["code"](*s["earlier"])))

    assert isinstance(result, CodedConflictError) and result.code == "statement_matched"
    detail = json.loads(str(result)[len("statement_matched: "):])
    assert [match["entry_id"] for match in detail["matches"]] == [s["target"]]
    assert detail["also_automatic"] == 1
    assert not grouped(db_session, s)
    db_session.expire_all()
    assert len(_active(db_session, s["statement"])) == 1 + len(s["earlier"])
    assert header(db_session, s["statement"])[0] is False


@pytest.fixture
def carried(seed, db_session, run):
    """A record its own statement matched gets a fee child afterwards, and a later statement of the card prints
    that fee. Reconciling the later statement reaches the child through the matched record (a carrier) and takes
    the child's row only, never the record's."""
    card, other_card = _card(seed, db_session), _card(seed, db_session, "測試卡乙")
    day, next_day = date(2026, 9, 30), date(2026, 10, 1)
    p = seed.entry(card, "-300", day=day)
    q = seed.entry(other_card, "-280", day=day)
    db_session.commit()
    p_id, q_id, card_id = p.id, q.id, card.id
    first, (line_p,), _ = _submit(db_session, run, card, [_line(1, day, "測試小館", 300)])
    later, (line_fee,), _ = _submit(db_session, run, card, [_line(1, next_day, "國外交易手續費", 9, "fee")],
                                    period=OCT)
    assert [c.entry_id for c in _active(db_session, first.id)] == [p_id] and _active(db_session, later.id) == []
    child = seed.entry(card, "-9", kind="fee", day=day, parent_entry_id=p_id)
    db_session.commit()
    return {"p": p_id, "q": q_id, "child": child.id, "card": card_id, "first": first.id, "later": later.id,
            "line_p": line_p.id, "line_fee": line_fee.id}


def test_a_confirmed_merge_asks_again_when_reconcile_claims_a_child_while_it_waits(pg_engine, db_session, carried):
    """The interleaving of the review, with the real reconcile: the later statement claims the fee child under
    the child's lock alone and has not committed when the merge reads the matches. The merge waits for the child,
    then finds a match that is not in the list it confirmed: 409 `matches_unconfirmed` with both, nothing
    written. Confirming that list releases both matches and names both."""
    s = carried
    ids = sorted([s["p"], s["q"]])
    previewed = code("merge", ids, [(s["first"], s["line_p"], s["p"], 0)])
    both = code("merge", ids, [(s["first"], s["line_p"], s["p"], 0), (s["later"], s["line_fee"], s["child"], 0)])
    before = state(db_session)

    result = race(pg_engine, lambda db: rec.reconcile(db, s["later"]),
                  lambda db: entry_grouping.merge_entries(db, [s["p"], s["q"]], release_matches=True,
                                                          confirm_token=previewed))

    assert isinstance(result, CodedConflictError) and result.code == "matches_unconfirmed"
    preview = json.loads(str(result)[len("matches_unconfirmed: "):])
    assert (preview["changed"], preview["count"], preview["confirm_token"]) == (True, 2, both)
    after = state(db_session)
    assert (after["ledger_entry"], after["entry_group"]) == (before["ledger_entry"], before["entry_group"])
    assert [c.entry_id for c in _active(db_session, s["first"])] == [s["p"]]
    assert [c.entry_id for c in _active(db_session, s["later"])] == [s["child"]]

    again = entry_grouping.merge_entries(db_session, [s["p"], s["q"]], release_matches=True, confirm_token=both)
    db_session.commit()

    assert again.released_matches == [
        {"entry_id": s["p"], "group_id": None, "account_id": s["card"], "statement_id": s["first"],
         "line_id": s["line_p"]},
        {"entry_id": s["child"], "group_id": None, "account_id": s["card"], "statement_id": s["later"],
         "line_id": s["line_fee"]}]
    assert _active(db_session, s["first"]) == [] and _active(db_session, s["later"]) == []
    assert group_of(db_session, s["p"]) == group_of(db_session, s["q"]) == again.group_id


def test_reconcile_yields_while_a_merge_holds_the_child(pg_engine, db_session, carried):
    """The other order: the merge holds the record and its fee child and has not committed. Reconcile takes the
    rows it claims without waiting, so the later statement answers `reconcile_busy` and claims nothing."""
    s = carried
    factory = sessionmaker(bind=pg_engine, autoflush=False)
    merging, reconciling = factory(), factory()
    try:
        entry_grouping.merge_entries(merging, [s["p"], s["q"]], release_matches=True, confirm_token=code(
            "merge", sorted([s["p"], s["q"]]), [(s["first"], s["line_p"], s["p"], 0)]))
        with pytest.raises(CodedConflictError) as busy:
            rec.reconcile(reconciling, s["later"])
        reconciling.rollback()
        merging.commit()
    finally:
        merging.close()
        reconciling.close()

    assert busy.value.code == "reconcile_busy"
    assert _active(db_session, s["later"]) == [] and group_of(db_session, s["p"]) is not None


# --- what a release writes on its members; the group-hint flag of the preview (review round 1) ----------------------

def test_release_lists_the_members_it_filled_and_writes_no_other_column(client, seed, db_session):
    """A release writes `group_id`, and `name` / `merchant` where the member's own is blank (None or spaces) and
    the group's is not. The answer lists exactly those writes; the description is answered, never copied."""
    card = _card(seed, db_session)
    kept = seed.entry(card, "-300", day=DAY, name="測試午餐", merchant="測試小館")
    spaces = seed.entry(card, "-120", day=DAY, name="  ", merchant="測試飲料店")
    bare = seed.entry(card, "-80", day=DAY, name="測試點心", merchant=None)
    db_session.commit()
    ids = [kept.id, spaces.id, bare.id]
    group_id = merge(client, *ids, name="測試聚餐", merchant="測試餐廳", description="測試說明").json()["group_id"]
    rows = {row["id"]: row for row in entries(db_session)}

    answer = release(client, group_id).json()

    assert answer["filled"] == [{"entry_id": ids[1], "fields": ["name"]}, {"entry_id": ids[2], "fields": ["merchant"]}]
    after = {row["id"]: row for row in entries(db_session)}
    changed = {entry_id: {key for key in after[entry_id] if after[entry_id][key] != rows[entry_id][key]}
               for entry_id in ids}  # `entries` leaves out `group_id` and `updated_at`, which every member gets
    assert changed == {ids[0]: set(), ids[1]: {"name"}, ids[2]: {"merchant"}}
    assert db_session.scalar(select(func.count()).select_from(LedgerEntry).where(
        LedgerEntry.group_id.is_not(None))) == 0
    assert (after[ids[1]]["name"], after[ids[2]]["merchant"]) == ("測試聚餐", "測試餐廳")
    assert {row["description"] for row in after.values()} == {None}


def test_release_of_a_group_without_a_name_fills_nothing(client, seed, db_session):
    card = _card(seed, db_session)
    a = seed.entry(card, "-300", day=DAY, name=None, merchant=None)
    b = seed.entry(card, "-120", day=DAY, name=None, merchant=None)
    db_session.commit()
    group_id = merge(client, a.id, b.id).json()["group_id"]

    answer = release(client, group_id).json()

    assert (answer["name"], answer["merchant"], answer["filled"]) == (None, None, [])


def hinted(client, seed, db, run, amounts, days=(), fee=False) -> dict:
    """The preview of releasing a group of these records that a live statement prints as one line."""
    card = _card(seed, db)
    days = list(days) or [DAY] * len(amounts)
    members = [seed.entry(card, f"-{amount}", day=day).id for amount, day in zip(amounts, days)]
    total = sum(amounts)
    if fee:
        seed.entry(card, "-9", kind="fee", day=days[0], parent_entry_id=members[0])
        total += 9
    db.commit()
    group_id = merge(client, *members).json()["group_id"]
    db.expire_all()
    stmt, _, _ = _submit(db, run, card, [_line(1, days[0], "測試餐廳", total)])
    assert {c.group_id for c in _active(db, stmt.id)} == {group_id}
    return unconfirmed(release(client, group_id))


@pytest.mark.parametrize("shape,flag", [
    ({"amounts": (300, 280)}, False),  # two records of one day: the inbox may offer to put them together again
    ({"amounts": (300, 280, 150)}, False),
    ({"amounts": (300, 280, 150, 70)}, True),  # four: more than the inbox lists as one set
    ({"amounts": (300, 280), "days": (DAY, DAY + timedelta(days=1))}, True),  # two entry dates
    ({"amounts": (300, 280), "fee": True}, True),  # a member with a fee child is not offered
])
def test_the_preview_says_when_the_inbox_cannot_offer_the_group_again(client, seed, db_session, run, shape, flag):
    preview = hinted(client, seed, db_session, run, **shape)

    (match,) = preview["matches"]
    assert (match["group_level"], match["back_to_inbox"], match["no_group_hint"]) == (True, True, flag)
    assert (preview["back_to_inbox"], preview["no_group_hint"]) == (1, int(flag))
