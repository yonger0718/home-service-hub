"""R7 Phase 1 reconcile orchestration (portfolio integration spec §4.3–§4.5, §4.7, §9): the settlement feed read
by settlement window, the global assignment's cases, the stand-in claim and its link, mismatches and orphans,
drift over claimed lines, twin retirement, owner-delete housekeeping and the neighbour re-check. Fictional amounts;
the fixture's own accounts only."""
import time
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.orm import sessionmaker

from app import auth
from app.models import AccountStatement, LedgerEntry, SettlementBooking
from app.schemas.statements import RevisionIn
from app.services import entry_write_service as ews
from app.services import pair_locks
from app.services import portfolio_client
from app.services import reconciliation_service as rec
from app.services import stand_ins
from app.services import statement_retire_service
from app.services import trade_settlement_service as tss
from app.services.errors import CodedConflictError
from tests.helpers import make_entry
from tests.integration import statement_fixtures
from tests.integration.settlement_fixtures import (  # noqa: F401  (portfolio_stub, policy_on are fixtures)
    AUG, bank_line, feed, policy_on, portfolio_stub, seed_stand_in, settle_line, settlement_bank, submit_bank,
)
from tests.integration.statement_fixtures import OCT, SEP, _active, _reconcile, _transfer, run  # noqa: F401


def _cases(db, statement_id, *statuses):
    """The statement's line and entry cases: a bank statement whose ledger lacks a printed settlement also opens a
    `balance_gap` case, which none of these tests is about."""
    return [c for c in statement_fixtures._cases(db, statement_id, *statuses) if c.kind != "balance_gap"]


def test_unique_settlement_writes_a_settlement_case_and_never_a_backfill(seed, db_session, run, portfolio_stub):
    bank, _ = settlement_bank(seed, db_session)
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:5", "ct:7")))
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])
    (case,) = _cases(db_session, sid, "open")
    assert (case.kind, case.context["fingerprint"], case.candidates[0]["settlement_date"]) == (
        "settlement", portfolio_stub.rows[0]["fingerprint"], "2026-09-14")


def test_net_mismatch_stays_pending(seed, db_session, run, portfolio_stub):
    bank, _ = settlement_bank(seed, db_session)
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-14", "-12306", ("ct:5",)))
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])
    (case,) = _cases(db_session, sid, "open")
    assert (case.kind, case.context["hint"]) == ("line_unmatched", "settlement_pending")
    assert case.context["nearest"] == {"date": "2026-09-14", "delta": "-1.0000"}  # spec §9: spot the missing import


def test_portfolio_unavailable_reconciles_the_rest(seed, db_session, run, portfolio_stub):
    bank, _ = settlement_bank(seed, db_session)
    portfolio_stub.down = True
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305"),
                                              bank_line(2, date(2026, 9, 15), "ATM", "-1000")])
    result = _reconcile(db_session, sid)
    assert result.settlement_source_unavailable is True and result.settlements["unavailable_code"] == "http_503"
    assert {(c.kind, (c.context or {}).get("hint")) for c in _cases(db_session, sid, "open")} >= {
        ("line_unmatched", "settlement_pending")}


def test_owner_twin_claims_first_and_contests_its_settlement(seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    _transfer(seed, bank, target, Decimal("12305"), date(2026, 9, 14))  # the owner's own record
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:5",)))
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305"),
                                              settle_line(2, date(2026, 9, 15), "-12305")])
    kinds = {c.line_id: (c.kind, c.context.get("hint")) for c in _cases(db_session, sid, "open")}
    assert len(_active(db_session, sid)) == 1 and list(kinds.values()) == [("ambiguous", "settlement_ambiguous")]


def test_stand_in_is_claimed_on_its_exact_date_and_linked(seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    booking = seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12305",
                            fingerprint="cathay:2026-09-10:aa", ids=("ct:5",))
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:5",)), fingerprint="cathay:2026-09-10:aa")
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])
    db_session.refresh(booking)
    assert _cases(db_session, sid, "open") == [] and booking.event_id is not None and booking.status == "booked"
    # §4.7 no duplicate effect: the claimed stand-in alone closes the statement's balance (no `balance_gap` either)
    assert statement_fixtures._cases(db_session, sid, "open") == []
    assert [c.match_rule for c in _active(db_session, sid)] == ["settlement_stand_in"]
    result = _reconcile(db_session, sid)  # the claim is kept and counted; the link is idempotent
    assert (result.settlements["claimed"], result.settlements["drift"]) == (1, 0)


def test_bank_line_on_another_date_is_a_mismatch_and_an_orphan(seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    booking = seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12305",
                            fingerprint="cathay:2026-09-10:aa", ids=("ct:5",))
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:5",)), fingerprint="cathay:2026-09-10:aa")
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 15), "-12305")])
    hints = {c.context.get("hint"): c for c in _cases(db_session, sid, "open")}
    assert hints["settlement_mismatch"].context["settlement_booking_id"] == booking.id
    assert hints["orphaned_stand_in"].context["settlement_booking_id"] == booking.id
    db_session.refresh(booking)
    assert (booking.status, booking.event_id) == ("booked", None)  # nothing moved


def test_drift_on_a_claimed_stand_in_opens_source_drift(seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12305",
                  fingerprint="cathay:2026-09-10:aa", ids=("ct:5", "ct:7"))
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:5", "ct:7")),
                               fingerprint="cathay:2026-09-10:aa")
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:5", "ct:7")),
                               fingerprint="cathay:2026-09-10:aa", amounts=("-12299", "-6"))  # offsetting edit
    _reconcile(db_session, sid)
    (case,) = _cases(db_session, sid, "open")
    assert (case.kind, case.context["hint"]) == ("settlement", "source_drift") and len(_active(db_session, sid)) == 1


def test_owner_twin_retires_an_unclaimed_stand_in_at_reconcile(seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    booking = seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12305",
                            fingerprint="cathay:2026-09-10:aa", ids=("ct:5",))
    _transfer(seed, bank, target, Decimal("12305"), date(2026, 9, 14))
    submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])
    db_session.refresh(booking)
    assert (booking.status, booking.reason, booking.out_entry_id) == ("retired", "twin", None)


