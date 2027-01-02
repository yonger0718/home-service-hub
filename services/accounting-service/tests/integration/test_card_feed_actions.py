"""Card feed step 3 integration tests: payment matching and review actions (link, ignore, reopen).

Every id, account, merchant and amount here is invented (identifiers start with ``0000``).
"""
from __future__ import annotations

import io
import logging
import time
import uuid
from datetime import date
from decimal import Decimal

import pytest
from shared_lib.plaid_link.cipher import TokenCipher, generate_key_file
from sqlalchemy import func, select, text
from sqlalchemy.orm import sessionmaker

from app import auth
from app.cli import card_feed as cli
from app.models import CoverageDirty, EntryGroup, FeedTransaction, LedgerEntry, StatementAutoPay
from app.schemas.writes import TransferIn
from app.services import auto_pay_service as aps
from app.services import statement_ingest_service as ing
from app.services import transfer_service
from app.services.card_feed.locks import connection_sync_lock
from app.services.card_feed.matcher import (
    REASON_AMBIGUOUS,
    REASON_CHANGED_AFTER_LINK,
    REASON_NEAR,
    REASON_REMOVED_AFTER_LINK,
    REASON_UNPAIRED_PAYMENT,
    REASON_UNRECORDED,
    match_connection,
)
from app.services.settings_service import AUTO_PAY_DEFAULTS
from tests.card_feed_fakes import ACCESS_TOKEN, make_source, page, tx
from tests.helpers import make_account, make_entry
from tests.integration.statement_fixtures import _line, _submit
from tests.integration.test_card_feed_match import (
    CARD_SRC,
    LIVE_FROM,
    _forbid_writes_on,
    by_provider_id,
    make_live_card,
    snapshot_ledger_tables,
    sync_rows,
)


@pytest.fixture()
def cipher(tmp_path):
    key = tmp_path / "feed.key"
    generate_key_file(str(key))
    return TokenCipher.from_key_file(str(key))


@pytest.fixture(autouse=True)
def action_loggers(monkeypatch):
    for name in (
        "app.services.card_feed.actions",
        "app.services.card_feed.matcher",
        "app.services.card_feed.sync",
    ):
        monkeypatch.setattr(logging.getLogger(name), "disabled", False)


@pytest.fixture()
def run_cli(pg_engine, db_session, cipher):
    def run(*argv, feed=None, env="sandbox", environ=None, **kwargs):
        out = io.StringIO()
        source = make_source(feed, env) if feed is not None else None
        code = cli.main(
            list(argv),
            db_factory=sessionmaker(bind=pg_engine, autoflush=False),
            source=source,
            cipher=cipher,
            environ=environ or {},
            out=out,
            **kwargs,
        )
        db_session.expire_all()
        return code, out.getvalue()

    return run


def _make_transfer_pair(
    db,
    from_account,
    to_account,
    amount: str,
    *,
    entry_date: date = date(2026, 3, 5),
    in_posted_date: date | None = None,
    source: str = "manual",
) -> tuple[LedgerEntry, LedgerEntry]:
    group_id = uuid.uuid4()
    out_leg = make_entry(
        db,
        from_account,
        f"-{amount}",
        kind="transfer_out",
        entry_date=entry_date,
        posted_date=entry_date,
        source=source,
        transfer_group_id=group_id,
    )
    in_leg = make_entry(
        db,
        to_account,
        amount,
        kind="transfer_in",
        entry_date=entry_date,
        posted_date=in_posted_date or entry_date,
        source=source,
        transfer_group_id=group_id,
    )
    return out_leg, in_leg


def _payment_tx(
    tx_id: str,
    amount: float,
    day: str,
    *,
    account: str = CARD_SRC,
    authorized: str | None = None,
    name: str = "AUTOPAY PAYMENT - THANK YOU",
    currency: str = "USD",
) -> dict:
    """Plaid payment row: negative Plaid amount -> positive ledger amount after adapter negation."""
    return tx(
        tx_id,
        -abs(amount),
        day,
        account=account,
        merchant=None,
        name=name,
        currency=currency,
        authorized=authorized,
        personal_finance_category={
            "primary": "LOAN_PAYMENTS",
            "detailed": "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT",
        },
    )


def _auto_pay_settings(**over) -> dict:
    return {**AUTO_PAY_DEFAULTS, "enabled": True, "enabled_from": "2026-01-01", "version": 1, **over}


def _ledger_entry_count(db) -> int:
    return int(db.scalar(select(func.count()).select_from(LedgerEntry)))


# --- Payment matching ---


def test_payment_matches_auto_pay_transfer_leg_and_creates_no_ledger_rows(db_session, cipher):
    bank = make_account(db_session, name="TEST BANK", currency="USD", is_credit=False)
    card = make_account(
        db_session,
        name="TEST CARD AUTO",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM,
        auto_pay_account_id=bank.id,
        closing_day=31,
    )
    conn, _, _ = make_live_card(db_session, cipher, ledger_account=card)

    r = ing.create_worker_run(db_session, trigger="timer", initiator_hint=None, mode="live")
    run_pair = ing.claim_run(db_session, r.id, label="worker")
    due = date(2026, 4, 15)  # Wednesday
    stmt, _, _ = _submit(
        db_session,
        run_pair,
        card,
        [_line(1, date(2026, 3, 5), "TEST SHOP", "320.00")],
        period=(date(2026, 3, 1), date(2026, 3, 31)),
        due_date=due,
    )
    settings = _auto_pay_settings()
    cand = [c for c in aps.candidates(db_session, due, settings) if c.statement_id == stmt.id][0]
    decision = aps.decide(db_session, cand, due, settings)
    db_session.commit()
    assert decision["decision"] == "booked"

    ap_row = db_session.query(StatementAutoPay).filter_by(statement_id=stmt.id).one()
    _out_leg, in_leg = transfer_service.transfer_legs(db_session, ap_row.transfer_group_id)

    count_before = _ledger_entry_count(db_session)
    snap_before = snapshot_ledger_tables(db_session)

    with _forbid_writes_on(db_session):
        res = sync_rows(
            db_session,
            cipher,
            conn,
            page([_payment_tx("0000-tx-pay-auto", 320.0, "2026-04-16")], cursor="0000-cur-01"),
            today=date(2026, 4, 18),
        )

    assert res.match is not None and res.match.matched == 1 and res.match.review == 0
    row = by_provider_id(db_session)["0000-tx-pay-auto"]
    assert (row.state, row.kind, row.ledger_entry_id, row.review_reason, row.decided_at) == (
        "matched",
        "payment",
        in_leg.id,
        None,
        None,
    )
    assert row.matched_at is not None
    assert _ledger_entry_count(db_session) == count_before
    assert snapshot_ledger_tables(db_session) == snap_before

    # Subsequent auto-pay candidate + housekeeping checks create no second transfer.
    assert [c for c in aps.candidates(db_session, date(2026, 4, 18), settings) if c.statement_id == stmt.id] == []
    assert aps.check_row(db_session, db_session.get(StatementAutoPay, ap_row.id), date(2026, 4, 18), settings) is None
    assert _ledger_entry_count(db_session) == count_before


