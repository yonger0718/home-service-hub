"""#509: a purchase MOZE already booked a reward for keeps its link to that rule, and the old reward row is deleted
only by the owner after a server-side preview.

A MOZE-era reward row is a `reward` entry booked for a purchase under a rule with no accrual pointing at it. The
engine skips a rule only where such a row exists for the same (purchase, rule); moving the link to another rule
would price the purchase again and book the reward twice. So every write that would remove such a link answers
409 `moze_reward_booked`, and `DELETE /entries/{id}` on the row answers 409 `moze_reward_unconfirmed` (the preview)
until the owner confirms with `?moze_reward=true` (admin scope). Fixtures are fictional."""

import json
import logging
import re
import uuid
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.orm import sessionmaker

from app import auth
from app.models import EntryGroup, EntryRewardRule, LedgerEntry, RewardAccrual
from app.services import entry_write_service, reward_engine, reward_posting
from tests.integration.statement_fixtures import _card, _line, _submit, run  # noqa: F401

DAY = date(2026, 3, 5)
BOOKED = date(2026, 4, 1)
ADMIN = {"Authorization": "Bearer adm-token"}
WRITE = {"Authorization": "Bearer wr-token"}
SPA = {"Authorization": "Bearer spa-token"}
READ = {"Authorization": "Bearer rd-token"}


@pytest.fixture(autouse=True)
def after_cutover(monkeypatch):
    """MOZE rows are editable only after cutover; production runs with the flag on."""
    monkeypatch.setenv("ACCOUNTING_IMPORT_LOCKED", "true")


@pytest.fixture
def scoped(monkeypatch):
    monkeypatch.setenv(auth.TOKENS_ENV, "adm:adm-token,wr:wr-token,spa:spa-token,rd:rd-token")
    monkeypatch.setenv(auth.SCOPES_ENV, "adm=read,write,admin; wr=read,write; spa=legacy; rd=read")


class Case:
    """A MOZE purchase of 3,000 on a test card linked to rule 甲, with the 200 points MOZE booked for it."""

    def __init__(self, seed, db, *, cap=None, group=None):
        self.card = seed.account("測試卡", is_credit=True, closing_day=15)
        self.points = seed.account("測試點數")
        self.old = points_rule(seed, self.card, "規則甲", self.points, total_cap=cap)
        self.new = points_rule(seed, self.card, "規則乙", self.points)
        self.purchase = seed.entry(self.card, "-3000", day=DAY, source="moze_backup", moze_id="0000-P1", name="測試消費")
        db.add(EntryRewardRule(entry_id=self.purchase.id, rule_id=self.old.id))
        self.reward = moze_reward(seed, self.points, self.purchase, self.old, "200", "0000-R1", group=group)
        db.commit()
        self.ids = (self.purchase.id, self.reward.id, self.old.id, self.new.id)


def points_rule(seed, card, name, points, **extra):
    """A 1 % rule of the card that pays into the points account."""
    rule = seed.rule(card, name, **extra)
    rule.reward_account_id = points.id
    seed.db.flush()
    return rule


def moze_reward(seed, account, purchase, rule, amount, moze_id, *, group=None, **extra):
    return seed.entry(account, amount, kind="reward", day=BOOKED, source="moze_backup", moze_id=moze_id,
                      name="測試回饋", reward_source_entry_id=purchase.id, reward_rule_id=rule.id,
                      group_id=group.id if group is not None else None, **extra)


def body(account_id, *rule_ids, **fields) -> dict:
    out = {"account_id": account_id, "kind": "expense", "amount": "3000", "entry_date": DAY.isoformat(),
           "reward_rule_ids": list(rule_ids)}
    out.update(fields)
    return out


def links(db, entry_id) -> set[int]:
    db.expire_all()
    return set(db.scalars(select(EntryRewardRule.rule_id).where(EntryRewardRule.entry_id == entry_id)))


def accruals(db, entry_id) -> list[tuple]:
    db.expire_all()
    return [(a.rule_id, a.state, a.amount) for a in db.scalars(
        select(RewardAccrual).where(RewardAccrual.source_entry_id == entry_id).order_by(RewardAccrual.id))]


def booked(response) -> list[dict]:
    """The reward rows a 409 `moze_reward_booked` names."""
    assert response.status_code == 409, response.text
    code, _, detail = response.json()["message"].partition(": ")
    assert code == "moze_reward_booked", response.text
    return json.loads(detail)["rewards"]


def preview(response) -> dict:
    """The preview a 409 `moze_reward_unconfirmed` carries."""
    assert response.status_code == 409, response.text
    code, _, detail = response.json()["message"].partition(": ")
    assert code == "moze_reward_unconfirmed", response.text
    return json.loads(detail)


def reward_ids(db) -> list[int]:
    db.expire_all()
    return list(db.scalars(select(LedgerEntry.id).where(LedgerEntry.kind == "reward").order_by(LedgerEntry.id)))


PREVIEW = "/entries/{}/moze-reward-delete-preview"
STATE_TABLES = {"ledger_entry": "id", "entry_reward_rule": "entry_id, rule_id", "entry_group": "id",
                "reward_accrual": "id", "statement_coverage": "id"}


def stored(db) -> dict[str, list[str]]:
    """Every row of the tables a reward delete can touch, as text: equal before and after = nothing was written
    (rows, rule links, groups, review and `reward_posted` flags, accrual states and windows)."""
    db.expire_all()
    return {table: list(db.scalars(text(f"SELECT t::text FROM {table} t ORDER BY {order}")))
            for table, order in STATE_TABLES.items()}


@pytest.fixture
def written(pg_engine):
    """`with written() as sent:` lists every statement sent to the database inside the block, on any connection,
    that is not a SELECT (a `SELECT … FOR UPDATE` is a lock, not a write). `sent == []` = the request issued no
    INSERT / UPDATE / DELETE at all, which a snapshot of the tables cannot tell from a write that was rolled back."""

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


def refused_alone(response, *named: int) -> None:
    """409 `reward_not_alone` whose detail names the other rows."""
    assert response.status_code == 409, response.text
    code, _, detail = response.json()["message"].partition(": ")
    assert code == "reward_not_alone", response.text
    assert set(map(str, named)) <= set(re.findall(r"\d+", detail)), detail


# --- (a) a write that would remove the booked rule's link is refused, on every path that writes links ------------


