"""E-invoice owner actions, seller mutes, preferences and the runbook dismiss (spec §5, §7.5-§7.7, §8, §14).
Synthetic data only."""
import queue
import threading
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app import auth
from app.models import Einvoice, EinvoiceLink, EinvoiceSellerMute, LedgerEntry
from app.services import einvoice_matcher, einvoice_service
from app.services.entry_write_service import delete_entries_cascade, dissolve_group
from app.services.errors import CodedConflictError
from tests.helpers import _import, wait_until_blocked
from tests.integration.einvoice_fixtures import enable, import_, invoice


@pytest.fixture(autouse=True)
def _reconciliation_on(monkeypatch):
    monkeypatch.setenv(auth.FEATURE_ENV, "true")


D = date(2026, 10, 5)


def _row(db, number="AB00000001") -> Einvoice:
    db.expire_all()
    return db.execute(select(Einvoice).where(Einvoice.number == number)).scalars().one()


def _state(db, number="AB00000001") -> tuple[str, str | None]:
    row = _row(db, number)
    return row.state, row.dismiss_reason


def _link(db, number="AB00000001") -> EinvoiceLink | None:
    return db.get(EinvoiceLink, _row(db, number).id)


def _links(db) -> int:
    db.expire_all()
    return db.scalar(select(func.count()).select_from(EinvoiceLink))


def _stamp(db, entry_id) -> str | None:
    db.expire_all()
    return db.get(LedgerEntry, entry_id).invoice_number


def _set_state(db, number, state, reason=None, **extra):
    row = _row(db, number)
    row.state, row.dismiss_reason = state, reason
    for k, v in extra.items():
        setattr(row, k, v)
    db.commit()
    return row


def _match(client) -> dict:
    res = client.post("/einvoices/match")
    assert res.status_code == 200, res.text
    return res.json()


def _post(client, number, action, body=None, *, status=200, db=None):
    invoice_id = _row(db, number).id
    res = client.post(f"/einvoices/{invoice_id}/{action}", json=body)
    assert res.status_code == status, res.text
    return res.json()


def _conflict(res, code):
    assert res.status_code == 409, res.text
    assert res.json()["message"] == code, res.text


def _auto_linked(client, db, seed, day=D) -> LedgerEntry:
    """Invoice AB00000001 (2026-10-05, 120) auto-linked to a fresh -120 entry dated `day`."""
    entry = seed.entry(seed.account("A"), "-120", day=day)
    db.commit()
    enable(client)
    assert import_(client, invoice())["match"]["linked"] == 1
    assert _link(db).entry_id == entry.id and _stamp(db, entry.id) == "AB00000001"
    return entry


# --- link -----------------------------------------------------------------------------------------------------

def test_owner_link_any_state_but_void(client, db_session, seed):
    import_(client, invoice(), invoice(number="AB00000002"), invoice(number="AB00000003", status="作廢"))
    a = seed.account("A")
    e1 = seed.entry(a, "-999", day=date(2026, 9, 20))
    e2 = seed.entry(a, "-888", day=date(2026, 9, 21))
    e3 = seed.entry(a, "-777", day=date(2026, 9, 22))
    db_session.commit()
    _set_state(db_session, "AB00000002", "dismissed", "owner")

    out = _post(client, "AB00000001", "link", {"entry_id": e1.id}, db=db_session)
    assert out == {"id": _row(db_session).id, "state": "linked", "dismiss_reason": None, "linked_by": "owner",
                   "entry_id": e1.id, "group_id": None}
    assert _stamp(db_session, e1.id) == "AB00000001"

    out = _post(client, "AB00000002", "link", {"entry_id": e2.id}, db=db_session)
    assert (out["state"], out["dismiss_reason"], out["linked_by"]) == ("linked", None, "owner")

    assert _row(db_session, "AB00000003").state == "void"
    res = client.post(f"/einvoices/{_row(db_session, 'AB00000003').id}/link", json={"entry_id": e3.id})
    _conflict(res, "einvoice_void")
    assert _stamp(db_session, e3.id) is None and _links(db_session) == 2


def test_link_body_needs_exactly_one_target(client, db_session, seed):
    import_(client, invoice())
    invoice_id = _row(db_session).id
    for body in ({}, {"entry_id": 1, "group_id": 1}):
        res = client.post(f"/einvoices/{invoice_id}/link", json=body)
        assert res.status_code == 422 and "target" in res.text, res.text
    assert client.post("/einvoices/999999/link", json={"entry_id": 1}).status_code == 404


def test_link_refuses_ineligible_target(client, db_session, seed):
    import_(client, invoice(), invoice(number="AB00000091", total="5", items=(("品項", "5"),)),
            invoice(number="AB00000092", total="6", items=(("品項", "6"),)))
    a = seed.account("A")
    income = seed.entry(a, "120", kind="income", day=D)
    parent = seed.entry(a, "-999", day=D)
    child = seed.entry(a, "-120", day=D, parent_entry_id=parent.id)
    stamped = seed.entry(a, "-120", day=D, invoice_number="AB00000009")
    taken = seed.entry(a, "-5", day=D)
    g = seed.group()
    member = seed.entry(a, "-100", day=D, group_id=g.id)
    seed.entry(a, "-20", day=D, group_id=g.id)
    db_session.add(EinvoiceLink(invoice_id=_row(db_session, "AB00000091").id, entry_id=taken.id, linked_by="owner"))
    db_session.add(EinvoiceLink(invoice_id=_row(db_session, "AB00000092").id, group_id=g.id, linked_by="owner"))
    db_session.commit()
    _set_state(db_session, "AB00000091", "linked")
    _set_state(db_session, "AB00000092", "linked")
    invoice_id = _row(db_session).id
    for target in (income, child, stamped, taken, member):
        _conflict(client.post(f"/einvoices/{invoice_id}/link", json={"entry_id": target.id}), "target_ineligible")
    assert _state(db_session) == ("unmatched", None) and _links(db_session) == 2


def _link_tuples(db) -> tuple[int, int, int]:
    """(inserted, updated, deleted) rows of einvoice_link as this backend counts them, pending stats included."""
    row = db.execute(text("SELECT n_tup_ins, n_tup_upd, n_tup_del FROM pg_stat_xact_user_tables "
                          "WHERE relname = 'einvoice_link'")).one()
    return tuple(row)