def test_payment_matches_hand_recorded_transfer_and_auto_pay_creates_no_second_transfer(db_session, cipher):
    bank = make_account(db_session, name="TEST BANK HAND", currency="USD", is_credit=False)
    card = make_account(
        db_session,
        name="TEST CARD HAND",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM,
        auto_pay_account_id=bank.id,
        closing_day=31,
    )
    conn, _, _ = make_live_card(db_session, cipher, ledger_account=card)

    r = ing.create_worker_run(db_session, trigger="timer", initiator_hint=None, mode="live")
    run_pair = ing.claim_run(db_session, r.id, label="worker")
    due = date(2026, 4, 15)
    stmt, _, _ = _submit(
        db_session,
        run_pair,
        card,
        [_line(1, date(2026, 3, 10), "TEST SHOP", "245.00")],
        period=(date(2026, 3, 1), date(2026, 3, 31)),
        due_date=due,
    )

    # Owner hand-records the card payment transfer via transfer_service.
    group_id = transfer_service.create_transfer(
        db_session,
        TransferIn(
            from_account_id=bank.id,
            to_account_id=card.id,
            out_amount=Decimal("245.00"),
            entry_date=date(2026, 4, 14),
            posted_date=date(2026, 4, 14),
            name="TEST PAYMENT",
        ),
        source="manual",
        remember=False,
    )
    db_session.commit()
    _out_leg, in_leg = transfer_service.transfer_legs(db_session, group_id)

    count_before = _ledger_entry_count(db_session)
    res = sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [_payment_tx("0000-tx-pay-hand", 245.0, "2026-04-17", authorized="2026-04-14")],
            cursor="0000-cur-01",
        ),
        today=date(2026, 4, 18),
    )
    assert res.match is not None and res.match.matched == 1
    row = by_provider_id(db_session)["0000-tx-pay-hand"]
    assert (row.state, row.kind, row.ledger_entry_id) == ("matched", "payment", in_leg.id)
    assert _ledger_entry_count(db_session) == count_before

    # Running auto-pay after the matched feed payment sees the twin and creates NO second transfer.
    settings = _auto_pay_settings()
    cand = [c for c in aps.candidates(db_session, due, settings) if c.statement_id == stmt.id][0]
    ap_decision = aps.decide(db_session, cand, due, settings)
    db_session.commit()
    assert ap_decision["decision"] == "skipped" and ap_decision["reason"] == "twin"
    assert _ledger_entry_count(db_session) == count_before


def test_payment_two_candidates_goes_to_review_ambiguous(db_session, cipher):
    bank = make_account(db_session, name="TEST BANK AMB", currency="USD", is_credit=False)
    conn, card, _ = make_live_card(db_session, cipher, account_name="TEST CARD AMB")
    _make_transfer_pair(db_session, bank, card, "180.00", entry_date=date(2026, 3, 5))
    _make_transfer_pair(db_session, bank, card, "180.00", entry_date=date(2026, 3, 6))
    db_session.commit()

    count_before = _ledger_entry_count(db_session)
    res = sync_rows(
        db_session,
        cipher,
        conn,
        page([_payment_tx("0000-tx-pay-amb", 180.0, "2026-03-05")], cursor="0000-cur-01"),
        today=date(2026, 3, 7),
    )

    row = by_provider_id(db_session)["0000-tx-pay-amb"]
    assert res.match is not None and res.match.matched == 0 and res.match.review_count(REASON_AMBIGUOUS) == 1
    assert (row.state, row.kind, row.review_reason, row.ledger_entry_id, row.hint_entry_id) == (
        "review",
        "payment",
        REASON_AMBIGUOUS,
        None,
        None,
    )
    assert _ledger_entry_count(db_session) == count_before


def test_payment_grace_period_then_unpaired_payment_and_rejects_card_peer_or_lone_leg(db_session, cipher):
    other_card = make_account(db_session, name="TEST OTHER CARD", currency="USD", is_credit=True)
    bank = make_account(db_session, name="TEST BANK LATE", currency="USD", is_credit=False)
    conn, card, _ = make_live_card(db_session, cipher, account_name="TEST CARD GRACE")

    # Non-candidates: card-to-card transfer, lone transfer_in, expense, income, and a transfer 4 days away.
    _make_transfer_pair(db_session, other_card, card, "300.00", entry_date=date(2026, 3, 5))
    make_entry(db_session, card, "300.00", kind="transfer_in", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5))
    make_entry(db_session, card, "-300.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5))
    make_entry(db_session, card, "300.00", kind="income", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5))
    _make_transfer_pair(db_session, bank, card, "300.00", entry_date=date(2026, 3, 1))  # 4 days apart (> ±3)
    db_session.commit()

    count_before = _ledger_entry_count(db_session)

    # Day 6 after Mar 5 (Mar 11): still inside 7-day grace period -> stays staged.
    res_day6 = sync_rows(
        db_session,
        cipher,
        conn,
        page([_payment_tx("0000-tx-pay-unpaired", 300.0, "2026-03-05")], cursor="0000-cur-01"),
        today=date(2026, 3, 11),
    )
    row = by_provider_id(db_session)["0000-tx-pay-unpaired"]
    assert res_day6.match is not None and res_day6.match.staged_payments == 1 and res_day6.match.review == 0
    assert (row.state, row.kind, row.review_reason, row.ledger_entry_id) == ("staged", "payment", None, None)

    # Day 7 after Mar 5 (Mar 12): grace period elapsed -> review (unpaired_payment).
    res_day7 = match_connection(db_session, conn, today=date(2026, 3, 12))
    row = by_provider_id(db_session)["0000-tx-pay-unpaired"]
    assert res_day7.review == 1 and res_day7.review_count(REASON_UNPAIRED_PAYMENT) == 1
    assert (row.state, row.kind, row.review_reason, row.ledger_entry_id) == (
        "review",
        "payment",
        REASON_UNPAIRED_PAYMENT,
        None,
    )
    assert _ledger_entry_count(db_session) == count_before