def test_put_entry_swapping_the_booked_rule_is_refused_and_writes_nothing(client, seed, db_session):
    case = Case(seed, db_session)
    purchase_id, reward_id, old, new = case.ids

    refused = client.put(f"/entries/{purchase_id}", json=body(case.card.id, new, name="改過的名稱"))

    assert booked(refused) == [{"entry_id": reward_id, "rule_id": old}]
    assert links(db_session, purchase_id) == {old}
    stored = db_session.get(LedgerEntry, purchase_id)
    assert (stored.name, stored.source) == ("測試消費", "moze_backup")  # the whole request rolled back
    assert accruals(db_session, purchase_id) == []
    assert reward_ids(db_session) == [reward_id]


def test_put_entry_with_the_links_unchanged_saves_and_prices_nothing_again(client, seed, db_session):
    case = Case(seed, db_session)
    purchase_id, reward_id, old, _ = case.ids

    saved = client.put(f"/entries/{purchase_id}", json=body(case.card.id, old, name="改過的名稱", amount="3200"))

    assert saved.status_code == 200, saved.text
    assert links(db_session, purchase_id) == {old}
    assert accruals(db_session, purchase_id) == []  # the engine still skips 規則甲: MOZE booked it
    assert reward_ids(db_session) == [reward_id]


def test_put_entry_without_the_rule_field_keeps_the_link_and_an_empty_list_is_refused(client, seed, db_session):
    """An update that does not send `reward_rule_ids` keeps the stored links, so it removes none and is no rule
    change. An empty list (or another rule) that the caller did send is one, and is refused as before."""
    case = Case(seed, db_session)
    purchase_id, reward_id, old, new = case.ids
    payload = body(case.card.id, name="改過的名稱", amount="3200")
    del payload["reward_rule_ids"]

    saved = client.put(f"/entries/{purchase_id}", json=payload)

    assert saved.status_code == 200, saved.text
    assert links(db_session, purchase_id) == {old}
    assert accruals(db_session, purchase_id) == []  # the engine still skips 規則甲: MOZE booked it
    assert reward_ids(db_session) == [reward_id]

    for sent in ([], [new]):
        refused = client.put(f"/entries/{purchase_id}", json={**payload, "reward_rule_ids": sent})
        assert booked(refused) == [{"entry_id": reward_id, "rule_id": old}]
        assert links(db_session, purchase_id) == {old}


def test_moving_the_purchase_to_another_card_is_the_same_refusal(client, seed, db_session):
    case = Case(seed, db_session)
    purchase_id, reward_id, old, _ = case.ids
    other = seed.account("別張測試卡", is_credit=True, closing_day=15)
    other_rule = seed.rule(other, "別卡規則")
    db_session.commit()

    refused = client.put(f"/entries/{purchase_id}", json=body(other.id, other_rule.id))

    assert booked(refused) == [{"entry_id": reward_id, "rule_id": old}]
    db_session.expire_all()
    assert db_session.get(LedgerEntry, purchase_id).account_id == case.card.id


def test_link_only_put_is_refused_in_one_step_and_in_two(client, seed, db_session):
    case = Case(seed, db_session)
    purchase_id, reward_id, old, new = case.ids
    put = lambda ids: client.put(f"/entries/{purchase_id}/reward-rules", json={"reward_rule_ids": ids})  # noqa: E731

    assert booked(put([new])) == [{"entry_id": reward_id, "rule_id": old}]
    assert booked(put([])) == [{"entry_id": reward_id, "rule_id": old}]  # "remove 甲 first, add 乙 later": step one
    assert links(db_session, purchase_id) == {old}
    assert accruals(db_session, purchase_id) == []


def test_adding_a_rule_beside_the_booked_one_is_allowed_and_prices_only_the_new_rule(client, seed, db_session):
    case = Case(seed, db_session)
    purchase_id, reward_id, old, new = case.ids

    # #585: adding a second rule to a MOZE-era purchase requires confirmation before creating its first accrual
    unconfirmed = client.put(f"/entries/{purchase_id}/reward-rules", json={"reward_rule_ids": [old, new]})
    assert unconfirmed.status_code == 409, unconfirmed.text
    assert unconfirmed.json()["message"].startswith("first_reward_unconfirmed: ")
    assert links(db_session, purchase_id) == {old}
    assert accruals(db_session, purchase_id) == []

    added = client.put(
        f"/entries/{purchase_id}/reward-rules",
        params={"confirm_first_reward": "true",
                "first_reward_token": json.loads(unconfirmed.json()["message"].split(": ", 1)[1])["first_reward_token"]},
        json={"reward_rule_ids": [old, new]},
    )

    assert added.status_code == 200, added.text
    assert links(db_session, purchase_id) == {old, new}
    assert accruals(db_session, purchase_id) == [(new, "estimated", Decimal("30.0000"))]
    assert reward_ids(db_session) == [reward_id]
    # the added rule has no MOZE row, so taking it off again is an ordinary edit
    removed = client.put(f"/entries/{purchase_id}/reward-rules", json={"reward_rule_ids": [old]})
    assert removed.status_code == 200, removed.text
    assert accruals(db_session, purchase_id) == []


def test_a_purchase_without_a_moze_reward_changes_rules_as_before(client, seed, db_session):
    case = Case(seed, db_session)
    _, _, old, new = case.ids
    plain = seed.entry(case.card, "-1000", day=DAY, source="moze_backup", moze_id="0000-P2")
    db_session.add(EntryRewardRule(entry_id=plain.id, rule_id=old))
    db_session.commit()
    plain_id = plain.id

    swapped = client.put(f"/entries/{plain_id}", json=body(case.card.id, new, amount="1000"))

    assert swapped.status_code == 200, swapped.text
    assert links(db_session, plain_id) == {new}
    assert accruals(db_session, plain_id) == [(new, "estimated", Decimal("10.0000"))]


