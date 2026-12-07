"""entry_grouping (group existing entries into a split, §2): the preflight refuses with `not_groupable: <reason>` and
writes nothing; a join sets `group_id` and nothing else; ungroup restores exactly. Synthetic data only."""
import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, inspect, select

from app.models import (
    CoverageDirty, Einvoice, EinvoiceLink, EntryGroup, LedgerEntry, RewardAccrual, StatementCoverage,
)
from app.services import entry_grouping
from app.services.errors import ValidationError
from app.services.reconciliation_actions.base import NotRevertable
from tests.integration.statement_fixtures import _card, _line, _submit, run  # noqa: F401  (run is a fixture)

DAY = date(2026, 9, 5)


def _fresh(db, model, pk):
    db.expire_all()
    return db.get(model, pk)


def _refuse(db, fn):
    with pytest.raises(ValidationError) as info:
        fn()
    db.rollback()
    return info.value


def _count(db, model) -> int:
    return db.scalar(select(func.count()).select_from(model))


def _columns(entry: LedgerEntry) -> dict:
    return {c.key: getattr(entry, c.key) for c in inspect(LedgerEntry).column_attrs}


def _two(seed, db, **second):
    card = _card(seed, db)
    a = seed.entry(card, "-300", day=DAY, name="午餐組合", merchant="示範小館")
    b = seed.entry(card, "-120", day=DAY, name="飲料", merchant="示範飲料", **second)
    db.commit()
    return card, a, b


# --- the join writes nothing but the link --------------------------------------------------------------------------

def test_group_entries_links_the_members_and_changes_nothing_else(seed, db_session):
    card = _card(seed, db_session)
    friend = seed.counterparty("示範友人")
    a = seed.entry(card, "-300", day=DAY, name="午餐組合", merchant="示範小館", tags=["聚餐"])
    b = seed.entry(card, "-1500", kind="receivable", day=DAY, name="代墊", merchant="示範店", counterparty_id=friend.id,
                   original_amount="-7500", original_currency="JPY")
    seed.entry(card, "500", kind="receivable", day=DAY, counterparty_id=friend.id, is_settlement=True,
               settles_entry_id=b.id)
    db_session.commit()
    a_id, b_id = a.id, b.id
    before = {e.id: _columns(e) for e in (a, b)}
    accruals = _count(db_session, RewardAccrual)

    group = entry_grouping.group_entries(db_session, [b_id, a_id])
    db_session.commit()

    assert (group.kind, group.name, group.merchant, group.description) == ("split", "午餐組合", "示範小館", None)
    for entry_id in (a_id, b_id):
        entry = _fresh(db_session, LedgerEntry, entry_id)
        after = _columns(entry)
        assert {k for k in after if after[k] != before[entry_id][k]} <= {"group_id", "updated_at"}
        assert entry.group_id == group.id
    assert _count(db_session, RewardAccrual) == accruals


def test_group_entries_marks_the_rows_dirty_when_tracking_is_on(dirty_on, seed, db_session):
    _, a, b = _two(seed, db_session)
    a_id, b_id = a.id, b.id
    last = db_session.scalar(select(func.coalesce(func.max(CoverageDirty.id), 0)))

    group = entry_grouping.group_entries(db_session, [a_id, b_id])
    db_session.commit()

    rows = db_session.execute(select(CoverageDirty).where(CoverageDirty.id > last)).scalars().all()
    assert {(r.kind, r.row_id) for r in rows} == {("entry", a_id), ("entry", b_id), ("group", group.id)}


# --- refusals ------------------------------------------------------------------------------------------------------

def _transfer_leg(seed, db, card, a):
    other = seed.account("轉入戶")
    pair = uuid.uuid4()
    leg = seed.entry(card, "-100", kind="transfer_out", day=DAY, transfer_group_id=pair)
    seed.entry(other, "100", kind="transfer_in", day=DAY, transfer_group_id=pair)
    return leg


def _fee_child(seed, db, card, a):
    parent = seed.entry(card, "-90", day=DAY)
    return seed.entry(card, "-9", kind="fee", day=DAY, parent_entry_id=parent.id)


def _with_fee_child(seed, db, card, a):
    other = seed.entry(card, "-90", day=DAY)
    seed.entry(card, "-9", kind="fee", day=DAY, parent_entry_id=other.id)
    return other


def _listed_by_a_posted_period(seed, db, card, a):
    other = seed.entry(card, "-90", day=DAY)
    definition = seed.definition([seed.line("expense", card, "90")], name="示範訂閱")
    seed.instance(definition, 1, DAY, status="posted", entries=[other])
    return other


def _reward_row(seed, db, card, a):
    return seed.entry(card, "3", kind="reward", day=DAY)


def _covered(seed, db, card, a):
    other = seed.entry(card, "-90", day=DAY)
    db.commit()
    stmt, (line,), _ = _submit(db, db.info["run"], card, [_line(1, DAY, "示範店", 90)])
    return other