def test_claimed_stand_in_is_retired_only_by_an_unclaimed_owner_transfer(seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    booking = seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 29), net="-12000",
                            fingerprint="cathay:2026-09-25:aa", ids=("ct:5",))
    portfolio_stub.rows = feed(("2026-09-25", "2026-09-29", "-12000", ("ct:5",)),
                               fingerprint="cathay:2026-09-25:aa")
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 29), "-12000")])
    db_session.refresh(booking)
    assert booking.event_id is not None and [c.entry_id for c in _active(db_session, sid)] == [booking.out_entry_id]
    out_leg, _ = _transfer(seed, bank, target, Decimal("12000"), date(2026, 10, 1))
    db_session.commit()
    other_sid = submit_bank(db_session, run, bank, [bank_line(1, date(2026, 10, 1), "轉帳支出", "-12000")], period=OCT)
    assert [c.entry_id for c in _active(db_session, other_sid)] == [out_leg.id]
    _reconcile(db_session, sid)
    db_session.refresh(booking)
    assert (booking.status, booking.reason) == ("booked", None)
    assert [c.entry_id for c in _active(db_session, sid)] == [booking.out_entry_id]
    assert [c.entry_id for c in _active(db_session, other_sid)] == [out_leg.id]
    # the locked re-check applies the same rule as the sweep: called directly, it refuses and leaves the pair alone
    assert tss.retire_pair(db_session, booking, reason="twin") is None
    db_session.rollback()
    db_session.refresh(booking)
    assert (booking.status, db_session.get(LedgerEntry, booking.out_entry_id) is not None) == ("booked", True)
    # Releasing the other statement's claim makes the same owner transfer unclaimed, so it now retires the pair.
    statement_retire_service.retire_statement(db_session, account_id=bank.id, statement_id=other_sid, note="t",
                                              label="owner-test", request_id=None)
    db_session.commit()
    assert _active(db_session, other_sid) == []
    _reconcile(db_session, sid)
    db_session.refresh(booking)
    assert (booking.status, booking.reason, booking.out_entry_id) == ("retired", "twin", None)
    assert [c.entry_id for c in _active(db_session, sid)] == [out_leg.id]


@pytest.mark.parametrize("path", ["sweep", "direct"])
def test_a_pair_claimed_only_on_its_target_leg_is_retired_by_the_owner_transfer_the_bank_line_claimed(
        seed, db_session, run, portfolio_stub, monkeypatch, path):
    """AGENT-729: only the pair's BANK leg tells whether the bank line claimed the pair. Here the target account's own
    statement claims the pair's incoming leg, the owner then records the transfer, and the bank statement's reconcile
    finds the pair busy, so its line takes the owner's leg. On the next pass the owner's covered transfer is this
    pair's twin: the pair goes, in the sweep and in the locked re-check alike. Keyed on either leg, the target's claim
    would hide the twin and both transfers would stay."""
    bank, target = settlement_bank(seed, db_session)
    booking = seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12000",
                            fingerprint="cathay:2026-09-10:aa", ids=("ct:5",))
    # a stand-in leg is claimable only on a settlement account's statement: make the target one as well
    target.settlement_source, target.statement_live_from = bank.settlement_source, date(2026, 1, 1)
    db_session.commit()
    target_sid = submit_bank(db_session, run, target, [settle_line(1, date(2026, 9, 14), "12000")])
    db_session.refresh(booking)
    assert [c.entry_id for c in _active(db_session, target_sid)] == [booking.in_entry_id]
    out_leg, _ = _transfer(seed, bank, target, Decimal("12000"), date(2026, 9, 14))
    db_session.commit()

    def busy(*args, **kwargs):
        raise CodedConflictError(tss.SETTLEMENT_BUSY, "held by another transaction")

    with monkeypatch.context() as patch:
        patch.setattr(tss, "retire_pair", busy)
        sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12000")])
    db_session.refresh(booking)
    assert booking.status == "booked" and [c.entry_id for c in _active(db_session, sid)] == [out_leg.id]
    assert [c.entry_id for c in _active(db_session, target_sid)] == [booking.in_entry_id]
    if path == "sweep":
        _reconcile(db_session, sid)
    else:
        assert tss.retire_pair(db_session, booking, reason="twin") == {target_sid}
        db_session.commit()
    db_session.refresh(booking)
    assert (booking.status, booking.reason, booking.out_entry_id, booking.in_entry_id) == ("retired", "twin", None, None)
    assert [c.entry_id for c in _active(db_session, sid)] == [out_leg.id] and _active(db_session, target_sid) == []


def test_find_twins_unclaimed_checks_the_bank_side_peer_leg_for_mirror_candidates(seed, db_session, run):
    bank, target = settlement_bank(seed, db_session)
    out_leg, in_leg = _transfer(seed, bank, target, Decimal("12000"), date(2026, 9, 14))
    db_session.commit()
    common = dict(account_id=bank.id, target_account_id=target.id, amount=Decimal("-12000"),
                  settlement_date=date(2026, 9, 14), window_days=3)
    target_sid = submit_bank(db_session, run, target, [bank_line(1, date(2026, 9, 14), "轉帳存入", "12000")])
    assert [c.entry_id for c in _active(db_session, target_sid)] == [in_leg.id]
    # Coverage on the mirror leg alone (on the target account's statement) does not remove the candidate.
    assert tss.find_twins(db_session, **common, exclude=[out_leg.id], unclaimed=True) == [in_leg.id]
    assert tss.find_twins(db_session, **common, unclaimed=True) == sorted([out_leg.id, in_leg.id])
    # Coverage on the bank-side peer leg removes both the bank-side entry and its mirror candidate.
    bank_sid = submit_bank(db_session, run, bank, [bank_line(1, date(2026, 9, 14), "轉帳支出", "-12000")])
    assert [c.entry_id for c in _active(db_session, bank_sid)] == [out_leg.id]
    assert tss.find_twins(db_session, **common, exclude=[out_leg.id], unclaimed=True) == []
    assert tss.find_twins(db_session, **common, unclaimed=True) == []
    assert tss.find_twins(db_session, **common, unclaimed=False) == sorted([out_leg.id, in_leg.id])


@pytest.mark.parametrize("net, kind", [("-12000", "expense"), ("8500", "income")])
def test_non_transfer_owner_entry_does_not_retire_settlement_pair_but_still_guards(
        seed, db_session, run, portfolio_stub, monkeypatch, net, kind):
    bank, target = settlement_bank(seed, db_session)
    booking = seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net=net,
                            fingerprint="cathay:2026-09-10:aa", ids=("ct:5",))
    out_id, in_id = booking.out_entry_id, booking.in_entry_id
    owner = make_entry(db_session, bank, net, kind=kind, entry_date=date(2026, 9, 14))
    db_session.commit()
    common = dict(account_id=bank.id, target_account_id=target.id, amount=Decimal(net),
                  settlement_date=date(2026, 9, 14), window_days=3, exclude=[out_id, in_id])
    assert tss.find_twins(db_session, **common) == [owner.id]
    assert tss.find_twins(db_session, **common, transfer_only=True) == []
    # Statement sweep path: a September statement with a settlement line runs `retire_twins_for_statement` over the pair
    # while leaving `owner` and `booking` unclaimed. Spy on `retire_pair` so the sweep's own filter is pinned too.
    retire_calls: list[tuple[int, str]] = []
    real_retire = tss.retire_pair

    def spy_retire(db, row, *, reason):
        retire_calls.append((row.id, reason))
        return real_retire(db, row, reason=reason)

    with monkeypatch.context() as patch:
        patch.setattr(tss, "retire_pair", spy_retire)
        submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 20), "-9999")])
    assert (booking.id, "twin") not in retire_calls
    db_session.refresh(booking)
    assert (booking.status, booking.reason) == ("booked", None)
    assert db_session.get(LedgerEntry, out_id) is not None and db_session.get(LedgerEntry, in_id) is not None
    # Direct locked re-check path: `retire_pair(reason="twin")` also refuses and leaves the pair and its legs intact.
    assert tss.retire_pair(db_session, booking, reason="twin") is None
    db_session.rollback()
    db_session.refresh(booking)
    assert (booking.status, booking.reason) == ("booked", None)
    assert db_session.get(LedgerEntry, out_id) is not None and db_session.get(LedgerEntry, in_id) is not None