def test_relink_in_place_keeps_linked_and_next_run_leaves_it(client, db_session, seed):
    a_entry = _auto_linked(client, db_session, seed)
    b_entry = seed.entry(seed.account("B"), "-500", day=date(2026, 9, 2))
    db_session.commit()
    linked_at = _link(db_session).linked_at

    invoice_id = _row(db_session).id
    # The service runs in this test's transaction; a backend flushes pending table stats only between transactions,
    # so the delta of the einvoice_link counters inside one transaction is exactly what link() did.
    before, out = _link_tuples(db_session), einvoice_service.link(db_session, invoice_id, entry_id=b_entry.id,
                                                                  group_id=None)
    after = _link_tuples(db_session)
    assert tuple(a - b for a, b in zip(after, before)) == (0, 1, 0)  # one UPDATE in place, never delete + insert
    db_session.commit()
    assert (out["state"], out["linked_by"], out["entry_id"], out["group_id"]) == ("linked", "owner", b_entry.id, None)
    link = _link(db_session)
    assert link.linked_at >= linked_at  # a move to another target sets linked_at = now()
    assert (link.entry_id, link.linked_by) == (b_entry.id, "owner")
    assert _links(db_session) == 1 and _state(db_session) == ("linked", None)
    assert _stamp(db_session, a_entry.id) is None and _stamp(db_session, b_entry.id) == "AB00000001"

    out = _match(client)
    assert out["processed"] == 0
    assert _state(db_session) == ("linked", None)
    link = _link(db_session)
    assert (link.entry_id, link.linked_by) == (b_entry.id, "owner")


def test_relink_onto_own_target_is_accepted(client, db_session, seed):
    entry = _auto_linked(client, db_session, seed)
    linked_at = _link(db_session).linked_at
    out = _post(client, "AB00000001", "link", {"entry_id": entry.id}, db=db_session)
    assert (out["state"], out["linked_by"], out["entry_id"]) == ("linked", "owner", entry.id)
    assert _link(db_session).linked_at == linked_at  # same target: only linked_by changes
    assert _stamp(db_session, entry.id) == "AB00000001"


def _move_out_of_window(db, entry_id):
    """A's date moves to 2026-10-25: inside period 11509, outside the 3-day window of 2026-10-05 (an edit of a
    linked entry never unlinks it)."""
    db.execute(update(LedgerEntry).where(LedgerEntry.id == entry_id).values(entry_date=date(2026, 10, 25)))
    db.commit()


def test_relink_then_delete_b_returns_unmatched_and_a_is_clear(client, db_session, seed):
    a_entry = _auto_linked(client, db_session, seed)
    _move_out_of_window(db_session, a_entry.id)
    b_entry = seed.entry(seed.account("B"), "-500", day=date(2026, 9, 2))
    db_session.commit()
    _post(client, "AB00000001", "link", {"entry_id": b_entry.id}, db=db_session)
    assert _stamp(db_session, a_entry.id) is None

    delete_entries_cascade(db_session, [b_entry.id])
    db_session.commit()
    assert _state(db_session) == ("unmatched", None) and _links(db_session) == 0
    _match(client)
    assert _row(db_session).state in ("unmatched", "near") and _links(db_session) == 0
    assert _stamp(db_session, a_entry.id) is None


def test_relink_to_group_then_dissolve_returns_unmatched_and_a_is_clear(client, db_session, seed):
    a_entry = _auto_linked(client, db_session, seed)
    _move_out_of_window(db_session, a_entry.id)
    b = seed.account("B")
    g = seed.group()
    m1 = seed.entry(b, "-300", day=date(2026, 9, 2), group_id=g.id)
    m2 = seed.entry(b, "-200", day=date(2026, 9, 2), group_id=g.id)
    db_session.commit()
    out = _post(client, "AB00000001", "link", {"group_id": g.id}, db=db_session)
    assert (out["state"], out["linked_by"], out["entry_id"], out["group_id"]) == ("linked", "owner", None, g.id)
    assert _stamp(db_session, a_entry.id) is None
    assert _stamp(db_session, m1.id) is None and _stamp(db_session, m2.id) is None  # a group is never stamped

    db_session.expire_all()
    dissolve_group(db_session, g.id, db_session.get(LedgerEntry, m1.id), name=None, merchant=None, description=None)
    db_session.commit()
    assert _state(db_session) == ("unmatched", None) and _links(db_session) == 0
    _match(client)
    assert _row(db_session).state in ("unmatched", "near") and _links(db_session) == 0


def test_link_race_is_409_not_500(db_session, seed, pg_engine):
    import_rows = [Einvoice(number=n, issue_date=D, period="11509", seller_name="測試商店", total_amount=120,
                            status_raw="開立", state="unmatched", source_drive_id="drive-fake-1")
                   for n in ("AB00000001", "AB00000002")]
    db_session.add_all(import_rows)
    entry = seed.entry(seed.account("A"), "-120", day=D)
    db_session.commit()
    x_id, y_id, entry_id = import_rows[0].id, import_rows[1].id, entry.id

    factory = sessionmaker(bind=pg_engine, autoflush=False)
    first, second = factory(), factory()
    pids: queue.Queue = queue.Queue()
    results: queue.Queue = queue.Queue()

    def racer():
        try:
            pids.put(second.execute(text("SELECT pg_backend_pid()")).scalar_one())
            results.put(einvoice_service.link(second, y_id, entry_id=entry_id, group_id=None))
        except BaseException as exc:
            results.put(exc)

    thread = None
    try:
        einvoice_service.link(first, x_id, entry_id=entry_id, group_id=None)  # holds the lock, not committed
        first_pid = first.execute(text("SELECT pg_backend_pid()")).scalar_one()
        thread = threading.Thread(target=racer)
        thread.start()
        wait_until_blocked(pg_engine, pids.get(timeout=5.0), blocker_pid=first_pid)
        first.commit()
        thread.join(5.0)
        outcome = results.get(timeout=5.0)
    finally:
        if thread is not None:
            thread.join(5.0)
        second.rollback()
        second.close()
        first.close()
    assert not isinstance(outcome, IntegrityError), outcome
    assert isinstance(outcome, CodedConflictError) and outcome.code == "target_ineligible", outcome
    assert _link(db_session).entry_id == entry_id and _link(db_session, "AB00000002") is None
    assert _state(db_session, "AB00000002") == ("unmatched", None)


# --- unlink, dismiss, undismiss -------------------------------------------------------------------------------