def test_matched_payment_invalidation_when_transfer_leg_disappears_or_changes(db_session, cipher):
    bank = make_account(db_session, name="TEST BANK INV", currency="USD", is_credit=False)
    other_card = make_account(db_session, name="TEST CARD INV 2", currency="USD", is_credit=True)
    conn, card, _ = make_live_card(db_session, cipher, account_name="TEST CARD INV")
    out1, in1 = _make_transfer_pair(db_session, bank, card, "110.00", entry_date=date(2026, 3, 5))
    out2, in2 = _make_transfer_pair(db_session, bank, card, "220.00", entry_date=date(2026, 3, 6))
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                _payment_tx("0000-tx-pay-del", 110.0, "2026-03-05"),
                _payment_tx("0000-tx-pay-peer", 220.0, "2026-03-06"),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 7),
    )
    stored = by_provider_id(db_session)
    assert stored["0000-tx-pay-del"].ledger_entry_id == in1.id
    assert stored["0000-tx-pay-peer"].ledger_entry_id == in2.id

    # Delete first transfer's legs; move second transfer's peer leg to a credit card account.
    db_session.delete(db_session.get(LedgerEntry, in1.id))
    db_session.delete(db_session.get(LedgerEntry, out1.id))
    db_session.get(LedgerEntry, out2.id).account_id = other_card.id
    db_session.commit()

    summary = match_connection(db_session, conn, today=date(2026, 3, 8))
    stored = by_provider_id(db_session)
    assert summary.links_dropped == 2 and summary.review_count(REASON_CHANGED_AFTER_LINK) == 2
    assert (
        stored["0000-tx-pay-del"].state,
        stored["0000-tx-pay-del"].review_reason,
        stored["0000-tx-pay-del"].ledger_entry_id,
        stored["0000-tx-pay-del"].hint_entry_id,
    ) == ("review", REASON_CHANGED_AFTER_LINK, None, in1.id)
    assert (
        stored["0000-tx-pay-peer"].state,
        stored["0000-tx-pay-peer"].review_reason,
        stored["0000-tx-pay-peer"].ledger_entry_id,
        stored["0000-tx-pay-peer"].hint_entry_id,
    ) == ("review", REASON_CHANGED_AFTER_LINK, None, in2.id)

    # Provider removing a matched payment also drops the link into review (removed_after_link) with old hint.
    _out3, in3 = _make_transfer_pair(db_session, bank, card, "135.00", entry_date=date(2026, 3, 9))
    db_session.commit()
    sync_rows(
        db_session,
        cipher,
        conn,
        page([_payment_tx("0000-tx-pay-rm", 135.0, "2026-03-09")], cursor="0000-cur-02"),
        today=date(2026, 3, 10),
    )
    assert by_provider_id(db_session)["0000-tx-pay-rm"].ledger_entry_id == in3.id
    sync_rows(
        db_session,
        cipher,
        conn,
        page(removed=[{"transaction_id": "0000-tx-pay-rm", "account_id": CARD_SRC}], cursor="0000-cur-03"),
        today=date(2026, 3, 11),
    )
    rm_row = by_provider_id(db_session)["0000-tx-pay-rm"]
    assert (rm_row.state, rm_row.review_reason, rm_row.ledger_entry_id, rm_row.hint_entry_id) == (
        "review",
        REASON_REMOVED_AFTER_LINK,
        None,
        in3.id,
    )
    assert rm_row.removed_at is not None


# --- Link action ---