def test_owner_transfer_to_third_account_retires_settlement_pair(seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    other = seed.account("其他帳戶")
    db_session.commit()
    booking = seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12305",
                            fingerprint="cathay:2026-09-10:aa", ids=("ct:5",))
    out_leg, _ = _transfer(seed, bank, other, Decimal("12305"), date(2026, 9, 14))
    db_session.commit()
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])
    db_session.refresh(booking)
    assert (booking.status, booking.reason, booking.out_entry_id, booking.in_entry_id) == ("retired", "twin", None, None)
    assert [c.entry_id for c in _active(db_session, sid)] == [out_leg.id]


def test_mirror_transfer_leg_on_target_account_retires_settlement_pair(seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    booking = seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12000",
                            fingerprint="cathay:2026-09-10:aa", ids=("ct:5",))
    out_leg, in_leg = _transfer(seed, bank, target, Decimal("12000"), date(2026, 9, 14))
    out_leg.entry_date = date(2026, 9, 1)  # outside the twin window so only the mirror leg on `target` matches
    db_session.commit()
    assert tss.find_twins(db_session, account_id=bank.id, target_account_id=target.id, amount=Decimal("-12000"),
                          settlement_date=date(2026, 9, 14), window_days=3,
                          exclude=[booking.out_entry_id, booking.in_entry_id], transfer_only=True) == [in_leg.id]
    submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 20), "-9999")])
    db_session.refresh(booking)
    assert (booking.status, booking.reason, booking.out_entry_id, booking.in_entry_id) == ("retired", "twin", None, None)


def test_settlement_orphan_is_reported_beside_plain_owner_entry_and_skipped_beside_transfer(
        seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    booking = seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12305",
                            fingerprint="cathay:2026-09-10:aa", ids=("ct:5",))
    make_entry(db_session, bank, "-12305", kind="expense", entry_date=date(2026, 9, 14))
    db_session.commit()
    sid = submit_bank(db_session, run, bank, [bank_line(1, date(2026, 9, 25), "ATM", "-1000")])
    hints = {(c.context or {}).get("hint"): c for c in _cases(db_session, sid, "open")}
    assert "orphaned_stand_in" in hints
    assert hints["orphaned_stand_in"].context["settlement_booking_id"] == booking.id
    assert hints["orphaned_stand_in"].entry_id == booking.out_entry_id
    stmt = db_session.get(AccountStatement, sid)
    assert [o["settlement_booking_id"] for o in stand_ins.orphans(db_session, stmt, [bank.id])] == [booking.id]
    # With an owner transfer twin in the window instead (while the stand-in is still booked and unclaimed),
    # `_settlement_orphans` skips the stand-in as before because the transfer twin will retire it.
    _transfer(seed, bank, target, Decimal("12305"), date(2026, 9, 14))
    db_session.commit()
    assert stand_ins.orphans(db_session, stmt, [bank.id]) == []



def test_retire_pair_is_settlement_busy_when_a_refund_of_a_leg_is_held(pg_engine, seed, db_session, run,
                                                                        portfolio_stub):
    """#296 M10: the retirement runs inside reconcile, which never waits. The delete's engine locks (refunds of the
    legs, their accrual windows) are taken NOWAIT inside the retire savepoint: a held refund is `settlement_busy` at
    once and nothing changes; once the refund is free the retire goes through."""
    bank, target = settlement_bank(seed, db_session)
    booking = seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12305",
                            fingerprint="cathay:2026-09-10:aa", ids=("ct:5",))
    _transfer(seed, bank, target, Decimal("12305"), date(2026, 9, 14))
    out_id = booking.out_entry_id
    refund_id = make_entry(db_session, bank, "10", kind="refund", entry_date=date(2026, 9, 15),
                           refunds_entry_id=out_id).id
    db_session.commit()

    holder = pg_engine.connect()
    try:
        holder.begin()
        holder.execute(text("SELECT id FROM ledger_entry WHERE id = :id FOR UPDATE"), {"id": refund_id})
        db_session.execute(text("SET lock_timeout = '3s'"))  # a regression waits; fail it instead of hanging
        booking_id, leg_ids = booking.id, [booking.out_entry_id, booking.in_entry_id]
        started = time.monotonic()
        with pytest.raises(CodedConflictError) as caught:
            tss.retire_pair(db_session, booking, reason="twin")
        assert caught.value.code == "settlement_busy"
        assert time.monotonic() - started < 1.5 and "lock timeout" not in str(caught.value.__cause__), \
            "the retire waited (lock timeout), it did not refuse at once"
        prober = pg_engine.connect()  # the busy result left the booking row and its legs unlocked
        try:
            prober.begin()
            prober.execute(text("SELECT id FROM settlement_booking WHERE id = :id FOR UPDATE NOWAIT"),
                           {"id": booking_id})
            prober.execute(text("SELECT id FROM ledger_entry WHERE id = ANY(:ids) FOR UPDATE NOWAIT"),
                           {"ids": [i for i in leg_ids if i is not None]})
        finally:
            prober.rollback()
            prober.close()
        db_session.rollback()
    finally:
        holder.rollback()
        holder.close()
        db_session.execute(text("SET lock_timeout = 0"))
    db_session.refresh(booking)
    assert (booking.status, booking.out_entry_id) == ("booked", out_id)
    assert tss.retire_pair(db_session, booking, reason="twin") is not None
    db_session.commit()
    assert db_session.get(LedgerEntry, refund_id).refunds_entry_id is None

def test_a_new_statement_flags_its_live_neighbour_for_recheck(seed, db_session, run, portfolio_stub):
    bank, _ = settlement_bank(seed, db_session)
    aug = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 8, 31), "-5000")], period=AUG)
    submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 1), "-5000")])
    assert db_session.get(AccountStatement, aug).needs_recheck is True