def test_an_engine_reward_row_does_not_block_the_rule_change(client, seed, db_session):
    """Only a row without an accrual blocks: a posted engine row is the reward_posted flow (unchanged)."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    old, new = seed.rule(card, "規則甲"), seed.rule(card, "規則乙")
    db_session.commit()
    entry_id = client.post("/entries", json=body(card.id, old.id)).json()["id"]
    accrual = db_session.scalar(select(RewardAccrual).where(RewardAccrual.source_entry_id == entry_id))
    reward = seed.entry(card, "30", kind="reward", day=BOOKED, source="rule", reward_source_entry_id=entry_id,
                        reward_rule_id=old.id)
    accrual.state, accrual.ledger_entry_id = "posted", reward.id
    db_session.commit()

    swapped = client.put(f"/entries/{entry_id}/reward-rules", json={"reward_rule_ids": [new.id]})

    assert swapped.status_code == 200, swapped.text
    assert swapped.json()["review_reason"] == "reward_posted"


def _split_case(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    points = seed.account("測試點數")
    old, new = seed.rule(card, "規則甲"), seed.rule(card, "規則乙")
    db_session.commit()
    member = lambda amount, **f: {"account_id": card.id, "kind": "expense", "amount": amount, **f}  # noqa: E731
    created = client.post("/splits", json={"entry_date": DAY.isoformat(), "members": [member("60"), member("40")]})
    assert created.status_code == 201, created.text
    first, second = created.json()["member_ids"]
    db_session.add(EntryRewardRule(entry_id=first, rule_id=old.id))
    reward = moze_reward(seed, points, db_session.get(LedgerEntry, first), old, "6", "0000-R1")
    db_session.commit()
    return created.json()["group_id"], first, second, reward.id, old.id, new.id, member


def test_split_member_update_swapping_the_booked_rule_is_refused(client, seed, db_session):
    group_id, first, second, reward_id, old, new, member = _split_case(client, seed, db_session)
    put = lambda rules: client.put(f"/splits/{group_id}", json={"entry_date": DAY.isoformat(), "members": [  # noqa: E731
        member("70", id=first, reward_rule_ids=rules), member("40", id=second)]})

    assert booked(put([new])) == [{"entry_id": reward_id, "rule_id": old}]
    db_session.expire_all()
    assert db_session.get(LedgerEntry, first).amount == Decimal("-60.0000")  # the member's amount rolled back too
    assert links(db_session, first) == {old}

    kept = put([old])
    assert kept.status_code == 200, kept.text
    assert db_session.get(LedgerEntry, first).amount == Decimal("-70.0000")
    assert links(db_session, first) == {old} and accruals(db_session, first) == []


def test_convert_to_split_dropping_the_booked_rule_is_refused(client, seed, db_session):
    case = Case(seed, db_session)
    purchase_id, reward_id, old, new = case.ids
    member = lambda amount, **f: {"account_id": case.card.id, "kind": "expense", "amount": amount, **f}  # noqa: E731
    put = lambda rules: client.put(f"/entries/{purchase_id}/split", json={"entry_date": DAY.isoformat(), "members": [  # noqa: E731
        member("2000", id=purchase_id, reward_rule_ids=rules), member("1000")]})

    assert booked(put([new])) == [{"entry_id": reward_id, "rule_id": old}]
    db_session.expire_all()
    assert db_session.get(LedgerEntry, purchase_id).group_id is None
    assert db_session.scalar(select(EntryGroup.id)) is None

    kept = put([old])
    assert kept.status_code == 200, kept.text
    assert links(db_session, purchase_id) == {old} and accruals(db_session, purchase_id) == []


def test_split_member_that_does_not_send_the_field_keeps_the_booked_rule(client, seed, db_session):
    """Not sending `reward_rule_ids` keeps the links, so it removes none: the update saves; `[]` is refused."""
    group_id, first, second, reward_id, old, _, member = _split_case(client, seed, db_session)
    put = lambda **f: client.put(f"/splits/{group_id}", json={"entry_date": DAY.isoformat(), "members": [  # noqa: E731
        member("70", id=first, **f), member("40", id=second)]})

    saved = put()
    assert saved.status_code == 200, saved.text
    assert db_session.get(LedgerEntry, first).amount == Decimal("-70.0000")
    assert links(db_session, first) == {old} and accruals(db_session, first) == []
    assert booked(put(reward_rule_ids=[])) == [{"entry_id": reward_id, "rule_id": old}]


def test_converted_entry_that_does_not_send_the_field_keeps_the_booked_rule(client, seed, db_session):
    case = Case(seed, db_session)
    purchase_id, case_reward, case_old, _ = case.ids
    own = lambda amount, **f: {"account_id": case.card.id, "kind": "expense", "amount": amount, **f}  # noqa: E731
    convert = lambda **f: client.put(f"/entries/{purchase_id}/split", json={  # noqa: E731
        "entry_date": DAY.isoformat(), "members": [own("2000", id=purchase_id, **f), own("1000", reward_rule_ids=[])]})

    assert booked(convert(reward_rule_ids=[])) == [{"entry_id": case_reward, "rule_id": case_old}]
    converted = convert()
    assert converted.status_code == 200, converted.text
    assert links(db_session, purchase_id) == {case_old} and accruals(db_session, purchase_id) == []


def test_transfer_update_dropping_the_booked_rule_of_its_out_leg_is_refused(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    wallet, points = seed.account("測試錢包"), seed.account("測試點數")
    old, new = seed.rule(card, "規則甲"), seed.rule(card, "規則乙")
    db_session.commit()
    payload = {"from_account_id": card.id, "to_account_id": wallet.id, "out_amount": "3000",
               "entry_date": DAY.isoformat()}
    created = client.post("/transfers", json=payload)
    assert created.status_code == 201, created.text
    out_id, group = created.json()["out_entry_id"], created.json()["transfer_group_id"]
    db_session.add(EntryRewardRule(entry_id=out_id, rule_id=old.id))
    reward = moze_reward(seed, points, db_session.get(LedgerEntry, out_id), old, "30", "0000-R1")
    db_session.commit()
    reward_id = reward.id

    refused = client.put(f"/transfers/{group}", json={**payload, "out_amount": "2500", "reward_rule_ids": [new.id]})

    assert booked(refused) == [{"entry_id": reward_id, "rule_id": old.id}]
    db_session.expire_all()
    assert db_session.get(LedgerEntry, out_id).amount == Decimal("-3000.0000")
    kept = client.put(f"/transfers/{group}", json={**payload, "out_amount": "2500", "reward_rule_ids": [old.id]})
    assert kept.status_code == 200, kept.text
    omitted = client.put(f"/transfers/{group}", json={**payload, "out_amount": "2400"})  # not sent: the link stays
    assert omitted.status_code == 200, omitted.text
    assert links(db_session, out_id) == {old.id}
    cleared = client.put(f"/transfers/{group}", json={**payload, "out_amount": "2400", "reward_rule_ids": []})
    assert booked(cleared) == [{"entry_id": reward_id, "rule_id": old.id}]
    assert links(db_session, out_id) == {old.id} and accruals(db_session, out_id) == []


def test_only_the_rules_with_a_booked_row_are_named(client, seed, db_session):
    """Two MOZE rows under two rules (a basic rule plus a bonus): the refusal names the ones being removed."""
    case = Case(seed, db_session)
    purchase_id, reward_id, old, new = case.ids
    bonus = points_rule(seed, case.card, "規則丙", case.points)
    db_session.add(EntryRewardRule(entry_id=purchase_id, rule_id=bonus.id))
    second = moze_reward(seed, case.points, case.purchase, bonus, "150", "0000-R2")
    db_session.commit()
    second_id, bonus_id = second.id, bonus.id
    put = lambda ids: client.put(f"/entries/{purchase_id}/reward-rules", json={"reward_rule_ids": ids})  # noqa: E731

    assert booked(put([old, new])) == [{"entry_id": second_id, "rule_id": bonus_id}]
    assert booked(put([new])) == [{"entry_id": reward_id, "rule_id": old}, {"entry_id": second_id, "rule_id": bonus_id}]


def test_the_detail_lists_the_booked_rows_and_marks_the_reward_row(client, seed, db_session):
    case = Case(seed, db_session)
    purchase_id, reward_id, old, _ = case.ids
    unruled = seed.entry(case.points, "5", kind="reward", day=BOOKED, source="moze_backup", moze_id="0000-R9",
                         reward_source_entry_id=purchase_id)  # MOZE lost its rule: blocks nothing
    db_session.commit()

    purchase = client.get(f"/entries/{purchase_id}").json()
    assert purchase["moze_rewards"] == [{"entry_id": reward_id, "rule_id": old}]
    assert purchase["moze_reward"] is False
    assert client.get(f"/entries/{reward_id}").json()["moze_reward"] is True
    assert client.get(f"/entries/{unruled.id}").json()["moze_reward"] is False


# --- (b) the owner deletes the MOZE-era reward row: preview first, then the confirmed delete ---------------------


def test_unconfirmed_delete_answers_the_preview_and_writes_nothing(client, seed, db_session):
    case = Case(seed, db_session)
    purchase_id, reward_id, old, _ = case.ids

    shown = preview(client.delete(f"/entries/{reward_id}"))

    assert shown == {
        "count": 1,
        "rows": [{"id": reward_id, "role": "entry", "kind": "reward", "name": "測試回饋", "amount": "200.0000",
                  "currency": "TWD", "account_id": case.points.id, "account_name": "測試點數",
                  "entry_date": BOOKED.isoformat()}],
        "purchase": {"id": purchase_id, "name": "測試消費", "merchant": None, "amount": "-3000.0000",
                     "currency": "TWD", "entry_date": DAY.isoformat()},
        "rule": {"id": old, "name": "規則甲"},
        "unlink": True, "linked": True, "others_remaining": 0, "group": None, "cascade": False,
    }
    assert reward_ids(db_session) == [reward_id]
    assert links(db_session, purchase_id) == {old}


def test_confirmed_delete_removes_the_row_and_the_link_then_the_new_rule_is_the_only_reward(
        client, seed, db_session, caplog, monkeypatch):
    from app.routers import entries as entries_router

    case = Case(seed, db_session)
    purchase_id, reward_id, old, new = case.ids
    monkeypatch.setattr(entries_router.logger, "disabled", False)  # alembic's fileConfig disables earlier loggers

    with caplog.at_level(logging.INFO, logger="app.routers.entries"):
        deleted = client.delete(f"/entries/{reward_id}", params={"moze_reward": "true"})

    assert deleted.status_code == 200, deleted.text
    assert [(row["id"], row["role"], row["kind"], row["amount"]) for row in deleted.json()["deleted"]] == [
        (reward_id, "entry", "reward", "200.0000")]
    assert deleted.json()["unlinked"] == {"entry_id": purchase_id, "rule_id": old}
    assert reward_ids(db_session) == []
    assert links(db_session, purchase_id) == set()
    (line,) = [record.getMessage() for record in caplog.records if "moze reward deleted" in record.getMessage()]
    assert f"reward={reward_id} purchase={purchase_id} rule={old} unlinked=True" in line
    assert "200" not in line  # ids only, never an amount

    # the second step of the two: the owner attaches the new rule, and only that one is priced
    swapped = client.put(f"/entries/{purchase_id}/reward-rules", json={"reward_rule_ids": [new]})
    assert swapped.status_code == 200, swapped.text
    assert accruals(db_session, purchase_id) == [(new, "estimated", Decimal("30.0000"))]
    assert client.get(f"/entries/{purchase_id}").json()["moze_rewards"] == []


def test_the_new_reward_of_an_old_purchase_posts_on_the_rule_date_of_the_purchase_window(client, seed, db_session):
    """Design note checked by test: an `after_window` rule dates the new reward from the purchase's own window, so
    for an old purchase the posting date is already past and the daily job books the row on that past date."""
    case = Case(seed, db_session)
    purchase_id, reward_id, _, new = case.ids
    assert client.delete(f"/entries/{reward_id}", params={"moze_reward": "true"}).status_code == 200
    assert client.put(f"/entries/{purchase_id}/reward-rules", json={"reward_rule_ids": [new]}).status_code == 200
    db_session.expire_all()
    accrual = db_session.scalar(select(RewardAccrual).where(RewardAccrual.source_entry_id == purchase_id))
    assert (accrual.window_start, accrual.window_end, accrual.post_on) == (
        date(2026, 2, 16), date(2026, 3, 15), date(2026, 3, 15))  # closing day 15: the window of 03-05

    assert reward_posting.post_due_accrual(db_session, accrual.id, date(2026, 12, 27)) == "posted"
    db_session.commit()

    row = db_session.get(LedgerEntry, accrual.ledger_entry_id)
    assert (row.entry_date, row.amount, row.account_id) == (date(2026, 3, 15), Decimal("30.0000"), case.points.id)


def test_confirming_needs_the_admin_scope(client, seed, db_session, scoped):
    case = Case(seed, db_session)
    purchase_id, reward_id, old, _ = case.ids

    assert preview(client.delete(f"/entries/{reward_id}", headers=WRITE))["count"] == 1  # write may look
    forbidden = client.delete(f"/entries/{reward_id}", headers=WRITE, params={"moze_reward": "true"})
    assert forbidden.status_code == 403, forbidden.text
    assert reward_ids(db_session) == [reward_id] and links(db_session, purchase_id) == {old}

    assert client.delete(f"/entries/{reward_id}", headers=ADMIN, params={"moze_reward": "true"}).status_code == 200
    assert reward_ids(db_session) == []


def test_the_spa_token_confirms(client, seed, db_session, scoped):
    case = Case(seed, db_session)
    _, reward_id, _, _ = case.ids

    assert client.delete(f"/entries/{reward_id}", headers=SPA, params={"moze_reward": "true"}).status_code == 200


def test_the_cutover_lock_comes_before_the_preview(client, seed, db_session, monkeypatch):
    case = Case(seed, db_session)
    _, reward_id, _, _ = case.ids
    monkeypatch.delenv("ACCOUNTING_IMPORT_LOCKED")

    for params in ({}, {"moze_reward": "true"}):
        locked = client.delete(f"/entries/{reward_id}", params=params)
        assert locked.status_code == 409 and locked.json()["message"] == "locked_until_cutover"
    assert reward_ids(db_session) == [reward_id]


@pytest.mark.parametrize("shape", ["no_purchase", "no_rule", "statement_row", "manual_row"])
def test_other_reward_rows_without_an_accrual_stay_refused(client, seed, db_session, shape):
    case = Case(seed, db_session)
    purchase_id, _, old, _ = case.ids
    fields = {
        "no_purchase": {"source": "moze_backup", "moze_id": "0000-R5", "reward_rule_id": old},
        "no_rule": {"source": "moze_backup", "moze_id": "0000-R5", "reward_source_entry_id": purchase_id},
        "statement_row": {"source": "statement"},
        "manual_row": {"source": "manual"},
    }[shape]
    row = seed.entry(case.points, "30", kind="reward", day=BOOKED, **fields)
    db_session.commit()
    row_id = row.id

    for params in ({}, {"moze_reward": "true"}):
        refused = client.delete(f"/entries/{row_id}", params=params)
        assert refused.status_code == 409, refused.text
        assert refused.json()["message"].startswith("reward_not_deletable: ")
    assert row_id in reward_ids(db_session)


@pytest.mark.parametrize("claim", ["entry", "group"])
def test_a_row_a_statement_line_is_matched_to_stays_refused(client, seed, db_session, run, claim):  # noqa: F811
    from app.models import StatementCoverage

    card = _card(seed, db_session)
    old = seed.rule(card, "規則甲")
    purchase = seed.entry(card, "-3000", day=DAY, source="moze_backup", moze_id="0000-P1")
    db_session.add(EntryRewardRule(entry_id=purchase.id, rule_id=old.id))
    group = seed.group("reward_claim", moze_id="0000-G1")
    reward = moze_reward(seed, card, purchase, old, "30", "0000-R1", group=group)
    db_session.commit()
    reward_id, group_id = reward.id, group.id
    stmt, (line,), _ = _submit(db_session, run, card, [_line(1, BOOKED, "回饋入帳", -30, "reward")])
    target = {"entry_id": reward_id} if claim == "entry" else {"group_id": group_id}
    db_session.execute(text("UPDATE statement_coverage SET status = 'stale' WHERE status = 'active'"))
    db_session.add(StatementCoverage(statement_id=stmt.id, line_id=line.id, event_id=line.event_id, role="principal",
                                     match_rule="owner", match_kind="manual", status="active",
                                     snapshot={"flow": "30.0000"}, **target))
    db_session.commit()

    for params in ({}, {"moze_reward": "true"}):
        refused = client.delete(f"/entries/{reward_id}", params=params)
        assert refused.status_code == 409, refused.text
        assert refused.json()["message"].startswith("reward_not_deletable: a statement line is matched")
    shown = client.get(PREVIEW.format(reward_id))  # the read-only preview refuses the same way
    assert shown.status_code == 409 and shown.json()["message"].startswith("reward_not_deletable: a statement line")
    assert reward_id in reward_ids(db_session)


def test_a_row_in_a_reward_claim_group_is_deleted_and_the_emptied_group_goes(client, seed, db_session):
    group = seed.group("reward_claim", moze_id="0000-G1", name="測試回饋入帳")
    case = Case(seed, db_session, group=group)
    purchase_id, reward_id, old, _ = case.ids
    other = seed.entry(case.points, "80", kind="reward", day=BOOKED, source="moze_backup", moze_id="0000-R2",
                       group_id=group.id)
    db_session.commit()
    group_id, other_id = group.id, other.id

    assert preview(client.delete(f"/entries/{reward_id}"))["group"] == {
        "id": group_id, "kind": "reward_claim", "members_left": 1}
    assert client.delete(f"/entries/{reward_id}", params={"moze_reward": "true"}).status_code == 200

    db_session.expire_all()
    assert reward_ids(db_session) == [other_id]
    assert db_session.get(EntryGroup, group_id) is not None  # one member left: the group stays
    assert db_session.get(LedgerEntry, other_id).group_id == group_id
    assert links(db_session, purchase_id) == set()

    # the last member of a group: the group row goes with it (existing behaviour of every delete)
    last_group = seed.group("reward_claim", moze_id="0000-G2")
    purchase = seed.entry(case.card, "-500", day=DAY, source="moze_backup", moze_id="0000-P3")
    db_session.add(EntryRewardRule(entry_id=purchase.id, rule_id=old))
    last = moze_reward(seed, case.points, purchase, case.old, "5", "0000-R3", group=last_group)
    db_session.commit()
    last_id, last_group_id = last.id, last_group.id
    assert preview(client.delete(f"/entries/{last_id}"))["group"]["members_left"] == 0
    assert client.delete(f"/entries/{last_id}", params={"moze_reward": "true"}).status_code == 200
    db_session.expire_all()
    assert db_session.get(EntryGroup, last_group_id) is None


def test_the_window_cap_is_given_back_to_the_estimated_accruals(client, seed, db_session):
    """The MOZE row counts as cap use of its purchase's window; once it is gone the window is recomputed."""
    case = Case(seed, db_session, cap=Decimal("210"))
    _, reward_id, old, _ = case.ids
    created = client.post("/entries", json=body(case.card.id, old, amount="5000"))  # 1 % = 50, cap leaves 10
    assert created.status_code == 201, created.text
    other_id = created.json()["id"]
    assert accruals(db_session, other_id) == [(old, "estimated", Decimal("10.0000"))]

    assert client.delete(f"/entries/{reward_id}", params={"moze_reward": "true"}).status_code == 200

    assert accruals(db_session, other_id) == [(old, "estimated", Decimal("50.0000"))]