@pytest.mark.parametrize("make, reason", [
    (lambda seed, db, card, a: seed.entry(card, "-1", day=DAY, group_id=seed.group().id), "grouped"),
    (_fee_child, "child"),
    (_transfer_leg, "transfer"),
    (_with_fee_child, "children"),
    (_listed_by_a_posted_period, "scheduled"),
    (_reward_row, "reward"),
    (_covered, "covered"),
])
def test_group_entries_refuses(seed, db_session, run, make, reason):
    db_session.info["run"] = run
    card = _card(seed, db_session)
    a = seed.entry(card, "-300", day=DAY)
    other = make(seed, db_session, card, a)
    db_session.commit()
    a_id, other_id = a.id, other.id
    groups = _count(db_session, EntryGroup)
    if reason == "covered":
        db_session.expire_all()
        assert db_session.scalar(select(func.count()).select_from(StatementCoverage).where(
            StatementCoverage.entry_id == other_id, StatementCoverage.status == "active")) == 1

    exc = _refuse(db_session, lambda: entry_grouping.group_entries(db_session, [a_id, other_id]))

    assert exc.code == "not_groupable" and exc.message.startswith(f"not_groupable: {reason}: entry {other_id}")
    assert _count(db_session, EntryGroup) == groups
    assert _fresh(db_session, LedgerEntry, a_id).group_id is None


def test_group_entries_refuses_a_scheduled_source(seed, db_session):
    card = _card(seed, db_session)
    a = seed.entry(card, "-300", day=DAY)
    other = seed.entry(card, "-90", day=DAY, source="schedule")
    db_session.commit()
    exc = _refuse(db_session, lambda: entry_grouping.group_entries(db_session, [a.id, other.id]))
    assert exc.message.startswith("not_groupable: scheduled")


def test_group_entries_refuses_too_few_or_repeated_ids(seed, db_session):
    _, a, b = _two(seed, db_session)
    a_id, b_id = a.id, b.id
    for ids in ([a_id], [a_id, a_id], [a_id, b_id + 1000]):
        exc = _refuse(db_session, lambda ids=ids: entry_grouping.group_entries(db_session, ids))
        assert exc.field == "entry_ids" and not getattr(exc, "code", None)
    assert _count(db_session, EntryGroup) == 0


def test_group_entries_accepts_a_settled_receivable(seed, db_session):
    card = _card(seed, db_session)
    friend = seed.counterparty("示範友人")
    lent = seed.entry(card, "-300", kind="receivable", day=DAY, counterparty_id=friend.id)
    seed.entry(card, "100", kind="receivable", day=DAY, counterparty_id=friend.id, is_settlement=True,
               settles_entry_id=lent.id)
    other = seed.entry(card, "-50", day=DAY)
    db_session.commit()

    group = entry_grouping.group_entries(db_session, [lent.id, other.id])
    db_session.commit()

    assert _fresh(db_session, LedgerEntry, lent.id).group_id == group.id


# --- ungroup -------------------------------------------------------------------------------------------------------

def test_ungroup_restores_and_refuses_a_changed_group(seed, db_session):
    card, a, b = _two(seed, db_session)
    a_id, b_id = a.id, b.id
    group_id = entry_grouping.group_entries(db_session, [a_id, b_id]).id
    db_session.commit()

    entry_grouping.ungroup_entries(db_session, group_id, [b_id, a_id])
    db_session.commit()

    assert _fresh(db_session, LedgerEntry, a_id).group_id is None
    assert _fresh(db_session, LedgerEntry, b_id).group_id is None
    assert db_session.get(EntryGroup, group_id) is None

    again = entry_grouping.group_entries(db_session, [a_id, b_id]).id
    third = seed.entry(card, "-5", day=DAY, group_id=again)
    db_session.commit()
    with pytest.raises(NotRevertable):
        entry_grouping.ungroup_entries(db_session, again, [a_id, b_id])
    db_session.rollback()
    assert db_session.get(EntryGroup, again) is not None
    assert _fresh(db_session, LedgerEntry, third.id).group_id == again


def test_ungroup_refuses_a_group_an_einvoice_is_linked_to(seed, db_session):
    """The link's `group_id` is ON DELETE CASCADE and no snapshot holds links: deleting the group would drop it."""
    _, a, b = _two(seed, db_session)
    a_id, b_id = a.id, b.id
    group_id = entry_grouping.group_entries(db_session, [a_id, b_id]).id
    invoice = Einvoice(number="ZZ00000042", issue_date=DAY, period="11509", seller_name="示範小館",
                       total_amount=Decimal("420"), status_raw="開立", source_drive_id="drive-fake-1", state="linked")
    db_session.add(invoice)
    db_session.flush()
    db_session.add(EinvoiceLink(invoice_id=invoice.id, group_id=group_id, linked_by="owner"))
    db_session.commit()

    with pytest.raises(NotRevertable):
        entry_grouping.ungroup_entries(db_session, group_id, [a_id, b_id])
    db_session.rollback()

    assert db_session.get(EntryGroup, group_id) is not None
    assert _fresh(db_session, LedgerEntry, a_id).group_id == group_id
    assert db_session.scalar(select(func.count()).select_from(EinvoiceLink).where(EinvoiceLink.group_id == group_id)) == 1