def test_unlink_dismisses_and_next_run_does_not_relink(client, db_session, seed):
    entry = _auto_linked(client, db_session, seed)
    out = _post(client, "AB00000001", "unlink", db=db_session)
    assert out == {"id": _row(db_session).id, "state": "dismissed", "dismiss_reason": "owner", "linked_by": None,
                   "entry_id": None, "group_id": None}
    assert _link(db_session) is None and _stamp(db_session, entry.id) is None
    _match(client)
    assert _state(db_session) == ("dismissed", "owner") and _links(db_session) == 0
    _conflict(client.post(f"/einvoices/{_row(db_session).id}/unlink"), "not_linked")


def test_unlink_overwrites_seller_muted(client, db_session, seed):
    import_(client, invoice())
    entry = seed.entry(seed.account("A"), "-120", day=D)
    db_session.add(EinvoiceSellerMute(seller_tax_id="00000001"))
    db_session.commit()
    _set_state(db_session, "AB00000001", "dismissed", "seller_muted")
    enable(client)
    assert _match(client)["linked"] == 1 and _link(db_session).entry_id == entry.id
    out = _post(client, "AB00000001", "unlink", db=db_session)
    assert (out["state"], out["dismiss_reason"]) == ("dismissed", "owner")
    _match(client)
    assert _state(db_session) == ("dismissed", "owner") and _links(db_session) == 0


def test_dismiss_linked_removes_link_and_detail(client, db_session, seed):
    entry = _auto_linked(client, db_session, seed)
    out = _post(client, "AB00000001", "dismiss", db=db_session)
    assert (out["state"], out["dismiss_reason"], out["entry_id"]) == ("dismissed", "owner", None)
    assert _link(db_session) is None and _stamp(db_session, entry.id) is None
    assert client.get(f"/entries/{entry.id}").json()["einvoice"] is None


def test_dismiss_void_is_409(client, db_session):
    import_(client, invoice(status="作廢"))
    _conflict(client.post(f"/einvoices/{_row(db_session).id}/dismiss"), "einvoice_void")


def test_undismiss_returns_to_matching(client, db_session, seed):
    import_(client, invoice())
    _post(client, "AB00000001", "dismiss", db=db_session)
    entry = seed.entry(seed.account("A"), "-120", day=D)
    db_session.commit()
    enable(client)
    _match(client)
    assert _state(db_session) == ("dismissed", "owner")
    out = _post(client, "AB00000001", "undismiss", db=db_session)
    assert (out["state"], out["dismiss_reason"], out["linked_by"]) == ("unmatched", None, None)
    assert _match(client)["linked"] == 1 and _link(db_session).entry_id == entry.id
    _conflict(client.post(f"/einvoices/{_row(db_session).id}/undismiss"), "not_dismissed")


def test_undismiss_rejected_while_seller_muted(client, db_session):
    import_(client, invoice())
    db_session.add(EinvoiceSellerMute(seller_tax_id="00000001"))
    db_session.commit()
    _set_state(db_session, "AB00000001", "dismissed", "owner")
    _conflict(client.post(f"/einvoices/{_row(db_session).id}/undismiss"), "seller_muted")
    assert _state(db_session) == ("dismissed", "owner")
    _set_state(db_session, "AB00000001", "dismissed", "seller_muted")
    _conflict(client.post(f"/einvoices/{_row(db_session).id}/undismiss"), "not_dismissed")


# --- restore (atomic 復原, #454) ------------------------------------------------------------------------------

def _inbox_card(client, number="AB00000001") -> dict:
    res = client.get("/reconciliation/inbox")
    assert res.status_code == 200, res.text
    return next(c for c in res.json()["einvoices"] if c["number"] == number)


def test_restore_owner_link_returns_ambiguous_with_same_candidates(client, db_session, seed):
    enable(client)
    a = seed.account("A")
    e1 = seed.entry(a, "-120", day=D, name="測試一")
    seed.entry(a, "-120", day=date(2026, 10, 6), name="測試二")
    db_session.commit()
    import_(client, invoice())
    before = _inbox_card(client)
    assert before["state"] == "ambiguous" and len(before["candidates"]) == 2

    _post(client, "AB00000001", "link", {"entry_id": e1.id}, db=db_session)
    assert _link(db_session).entry_id == e1.id and _stamp(db_session, e1.id) == "AB00000001"

    out = _post(client, "AB00000001", "restore", {"expect_entry_id": e1.id}, db=db_session)
    assert out == {"id": _row(db_session).id, "state": "ambiguous", "dismiss_reason": None, "linked_by": None,
                   "entry_id": None, "group_id": None}
    assert _link(db_session) is None and _stamp(db_session, e1.id) is None
    after = _inbox_card(client)
    assert after["state"] == "ambiguous" and after["candidates"] == before["candidates"]


def test_restore_owner_link_returns_near_with_same_candidates(client, db_session, seed):
    enable(client)
    e1 = seed.entry(seed.account("A"), "-100", day=D, name="近似測試")
    db_session.commit()
    import_(client, invoice(total="104", items=(("測試品項", "104"),)))
    before = _inbox_card(client)
    assert before["state"] == "near" and len(before["candidates"]) == 1

    _post(client, "AB00000001", "link", {"entry_id": e1.id}, db=db_session)
    assert _stamp(db_session, e1.id) == "AB00000001"

    out = _post(client, "AB00000001", "restore", {"expect_entry_id": e1.id}, db=db_session)
    assert (out["state"], out["dismiss_reason"], out["linked_by"], out["entry_id"]) == ("near", None, None, None)
    assert _link(db_session) is None and _stamp(db_session, e1.id) is None
    after = _inbox_card(client)
    assert after["state"] == "near" and after["candidates"] == before["candidates"]


def test_restore_owner_dismiss_returns_ambiguous_and_near(client, db_session, seed):
    enable(client)
    a = seed.account("A")
    seed.entry(a, "-120", day=D)
    seed.entry(a, "-120", day=date(2026, 10, 6))
    seed.entry(a, "-100", day=date(2026, 10, 20))
    db_session.commit()
    import_(client, invoice(number="AB00000001", issue_date="2026-10-05"),
            invoice(number="AB00000002", issue_date="2026-10-21", total="104", seller_tax_id="00000002",
                    items=(("測試品項二", "104"),)))
    before_amb = _inbox_card(client, "AB00000001")["candidates"]
    before_near = _inbox_card(client, "AB00000002")["candidates"]

    _post(client, "AB00000001", "dismiss", db=db_session)
    _post(client, "AB00000002", "dismiss", db=db_session)

    out_amb = _post(client, "AB00000001", "restore", db=db_session)
    out_near = _post(client, "AB00000002", "restore", {"expect_dismissed": True}, db=db_session)
    assert (out_amb["state"], out_amb["dismiss_reason"]) == ("ambiguous", None)
    assert (out_near["state"], out_near["dismiss_reason"]) == ("near", None)
    assert _inbox_card(client, "AB00000001")["candidates"] == before_amb
    assert _inbox_card(client, "AB00000002")["candidates"] == before_near