def test_a_purchase_no_longer_linked_to_the_rule_keeps_its_links(client, seed, db_session):
    """MOZE booked the reward but the purchase carries no link to that rule: the row goes, nothing is unlinked."""
    case = Case(seed, db_session)
    purchase_id, reward_id, old, new = case.ids
    db_session.execute(text("DELETE FROM entry_reward_rule WHERE entry_id = :id"), {"id": purchase_id})
    db_session.add(EntryRewardRule(entry_id=purchase_id, rule_id=new))
    db_session.commit()

    shown = preview(client.delete(f"/entries/{reward_id}"))
    assert (shown["linked"], shown["unlink"]) == (False, False)
    deleted = client.delete(f"/entries/{reward_id}", params={"moze_reward": "true"})

    assert deleted.status_code == 200 and deleted.json()["unlinked"] is None
    assert links(db_session, purchase_id) == {new}


def test_a_preview_gone_stale_still_deletes_only_the_row_in_the_url(client, seed, db_session):
    """Between the preview and the confirmation another MOZE row of the purchase appears and the previewed row's
    amount changes: the confirmed call removes the one row it names, and answers with what it removed."""
    case = Case(seed, db_session)
    purchase_id, reward_id, old, _ = case.ids
    assert preview(client.delete(f"/entries/{reward_id}"))["rows"][0]["amount"] == "200.0000"
    bonus = points_rule(seed, case.card, "規則丙", case.points)
    db_session.add(EntryRewardRule(entry_id=purchase_id, rule_id=bonus.id))
    second = moze_reward(seed, case.points, case.purchase, bonus, "150", "0000-R2")
    db_session.get(LedgerEntry, reward_id).amount = Decimal("250")
    db_session.commit()
    second_id, bonus_id = second.id, bonus.id

    deleted = client.delete(f"/entries/{reward_id}", params={"moze_reward": "true"})

    assert deleted.status_code == 200, deleted.text
    assert [(row["id"], row["amount"]) for row in deleted.json()["deleted"]] == [(reward_id, "250.0000")]
    assert reward_ids(db_session) == [second_id]
    assert links(db_session, purchase_id) == {bonus_id}  # the other rule's link and row are untouched