def test_a_window_past_the_calendar_assigns_nothing(seed, db_session, run, portfolio_stub):
    bank, _ = settlement_bank(seed, db_session)
    portfolio_stub.rows = feed(("2028-01-04", "2028-01-06", "-1000", ("ct:5",)))
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2028, 1, 6), "-1000")],
                      period=(date(2028, 1, 1), date(2028, 1, 31)))
    result = _reconcile(db_session, sid)
    assert portfolio_stub.calls == []                                                           # no provable bound
    assert (result.settlement_source_unavailable, result.settlements["unavailable_code"]) == (True, "calendar_expired")
    assert _cases(db_session, sid, "open")[0].context["hint"] == "settlement_pending"


def test_a_long_holiday_settlement_is_fetched_by_settlement_date(seed, db_session, run, portfolio_stub):
    bank, _ = settlement_bank(seed, db_session)
    portfolio_stub.rows = feed(("2026-02-13", "2026-02-24", "-12305", ("ct:5",)),  # last session before 春節, printed
                               ("2026-02-23", None, "-12305", ("ct:6",), {"date_source": "legs"}))  # CSV-only, 02-25
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 2, 24), "-12305")],
                      period=(date(2026, 2, 24), date(2026, 3, 23)))
    (case,) = _cases(db_session, sid, "open")
    assert (case.kind, case.context["hint"]) == ("ambiguous", "settlement_ambiguous") and len(case.candidates) == 2
    # T+2(02-12) = 02-23 ≥ 02-19, T+2(02-11) = 02-13 < 02-19: from business_days, not a constant
    assert portfolio_stub.calls[-1]["settle_from"] == "2026-02-19" and portfolio_stub.calls[-1]["from"] == "2026-02-12"


def test_an_incomplete_feed_answer_assigns_nothing(seed, db_session, run, portfolio_stub):
    bank, _ = settlement_bank(seed, db_session)
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:5",)))
    portfolio_stub.narrow = True
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])
    result = _reconcile(db_session, sid)
    (case,) = _cases(db_session, sid, "open")
    assert (case.context["hint"], result.settlement_source_unavailable, result.settlements["unavailable_code"]) == (
        "settlement_pending", True, "incomplete")


def test_undated_rows_are_counted_through_to_the_result(seed, db_session, run, portfolio_stub):
    bank, _ = settlement_bank(seed, db_session)
    portfolio_stub.rows = feed(("2027-12-29", None, "-1000", ("ct:5",), {"date_source": "legs"}))  # T+2 past 2027-12-31
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2027, 12, 26), "-1000")],
                      period=(date(2027, 12, 1), date(2027, 12, 26)))  # settle_hi = 12-31, still covered (B3)
    result = _reconcile(db_session, sid)
    assert result.settlements["unknown_dates"] == 1
    assert _cases(db_session, sid, "open")[0].context["hint"] == "settlement_pending"


def test_a_covered_neighbour_line_still_contests(seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    _transfer(seed, bank, target, Decimal("5000"), date(2026, 9, 30))  # the owner recorded September's line
    portfolio_stub.rows = feed(("2026-09-29", "2026-10-01", "-5000", ("ct:5",)))
    sep = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 30), "-5000")])  # owner twin → covered
    assert _cases(db_session, sep, "open") == []
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 10, 2), "-5000")], period=OCT)
    (case,) = _cases(db_session, sid, "open")
    assert (case.kind, case.context["hint"]) == ("ambiguous", "settlement_ambiguous")  # 09-30 contests 10-01


def test_date_only_drift_on_a_claimed_row_opens_source_drift(seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12305",
                  fingerprint="cathay:2026-09-10:aa", ids=("ct:5",))
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:5",)), fingerprint="cathay:2026-09-10:aa")
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-15", "-12305", ("ct:5",)),
                               fingerprint="cathay:2026-09-10:aa")  # only the printed date moved
    _reconcile(db_session, sid)
    (case,) = _cases(db_session, sid, "open")
    assert (case.kind, case.context["hint"], case.context["now"]["settlement_date"]) == (
        "settlement", "source_drift", "2026-09-15")
    assert len(_active(db_session, sid)) == 1 and db_session.scalar(select(SettlementBooking.status)) == "booked"


def test_drift_case_is_carried_while_the_feed_is_down(seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12305",
                  fingerprint="cathay:2026-09-10:aa", ids=("ct:5",))
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-15", "-12305", ("ct:5",)), fingerprint="cathay:2026-09-10:aa")
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])
    (drift,) = _cases(db_session, sid, "open")
    portfolio_stub.down = True
    _reconcile(db_session, sid)  # the owner still sees it: silence never supersedes a drift case
    assert [c.id for c in _cases(db_session, sid, "open")] == [drift.id]


def test_drift_is_still_read_when_the_window_is_past_the_calendar(seed, db_session, run, portfolio_stub):
    """#243: `calendar_expired` made no call, so it is no sign of an outage: the drift re-reads (trade axis, no
    business-day maths) still run and a changed booked row still opens its case."""
    bank, target = settlement_bank(seed, db_session)
    seed_stand_in(db_session, bank, target, settlement_date=date(2028, 1, 6), net="-12305",
                  fingerprint="cathay:2028-01-04:aa", ids=("ct:5", "ct:7"))
    portfolio_stub.rows = feed(("2028-01-04", "2028-01-06", "-12305", ("ct:5", "ct:7")),
                               fingerprint="cathay:2028-01-04:aa", amounts=("-12299", "-6"))  # offsetting edit
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2028, 1, 6), "-12305")],
                      period=(date(2028, 1, 1), date(2028, 1, 31)))
    result = _reconcile(db_session, sid)
    assert result.settlements["unavailable_code"] == "calendar_expired"
    assert portfolio_stub.calls and {(c["from"], c["to"]) for c in portfolio_stub.calls} == {
        ("2028-01-04", "2028-01-04")}                           # the booked row's trade day only: no window read
    assert [(c.kind, c.context["hint"]) for c in _cases(db_session, sid, "open")] == [("settlement", "source_drift")]


def test_reconcile_tombstones_an_owner_deleted_bank_booking_before_reserving(seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    booking = seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12305",
                            fingerprint="cathay:2026-09-10:aa", ids=("ct:5",), origin="bank")
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:5",)), fingerprint="cathay:2026-09-10:aa")
    ews.delete_entry(db_session, booking.out_entry_id)
    db_session.commit()
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])  # no job ran
    db_session.refresh(booking)
    (case,) = _cases(db_session, sid, "open")
    assert (booking.status, booking.items) == ("owner_deleted", [])
    assert (case.kind, case.context["owner_deleted"]) == ("settlement", True)