def test_restore_with_no_candidate_returns_unmatched(client, db_session, seed):
    enable(client)
    e1 = seed.entry(seed.account("A"), "-100", day=D)
    db_session.commit()
    import_(client, invoice(total="104", items=(("測試品項", "104"),)))
    assert _state(db_session) == ("near", None)

    _post(client, "AB00000001", "dismiss", db=db_session)
    _move_out_of_window(db_session, e1.id)

    out = _post(client, "AB00000001", "restore", db=db_session)
    assert (out["state"], out["dismiss_reason"]) == ("unmatched", None)
    assert _state(db_session) == ("unmatched", None)


def test_restore_with_single_rule_candidate_stays_ambiguous_not_linked(client, db_session, seed):
    enable(client)
    a = seed.account("A")
    e1 = seed.entry(a, "-120", day=D)
    e2 = seed.entry(a, "-120", day=date(2026, 10, 6))
    db_session.commit()
    import_(client, invoice())
    _post(client, "AB00000001", "link", {"entry_id": e1.id}, db=db_session)
    delete_entries_cascade(db_session, [e2.id])
    db_session.commit()

    out = _post(client, "AB00000001", "restore", db=db_session)
    assert (out["state"], out["dismiss_reason"], out["linked_by"], out["entry_id"]) == ("ambiguous", None, None, None)
    assert _link(db_session) is None and _stamp(db_session, e1.id) is None


def test_restore_refusals_change_nothing(client, db_session, seed):
    # auto link -> einvoice_changed
    auto_entry = _auto_linked(client, db_session, seed)
    _conflict(client.post(f"/einvoices/{_row(db_session).id}/restore"), "einvoice_changed")
    assert _state(db_session) == ("linked", None) and _link(db_session).entry_id == auto_entry.id
    assert _stamp(db_session, auto_entry.id) == "AB00000001"

    # expect_entry_id mismatch -> einvoice_changed, link untouched; both targets -> 422
    a = seed.account("B")
    e1 = seed.entry(a, "-200", day=D)
    e2 = seed.entry(a, "-200", day=date(2026, 10, 6))
    db_session.commit()
    import_(client, invoice(number="AB00000002", seller_tax_id="00000002", total="200", items=(("品項二", "200"),)),
            invoice(number="AB00000003", seller_tax_id="00000003", status="作廢"),
            invoice(number="AB00000004", seller_tax_id="00000004", total="300", items=(("品項四", "300"),)))
    _post(client, "AB00000002", "link", {"entry_id": e1.id}, db=db_session)
    inv2_id = _row(db_session, "AB00000002").id
    _conflict(client.post(f"/einvoices/{inv2_id}/restore", json={"expect_entry_id": e2.id}), "einvoice_changed")
    assert _link(db_session, "AB00000002").entry_id == e1.id and _stamp(db_session, e1.id) == "AB00000002"
    assert client.post(f"/einvoices/{inv2_id}/restore",
                       json={"expect_entry_id": e1.id, "expect_group_id": 1}).status_code == 422
    assert client.post(f"/einvoices/{inv2_id}/restore",
                       json={"expect_entry_id": e1.id, "expect_dismissed": True}).status_code == 422

    # the 復原 of 都不是 never removes an owner link made since
    _conflict(client.post(f"/einvoices/{inv2_id}/restore", json={"expect_dismissed": True}), "einvoice_changed")
    assert _link(db_session, "AB00000002").entry_id == e1.id and _stamp(db_session, e1.id) == "AB00000002"

    # the 復原 of a link refuses once that link is gone and the invoice was dismissed since
    _set_state(db_session, "AB00000004", "dismissed", "owner")
    _conflict(client.post(f"/einvoices/{_row(db_session, 'AB00000004').id}/restore",
                          json={"expect_entry_id": e1.id}), "einvoice_changed")
    assert _state(db_session, "AB00000004") == ("dismissed", "owner")

    # already ambiguous -> einvoice_changed
    _set_state(db_session, "AB00000004", "ambiguous")
    _conflict(client.post(f"/einvoices/{_row(db_session, 'AB00000004').id}/restore"), "einvoice_changed")
    assert _state(db_session, "AB00000004") == ("ambiguous", None)

    # void -> einvoice_void
    _conflict(client.post(f"/einvoices/{_row(db_session, 'AB00000003').id}/restore"), "einvoice_void")
    assert _state(db_session, "AB00000003") == ("void", None)

    # seller_muted: linked and dismissed both refused with nothing changed
    db_session.add(EinvoiceSellerMute(seller_tax_id="00000002"))
    db_session.add(EinvoiceSellerMute(seller_tax_id="00000004"))
    db_session.commit()
    _conflict(client.post(f"/einvoices/{inv2_id}/restore"), "seller_muted")
    assert _state(db_session, "AB00000002") == ("linked", None) and _link(db_session, "AB00000002").entry_id == e1.id
    assert _stamp(db_session, e1.id) == "AB00000002"

    _set_state(db_session, "AB00000004", "dismissed", "owner")
    _conflict(client.post(f"/einvoices/{_row(db_session, 'AB00000004').id}/restore"), "seller_muted")
    assert _state(db_session, "AB00000004") == ("dismissed", "owner")


def test_restore_failure_halfway_rolls_back_link_and_stamp(client, db_session, seed, monkeypatch):
    enable(client)
    a = seed.account("A")
    e1 = seed.entry(a, "-120", day=D)
    seed.entry(a, "-120", day=date(2026, 10, 6))
    db_session.commit()
    import_(client, invoice())
    _post(client, "AB00000001", "link", {"entry_id": e1.id}, db=db_session)
    inv_id = _row(db_session).id

    reached = []

    def boom(_db, _invoice):
        reached.append(True)
        raise RuntimeError("boom")

    monkeypatch.setattr(einvoice_matcher, "candidates_for", boom)
    with TestClient(client.app, raise_server_exceptions=False) as raw:
        res = raw.post(f"/einvoices/{inv_id}/restore", json={"expect_entry_id": e1.id})
    assert res.status_code == 500 and reached == [True]  # the failure came after the link delete, not before it
    assert _state(db_session) == ("linked", None)
    link = _link(db_session)
    assert link is not None and link.entry_id == e1.id and link.linked_by == "owner"
    assert _stamp(db_session, e1.id) == "AB00000001"