def test_a_child_on_another_account_is_listed_and_needs_both_confirmations(client, seed, db_session):
    case = Case(seed, db_session)
    _, reward_id, _, _ = case.ids
    fee = seed.entry(case.card, "-1", kind="fee", day=BOOKED, parent_entry_id=reward_id, source="moze_backup",
                     moze_id="0000-F1")
    db_session.commit()
    fee_id = fee.id

    shown = preview(client.delete(f"/entries/{reward_id}"))
    assert (shown["count"], shown["cascade"]) == (2, True)
    assert [(row["id"], row["role"], row["amount"]) for row in shown["rows"]] == [
        (reward_id, "entry", "200.0000"), (fee_id, "child", "-1.0000")]

    half = client.delete(f"/entries/{reward_id}", params={"moze_reward": "true"})
    assert half.status_code == 409 and half.json()["message"].startswith("cascade_unconfirmed")
    assert reward_ids(db_session) == [reward_id]
    both = client.delete(f"/entries/{reward_id}", params={"moze_reward": "true", "cascade": "true"})
    assert both.status_code == 200, both.text
    assert [row["id"] for row in both.json()["deleted"]] == [reward_id, fee_id]


def test_an_engine_reward_row_is_deleted_as_before_without_the_parameter(client, seed, db_session):
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    rule = seed.rule(card, "規則甲")
    db_session.commit()
    entry_id = client.post("/entries", json=body(card.id, rule.id)).json()["id"]
    accrual = db_session.scalar(select(RewardAccrual).where(RewardAccrual.source_entry_id == entry_id))
    assert reward_posting.post_accrual(db_session, accrual.id, on=BOOKED) == "posted"
    db_session.commit()
    reward_id = accrual.ledger_entry_id
    assert client.get(f"/entries/{reward_id}").json()["moze_reward"] is False

    deleted = client.delete(f"/entries/{reward_id}")

    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["unlinked"] is None
    assert links(db_session, entry_id) == {rule.id}  # an engine row's delete forfeits the accrual, the link stays
    assert accruals(db_session, entry_id) == [(rule.id, "forfeited", Decimal("30.0000"))]