def test_link_success_keeps_hint_flags_amount_diff_and_touches_no_ledger_or_dirty(
    db_session, cipher, client, dirty_on, today
):
    today(date(2026, 3, 20))
    conn, card, _ = make_live_card(db_session, cipher, account_name="TEST CARD LINK")
    # Near entry ($50.00 vs feed $50.75) -> opens review with hint_entry_id = near_entry.id.
    near_entry = make_entry(
        db_session, card, "-50.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5),
        merchant="TEST SHOP",
    )
    # Exact entry for a staged row (arrives later -> user manually links staged row before grace ends).
    staged_entry = make_entry(
        db_session, card, "-19.99", kind="receivable", entry_date=date(2026, 3, 18), posted_date=date(2026, 3, 18),
        merchant="TEST CAFE",
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-link-near", 50.75, "2026-03-05", account=CARD_SRC, merchant="TEST SHOP"),
                # Different date (6 days off) and different amount -> stays staged on Mar 20.
                tx("0000-tx-link-staged", 19.99, "2026-03-19", account=CARD_SRC, merchant="TEST CAFE"),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 20),
    )
    # Wait: 0000-tx-link-staged matched staged_entry automatically because Mar 18 vs Mar 19 is 1 day!
    # Add a genuinely staged row (no matching entry within 7 days) + a distant entry (10 days away) to link it to.
    distant_entry = make_entry(
        db_session, card, "-33.00", kind="receivable", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5),
        merchant="TEST DISTANT",
    )
    db_session.commit()
    sync_rows(
        db_session,
        cipher,
        conn,
        page([tx("0000-tx-staged-grace", 33.0, "2026-03-18", account=CARD_SRC, merchant="TEST DISTANT")], cursor="0000-cur-02"),
        today=date(2026, 3, 20),
    )

    stored = by_provider_id(db_session)
    near_row = stored["0000-tx-link-near"]
    staged_row = stored["0000-tx-staged-grace"]
    assert (near_row.state, near_row.review_reason, near_row.hint_entry_id) == ("review", REASON_NEAR, near_entry.id)
    assert staged_row.state == "staged"
    assert stored["0000-tx-link-staged"].ledger_entry_id == staged_entry.id

    snap_before = snapshot_ledger_tables(db_session)
    dirty_before = int(db_session.scalar(select(func.count()).select_from(CoverageDirty)))

    with _forbid_writes_on(db_session):
        # 1. Link review row to entry with differing amount -> allowed, amount_differs=True, hint_entry_id kept.
        resp1 = client.post(f"/card-feed/review/{near_row.id}/link", json={"entry_id": near_entry.id})
        assert resp1.status_code == 200, resp1.text
        body1 = resp1.json()
        assert body1["id"] == near_row.id
        assert body1["state"] == "matched"
        assert body1["ledger_entry_id"] == near_entry.id
        assert body1["matched_at"] is not None
        assert body1["decided_at"] is not None
        assert body1["decided_by"] == "api"
        assert body1["decision_note"] is None
        assert body1["reason"] is None
        assert body1["hint_entry_id"] == near_entry.id
        assert body1["amount_differs"] is True
        for forbidden in (ACCESS_TOKEN, "0000-tx-link-near", CARD_SRC, "provider_transaction_id"):
            assert forbidden not in resp1.text

        # 2. Link staged row (waiting for grace) to receivable entry with exact amount (date differs) -> amount_differs=False.
        resp2 = client.post(f"/card-feed/review/{staged_row.id}/link", json={"entry_id": distant_entry.id})
        assert resp2.status_code == 200, resp2.text
        body2 = resp2.json()
        assert body2["state"] == "matched"
        assert body2["ledger_entry_id"] == distant_entry.id
        assert body2["amount_differs"] is False
        assert body2["decided_by"] == "api"

    assert snapshot_ledger_tables(db_session) == snap_before
    assert int(db_session.scalar(select(func.count()).select_from(CoverageDirty))) == dirty_before

    # List route with state=matched returns both auto- and manually-matched rows; match_source filters them.
    resp_matched = client.get("/card-feed/review", params={"state": "matched"})
    assert resp_matched.status_code == 200
    m_body = resp_matched.json()
    assert m_body["total"] == 3
    by_id = {item["id"]: item for item in m_body["items"]}
    auto_row = stored["0000-tx-link-staged"]
    assert set(by_id) == {near_row.id, staged_row.id, auto_row.id}
    assert by_id[near_row.id]["amount_differs"] is True and by_id[near_row.id]["match_source"] == "manual"
    assert by_id[staged_row.id]["amount_differs"] is False and by_id[staged_row.id]["match_source"] == "manual"
    assert by_id[auto_row.id]["match_source"] == "auto"

    resp_manual = client.get("/card-feed/review", params={"state": "matched", "match_source": "manual"})
    assert resp_manual.status_code == 200
    assert {item["id"] for item in resp_manual.json()["items"]} == {near_row.id, staged_row.id}

    resp_auto = client.get("/card-feed/review", params={"state": "matched", "match_source": "auto"})
    assert resp_auto.status_code == 200
    assert {item["id"] for item in resp_auto.json()["items"]} == {auto_row.id}


def test_link_conflict_and_not_found_rules(db_session, cipher, client):
    bank = make_account(db_session, name="TEST BANK ERR", currency="USD", is_credit=False)
    other_card = make_account(db_session, name="TEST CARD OTHER", currency="USD", is_credit=True)
    conn, card, _ = make_live_card(db_session, cipher, account_name="TEST CARD ERR")

    exp_on_card = make_entry(db_session, card, "-40.00", kind="expense", entry_date=date(2026, 3, 5))
    exp_claimed = make_entry(db_session, card, "-25.00", kind="expense", entry_date=date(2026, 3, 5))
    exp_other_acct = make_entry(db_session, other_card, "-40.00", kind="expense", entry_date=date(2026, 3, 5))
    exp_eur = make_entry(db_session, card, "-40.00", kind="expense", entry_date=date(2026, 3, 5))
    exp_eur.currency = "EUR"
    refund_on_card = make_entry(db_session, card, "40.00", kind="refund", entry_date=date(2026, 3, 5))
    income_on_card = make_entry(db_session, card, "40.00", kind="income", entry_date=date(2026, 3, 5))
    child_fee = make_entry(
        db_session, card, "-1.50", kind="fee", entry_date=date(2026, 3, 5), parent_entry_id=exp_on_card.id
    )
    lone_tin = make_entry(db_session, card, "200.00", kind="transfer_in", entry_date=date(2026, 3, 5))
    _card_out, card_peer_tin = _make_transfer_pair(db_session, other_card, card, "200.00", entry_date=date(2026, 3, 5))
    _bank_out, valid_tin = _make_transfer_pair(db_session, bank, card, "200.00", entry_date=date(2026, 3, 20))
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-claimed", 25.0, "2026-03-05", account=CARD_SRC),  # auto-matches exp_claimed
                tx("0000-tx-purch-rev", 99.0, "2026-03-01", account=CARD_SRC),  # unrecorded review
                tx("0000-tx-ref-rev", -88.0, "2026-03-01", account=CARD_SRC, name="TEST SHOP REFUND"),
                _payment_tx("0000-tx-pay-rev", 200.0, "2026-03-01"),  # unpaired_payment review
                tx("0000-tx-pend", 12.0, "2026-03-10", account=CARD_SRC, pending=True),
                tx("0000-tx-oos", 12.0, "2026-02-15", account=CARD_SRC),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 15),
    )
    stored = by_provider_id(db_session)
    purch_row = stored["0000-tx-purch-rev"]
    ref_row = stored["0000-tx-ref-rev"]
    pay_row = stored["0000-tx-pay-rev"]
    matched_row = stored["0000-tx-claimed"]
    pend_row = stored["0000-tx-pend"]
    oos_row = stored["0000-tx-oos"]
    assert matched_row.state == "matched" and matched_row.ledger_entry_id == exp_claimed.id
    assert purch_row.state == "review" and ref_row.state == "review" and pay_row.state == "review"

    # 404 unknown row & 404 unknown entry.
    assert client.post("/card-feed/review/99999/link", json={"entry_id": exp_on_card.id}).status_code == 404
    assert client.post(f"/card-feed/review/{purch_row.id}/link", json={"entry_id": 99999}).status_code == 404

    # 409 wrong state (matched, pending, out_of_scope).
    for bad_row in (matched_row, pend_row, oos_row):
        resp = client.post(f"/card-feed/review/{bad_row.id}/link", json={"entry_id": exp_on_card.id})
        assert resp.status_code == 409 and "wrong state" in resp.json()["message"].lower()

    # 409 already claimed by another active feed row.
    resp = client.post(f"/card-feed/review/{purch_row.id}/link", json={"entry_id": exp_claimed.id})
    assert resp.status_code == 409 and "claimed" in resp.json()["message"].lower()

    # 409 wrong account.
    resp = client.post(f"/card-feed/review/{purch_row.id}/link", json={"entry_id": exp_other_acct.id})
    assert resp.status_code == 409 and "wrong account" in resp.json()["message"].lower()

    # 409 currency mismatch.
    resp = client.post(f"/card-feed/review/{purch_row.id}/link", json={"entry_id": exp_eur.id})
    assert resp.status_code == 409 and "currency" in resp.json()["message"].lower()

    # 409 wrong kind: purchase -> refund / income / child / transfer_in.
    for wrong_entry in (refund_on_card, income_on_card, child_fee, valid_tin):
        resp = client.post(f"/card-feed/review/{purch_row.id}/link", json={"entry_id": wrong_entry.id})
        assert resp.status_code == 409 and "wrong kind" in resp.json()["message"].lower()

    # 409 wrong kind: refund -> expense.
    resp = client.post(f"/card-feed/review/{ref_row.id}/link", json={"entry_id": exp_on_card.id})
    assert resp.status_code == 409 and "wrong kind" in resp.json()["message"].lower()

    # 409 wrong kind: payment -> expense, lone transfer_in, card-to-card transfer_in.
    for wrong_entry in (exp_on_card, lone_tin, card_peer_tin):
        resp = client.post(f"/card-feed/review/{pay_row.id}/link", json={"entry_id": wrong_entry.id})
        assert resp.status_code == 409 and "wrong kind" in resp.json()["message"].lower()

    # Valid payment link to non-card transfer_in (even when date is 19 days apart) succeeds.
    resp_ok = client.post(f"/card-feed/review/{pay_row.id}/link", json={"entry_id": valid_tin.id})
    assert resp_ok.status_code == 200
    assert resp_ok.json()["state"] == "matched" and resp_ok.json()["ledger_entry_id"] == valid_tin.id