def test_restore_expectation_compares_the_current_state_only(client, db_session, seed):
    """Accepted limit (AGENT-744): a link undone and made again on the same target is not told apart."""
    enable(client)
    a = seed.account("A")
    e1 = seed.entry(a, "-120", day=D)
    e2 = seed.entry(a, "-120", day=date(2026, 10, 6))
    db_session.commit()
    import_(client, invoice())
    for target in (e1, e2, e1):
        _post(client, "AB00000001", "link", {"entry_id": target.id}, db=db_session)
    out = _post(client, "AB00000001", "restore", {"expect_entry_id": e1.id}, db=db_session)
    assert (out["state"], out["linked_by"], out["entry_id"]) == ("ambiguous", None, None)
    assert _link(db_session) is None
    assert _stamp(db_session, e1.id) is None and _stamp(db_session, e2.id) is None


def test_restore_owner_group_link_with_expect_group_id(client, db_session, seed):
    a_entry = _auto_linked(client, db_session, seed)
    _move_out_of_window(db_session, a_entry.id)
    b = seed.account("B")
    g = seed.group()
    seed.entry(b, "-300", day=date(2026, 9, 2), group_id=g.id)
    seed.entry(b, "-200", day=date(2026, 9, 2), group_id=g.id)
    other = seed.group()
    db_session.commit()
    _post(client, "AB00000001", "link", {"group_id": g.id}, db=db_session)
    inv_id = _row(db_session).id

    _conflict(client.post(f"/einvoices/{inv_id}/restore", json={"expect_group_id": other.id}), "einvoice_changed")
    _conflict(client.post(f"/einvoices/{inv_id}/restore", json={"expect_entry_id": a_entry.id}), "einvoice_changed")
    assert _link(db_session).group_id == g.id and _state(db_session) == ("linked", None)

    out = _post(client, "AB00000001", "restore", {"expect_group_id": g.id}, db=db_session)
    assert (out["state"], out["linked_by"], out["entry_id"], out["group_id"]) == ("unmatched", None, None, None)
    assert _link(db_session) is None


def test_restore_when_settings_disabled_leaves_unmatched(client, db_session, seed):
    a = seed.account("A")
    e1 = seed.entry(a, "-120", day=D)
    seed.entry(a, "-120", day=date(2026, 10, 6))
    db_session.commit()
    enable(client, enabled=False)
    import_(client, invoice())
    _post(client, "AB00000001", "link", {"entry_id": e1.id}, db=db_session)

    out = _post(client, "AB00000001", "restore", db=db_session)
    assert (out["state"], out["dismiss_reason"], out["linked_by"], out["entry_id"]) == ("unmatched", None, None, None)
    assert _link(db_session) is None and _stamp(db_session, e1.id) is None


# --- replace (D12 換一張發票) ---------------------------------------------------------------------------------

def _replace(client, db, old, new, *, status=200):
    res = client.post(f"/einvoices/{_row(db, old).id}/replace", json={"with_invoice_id": _row(db, new).id})
    assert res.status_code == status, res.text
    return res


def _second(client, **kw):
    import_(client, invoice(number="AB00000002", issue_date="2026-10-06", seller_tax_id="00000002", total="125",
                            items=(("測試品項二", "125"),), **kw))


def test_replace_moves_the_link_and_old_returns_to_unmatched(client, db_session, seed):
    entry = _auto_linked(client, db_session, seed)
    _second(client)
    out = _replace(client, db_session, "AB00000001", "AB00000002").json()
    old_id, new_id = _row(db_session).id, _row(db_session, "AB00000002").id
    assert out == {"previous": {"id": old_id, "state": "unmatched", "dismiss_reason": None, "linked_by": None,
                                "entry_id": None, "group_id": None},
                   "current": {"id": new_id, "state": "linked", "dismiss_reason": None, "linked_by": "owner",
                               "entry_id": entry.id, "group_id": None}}
    assert _stamp(db_session, entry.id) == "AB00000002" and _links(db_session) == 1
    _match(client)  # the old one is offered again, but this entry is taken
    assert _state(db_session) == ("unmatched", None) and _link(db_session, "AB00000002").entry_id == entry.id

    _replace(client, db_session, "AB00000002", "AB00000001")  # 復原 is the same call the other way round
    assert _state(db_session, "AB00000002") == ("unmatched", None)
    assert _state(db_session) == ("linked", None) and _link(db_session).linked_by == "owner"
    assert _stamp(db_session, entry.id) == "AB00000001" and _links(db_session) == 1


def test_replace_old_of_muted_seller_goes_back_to_seller_muted(client, db_session, seed):
    _auto_linked(client, db_session, seed)
    _second(client)
    db_session.add(EinvoiceSellerMute(seller_tax_id="00000001"))
    db_session.commit()
    _replace(client, db_session, "AB00000001", "AB00000002")
    assert _state(db_session) == ("dismissed", "seller_muted")


def test_replace_keeps_a_group_link_on_the_group(client, db_session, seed):
    a = seed.account("A")
    g = seed.group()
    seed.entry(a, "-100", day=D, group_id=g.id)
    seed.entry(a, "-20", day=D, group_id=g.id)
    db_session.commit()
    import_(client, invoice())
    _second(client)
    _post(client, "AB00000001", "link", {"group_id": g.id}, db=db_session)
    out = _replace(client, db_session, "AB00000001", "AB00000002").json()
    assert (out["current"]["group_id"], out["current"]["entry_id"]) == (g.id, None)
    assert _link(db_session) is None and _state(db_session) == ("unmatched", None)