def test_a_retired_or_historical_neighbours_line_is_not_in_the_graph(seed, db_session, run, portfolio_stub):
    bank, _ = settlement_bank(seed, db_session)
    portfolio_stub.rows = feed(("2026-09-29", "2026-10-01", "-5000", ("ct:5",)))
    old = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 30), "-5000")])  # would contest 10-01
    statement_retire_service.retire_statement(db_session, account_id=bank.id, statement_id=old, note="t",
                                              label="owner-test", request_id=None)
    db_session.commit()
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 10, 2), "-5000")], period=OCT)
    assert [c.kind for c in _cases(db_session, sid, "open")] == ["settlement"]  # the retired line does not contest (B4)


def test_neighbour_lines_at_the_window_edge_are_in_the_graph(seed, db_session, run, portfolio_stub):
    bank, _ = settlement_bank(seed, db_session)
    portfolio_stub.rows = feed(("2026-09-29", "2026-10-01", "-5000", ("ct:5",)))
    sep = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 30), "-5000")])  # within 10-01's window
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 10, 2), "-5000")], period=OCT)
    assert {c.context.get("hint") for c in _cases(db_session, sid, "open")} == {"settlement_ambiguous"}
    assert db_session.get(AccountStatement, sep).needs_recheck is True  # the hook only flags September …
    _reconcile(db_session, sep)  # … its own reconcile sees October's line (B6)
    assert {c.context.get("hint") for c in _cases(db_session, sep, "open")} == {"settlement_ambiguous"}


def test_the_reconcile_route_reports_the_settlement_outcome(client, seed, db_session, run, portfolio_stub,
                                                            monkeypatch):
    monkeypatch.setenv(auth.TOKENS_ENV, "spa:spa-token")
    monkeypatch.setenv(auth.SCOPES_ENV, "spa=legacy")
    monkeypatch.setenv(auth.FEATURE_ENV, "true")
    bank, _ = settlement_bank(seed, db_session)
    portfolio_stub.down = True
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])
    done = client.post(f"/accounts/{bank.id}/statements/{sid}/reconcile", headers={"Authorization": "Bearer spa-token"})
    assert done.status_code == 200, done.text
    body = done.json()
    assert (body["settlement_source_unavailable"], body["settlements"]["unavailable_code"],
            body["settlements"]["pending"]) == (True, "http_503", 1)


def test_an_owner_edited_leg_tombstones_the_row_and_keeps_its_reservation(seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    booking = seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12305",
                            fingerprint="cathay:2026-09-10:aa", ids=("ct:5",))
    db_session.execute(update(LedgerEntry).where(LedgerEntry.id == booking.in_entry_id).values(source="manual"))
    db_session.commit()  # the owner took the target leg over (PUT /transfers)
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:5",)), fingerprint="cathay:2026-09-10:aa")
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 15), "-12305")])
    db_session.refresh(booking)
    assert (booking.status, [i.source_id for i in booking.items]) == ("owner_edited", ["ct:5"])
    # the edited pair still records the event: no longer a stand-in, its bank leg meets the line as any owner entry
    # does, and ct:5 stays reserved — never offered to another line
    (held,) = _active(db_session, sid)
    assert (held.entry_id, _cases(db_session, sid, "open")) == (booking.out_entry_id, [])
    assert "ct:5" in tss.reservations(db_session)[1]


def test_a_claimed_stand_in_is_never_retired_for_a_source_reason(seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    booking = seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12305",
                            fingerprint="cathay:2026-09-10:aa", ids=("ct:5",))
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])
    assert len(_active(db_session, sid)) == 1
    assert tss.retire_pair(db_session, db_session.get(SettlementBooking, booking.id), reason="gone") is None
    db_session.commit()
    db_session.refresh(booking)
    assert (booking.status, len(_active(db_session, sid))) == ("booked", 1)  # AGENT-360 major 2


def test_a_held_booking_row_is_settlement_busy_never_a_wait(pg_engine, seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    booking = seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12305",
                            fingerprint="cathay:2026-09-10:aa", ids=("ct:5",))
    ews.delete_entry(db_session, booking.out_entry_id)  # the owner deleted the pair
    db_session.commit()
    holder = sessionmaker(bind=pg_engine)()
    try:
        holder.execute(text("SELECT id FROM settlement_booking WHERE id = :id FOR UPDATE"), {"id": booking.id})
        with pytest.raises(CodedConflictError) as caught:
            tss.lock_pair(db_session, db_session.get(SettlementBooking, booking.id))
        assert caught.value.code == tss.SETTLEMENT_BUSY
        # the session is still usable after the busy savepoint; the held row waits for the next run, still reserving
        assert tss.housekeep(db_session, bank.id) == {"owner_deleted": 0, "owner_edited": 0, "settlement_busy": 1}
        db_session.commit()
    finally:
        holder.rollback()
        holder.close()
    assert tss.housekeep(db_session, bank.id)["owner_deleted"] == 1


def test_the_neighbour_flag_lands_after_the_ingest_commit_when_the_hook_pass_yields(
        client, seed, db_session, run, portfolio_stub, monkeypatch):
    monkeypatch.setenv(auth.TOKENS_ENV, "worker:worker-token")
    monkeypatch.setenv(auth.SCOPES_ENV, "worker=ingest")
    monkeypatch.setenv(auth.FEATURE_ENV, "true")
    bank, _ = settlement_bank(seed, db_session)
    aug = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 8, 31), "-5000")], period=AUG)
    assert db_session.get(AccountStatement, aug).needs_recheck is False
    real = rec.reconcile

    def yielded(*args, **kwargs):  # the hook pass meets a held candidate row
        raise CodedConflictError("reconcile_busy", "held")

    monkeypatch.setattr(rec, "reconcile", yielded)
    r, token = run
    body = RevisionIn(run_id=r.id, lease_token=token, file_id=None, account_id=bank.id, kind="bank", parser="t",
                      parser_version="1", currency=bank.currency, period_start=SEP[0], period_end=SEP[1],
                      opening_balance=Decimal(0), statement_total=Decimal("-5000"),
                      lines=[settle_line(1, date(2026, 9, 1), "-5000")], raw={})
    done = client.post("/statements/revisions", headers={"Authorization": "Bearer worker-token"},
                       json=body.model_dump(mode="json"))
    assert done.status_code == 201, done.text
    sep = done.json()["statement_id"]
    db_session.expire_all()
    # the pass yielded (its own statement waits for the batch), yet the neighbour flag was written after the commit
    assert (db_session.get(AccountStatement, sep).needs_recheck, db_session.get(AccountStatement, aug).needs_recheck) \
        == (True, True)
    monkeypatch.setattr(rec, "reconcile", real)
    (item,) = list(rec.reconcile_each(db_session, [sep]))  # the batch path then completes the yielded pass
    db_session.commit()
    assert item["result"].skipped is None and len(_cases(db_session, sep, "open")) == 1
    assert db_session.get(AccountStatement, aug).needs_recheck is True