def test_link_rejects_non_first_member_of_auto_matched_split_group(db_session, cipher, client):
    conn, card, _ = make_live_card(db_session, cipher, account_name="TEST CARD SPLIT CLAIM")
    group = EntryGroup(kind="split", name="TEST SPLIT SHOP", merchant="TEST SPLIT SHOP")
    db_session.add(group)
    db_session.flush()

    first_member = make_entry(
        db_session,
        card,
        "-30.00",
        kind="expense",
        entry_date=date(2026, 3, 5),
        posted_date=date(2026, 3, 5),
        merchant="TEST SPLIT SHOP",
        group_id=group.id,
    )
    second_member = make_entry(
        db_session,
        card,
        "-20.00",
        kind="expense",
        entry_date=date(2026, 3, 5),
        posted_date=date(2026, 3, 5),
        merchant="TEST SPLIT SHOP",
        group_id=group.id,
    )
    db_session.commit()
    assert first_member.id < second_member.id

    # Auto-match the whole split group (-30.00 + -20.00 = -50.00); feed row stores only first_member.id.
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [tx("0000-tx-split-whole", 50.0, "2026-03-05", account=CARD_SRC, merchant="TEST SPLIT SHOP")],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 15),
    )
    whole_row = by_provider_id(db_session)["0000-tx-split-whole"]
    assert whole_row.state == "matched" and whole_row.ledger_entry_id == first_member.id
    whole_matched_at = whole_row.matched_at

    # Second feed row lands in review because the entire split group is already claimed.
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [tx("0000-tx-split-second", 20.0, "2026-03-05", account=CARD_SRC, merchant="TEST SPLIT SHOP")],
            cursor="0000-cur-02",
        ),
        today=date(2026, 3, 15),
    )
    other_row = by_provider_id(db_session)["0000-tx-split-second"]
    assert other_row.state == "review" and other_row.ledger_entry_id is None
    other_review_reason = other_row.review_reason

    # Manually linking the review row to the non-first member must return 409 and write nothing.
    resp = client.post(f"/card-feed/review/{other_row.id}/link", json={"entry_id": second_member.id})
    assert resp.status_code == 409 and "claimed" in resp.json()["message"].lower()

    db_session.expire_all()
    stored = by_provider_id(db_session)
    other_after = stored["0000-tx-split-second"]
    whole_after = stored["0000-tx-split-whole"]
    assert (
        other_after.state,
        other_after.review_reason,
        other_after.ledger_entry_id,
        other_after.matched_at,
        other_after.decided_at,
        other_after.decided_by,
        other_after.decision_note,
    ) == ("review", other_review_reason, None, None, None, None, None)
    assert (
        whole_after.state,
        whole_after.ledger_entry_id,
        whole_after.matched_at,
        whole_after.decided_at,
        whole_after.decided_by,
        whole_after.decision_note,
    ) == ("matched", first_member.id, whole_matched_at, None, None, None)


def test_link_rejects_removed_row(db_session, cipher, client):
    conn, card, _ = make_live_card(db_session, cipher, account_name="TEST CARD REMOVED")
    entry = make_entry(
        db_session,
        card,
        "-42.00",
        kind="expense",
        entry_date=date(2026, 3, 5),
        posted_date=date(2026, 3, 5),
        merchant="TEST SHOP",
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page([tx("0000-tx-rm-link", 42.0, "2026-03-05", account=CARD_SRC, merchant="TEST SHOP")], cursor="0000-cur-01"),
        today=date(2026, 3, 10),
    )
    assert by_provider_id(db_session)["0000-tx-rm-link"].ledger_entry_id == entry.id

    # Provider removes the previously matched row -> review (removed_after_link) with removed_at set.
    sync_rows(
        db_session,
        cipher,
        conn,
        page(removed=[{"transaction_id": "0000-tx-rm-link", "account_id": CARD_SRC}], cursor="0000-cur-02"),
        today=date(2026, 3, 11),
    )
    rm_row = by_provider_id(db_session)["0000-tx-rm-link"]
    assert rm_row.state == "review" and rm_row.review_reason == REASON_REMOVED_AFTER_LINK
    assert rm_row.removed_at is not None and rm_row.ledger_entry_id is None and rm_row.hint_entry_id == entry.id

    # Linking a removed row must return 409 and write no decision.
    resp = client.post(f"/card-feed/review/{rm_row.id}/link", json={"entry_id": entry.id})
    assert resp.status_code == 409 and "removed" in resp.json()["message"].lower()

    db_session.expire_all()
    rm_after = by_provider_id(db_session)["0000-tx-rm-link"]
    assert (
        rm_after.state,
        rm_after.review_reason,
        rm_after.ledger_entry_id,
        rm_after.matched_at,
        rm_after.decided_at,
        rm_after.decided_by,
        rm_after.decision_note,
        rm_after.hint_entry_id,
    ) == ("review", REASON_REMOVED_AFTER_LINK, None, None, None, None, None, entry.id)
    assert rm_after.removed_at is not None