def test_replace_refusals_change_nothing(client, db_session, seed):
    entry = _auto_linked(client, db_session, seed)
    _second(client)
    import_(client, invoice(number="AB00000003", status="作廢"), invoice(number="AB00000004", seller_tax_id="00000004"))
    other = seed.entry(seed.account("B"), "-9", day=D)
    db_session.commit()
    _post(client, "AB00000004", "link", {"entry_id": other.id}, db=db_session)

    def unchanged():
        assert _state(db_session) == ("linked", None) and _link(db_session).entry_id == entry.id
        assert _stamp(db_session, entry.id) == "AB00000001" and _state(db_session, "AB00000002") == ("unmatched", None)

    _conflict(_replace(client, db_session, "AB00000001", "AB00000003", status=409), "einvoice_void")
    unchanged()
    _conflict(_replace(client, db_session, "AB00000001", "AB00000004", status=409), "einvoice_linked")
    unchanged()
    _conflict(_replace(client, db_session, "AB00000002", "AB00000001", status=409), "not_linked")
    unchanged()
    assert _replace(client, db_session, "AB00000001", "AB00000001", status=422)
    unchanged()
    db_session.execute(update(LedgerEntry).where(LedgerEntry.id == entry.id).values(kind="income", amount=120))
    db_session.commit()
    _conflict(_replace(client, db_session, "AB00000001", "AB00000002", status=409), "target_ineligible")
    unchanged()
    res = client.post(f"/einvoices/{_row(db_session).id}/replace", json={"with_invoice_id": 999999})
    assert res.status_code == 404, res.text
    unchanged()


# --- 復原 preconditions (AGENT-638): an undo whose state moved on refuses and changes nothing ---------------------

def test_replace_undo_refuses_once_the_invoice_sits_on_another_target(client, db_session, seed):
    entry = _auto_linked(client, db_session, seed)
    _second(client)
    other = seed.entry(seed.account("B"), "-125", day=D)
    db_session.commit()
    _replace(client, db_session, "AB00000001", "AB00000002")
    _post(client, "AB00000002", "link", {"entry_id": other.id}, db=db_session)  # another client moved it on
    res = client.post(f"/einvoices/{_row(db_session, 'AB00000002').id}/replace",
                      json={"with_invoice_id": _row(db_session).id, "entry_id": entry.id})
    _conflict(res, "einvoice_changed")
    assert _link(db_session, "AB00000002").entry_id == other.id and _stamp(db_session, other.id) == "AB00000002"
    assert _state(db_session) == ("unmatched", None) and _stamp(db_session, entry.id) is None
    ok = client.post(f"/einvoices/{_row(db_session, 'AB00000002').id}/replace",
                     json={"with_invoice_id": _row(db_session).id, "entry_id": other.id})
    assert ok.status_code == 200, ok.text  # the precondition holds: the same call goes through


def test_replace_precondition_names_one_target(client, db_session):
    res = client.post("/einvoices/1/replace", json={"with_invoice_id": 2, "entry_id": 1, "group_id": 1})
    assert res.status_code == 422, res.text


def test_link_if_unlinked_refuses_once_the_invoice_is_linked_elsewhere(client, db_session, seed):
    entry = _auto_linked(client, db_session, seed)
    other = seed.entry(seed.account("B"), "-120", day=D)
    db_session.commit()
    _post(client, "AB00000001", "unlink", db=db_session)
    _post(client, "AB00000001", "link", {"entry_id": other.id}, db=db_session)  # linked elsewhere meanwhile
    res = client.post(f"/einvoices/{_row(db_session).id}/link", json={"entry_id": entry.id, "if_unlinked": True})
    _conflict(res, "einvoice_changed")
    assert _link(db_session).entry_id == other.id and _stamp(db_session, entry.id) is None
    _post(client, "AB00000001", "unlink", db=db_session)
    out = _post(client, "AB00000001", "link", {"entry_id": entry.id, "if_unlinked": True}, db=db_session)
    assert (out["state"], out["entry_id"]) == ("linked", entry.id)


def test_dismiss_if_unmatched_refuses_once_the_invoice_moved_on(client, db_session, seed):
    import_(client, invoice())
    _post(client, "AB00000001", "dismiss", db=db_session)
    _post(client, "AB00000001", "undismiss", db=db_session)  # 放回
    entry = seed.entry(seed.account("A"), "-120", day=D)
    db_session.commit()
    enable(client)
    assert _match(client)["linked"] == 1  # the next run linked it before the 復原
    res = client.post(f"/einvoices/{_row(db_session).id}/dismiss", json={"if_unmatched": True})
    _conflict(res, "einvoice_changed")
    assert _link(db_session).entry_id == entry.id and _stamp(db_session, entry.id) == "AB00000001"
    _post(client, "AB00000001", "unlink", db=db_session)
    _post(client, "AB00000001", "undismiss", db=db_session)
    out = _post(client, "AB00000001", "dismiss", {"if_unmatched": True}, db=db_session)
    assert (out["state"], out["dismiss_reason"]) == ("dismissed", "owner")


# --- mutes ----------------------------------------------------------------------------------------------------

def _keeps_questions_and_links(db, linked_entry_id):
    """§8: a mute (or its removal) touches `unmatched` / `seller_muted` only; questions and links stay."""
    assert _state(db, "AB00000005") == ("ambiguous", None)
    assert _state(db, "AB00000006") == ("linked", None)
    assert _link(db, "AB00000006").entry_id == linked_entry_id and _stamp(db, linked_entry_id) == "AB00000006"


def test_mute_converts_unmatched_and_removal_restores(client, db_session, seed):
    import_(client, invoice(), invoice(number="AB00000002", issue_date="2026-10-08", seller_name="測試商店新名"),
            invoice(number="AB00000003"), invoice(number="AB00000004", seller_tax_id="00000002"),
            invoice(number="AB00000005", issue_date="2026-10-01"), invoice(number="AB00000006", issue_date="2026-10-01"))
    _set_state(db_session, "AB00000005", "ambiguous")
    linked = seed.entry(seed.account("A"), "-120", day=date(2026, 10, 1), invoice_number="AB00000006")
    db_session.add(EinvoiceLink(invoice_id=_row(db_session, "AB00000006").id, entry_id=linked.id, linked_by="auto"))
    db_session.commit()
    _set_state(db_session, "AB00000006", "linked")

    out = _post(client, "AB00000003", "dismiss", {"mute_seller": True}, db=db_session)
    assert (out["state"], out["dismiss_reason"]) == ("dismissed", "owner")
    assert _state(db_session, "AB00000001") == ("dismissed", "seller_muted")
    assert _state(db_session, "AB00000002") == ("dismissed", "seller_muted")
    assert _state(db_session, "AB00000004") == ("unmatched", None)
    _keeps_questions_and_links(db_session, linked.id)

    mutes = client.get("/einvoices/mutes")
    assert mutes.status_code == 200, mutes.text
    [mute] = mutes.json()
    assert (mute["seller_tax_id"], mute["seller_name"]) == ("00000001", "測試商店新名") and mute["created_at"]
    einvoice_service.create_mute(db_session, "00000001")  # idempotent: still one row
    db_session.commit()
    assert len(client.get("/einvoices/mutes").json()) == 1

    res = client.delete("/einvoices/mutes/00000001")
    assert res.status_code == 204, res.text
    assert _state(db_session, "AB00000001") == ("unmatched", None)
    assert _state(db_session, "AB00000002") == ("unmatched", None)
    assert _state(db_session, "AB00000003") == ("dismissed", "owner")
    _keeps_questions_and_links(db_session, linked.id)
    assert client.get("/einvoices/mutes").json() == []
    assert client.delete("/einvoices/mutes/00000001").status_code == 404