def _two_claimed(seed, db_session, run, portfolio_stub):
    """Two stand-ins of two items each, both claimed by a September statement: `(statement id, rows a, rows b)` with
    the feed rows they were booked from."""
    bank, target = settlement_bank(seed, db_session)
    for day, net, fp in ((14, "-12305", "cathay:2026-09-10:aa"), (15, "-4000", "cathay:2026-09-11:bb")):
        seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, day), net=net, fingerprint=fp,
                      ids=(f"ct:{day}", f"ct:{day}9"))
    a = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:14", "ct:149")), fingerprint="cathay:2026-09-10:aa")
    b = feed(("2026-09-11", "2026-09-15", "-4000", ("ct:15", "ct:159")), fingerprint="cathay:2026-09-11:bb")
    portfolio_stub.rows = a + b
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305"),
                                              settle_line(2, date(2026, 9, 15), "-4000")])
    assert len(_active(db_session, sid)) == 2 and _cases(db_session, sid, "open") == []
    return sid, a, b


def _edited(rows, *amounts):
    """The same feed row with its item amounts moved (an offsetting edit: same net, same ids, same fingerprint)."""
    return [{**r, "items": [{**i, "amount": f"{Decimal(a):.4f}"} for i, a in zip(r["items"], amounts)]} for r in rows]


def test_drift_reads_stop_after_the_first_failure(seed, db_session, run, portfolio_stub):
    sid, a, b = _two_claimed(seed, db_session, run, portfolio_stub)
    portfolio_stub.rows = _edited(a, "-12299", "-6") + _edited(b, "-3990", "-10")  # both differ: both need a re-read
    portfolio_stub.fail_after = len(portfolio_stub.calls) + 1  # the window read answers, every later read fails
    result = _reconcile(db_session, sid)
    # one failed drift re-read; the second claimed line is not re-read (and nothing is superseded by the silence)
    assert len(portfolio_stub.calls) == portfolio_stub.fail_after + 1
    assert (result.settlement_source_unavailable, result.settlements["drift"]) == (False, 0)
    assert _cases(db_session, sid, "open") == []


def test_a_failed_re_read_keeps_its_case_while_the_window_read_still_clears_the_next_line(seed, db_session, run,
                                                                                          portfolio_stub):
    """Review of #241: the window read's proof does not depend on the re-reads. Line 1 still differs and its re-read
    fails → its open case is carried; line 2 is shown with its booked facts again → its case closes, with no call."""
    sid, a, b = _two_claimed(seed, db_session, run, portfolio_stub)
    portfolio_stub.rows = _edited(a, "-12299", "-6") + _edited(b, "-3990", "-10")
    _reconcile(db_session, sid)
    first, second = sorted(_cases(db_session, sid, "open"), key=lambda c: c.line_id)
    assert {first.context["hint"], second.context["hint"]} == {"source_drift"}
    portfolio_stub.rows = _edited(a, "-12299", "-6") + b               # b is back to its booked facts
    portfolio_stub.fail_after = len(portfolio_stub.calls) + 1          # the window read answers, the re-read fails
    result = _reconcile(db_session, sid)
    assert len(portfolio_stub.calls) == portfolio_stub.fail_after + 1  # one failed re-read, nothing for line 2
    assert [c.id for c in _cases(db_session, sid, "open")] == [first.id]
    assert result.settlements["drift"] == 1


def test_claimed_rows_the_window_read_shows_unchanged_cost_no_drift_read(seed, db_session, run, portfolio_stub):
    """#241: the reconcile's one window read already proves the claimed bookings unchanged — no call per claimed
    line while the statement row and its locks are held."""
    sid, _, _ = _two_claimed(seed, db_session, run, portfolio_stub)
    before = len(portfolio_stub.calls)
    result = _reconcile(db_session, sid)
    assert len(portfolio_stub.calls) == before + 1 and portfolio_stub.calls[-1]["settle_from"] == "2026-08-27"
    assert (result.settlements["claimed"], result.settlements["drift"]) == (2, 0)
    assert _cases(db_session, sid, "open") == []


def test_only_the_claimed_row_that_differs_in_the_window_read_is_re_read(seed, db_session, run, portfolio_stub):
    sid, a, b = _two_claimed(seed, db_session, run, portfolio_stub)
    portfolio_stub.rows = a + _edited(b, "-3990", "-10")
    before = len(portfolio_stub.calls)
    result = _reconcile(db_session, sid)
    assert len(portfolio_stub.calls) == before + 2                      # the window read, then one trade-axis re-read
    assert (portfolio_stub.calls[-1]["from"], portfolio_stub.calls[-1]["to"]) == ("2026-09-11", "2026-09-11")
    (case,) = _cases(db_session, sid, "open")
    assert (case.kind, case.context["hint"], result.settlements["drift"]) == ("settlement", "source_drift", 1)
    assert [i["amount"] for i in case.context["now"]["items"]] == ["-3990.0000", "-10.0000"]
    assert case.context["booked"]["fingerprint"] == "cathay:2026-09-11:bb"


class _SwapAfter(list):
    """`portfolio_stub.calls` that changes the served rows as the n-th request is recorded: the stub records a
    request before it reads `.rows`, so the n-th request is the first one answered from the new rows."""

    def __init__(self, seen, stub, at, rows):
        super().__init__(seen)
        self.stub, self.at, self.rows = stub, at, rows

    def append(self, item):
        super().append(item)
        if len(self) == self.at:
            self.stub.rows = self.rows


def test_a_drift_case_rests_on_the_re_read_never_on_the_window_read(seed, db_session, run, portfolio_stub):
    """#241: the window read is the older one (made before the row locks). When it shows other facts but the
    trade-axis re-read shows the booked ones again, no case opens."""
    sid, a, b = _two_claimed(seed, db_session, run, portfolio_stub)
    portfolio_stub.rows = _edited(a, "-12299", "-6") + b               # what the window read sees
    before = len(portfolio_stub.calls)
    portfolio_stub.calls = _SwapAfter(portfolio_stub.calls, portfolio_stub, before + 2, a + b)  # back for the re-read
    result = _reconcile(db_session, sid)
    assert len(portfolio_stub.calls) == before + 2 and result.settlements["drift"] == 0
    assert _cases(db_session, sid, "open") == []