@pytest.fixture
def no_pair_index(pg_engine, db_session):
    """A database whose migration skipped `ux_ledger_entry_reward_source_rule` (it does when duplicate
    (purchase, rule) pairs exist): only there can two MOZE-era rows share a purchase and a rule."""
    index = "ux_ledger_entry_reward_source_rule"
    with pg_engine.begin() as conn:
        conn.execute(text(f"DROP INDEX {index}"))
    try:
        yield
    finally:
        db_session.rollback()
        with pg_engine.begin() as conn:
            conn.execute(text("DELETE FROM statement_coverage"))
            conn.execute(text("DELETE FROM reward_accrual"))
            conn.execute(text("UPDATE ledger_entry SET reward_source_entry_id = NULL"))
            conn.execute(text(
                f"CREATE UNIQUE INDEX {index} ON ledger_entry (reward_source_entry_id, reward_rule_id) "
                "WHERE reward_source_entry_id IS NOT NULL AND reward_rule_id IS NOT NULL"))


def test_the_link_stays_until_the_last_row_of_the_same_purchase_and_rule_is_deleted(
        client, seed, db_session, no_pair_index):
    case = Case(seed, db_session)
    purchase_id, reward_id, old, _ = case.ids
    twin = moze_reward(seed, case.points, case.purchase, case.old, "40", "0000-R2")
    db_session.commit()
    twin_id = twin.id

    shown = preview(client.delete(f"/entries/{reward_id}"))
    assert (shown["count"], shown["others_remaining"], shown["unlink"]) == (1, 1, False)
    first = client.delete(f"/entries/{reward_id}", params={"moze_reward": "true"})
    assert first.status_code == 200 and first.json()["unlinked"] is None
    assert links(db_session, purchase_id) == {old}  # the twin still books 規則甲: the engine keeps skipping it
    assert booked(client.put(f"/entries/{purchase_id}/reward-rules", json={"reward_rule_ids": []})) == [
        {"entry_id": twin_id, "rule_id": old}]

    last = preview(client.delete(f"/entries/{twin_id}"))
    assert (last["others_remaining"], last["unlink"]) == (0, True)
    second = client.delete(f"/entries/{twin_id}", params={"moze_reward": "true"})
    assert second.json()["unlinked"] == {"entry_id": purchase_id, "rule_id": old}
    assert links(db_session, purchase_id) == set()