def test_mute_create_route_is_the_undo_of_removal(client, db_session):
    import_(client, invoice(), invoice(number="AB00000002", seller_tax_id="00000002"))
    _set_state(db_session, "AB00000001", "dismissed", "seller_muted")
    db_session.add(EinvoiceSellerMute(seller_tax_id="00000001"))
    db_session.commit()
    assert client.delete("/einvoices/mutes/00000001").status_code == 204
    assert _state(db_session) == ("unmatched", None)
    for _ in range(2):  # idempotent
        res = client.post("/einvoices/mutes/00000001")
        assert res.status_code == 204, res.text
    assert _state(db_session) == ("dismissed", "seller_muted")
    assert _state(db_session, "AB00000002") == ("unmatched", None)
    assert [m["seller_tax_id"] for m in client.get("/einvoices/mutes").json()] == ["00000001"]
    for bad in ("x" * 17, "a b"):
        assert client.post(f"/einvoices/mutes/{bad}").status_code == 422, bad


def test_mute_needs_tax_id(client, db_session):
    import_(client, invoice(seller_tax_id=""))
    res = client.post(f"/einvoices/{_row(db_session).id}/dismiss", json={"mute_seller": True})
    assert res.status_code == 422, res.text
    assert res.json()["detail"][0]["loc"] == ["mute_seller"]
    assert _state(db_session) == ("unmatched", None)
    assert db_session.scalar(select(func.count()).select_from(EinvoiceSellerMute)) == 0


# --- preferences ----------------------------------------------------------------------------------------------

def test_preferences_patch_merges_and_bumps(client, db_session):
    enable(client, date_window_days=5)
    before = client.get("/settings/reconciliation").json()
    prefs = client.get("/einvoices/preferences")
    assert prefs.status_code == 200, prefs.text
    base = {"enabled": True, "remind_unmatched": True, "date_window_days": 5, "mute_prompt_after": 3,
            "last_import_at": None, "auto_linked_count": 0}
    assert prefs.json() == {**base, "version": before["version"]}

    res = client.patch("/einvoices/preferences", json={"remind_unmatched": False})
    assert res.status_code == 200, res.text
    assert res.json() == {**base, "remind_unmatched": False, "version": before["version"] + 1}

    after = client.get("/settings/reconciliation").json()
    assert after["einvoice"] == {**before["einvoice"], "remind_unmatched": False}
    assert after["einvoice"]["date_window_days"] == 5
    assert after["version"] == before["version"] + 1
    others = ("einvoice", "version")
    assert {k: v for k, v in after.items() if k not in others} == {k: v for k, v in before.items() if k not in others}
    assert client.patch("/einvoices/preferences", json={}).status_code == 422


def test_preferences_patch_numeric_fields(client):
    enable(client)
    version = client.get("/einvoices/preferences").json()["version"]
    res = client.patch("/einvoices/preferences", json={"date_window_days": 0})
    assert res.status_code == 200, res.text
    assert (res.json()["date_window_days"], res.json()["mute_prompt_after"], res.json()["remind_unmatched"]) == (0, 3, True)
    res = client.patch("/einvoices/preferences", json={"date_window_days": 7, "mute_prompt_after": 10})
    assert res.status_code == 200, res.text
    assert (res.json()["date_window_days"], res.json()["mute_prompt_after"]) == (7, 10)
    assert res.json()["version"] == version + 2
    stored = client.get("/settings/reconciliation").json()["einvoice"]
    assert (stored["date_window_days"], stored["mute_prompt_after"], stored["remind_unmatched"]) == (7, 10, True)


@pytest.mark.parametrize("body", [
    {"date_window_days": -1}, {"date_window_days": 8}, {"date_window_days": "3"}, {"date_window_days": True},
    {"date_window_days": 2.5}, {"date_window_days": None}, {"mute_prompt_after": 0}, {"mute_prompt_after": 11},
    {"mute_prompt_after": "3"}, {"remind_unmatched": None}, {"remind_unmatched": 1},
    # read-only and unknown fields
    {"last_import_at": "2026-10-05T00:00:00Z"}, {"auto_linked_count": 1}, {"enabled": False}, {"version": 1},
    {"date_window_days": 2, "auto_linked_count": 1},
])
def test_preferences_patch_refuses(client, body):
    enable(client)
    before = client.get("/settings/reconciliation").json()
    assert client.patch("/einvoices/preferences", json=body).status_code == 422
    assert client.get("/settings/reconciliation").json() == before


def test_preferences_read_import_time_and_auto_links(client, db_session, seed):
    enable(client)
    entry = seed.entry(seed.account("A"), "-120", day=D)
    db_session.commit()
    import_(client, invoice(), invoice(number="AB00000002", issue_date="2026-10-20", total="999", items=(("測試品項", "999"),)))
    assert _link(db_session).linked_by == "auto" and _link(db_session).entry_id == entry.id
    newest = db_session.scalar(select(func.max(Einvoice.first_seen_at)))
    prefs = client.get("/einvoices/preferences").json()
    assert prefs["auto_linked_count"] == 1
    assert prefs["last_import_at"] is not None and datetime.fromisoformat(prefs["last_import_at"]) == newest

    db_session.execute(update(EinvoiceLink).values(linked_by="owner"))  # an owner link is not counted
    db_session.commit()
    assert client.get("/einvoices/preferences").json()["auto_linked_count"] == 0


# --- runbook --------------------------------------------------------------------------------------------------