def test_a_claimed_row_missing_from_the_window_read_is_re_read_before_it_counts_as_gone(seed, db_session, run,
                                                                                         portfolio_stub):
    sid, a, b = _two_claimed(seed, db_session, run, portfolio_stub)
    portfolio_stub.rows = a                                            # b's trade day vanished from the feed
    before = len(portfolio_stub.calls)
    _reconcile(db_session, sid)
    assert len(portfolio_stub.calls) == before + 2
    assert (portfolio_stub.calls[-1]["from"], portfolio_stub.calls[-1]["to"]) == ("2026-09-11", "2026-09-11")
    (case,) = _cases(db_session, sid, "open")
    assert (case.context["hint"], case.context["now"]) == ("source_drift", None)


def test_an_open_drift_case_closes_once_the_window_read_shows_the_booked_facts_again(seed, db_session, run,
                                                                                      portfolio_stub):
    sid, a, b = _two_claimed(seed, db_session, run, portfolio_stub)
    portfolio_stub.rows = a + _edited(b, "-3990", "-10")
    _reconcile(db_session, sid)
    assert len(_cases(db_session, sid, "open")) == 1
    portfolio_stub.rows = a + b
    before = len(portfolio_stub.calls)
    _reconcile(db_session, sid)
    assert len(portfolio_stub.calls) == before + 1 and _cases(db_session, sid, "open") == []


def _settlement(trade_date, settlement_date, net, ids, fingerprint, currency="TWD"):
    (raw,) = feed((trade_date, settlement_date, net, ids), fingerprint=fingerprint)
    return portfolio_client._settlement({**raw, "currency": currency})


def test_the_window_read_proves_a_pair_unchanged_only_with_both_parts(seed, db_session):
    """#241 `_unchanged_in` for a pair (`a+b`): both parts among the window's rows, merged again, with the booked
    facts. One part missing, a part in another currency, other facts, or no window feed proves nothing."""
    bank, _ = settlement_bank(seed, db_session)
    one = _settlement("2026-09-10", "2026-09-14", "-100", ("ct:1",), "cathay:2026-09-10:aa")
    two = _settlement("2026-09-11", "2026-09-14", "-200", ("ct:2",), "cathay:2026-09-11:bb")
    other = _settlement("2026-09-12", "2026-09-16", "-300", ("ct:3",), "cathay:2026-09-12:cc")
    merged = tss.settlement_match.merge((one, two))
    row = SettlementBooking(fingerprint=merged.fingerprint, trade_date=merged.trade_date,
                            settlement_date=merged.settlement_date, facts=tss.facts_of(merged))

    def window(*rows):
        return portfolio_client.Feed(rows=tuple(rows), bounds=None, complete=True)

    assert tss._unchanged_in(window(other, two, one), bank, row) is True
    assert tss._unchanged_in(window(one, other), bank, row) is False
    assert tss._unchanged_in(None, bank, row) is False
    foreign = _settlement("2026-09-11", "2026-09-14", "-200", ("ct:2",), "cathay:2026-09-11:bb", currency="USD")
    assert tss._unchanged_in(window(one, foreign), bank, row) is False
    moved = _settlement("2026-09-11", "2026-09-14", "-201", ("ct:2",), "cathay:2026-09-11:bb")
    assert tss._unchanged_in(window(one, moved), bank, row) is False
    late = _settlement("2026-09-11", "2026-09-15", "-200", ("ct:2",), "cathay:2026-09-11:bb")  # no longer one pair
    assert tss._unchanged_in(window(one, late), bank, row) is False


def test_the_shared_selection_answers_none_for_half_a_pair_or_another_trade_day(seed, db_session):
    """`_facts_among` (the selection `facts_now` and the window comparison share): one part of a pair is not the
    pair, and a single fingerprint counts only on its own trade day."""
    bank, _ = settlement_bank(seed, db_session)
    one = _settlement("2026-09-10", "2026-09-14", "-100", ("ct:1",), "cathay:2026-09-10:aa")
    two = _settlement("2026-09-11", "2026-09-14", "-200", ("ct:2",), "cathay:2026-09-11:bb")
    pair = dict(fingerprint="cathay:2026-09-10:aa+cathay:2026-09-11:bb", trade_date=date(2026, 9, 10),
                settlement_date=date(2026, 9, 14))
    assert tss._facts_among([one, two], bank, **pair)["net_amount"] == "-300.0000"
    assert tss._facts_among([one], bank, **pair) is None
    assert tss._facts_among([one, two], bank, **{**pair, "settlement_date": None}) is None
    single = dict(fingerprint="cathay:2026-09-10:aa", settlement_date=date(2026, 9, 14))
    assert tss._facts_among([one, two], bank, trade_date=date(2026, 9, 10), **single)["net_amount"] == "-100.0000"
    assert tss._facts_among([one, two], bank, trade_date=date(2026, 9, 9), **single) is None


def test_a_historical_reconcile_makes_no_drift_read(seed, db_session, run, portfolio_stub):
    bank, target = settlement_bank(seed, db_session)
    bank.statement_live_from = date(2026, 12, 1)  # September is a historical statement
    db_session.commit()
    seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12305",
                  fingerprint="cathay:2026-09-10:aa", ids=("ct:5",))
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:5",)), fingerprint="cathay:2026-09-10:aa")
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])
    assert db_session.get(AccountStatement, sid).mode == "historical" and len(_active(db_session, sid)) == 1
    before = len(portfolio_stub.calls)
    result = _reconcile(db_session, sid)
    assert len(portfolio_stub.calls) == before + 1 and result.settlements["drift"] == 0  # the window read only


def test_the_window_read_comes_before_any_row_lock(seed, db_session, run, portfolio_stub, monkeypatch):
    bank, target = settlement_bank(seed, db_session)
    booking = seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 14), net="-12305",
                            fingerprint="cathay:2026-09-10:aa", ids=("ct:5",))
    ews.delete_entry(db_session, booking.out_entry_id)  # housekeep locks the row and its legs
    db_session.commit()
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:5",)))
    seen: list[tuple[str, int]] = []

    def spy(name, real):
        def wrapped(*args, **kwargs):
            seen.append((name, len(portfolio_stub.calls)))
            return real(*args, **kwargs)
        return wrapped

    for module, name in ((pair_locks, "lock_row"), (pair_locks, "lock_legs"), (rec, "_lock_candidates")):
        monkeypatch.setattr(module, name, spy(name, getattr(module, name)))
    submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305"),
                                        bank_line(2, date(2026, 9, 15), "ATM", "-1000")])
    db_session.refresh(booking)
    assert booking.status == "owner_deleted" and {"lock_row", "_lock_candidates"} <= {n for n, _ in seen}
    assert {calls for _, calls in seen} == {1}  # every lock was taken after the one window read