# --- Ignore action ---


def test_ignore_success_validation_and_state_rules(db_session, cipher, client, dirty_on, today):
    today(date(2026, 3, 20))
    conn, _card, _ = make_live_card(db_session, cipher, account_name="TEST CARD IGN")
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-ign-rev", 45.0, "2026-03-01", account=CARD_SRC, merchant="TEST SHOP"),
                tx("0000-tx-ign-rev2", 46.0, "2026-03-02", account=CARD_SRC, merchant="TEST SHOP"),
                tx("0000-tx-ign-staged", 47.0, "2026-03-18", account=CARD_SRC, merchant="TEST SHOP"),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 20),
    )
    stored = by_provider_id(db_session)
    rev_row = stored["0000-tx-ign-rev"]
    rev_row2 = stored["0000-tx-ign-rev2"]
    staged_row = stored["0000-tx-ign-staged"]

    # Empty, whitespace-only, and >500-char reasons are rejected with 422.
    assert client.post(f"/card-feed/review/{rev_row.id}/ignore", json={"reason": ""}).status_code == 422
    assert client.post(f"/card-feed/review/{rev_row.id}/ignore", json={"reason": "   \t\n  "}).status_code == 422
    assert client.post(f"/card-feed/review/{rev_row.id}/ignore", json={"reason": "x" * 501}).status_code == 422

    # 404 unknown row; 409 wrong state (staged cannot be ignored).
    assert client.post("/card-feed/review/99999/ignore", json={"reason": "duplicate notice"}).status_code == 404
    resp_staged = client.post(f"/card-feed/review/{staged_row.id}/ignore", json={"reason": "not review"})
    assert resp_staged.status_code == 409 and "wrong state" in resp_staged.json()["message"].lower()

    snap_before = snapshot_ledger_tables(db_session)
    dirty_before = int(db_session.scalar(select(func.count()).select_from(CoverageDirty)))

    with _forbid_writes_on(db_session):
        resp = client.post(f"/card-feed/review/{rev_row.id}/ignore", json={"reason": "  duplicate hold  "})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["state"] == "ignored"
        assert body["decision_note"] == "duplicate hold"
        assert body["decided_at"] is not None
        assert body["decided_by"] == "api"
        assert body["reason"] is None

        # Exact 500 chars after trim is accepted.
        resp_500 = client.post(f"/card-feed/review/{rev_row2.id}/ignore", json={"reason": f"  {'a' * 500}  "})
        assert resp_500.status_code == 200 and len(resp_500.json()["decision_note"]) == 500

    assert snapshot_ledger_tables(db_session) == snap_before
    assert int(db_session.scalar(select(func.count()).select_from(CoverageDirty))) == dirty_before

    # Already-ignored row returns 409 on second ignore.
    assert client.post(f"/card-feed/review/{rev_row.id}/ignore", json={"reason": "again"}).status_code == 409

    # Default list returns review only (empty now); state=ignored lists both ignored rows.
    assert client.get("/card-feed/review").json()["total"] == 0
    ign_list = client.get("/card-feed/review", params={"state": "ignored"}).json()
    assert ign_list["total"] == 2
    assert {item["id"] for item in ign_list["items"]} == {rev_row.id, rev_row2.id}
    assert any(item["decision_note"] == "duplicate hold" for item in ign_list["items"])


# --- Reopen action & stays-in-review guarantee ---