def test_delete_entry_keeps_refusing_without_the_confirmation(seed, db_session):
    """The service function the other callers use (`delete_entry`) never confirms."""
    case = Case(seed, db_session)
    _, reward_id, _, _ = case.ids

    with pytest.raises(entry_write_service.CodedConflictError) as refused:
        entry_write_service.delete_entry(db_session, reward_id)

    assert refused.value.code == "moze_reward_unconfirmed"


# --- review of #509: a reward row never goes with another row's delete, and the preview has its own read-only route


def test_a_moze_reward_that_shares_a_transfer_with_another_reward_is_refused_and_nothing_is_written(
        client, seed, db_session, written):
    """Two MOZE-era reward rows of different purchases under one `transfer_group_id` (the backup import pairs the
    two records of a MOZE transfer without looking at their kind): deleting one would take the other with it,
    unchecked and with its rule link left behind."""
    case = Case(seed, db_session)
    _, reward_id, _, new = case.ids
    other = seed.entry(case.card, "-900", day=DAY, source="moze_backup", moze_id="0000-P2", name="測試消費二")
    db_session.add(EntryRewardRule(entry_id=other.id, rule_id=new))
    second = moze_reward(seed, case.points, other, case.new, "9", "0000-R2")
    case.reward.transfer_group_id = second.transfer_group_id = uuid.uuid4()
    db_session.commit()
    second_id = second.id
    before = stored(db_session)

    with written() as sent:
        refused_alone(client.delete(f"/entries/{reward_id}"), second_id)  # no preview that under-reports
        refused_alone(client.delete(f"/entries/{reward_id}", params={"moze_reward": "true"}), second_id)
        refused_alone(
            client.delete(f"/entries/{reward_id}", params={"moze_reward": "true", "cascade": "true"}), second_id)
        refused_alone(client.get(PREVIEW.format(reward_id)), second_id)
        refused_alone(client.delete(f"/entries/{second_id}", params={"moze_reward": "true"}), reward_id)

    assert sent == []
    assert stored(db_session) == before


@pytest.mark.parametrize("shape", ["transfer_leg", "child"])
def test_a_delete_that_would_take_a_moze_reward_along_is_refused_and_nothing_is_written(
        client, seed, db_session, written, shape):
    """The reverse: the row asked for is an ordinary one, and a no-accrual reward row is among the rows that would
    go with it (the other leg of its transfer, or its child). That row would skip the preview and the admin
    confirmation, and its purchase would keep a link the engine no longer skips."""
    case = Case(seed, db_session)
    _, reward_id, _, _ = case.ids
    plain = seed.entry(case.card, "-50", day=BOOKED, name="測試轉出")
    if shape == "transfer_leg":
        plain.transfer_group_id = case.reward.transfer_group_id = uuid.uuid4()
    else:
        case.reward.parent_entry_id = plain.id
    db_session.commit()
    plain_id = plain.id
    before = stored(db_session)

    with written() as sent:
        for params in ({}, {"cascade": "true"}, {"moze_reward": "true", "cascade": "true"}):
            refused_alone(client.delete(f"/entries/{plain_id}", params=params), reward_id)
        # the preview route has nothing to show for a row that is no reward row: its own code, not the delete's
        no_preview = client.get(PREVIEW.format(plain_id))

    assert no_preview.status_code == 409 and no_preview.json()["message"].startswith("not_moze_reward: ")
    assert sent == []
    assert stored(db_session) == before


def test_a_delete_that_would_take_an_engine_reward_along_is_refused_and_its_accrual_stays_posted(
        client, seed, db_session, written):
    """The same hole on the engine side: an engine reward row deleted as another row's transfer leg would lose its
    ledger row while its accrual stays `posted` (never forfeited, the purchase's flag never cleared)."""
    card = seed.account("測試卡", is_credit=True, closing_day=15)
    rule = seed.rule(card, "規則甲")
    db_session.commit()
    entry_id = client.post("/entries", json=body(card.id, rule.id)).json()["id"]
    accrual = db_session.scalar(select(RewardAccrual).where(RewardAccrual.source_entry_id == entry_id))
    assert reward_posting.post_accrual(db_session, accrual.id, on=BOOKED) == "posted"
    reward_id = accrual.ledger_entry_id
    plain = seed.entry(card, "-50", day=BOOKED, name="測試轉出")
    plain.transfer_group_id = db_session.get(LedgerEntry, reward_id).transfer_group_id = uuid.uuid4()
    db_session.commit()
    plain_id = plain.id
    before = stored(db_session)

    with written() as sent:
        refused_alone(client.delete(f"/entries/{plain_id}"), reward_id)

    assert sent == []
    assert stored(db_session) == before
    assert accruals(db_session, entry_id) == [(rule.id, "posted", Decimal("30.0000"))]


def test_an_engine_reward_that_shares_a_transfer_with_another_reward_is_refused_before_any_write(
        client, seed, db_session, written):
    """The row in the URL is a posted engine reward row whose purchase carries the `reward_posted` flag, and a
    second reward row shares its transfer. The delete locks the purchase and the accrual window, then refuses:
    the flag is cleared with the forfeit, when the delete goes ahead, not while the locks are taken. Once the
    other row is out of the transfer the same delete clears the flag and forfeits as it always did."""
    case = Case(seed, db_session)
    _, moze_id, _, new = case.ids
    purchase_id = client.post("/entries", json=body(case.card.id, new)).json()["id"]
    accrual = db_session.scalar(select(RewardAccrual).where(RewardAccrual.source_entry_id == purchase_id))
    assert reward_posting.post_accrual(db_session, accrual.id, on=BOOKED) == "posted"
    reward_id = accrual.ledger_entry_id
    db_session.commit()
    edited = client.put(f"/entries/{purchase_id}", json=body(case.card.id, new, amount="2000"))
    assert edited.status_code == 200, edited.text
    assert (edited.json()["needs_review"], edited.json()["review_reason"]) == (True, "reward_posted")
    db_session.get(LedgerEntry, reward_id).transfer_group_id = case.reward.transfer_group_id = uuid.uuid4()
    db_session.commit()
    before = stored(db_session)

    with written() as sent:
        refused_alone(client.delete(f"/entries/{reward_id}"), moze_id)
        refused_alone(client.delete(f"/entries/{reward_id}", params={"cascade": "true"}), moze_id)

    assert sent == []  # not even the flag's UPDATE: the locks are SELECT … FOR UPDATE
    assert stored(db_session) == before
    assert accruals(db_session, purchase_id) == [(new, "posted", Decimal("30.0000"))]

    db_session.get(LedgerEntry, moze_id).transfer_group_id = None
    db_session.commit()
    assert client.delete(f"/entries/{reward_id}").status_code == 200
    purchase = db_session.get(LedgerEntry, purchase_id)
    db_session.refresh(purchase)
    assert (purchase.needs_review, purchase.review_reason) == (False, None)
    assert accruals(db_session, purchase_id) == [(new, "forfeited", Decimal("30.0000"))]
    assert reward_ids(db_session) == [moze_id]