def test_runbook_dismiss(client, db_session, seed):
    import_(client, invoice(), invoice(number="AB00000002", issue_date="2026-10-06"),
            invoice(number="AB00000003", status="作廢"))
    entry = seed.entry(seed.account("A"), "-120", day=D)
    db_session.commit()
    refs = [{"number": "AB00000001", "issue_date": "2026-10-05"}, {"number": "AB00000002", "issue_date": "2026-10-06"},
            {"number": "AB00000099", "issue_date": "2026-10-05"}, {"number": "AB00000003", "issue_date": "2026-10-05"}]
    res = client.post("/einvoices/runbook-dismiss", json={"invoices": refs})
    assert res.status_code == 200, res.text
    assert res.json() == {"dismissed": 2, "not_found": [2, 3]}
    assert _state(db_session, "AB00000001") == ("dismissed", "runbook")
    assert _state(db_session, "AB00000002") == ("dismissed", "runbook")
    assert _state(db_session, "AB00000003") == ("void", None)

    enable(client)
    assert _match(client)["processed"] == 0
    assert _state(db_session, "AB00000001") == ("dismissed", "runbook") and _links(db_session) == 0
    _post(client, "AB00000001", "undismiss", db=db_session)
    assert _match(client)["linked"] == 1 and _link(db_session).entry_id == entry.id
    assert _state(db_session, "AB00000002") == ("dismissed", "runbook")
    assert client.post("/einvoices/runbook-dismiss", json={"invoices": []}).status_code == 422


# --- scope ----------------------------------------------------------------------------------------------------

def test_owner_routes_need_write(client, monkeypatch, db_session):
    from tests.integration.test_scope_enforcement import SCOPES, TOKENS
    monkeypatch.setenv(auth.TOKENS_ENV, TOKENS)
    monkeypatch.setenv(auth.SCOPES_ENV, SCOPES)
    hermes = {"Authorization": "Bearer hermes-token"}
    for method, path, body in (("POST", "/einvoices/1/link", {"entry_id": 1}),
                               ("POST", "/einvoices/1/replace", {"with_invoice_id": 2}),
                               ("POST", "/einvoices/1/restore", None),
                               ("POST", "/einvoices/mutes/00000001", None),
                               ("PATCH", "/einvoices/preferences", {"remind_unmatched": False}),
                               ("GET", "/einvoices/mutes", None), ("GET", "/einvoices/preferences", None)):
        res = client.request(method, path, headers=hermes, json=body)
        assert res.status_code == 403, (method, path, res.text)
    assert client.get("/einvoices/mutes", headers={"Authorization": "Bearer spa-token"}).status_code == 200


def test_runbook_dismiss_needs_admin(client, monkeypatch, db_session):
    import_(client, invoice())
    monkeypatch.setenv(auth.TOKENS_ENV, "adm:adm-token,wr:wr-token")
    monkeypatch.setenv(auth.SCOPES_ENV, "adm=read,write,admin; wr=read,write")  # wr: write without admin
    body = {"invoices": [{"number": "AB00000001", "issue_date": "2026-10-05"}]}
    res = client.post("/einvoices/runbook-dismiss", headers={"Authorization": "Bearer wr-token"}, json=body)
    assert res.status_code == 403 and res.json()["message"] == "scope", res.text
    assert _state(db_session) == ("unmatched", None)
    res = client.post("/einvoices/runbook-dismiss", headers={"Authorization": "Bearer adm-token"}, json=body)
    assert res.status_code == 200 and res.json() == {"dismissed": 1, "not_found": []}, res.text


# --- cascades -------------------------------------------------------------------------------------------------

def test_moze_full_replace_unmatches(client, db_session, moze):
    data = moze.csv(moze.opening("錢包", "TWD", "0"),
                    moze.row("錢包", "TWD", "支出", "-120", main="飲食", date="2026/10/06"))
    _import(db_session, data)
    enable(client)
    assert import_(client, invoice())["match"]["linked"] == 1
    first = _link(db_session).entry_id

    _import(db_session, data)  # the full replace deletes every MOZE entry: the link cascades away
    assert _state(db_session) == ("unmatched", None) and _links(db_session) == 0
    assert _match(client)["linked"] == 1
    second = _link(db_session).entry_id
    assert second != first
    assert db_session.get(LedgerEntry, second).source == "moze_import"


def test_void_then_cascade_stays_void(client, db_session, seed):
    entry = _auto_linked(client, db_session, seed)
    out = import_(client, invoice(status="作廢"))
    assert out["voided"] == 1
    assert _state(db_session) == ("void", None) and _links(db_session) == 0
    assert _stamp(db_session, entry.id) is None
    delete_entries_cascade(db_session, [entry.id])
    db_session.commit()
    assert _state(db_session) == ("void", None)


# --- a deadlock is the 409 `retry` (final review A1) ------------------------------------------------------------

def _retry(res):
    assert res.status_code == 409, res.text
    assert res.json()["message"].split(":")[0] == "retry", res.text


def _deadlock(*_args, **_kwargs):
    from psycopg2.errors import DeadlockDetected
    from sqlalchemy.exc import OperationalError
    raise OperationalError("UPDATE einvoice ...", {}, DeadlockDetected("deadlock detected"))


def test_deadlock_in_unlink_is_409_retry(client, db_session, seed, monkeypatch):
    entry = _auto_linked(client, db_session, seed)
    monkeypatch.setattr(einvoice_service, "remove_link", _deadlock)
    _retry(client.post(f"/einvoices/{_row(db_session).id}/unlink"))
    monkeypatch.undo()
    assert _state(db_session) == ("linked", None) and _link(db_session).entry_id == entry.id


def test_deadlock_in_link_is_409_retry(client, db_session, seed, monkeypatch):
    import_(client, invoice())
    entry = seed.entry(seed.account("A"), "-999", day=D)
    db_session.commit()
    monkeypatch.setattr(einvoice_service, "stamp", _deadlock)
    _retry(client.post(f"/einvoices/{_row(db_session).id}/link", json={"entry_id": entry.id}))
    assert _links(db_session) == 0 and _state(db_session) == ("unmatched", None)


def test_deadlock_in_import_is_409_retry(client, db_session, monkeypatch):
    monkeypatch.setattr(einvoice_service, "void_invoice", _deadlock)
    _retry(client.post("/einvoices/import", json={"invoices": [invoice(status="作廢")]}))
    assert db_session.scalar(select(func.count()).select_from(Einvoice)) == 0