def test_reopen_from_matched_and_ignored_stays_in_review_across_next_match_pass(db_session, cipher, client):
    bank = make_account(db_session, name="TEST BANK REOPEN", currency="USD", is_credit=False)
    conn, card, _ = make_live_card(db_session, cipher, account_name="TEST CARD REOPEN")
    exp_exact = make_entry(
        db_session, card, "-30.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5),
        merchant="TEST SHOP",
    )
    _out_leg, in_leg = _make_transfer_pair(db_session, bank, card, "150.00", entry_date=date(2026, 3, 5))
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-reopen-exp", 30.0, "2026-03-05", account=CARD_SRC, merchant="TEST SHOP"),
                _payment_tx("0000-tx-reopen-pay", 150.0, "2026-03-05"),
                tx("0000-tx-reopen-ign-exp", 77.0, "2026-03-01", account=CARD_SRC, merchant="TEST SHOP"),
                _payment_tx("0000-tx-reopen-ign-pay", 95.0, "2026-03-01"),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 15),
    )
    stored = by_provider_id(db_session)
    row_exp = stored["0000-tx-reopen-exp"]
    row_pay = stored["0000-tx-reopen-pay"]
    row_ign_exp = stored["0000-tx-reopen-ign-exp"]
    row_ign_pay = stored["0000-tx-reopen-ign-pay"]
    assert row_exp.state == "matched" and row_exp.ledger_entry_id == exp_exact.id
    assert row_pay.state == "matched" and row_pay.ledger_entry_id == in_leg.id
    assert (row_ign_exp.state, row_ign_exp.review_reason) == ("review", REASON_UNRECORDED)
    assert (row_ign_pay.state, row_ign_pay.review_reason) == ("review", REASON_UNPAIRED_PAYMENT)

    # Ignore both unrecorded/unpaired rows first.
    assert client.post(f"/card-feed/review/{row_ign_exp.id}/ignore", json={"reason": "test ignore"}).status_code == 200
    assert client.post(f"/card-feed/review/{row_ign_pay.id}/ignore", json={"reason": "test ignore"}).status_code == 200

    # Reopen auto-matched purchase -> review (not auto-rematched!), clears ledger_entry_id & decision fields.
    r1 = client.post(f"/card-feed/review/{row_exp.id}/reopen")
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert (b1["state"], b1["ledger_entry_id"], b1["matched_at"], b1["decided_at"], b1["decided_by"], b1["decision_note"]) == (
        "review",
        None,
        None,
        None,
        None,
        None,
    )
    assert b1["reason"] == REASON_AMBIGUOUS and b1["hint_entry_id"] == exp_exact.id

    # Reopen auto-matched payment -> review (not auto-rematched!).
    r2 = client.post(f"/card-feed/review/{row_pay.id}/reopen")
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert (b2["state"], b2["ledger_entry_id"], b2["reason"], b2["hint_entry_id"]) == (
        "review",
        None,
        REASON_AMBIGUOUS,
        in_leg.id,
    )

    # Reopen ignored purchase -> review with review_reason=unrecorded.
    r3 = client.post(f"/card-feed/review/{row_ign_exp.id}/reopen")
    assert r3.status_code == 200, r3.text
    assert (r3.json()["state"], r3.json()["reason"], r3.json()["decision_note"], r3.json()["decided_at"]) == (
        "review",
        REASON_UNRECORDED,
        None,
        None,
    )

    # Reopen ignored payment -> review with review_reason=unpaired_payment.
    r4 = client.post(f"/card-feed/review/{row_ign_pay.id}/reopen")
    assert r4.status_code == 200, r4.text
    assert (r4.json()["state"], r4.json()["reason"], r4.json()["decision_note"], r4.json()["decided_at"]) == (
        "review",
        REASON_UNPAIRED_PAYMENT,
        None,
        None,
    )

    # Reopening an already-in-review row returns 409; unknown row returns 404.
    assert client.post(f"/card-feed/review/{row_exp.id}/reopen").status_code == 409
    assert client.post("/card-feed/review/99999/reopen").status_code == 404

    # Next automatic match pass MUST leave all reopened rows in review (never auto re-linked).
    summary = match_connection(db_session, conn, today=date(2026, 3, 16))
    assert summary.matched == 0
    stored = by_provider_id(db_session)
    for tx_id in ("0000-tx-reopen-exp", "0000-tx-reopen-pay", "0000-tx-reopen-ign-exp", "0000-tx-reopen-ign-pay"):
        assert stored[tx_id].state == "review" and stored[tx_id].ledger_entry_id is None


# --- Scopes & actor attribution ---


def test_action_routes_enforce_write_scope_and_record_token_label(db_session, cipher, client, monkeypatch):
    conn, card, _ = make_live_card(db_session, cipher, account_name="TEST CARD SCOPE")
    entry = make_entry(db_session, card, "-55.00", kind="expense", entry_date=date(2026, 3, 5))
    db_session.commit()
    sync_rows(
        db_session,
        cipher,
        conn,
        page([tx("0000-tx-scope", 60.0, "2026-03-01", account=CARD_SRC, merchant="TEST SHOP")], cursor="0000-cur-01"),
        today=date(2026, 3, 15),
    )
    row = by_provider_id(db_session)["0000-tx-scope"]

    monkeypatch.setenv(auth.TOKENS_ENV, "rd:0000-rd-tok,agent:0000-wr-tok,wk:0000-wk-tok")
    monkeypatch.setenv(auth.SCOPES_ENV, "rd=read; agent=read,write; wk=ingest")

    rd_headers = {"Authorization": "Bearer 0000-rd-tok"}
    wr_headers = {"Authorization": "Bearer 0000-wr-tok"}

    # Unauthenticated -> 401.
    assert client.post(f"/card-feed/review/{row.id}/link", json={"entry_id": entry.id}).status_code == 401
    assert client.post(f"/card-feed/review/{row.id}/ignore", json={"reason": "test"}).status_code == 401
    assert client.post(f"/card-feed/review/{row.id}/reopen").status_code == 401

    # Read token -> 403 on all three POST routes, 200 on GET.
    assert client.get("/card-feed/review", headers=rd_headers).status_code == 200
    assert client.post(f"/card-feed/review/{row.id}/link", json={"entry_id": entry.id}, headers=rd_headers).status_code == 403
    assert client.post(f"/card-feed/review/{row.id}/ignore", json={"reason": "test"}, headers=rd_headers).status_code == 403
    assert client.post(f"/card-feed/review/{row.id}/reopen", headers=rd_headers).status_code == 403

    # Write token -> 200 on link, reopen, ignore; decided_by captures the token label ("agent").
    resp_link = client.post(f"/card-feed/review/{row.id}/link", json={"entry_id": entry.id}, headers=wr_headers)
    assert resp_link.status_code == 200 and resp_link.json()["decided_by"] == "agent"

    resp_reopen = client.post(f"/card-feed/review/{row.id}/reopen", headers=wr_headers)
    assert resp_reopen.status_code == 200 and resp_reopen.json()["state"] == "review"

    resp_ignore = client.post(f"/card-feed/review/{row.id}/ignore", json={"reason": "resolved by agent"}, headers=wr_headers)
    assert resp_ignore.status_code == 200 and resp_ignore.json()["decided_by"] == "agent"


# --- Concurrency: action while connection lock is held ---


def test_action_while_connection_lock_is_held_fails_cleanly(db_session, cipher, client):
    conn, card, _ = make_live_card(db_session, cipher, account_name="TEST CARD LOCK")
    entry = make_entry(db_session, card, "-40.00", kind="expense", entry_date=date(2026, 3, 5))
    db_session.commit()
    sync_rows(
        db_session,
        cipher,
        conn,
        page([tx("0000-tx-lock", 45.0, "2026-03-01", account=CARD_SRC, merchant="TEST SHOP")], cursor="0000-cur-01"),
        today=date(2026, 3, 15),
    )
    row = by_provider_id(db_session)["0000-tx-lock"]
    assert row.state == "review"

    # Hold the same advisory lock the sync/match pass uses -> actions fail cleanly with 409 and write nothing.
    with connection_sync_lock(db_session, conn.id) as acquired:
        assert acquired is True
        resp_link = client.post(f"/card-feed/review/{row.id}/link", json={"entry_id": entry.id})
        assert resp_link.status_code == 409 and "busy" in resp_link.json()["message"].lower()

        resp_ignore = client.post(f"/card-feed/review/{row.id}/ignore", json={"reason": "busy test"})
        assert resp_ignore.status_code == 409 and "busy" in resp_ignore.json()["message"].lower()

        resp_reopen = client.post(f"/card-feed/review/{row.id}/reopen")
        assert resp_reopen.status_code == 409 and "busy" in resp_reopen.json()["message"].lower()

    assert by_provider_id(db_session)["0000-tx-lock"].state == "review"

    # Once the lock is released, the action succeeds cleanly.
    resp_ok = client.post(f"/card-feed/review/{row.id}/link", json={"entry_id": entry.id})
    assert resp_ok.status_code == 200 and resp_ok.json()["state"] == "matched"