@pytest.mark.parametrize("stored", ["", "portfolio:cathy"])
def test_an_unknown_stored_source_is_neither_rechecked_nor_read_by_the_job(seed, db_session, run, portfolio_stub, stored):
    """Final review Minor 3: owner SQL can store what the PATCH schema refuses; the re-check list and the job's
    account list both take the known sources only, so "" and a typo are treated alike."""
    from app.services import settings_service
    bank, target = settlement_bank(seed, db_session)
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])   # feed empty -> pending
    seed_stand_in(db_session, bank, target, settlement_date=date(2026, 9, 21), net="-500",
                  fingerprint="cathay:2026-09-17:ct:9", ids=("ct:9",))
    settings = settings_service.read_settlement_settings(db_session)
    assert tss.recheck_statement_ids(db_session) == [sid] and [a for a, _ in tss._accounts(db_session, settings)] == [bank.id]
    db_session.execute(update(type(bank)).where(type(bank).id == bank.id).values(settlement_source=stored))
    db_session.commit()
    assert tss.recheck_statement_ids(db_session) == [] and tss._accounts(db_session, settings) == []


def test_a_reconcile_on_a_typo_source_reports_unknown_source_without_a_call(seed, db_session, run, portfolio_stub):
    """#246: the reconcile still runs on such an account (it has a stored source and a settlement line). It used to
    ask the portfolio for a broker that does not exist on every run; now it fails closed before any call, with a code
    that names the misconfiguration. The cases stay as they were."""
    bank, target = settlement_bank(seed, db_session)
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])   # feed empty -> pending
    before = [(c.id, c.kind, c.context.get("hint")) for c in _cases(db_session, sid, "open")]
    db_session.execute(update(type(bank)).where(type(bank).id == bank.id).values(settlement_source="portfolio:cathy"))
    db_session.commit(); db_session.expire_all()
    calls = (len(portfolio_stub.calls), len(portfolio_stub.dividend_calls))
    result = _reconcile(db_session, sid)
    assert (result.settlement_source_unavailable, result.settlements["unavailable_code"]) == (True, "unknown_source")
    assert (len(portfolio_stub.calls), len(portfolio_stub.dividend_calls)) == calls            # no HTTP call at all
    assert [(c.id, c.kind, c.context.get("hint")) for c in _cases(db_session, sid, "open")] == before


def test_a_failed_neighbour_flag_logs_the_class_name_only(seed, db_session, run, portfolio_stub, monkeypatch, caplog):
    """Final review Minor 5: no message, no traceback (a driver message can carry amounts)."""
    import logging
    bank, _ = settlement_bank(seed, db_session)
    sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])

    calls = 0

    def boom(db, statement):
        nonlocal calls
        calls += 1
        raise ValueError("amount 12305")

    monkeypatch.setattr(tss, "neighbour_statement_ids", boom)
    monkeypatch.setattr(rec.log, "disabled", False)  # alembic's fileConfig disables loggers created before it
    with caplog.at_level(logging.INFO, logger=rec.log.name):
        assert rec.flag_neighbours_safe(db_session, sid) == 0
    assert calls == 1  # non-OperationalError is not retried
    (record,) = [r for r in caplog.records if r.getMessage().startswith("reconciliation.neighbour_flag_failed")]
    assert record.getMessage() == "reconciliation.neighbour_flag_failed: ValueError" and record.exc_info is None
    assert "12305" not in caplog.text


def test_settlement_account_still_gets_the_seven_day_same_account_flag(
        seed, db_session, run, portfolio_stub, monkeypatch):
    """Regression: a `settlement_source` account still includes `trade_settlement_service.neighbour_statement_ids`
    (±7 days) even when the guard's own population window is narrower, while an ordinary bank account does not."""
    bank, _ = settlement_bank(seed, db_session)
    plain = seed.account("一般戶", statement_live_from=date(2026, 1, 1))
    db_session.commit()
    prev_period = (date(2026, 8, 1), date(2026, 8, 26))  # 6 days before Sep 1: outside ±2 guard, inside ±7 settlement
    prev_settle = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 8, 25), "-5000")], period=prev_period)
    prev_plain = submit_bank(db_session, run, plain, [bank_line(1, date(2026, 8, 25), "ATM", "-5000")],
                             period=prev_period)
    monkeypatch.setattr(rec.matching, "population_window_days", lambda rules: 2)
    submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 1), "-5000")], period=SEP)
    submit_bank(db_session, run, plain, [bank_line(1, date(2026, 9, 1), "ATM", "-5000")], period=SEP)
    db_session.expire_all()
    assert db_session.get(AccountStatement, prev_settle).needs_recheck is True
    assert db_session.get(AccountStatement, prev_plain).needs_recheck is False


def test_a_feed_in_another_currency_leaves_every_line_pending_and_books_nothing(seed, db_session, run, portfolio_stub,
                                                                                policy_on, monkeypatch, caplog):
    """PR #234 review finding 1: a feed answering in a currency other than the account's is treated as an
    unavailable source — every settlement line pending, code `currency_mismatch`, logged by code only."""
    import logging
    from sqlalchemy import func
    from app.services import policy_service
    policy_on()
    bank, _ = settlement_bank(seed, db_session)
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:5",), {"currency": "USD"}))
    monkeypatch.setattr(tss.logger, "disabled", False)  # alembic's fileConfig disables loggers created before it
    with caplog.at_level(logging.INFO, logger=tss.logger.name):
        sid = submit_bank(db_session, run, bank, [settle_line(1, date(2026, 9, 14), "-12305")])
        policy_service.run_policy(db_session, sid)
        result = _reconcile(db_session, sid)
    assert result.settlement_source_unavailable is True
    assert (result.settlements["unavailable_code"], result.settlements["pending"], result.settlements["booked"]) == (
        "currency_mismatch", 1, 0)
    (case,) = _cases(db_session, sid, "open")
    assert (case.kind, case.context["hint"], case.context["nearest"]) == ("line_unmatched", "settlement_pending", None)
    assert db_session.scalar(select(func.count(SettlementBooking.id))) == 0
    assert db_session.scalar(select(func.count(LedgerEntry.id)).where(LedgerEntry.account_id == bank.id)) == 0
    records = [r for r in caplog.records if r.getMessage() == "settlement.currency_mismatch"]
    assert records and {r.code for r in records} == {"currency_mismatch"} and "12305" not in caplog.text


def test_drift_is_not_read_from_a_feed_in_another_currency(seed, db_session, run, portfolio_stub):
    """The re-read behind drift and `book_settlement` (`facts_now`) refuses a row in another currency."""
    bank, _ = settlement_bank(seed, db_session)
    portfolio_stub.rows = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:5",), {"currency": "USD"}))
    with pytest.raises(tss.PortfolioUnavailable) as info:
        tss.facts_now(db_session, bank, fingerprint=portfolio_stub.rows[0]["fingerprint"], trade_date=date(2026, 9, 10),
                      settlement_date=date(2026, 9, 14))
    assert info.value.code == "currency_mismatch"