def test_the_preview_route_answers_the_body_of_the_unconfirmed_delete_and_writes_nothing(
        client, seed, db_session, scoped, written):
    case = Case(seed, db_session)
    purchase_id, reward_id, old, _ = case.ids
    fee = seed.entry(case.card, "-1", kind="fee", day=BOOKED, parent_entry_id=reward_id, source="moze_backup",
                     moze_id="0000-F1")
    db_session.commit()
    fee_id = fee.id
    before = stored(db_session)

    with written() as sent:
        shown = client.get(PREVIEW.format(reward_id), headers=READ)  # the read scope is enough
        unconfirmed = client.delete(f"/entries/{reward_id}", headers=WRITE)

    assert sent == []
    assert shown.status_code == 200, shown.text
    assert shown.json() == preview(unconfirmed)
    assert (shown.json()["count"], shown.json()["cascade"], shown.json()["unlink"]) == (2, True, True)
    assert [(row["id"], row["role"], row["kind"], row["amount"]) for row in shown.json()["rows"]] == [
        (reward_id, "entry", "reward", "200.0000"), (fee_id, "child", "fee", "-1.0000")]
    assert shown.json()["purchase"]["id"] == purchase_id and shown.json()["rule"] == {"id": old, "name": "規則甲"}
    assert stored(db_session) == before


@pytest.mark.parametrize("row", ["engine_reward", "expense", "no_rule", "manual_reward"])
def test_the_preview_route_never_deletes_whatever_the_row_is(client, seed, db_session, written, row):
    """The app's dialog reads this route, not a bare DELETE: on a row that is no deletable MOZE-era reward row it
    answers a coded 409 and the row stays, also where the bare DELETE would delete it (an engine reward row, an
    ordinary entry)."""
    case = Case(seed, db_session)
    purchase_id, _, _, _ = case.ids
    code = "reward_not_deletable"
    if row == "engine_reward":
        made = client.post("/entries", json=body(case.card.id, case.new.id)).json()["id"]
        accrual = db_session.scalar(select(RewardAccrual).where(RewardAccrual.source_entry_id == made))
        assert reward_posting.post_accrual(db_session, accrual.id, on=BOOKED) == "posted"
        target, code = accrual.ledger_entry_id, "not_moze_reward"
    elif row == "expense":
        target, code = seed.entry(case.card, "-50", day=BOOKED, name="測試支出").id, "not_moze_reward"
    elif row == "no_rule":
        target = seed.entry(case.points, "30", kind="reward", day=BOOKED, source="moze_backup", moze_id="0000-R5",
                            reward_source_entry_id=purchase_id).id
    else:
        target = seed.entry(case.points, "30", kind="reward", day=BOOKED, source="manual").id
    db_session.commit()
    before = stored(db_session)

    with written() as sent:
        refused = client.get(PREVIEW.format(target))

    assert sent == []
    assert refused.status_code == 409, refused.text
    assert refused.json()["message"].startswith(f"{code}: "), refused.text
    assert stored(db_session) == before


def test_the_preview_route_keeps_the_cutover_lock_and_the_404(client, seed, db_session, monkeypatch):
    case = Case(seed, db_session)
    _, reward_id, _, _ = case.ids

    assert client.get(PREVIEW.format(reward_id + 1000)).status_code == 404
    monkeypatch.delenv("ACCOUNTING_IMPORT_LOCKED")
    locked = client.get(PREVIEW.format(reward_id))
    assert locked.status_code == 409 and locked.json()["message"] == "locked_until_cutover"
    assert reward_ids(db_session) == [reward_id]


@pytest.mark.parametrize("gone", ["purchase", "rule", "row"])
@pytest.mark.parametrize("moment", ["after_the_row_is_read", "after_the_plan_is_read"])
def test_the_preview_route_answers_a_code_when_a_row_goes_while_it_reads(
        client, seed, db_session, pg_engine, monkeypatch, written, moment, gone):
    """The route takes no lock, so another transaction can commit between two of its reads. Reproduced without
    threads: the first call of one of the functions the route calls after it read the row (`is_moze_reward`, its
    next read, or `affected_set`, after the plan) first runs the other transaction in a second session and commits
    it, then goes on. The purchase deleted meanwhile, or the rule removed, is a 409 `retry` (it was a 500); the row
    itself deleted with its confirmation meanwhile is a 404 (it was a 200 with `count` 0)."""
    case = Case(seed, db_session)
    purchase_id, reward_id, old, _ = case.ids
    module, name = {"after_the_row_is_read": (reward_engine, "is_moze_reward"),
                    "after_the_plan_is_read": (entry_write_service, "affected_set")}[moment]
    real, ran = getattr(module, name), []

    def other_transaction_first(*args, **kwargs):
        if not ran:
            ran.append(gone)
            with sessionmaker(bind=pg_engine, autoflush=False)() as other:
                if gone == "purchase":
                    entry_write_service.delete_entry(other, purchase_id)
                elif gone == "rule":  # no route removes a rule a reward row names; the guard is for a repair by hand
                    other.execute(text("UPDATE ledger_entry SET reward_rule_id = NULL WHERE reward_rule_id = :r"),
                                  {"r": old})
                    other.execute(text("DELETE FROM entry_reward_rule WHERE rule_id = :r"), {"r": old})
                    other.execute(text("DELETE FROM reward_rule WHERE id = :r"), {"r": old})
                else:
                    entry_write_service.delete_entry_result(other, reward_id, moze_reward=True)
                other.commit()
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, other_transaction_first)

    answered = client.get(PREVIEW.format(reward_id))

    assert ran == [gone]
    if gone == "row":
        assert answered.status_code == 404, answered.text
        assert reward_ids(db_session) == []
        return
    assert answered.status_code == 409 and answered.json()["message"].startswith("retry: "), answered.text
    with written() as sent:
        again = client.get(PREVIEW.format(reward_id))  # read again: the row is no deletable MOZE-era row any more
    assert again.status_code == 409 and again.json()["message"].startswith("reward_not_deletable: "), again.text
    assert sent == []
    assert reward_ids(db_session) == [reward_id]