def test_action_while_row_lock_is_held_fails_promptly(db_session, pg_engine, cipher, client):
    conn, card, _ = make_live_card(db_session, cipher, account_name="TEST CARD ROWLOCK")
    entry_for_link = make_entry(
        db_session, card, "-40.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5)
    )
    matched_entry = make_entry(
        db_session, card, "-75.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5)
    )
    db_session.commit()
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-rowlock-rev", 45.0, "2026-03-01", account=CARD_SRC, merchant="TEST SHOP"),
                tx("0000-tx-rowlock-matched", 75.0, "2026-03-05", account=CARD_SRC, merchant="TEST SHOP"),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 15),
    )
    stored = by_provider_id(db_session)
    rev_row = stored["0000-tx-rowlock-rev"]
    matched_row = stored["0000-tx-rowlock-matched"]
    assert rev_row.state == "review" and rev_row.review_reason == REASON_UNRECORDED
    assert matched_row.state == "matched" and matched_row.ledger_entry_id == matched_entry.id

    rev_row_id = rev_row.id
    matched_row_id = matched_row.id
    entry_for_link_id = entry_for_link.id
    matched_entry_id = matched_entry.id
    matched_at_before = matched_row.matched_at
    db_session.commit()

    # Hold ONLY the PostgreSQL row locks in a separate connection/transaction (no advisory lock).
    with pg_engine.connect() as lock_conn:
        with lock_conn.begin():
            locked = lock_conn.execute(
                text("SELECT id FROM feed_transaction WHERE id IN (:id1, :id2) ORDER BY id FOR UPDATE"),
                {"id1": rev_row_id, "id2": matched_row_id},
            ).all()
            assert len(locked) == 2

            started = time.monotonic()
            resp_link = client.post(
                f"/card-feed/review/{rev_row_id}/link", json={"entry_id": entry_for_link_id}
            )
            resp_ignore = client.post(
                f"/card-feed/review/{rev_row_id}/ignore", json={"reason": "row lock test"}
            )
            resp_reopen = client.post(f"/card-feed/review/{matched_row_id}/reopen")
            elapsed = time.monotonic() - started

            assert elapsed < 5.0
            for resp in (resp_link, resp_ignore, resp_reopen):
                assert resp.status_code == 409
                assert "busy" in resp.json()["message"].lower()

    # Nothing was written to either row while the row lock was held.
    db_session.expire_all()
    stored_after = by_provider_id(db_session)
    rev_after = stored_after["0000-tx-rowlock-rev"]
    matched_after = stored_after["0000-tx-rowlock-matched"]
    assert (
        rev_after.state,
        rev_after.review_reason,
        rev_after.ledger_entry_id,
        rev_after.matched_at,
        rev_after.decided_at,
        rev_after.decided_by,
        rev_after.decision_note,
    ) == ("review", REASON_UNRECORDED, None, None, None, None, None)
    assert (
        matched_after.state,
        matched_after.ledger_entry_id,
        matched_after.matched_at,
        matched_after.decided_at,
        matched_after.decided_by,
        matched_after.decision_note,
    ) == ("matched", matched_entry_id, matched_at_before, None, None, None)

    # Once the row lock is released, actions succeed cleanly.
    resp_ok_link = client.post(f"/card-feed/review/{rev_row_id}/link", json={"entry_id": entry_for_link_id})
    assert resp_ok_link.status_code == 200 and resp_ok_link.json()["state"] == "matched"
    resp_ok_reopen = client.post(f"/card-feed/review/{matched_row_id}/reopen")
    assert resp_ok_reopen.status_code == 200 and resp_ok_reopen.json()["state"] == "review"


# --- CLI wrappers ---


def test_cli_review_actions_link_reopen_ignore(db_session, pg_engine, cipher, run_cli):
    conn, card, _ = make_live_card(db_session, cipher, account_name="TEST CARD CLI")
    entry = make_entry(db_session, card, "-65.00", kind="expense", entry_date=date(2026, 3, 5))
    db_session.commit()
    sync_rows(
        db_session,
        cipher,
        conn,
        page([tx("0000-tx-cli-act", 66.5, "2026-03-01", account=CARD_SRC, merchant="SECRET CLI SHOP")], cursor="0000-cur-01"),
        today=date(2026, 3, 15),
    )
    row = by_provider_id(db_session)["0000-tx-cli-act"]

    code1, out1 = run_cli("review-link", "--row", str(row.id), "--entry", str(entry.id))
    assert code1 == 0
    assert out1.splitlines()[0].startswith(f"database: {pg_engine.url.database} @ ")
    assert f"row {row.id}: state=matched ledger_entry={entry.id} decided_by=cli amount_differs=yes" in out1
    assert "SECRET CLI SHOP" not in out1 and "66.5" not in out1 and "0000-tx-cli-act" not in out1

    code2, out2 = run_cli("review-reopen", "--row", str(row.id), today=date(2026, 3, 15))
    assert code2 == 0 and f"row {row.id}: state=review" in out2

    code3, out3 = run_cli("review-ignore", "--row", str(row.id), "--reason", "CLI secret note")
    assert code3 == 0 and f"row {row.id}: state=ignored decided_by=cli" in out3
    assert "CLI secret note" not in out3

    stored = db_session.get(FeedTransaction, row.id)
    assert (stored.state, stored.decided_by, stored.decision_note) == ("ignored", "cli", "CLI secret note")

    code_err, out_err = run_cli("review-link", "--row", "99999", "--entry", str(entry.id))
    assert code_err == 2 and "error:" in out_err
