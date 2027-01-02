"""Integration tests for issue #650: per-card claims, handover date, and overlap resent rows.

Every merchant, amount, date, account and identifier here is invented (dates in 2031, identifiers start with ``0000``).
"""
from __future__ import annotations

import io
import logging
import threading
import time
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from shared_lib.plaid_link.cipher import TokenCipher, generate_key_file
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.cli import card_feed as cli
from app.models import (
    EntryGroup,
    FeedConnection,
    FeedConnectionAccount,
    FeedSyncRun,
    FeedTransaction,
)
from app.services.card_feed import actions as card_feed_actions
from app.services.card_feed import matcher as card_feed_matcher
from app.services.card_feed.connections import (
    AccountConfigError,
    map_account,
    preflight,
    set_account_enabled,
    verify,
)
from app.services.card_feed.matcher import (
    HANDOVER_OUT_OF_SCOPE_REASON,
    REASON_CHANGED_AFTER_LINK,
    REASON_UNRECORDED,
    RESENT_FROM_PREVIOUS_REASON,
    match_connection,
)
from app.services.errors import ConflictError
from tests.card_feed_fakes import (
    ACCESS_TOKEN,
    ITEM_ID,
    FakeFeed,
    accounts_get,
    item_get,
    link_created,
    make_source,
    page,
    plaid_account,
    tx,
)
from tests.helpers import make_account, make_entry
from tests.integration.test_card_feed_match import (
    by_provider_id,
    snapshot_ledger_tables,
    sync_rows,
)

OLD_SRC = "0000-acct-old-01"
NEW_SRC = "0000-acct-new-01"
LIVE_FROM_2031 = date(2031, 1, 1)

PREV_HEAD = "c3e8a5f1d2b7"
HANDOVER_HEAD = "d4f9b2e6a1c8"


@pytest.fixture()
def cipher(tmp_path):
    key = tmp_path / "feed.key"
    generate_key_file(str(key))
    return TokenCipher.from_key_file(str(key))


@pytest.fixture(autouse=True)
def _enable_loggers_and_terminal(monkeypatch):
    for name in (
        "app.services.card_feed.actions",
        "app.services.card_feed.connections",
        "app.services.card_feed.matcher",
        "app.services.card_feed.sync",
    ):
        monkeypatch.setattr(logging.getLogger(name), "disabled", False)
    monkeypatch.setattr(cli, "_is_terminal", lambda _stream: True)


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


def _make_verified_connection(
    db,
    cipher,
    *,
    label: str,
    source_account_id: str,
    mask: str = "0001",
    account_name: str = "0000 Test Card",
) -> FeedConnection:
    conn = preflight(db, cipher, label=label, environment="sandbox")
    conn.access_token_enc = cipher.encrypt(ACCESS_TOKEN)
    conn.item_id_enc = cipher.encrypt(ITEM_ID)
    conn.status = "unverified"
    db.commit()
    res = verify(
        db,
        make_source(
            FakeFeed(
                item_get(),
                accounts_get([plaid_account(account_id=source_account_id, mask=mask, name=account_name)]),
            )
        ),
        cipher,
        conn,
    )
    assert res.status == "active"
    return conn


def test_handover_overlap_resent_and_claims_per_card(db_session, cipher, client, run_cli):
    card = make_account(
        db_session,
        name="0000 Handover Card",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    entry_old_matched = make_entry(
        db_session,
        card,
        "-120.00",
        kind="expense",
        entry_date=date(2031, 3, 14),
        posted_date=date(2031, 3, 14),
        merchant="0000 Cedar Market",
    )
    entry_claimed_nearby = make_entry(
        db_session,
        card,
        "-88.50",
        kind="expense",
        entry_date=date(2031, 3, 15),
        posted_date=date(2031, 3, 15),
        merchant="0000 Harbor Cafe",
    )
    entry_new_in_overlap = make_entry(
        db_session,
        card,
        "-45.00",
        kind="expense",
        entry_date=date(2031, 3, 15),
        posted_date=date(2031, 3, 15),
        merchant="0000 Maple Bakery",
    )
    db_session.commit()

    conn1 = _make_verified_connection(db_session, cipher, label="0000 Old Conn", source_account_id=OLD_SRC)
    map_account(db_session, conn1, OLD_SRC, card.id)
    set_account_enabled(db_session, conn1, OLD_SRC, True)

    # Sync old connection with matched, ignored, and unmatched rows plus an earlier pre-handover row.
    sync_rows(
        db_session,
        cipher,
        conn1,
        page(
            [
                tx("0000-old-early", 19.0, "2031-03-10", account=OLD_SRC, merchant="0000 Early Shop"),
                tx("0000-old-matched", 120.0, "2031-03-14", account=OLD_SRC, merchant="0000 Cedar Market"),
                tx("0000-old-claimed-near", 88.5, "2031-03-15", account=OLD_SRC, merchant="0000 Harbor Cafe"),
                tx("0000-old-ignored", 62.25, "2031-03-15", account=OLD_SRC, merchant="0000 Ignored Shop"),
                tx("0000-old-unmatched", 31.0, "2031-03-16", account=OLD_SRC, merchant="0000 Unmatched Shop"),
            ],
            cursor="0000-cur-old-01",
        ),
        today=date(2031, 3, 25),
    )

    old_rows = by_provider_id(db_session, conn1.id)
    assert (old_rows["0000-old-matched"].state, old_rows["0000-old-matched"].ledger_entry_id) == (
        "matched",
        entry_old_matched.id,
    )
    assert (old_rows["0000-old-claimed-near"].state, old_rows["0000-old-claimed-near"].ledger_entry_id) == (
        "matched",
        entry_claimed_nearby.id,
    )
    assert old_rows["0000-old-ignored"].state == "review"
    assert old_rows["0000-old-unmatched"].state == "review"

    card_feed_actions.ignore(db_session, old_rows["0000-old-ignored"].id, "0000 test ignored on old conn", actor="api")
    db_session.expire_all()
    assert by_provider_id(db_session, conn1.id)["0000-old-ignored"].state == "ignored"

    # Pin old connection's last successful sync to 2031-03-20 (Taipei date) -> default handover date = 2031-03-13.
    conn1 = db_session.get(FeedConnection, conn1.id)
    conn1.last_sync_at = datetime(2031, 3, 20, 4, 0, tzinfo=timezone.utc)
    db_session.commit()

    conn2 = _make_verified_connection(
        db_session, cipher, label="0000 New Conn", source_account_id=NEW_SRC, mask="0002"
    )

    # Cannot map a new connection while the old mapping is still enabled.
    with pytest.raises(AccountConfigError, match="already mapped"):
        map_account(db_session, conn2, NEW_SRC, card.id)

    # Deactivate old mapping, then map and enable the new connection via CLI without --handover-date.
    code_dis, _ = run_cli("accounts", "--connection", str(conn1.id), "--disable", OLD_SRC)
    assert code_dis == 0

    code_map, out_map = run_cli(
        "accounts",
        "--connection",
        str(conn2.id),
        "--map",
        f"{NEW_SRC}={card.id}",
        "--enable",
        NEW_SRC,
    )
    assert code_map == 0
    assert "using default handover_date=2031-03-13" in out_map
    assert "handover_date=2031-03-13" in out_map

    acc2 = (
        db_session.query(FeedConnectionAccount)
        .filter_by(connection_id=conn2.id, source_account_id=NEW_SRC)
        .one()
    )
    assert (acc2.ledger_account_id, acc2.enabled, acc2.handover_date) == (card.id, True, date(2031, 3, 13))

    snap_before = snapshot_ledger_tables(db_session)

    # Sync new connection: pre-handover rows, overlap duplicates (matched/ignored/unmatched),
    # genuinely new overlap rows (matchable & review), and a row within ±3 days of an already-claimed entry.
    res = sync_rows(
        db_session,
        cipher,
        conn2,
        page(
            [
                tx("0000-new-pre-handover", 19.0, "2031-03-12", account=NEW_SRC, merchant="0000 Pre Handover"),
                tx(
                    "0000-new-pre-unread",
                    None,
                    "2031-03-11",
                    account=NEW_SRC,
                    merchant="0000 Pre Unreadable",
                ),
                tx("0000-new-dup-matched", 120.0, "2031-03-14", account=NEW_SRC, merchant="0000 Cedar Market"),
                tx("0000-new-dup-ignored", 62.25, "2031-03-15", account=NEW_SRC, merchant="0000 Ignored Shop"),
                tx("0000-new-dup-unmatched", 31.0, "2031-03-16", account=NEW_SRC, merchant="0000 Unmatched Shop"),
                tx("0000-new-fresh-match", 45.0, "2031-03-15", account=NEW_SRC, merchant="0000 Maple Bakery"),
                tx("0000-new-fresh-review", 77.0, "2031-03-15", account=NEW_SRC, merchant="0000 Fresh Unrecorded"),
                tx("0000-new-claimed-near", 88.5, "2031-03-16", account=NEW_SRC, merchant="0000 Harbor Cafe"),
            ],
            cursor="0000-cur-new-01",
        ),
        today=date(2031, 3, 28),
    )

    assert res.result == "ok"
    assert res.match is not None
    assert (res.match.matched, res.match.resent_from_previous, res.match.review) == (1, 3, 2)

    new_rows = by_provider_id(db_session, conn2.id)

    # Pre-handover rows (both normal and unreadable) are automatically out_of_scope.
    assert (new_rows["0000-new-pre-handover"].state, new_rows["0000-new-pre-handover"].reason) == (
        "out_of_scope",
        HANDOVER_OUT_OF_SCOPE_REASON,
    )
    assert (new_rows["0000-new-pre-unread"].state, new_rows["0000-new-pre-unread"].reason) == (
        "out_of_scope",
        HANDOVER_OUT_OF_SCOPE_REASON,
    )

    # Same date + amount in overlap [2031-03-13, 2031-03-16] -> resent_from_previous, never review or matched.
    for dup_id in ("0000-new-dup-matched", "0000-new-dup-ignored", "0000-new-dup-unmatched"):
        row = new_rows[dup_id]
        assert (row.state, row.reason, row.review_reason, row.ledger_entry_id) == (
            "resent_from_previous",
            RESENT_FROM_PREVIOUS_REASON,
            None,
            None,
        )

    # Genuinely new rows in the overlap still match or reach review.
    assert (new_rows["0000-new-fresh-match"].state, new_rows["0000-new-fresh-match"].ledger_entry_id) == (
        "matched",
        entry_new_in_overlap.id,
    )
    assert (new_rows["0000-new-fresh-review"].state, new_rows["0000-new-fresh-review"].review_reason) == (
        "review",
        REASON_UNRECORDED,
    )

    # Row within ±3 days of entry_claimed_nearby MUST NOT double-claim the entry claimed by conn1.
    claimed_collision = new_rows["0000-new-claimed-near"]
    assert (claimed_collision.state, claimed_collision.review_reason, claimed_collision.ledger_entry_id) == (
        "review",
        REASON_UNRECORDED,
        None,
    )

    # Review API lists only the 2 review rows (never resent_from_previous or out_of_scope) and exposes counts.
    resp = client.get("/card-feed/review", params={"connection_id": conn2.id, "include_all": "true"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 2
    assert {item["id"] for item in body["items"]} == {
        new_rows["0000-new-fresh-review"].id,
        claimed_collision.id,
    }
    assert body["counts"]["resent_from_previous"] == 3
    assert body["counts"]["out_of_scope"] == 2
    assert body["counts"]["matched"] == 1
    assert body["counts"]["review"] == 2

    # Manual link refuses claiming an entry already claimed by the old connection with the same 409 error.
    resp_dup_claim = client.post(
        f"/card-feed/review/{claimed_collision.id}/link",
        json={"entry_id": entry_claimed_nearby.id},
    )
    assert resp_dup_claim.status_code == 409
    assert resp_dup_claim.json()["message"] == "entry already claimed by another feed row"

    # Resent and pre-handover out_of_scope rows cannot be linked either.
    resp_resent = client.post(
        f"/card-feed/review/{new_rows['0000-new-dup-matched'].id}/link",
        json={"entry_id": entry_old_matched.id},
    )
    assert resp_resent.status_code == 409 and "wrong state" in resp_resent.json()["message"].lower()

    resp_oos = client.post(
        f"/card-feed/review/{new_rows['0000-new-pre-handover'].id}/link",
        json={"entry_id": entry_old_matched.id},
    )
    assert resp_oos.status_code == 409 and "wrong state" in resp_oos.json()["message"].lower()

    # DB partial unique index also enforces cross-connection one-to-one claims.
    claimed_collision_orm = db_session.get(FeedTransaction, claimed_collision.id)
    claimed_collision_orm.state = "matched"
    claimed_collision_orm.ledger_entry_id = entry_claimed_nearby.id
    with pytest.raises(IntegrityError, match="ux_feed_transaction_ledger_entry"):
        db_session.flush()
    db_session.rollback()

    assert snapshot_ledger_tables(db_session) == snap_before


def test_default_handover_date_uses_taipei_day_and_explicit_handover_date_overrides(db_session, cipher, run_cli):
    card = make_account(
        db_session,
        name="0000 Explicit Handover Card",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    db_session.commit()

    conn1 = _make_verified_connection(db_session, cipher, label="0000 Old Taipei", source_account_id=OLD_SRC)

    # First-time mapping rejects --handover-date.
    code_first, out_first = run_cli(
        "accounts",
        "--connection",
        str(conn1.id),
        "--map",
        f"{OLD_SRC}={card.id}",
        "--handover-date",
        "2031-04-01",
    )
    assert code_first == 2 and "new connection" in out_first

    # --handover-date without --map or with invalid format is refused.
    code_nomap, out_nomap = run_cli("accounts", "--connection", str(conn1.id), "--handover-date", "2031-04-01")
    assert code_nomap == 2 and "--map" in out_nomap

    map_account(db_session, conn1, OLD_SRC, card.id)
    # 2031-04-10 17:30 UTC == 2031-04-11 01:30 Asia/Taipei -> minus 7 days == 2031-04-04.
    conn1 = db_session.get(FeedConnection, conn1.id)
    conn1.last_sync_at = datetime(2031, 4, 10, 17, 30, tzinfo=timezone.utc)
    db_session.commit()

    conn2 = _make_verified_connection(
        db_session, cipher, label="0000 New Taipei", source_account_id=NEW_SRC, mask="0002"
    )

    code_bad, out_bad = run_cli(
        "accounts",
        "--connection",
        str(conn2.id),
        "--map",
        f"{NEW_SRC}={card.id}",
        "--handover-date",
        "not-a-date",
    )
    assert code_bad == 2 and "YYYY-MM-DD" in out_bad

    # Default handover date uses Asia/Taipei calendar day (2031-04-11 - 7 = 2031-04-04).
    code_def, out_def = run_cli("accounts", "--connection", str(conn2.id), "--map", f"{NEW_SRC}={card.id}")
    assert code_def == 0
    assert "using default handover_date=2031-04-04" in out_def
    acc2 = (
        db_session.query(FeedConnectionAccount)
        .filter_by(connection_id=conn2.id, source_account_id=NEW_SRC)
        .one()
    )
    assert acc2.handover_date == date(2031, 4, 4)

    # Explicit --handover-date overrides the default and does not print the default line.
    code_exp, out_exp = run_cli(
        "accounts",
        "--connection",
        str(conn2.id),
        "--map",
        f"{NEW_SRC}={card.id}",
        "--handover-date",
        "2031-04-01",
        "--enable",
        NEW_SRC,
    )
    assert code_exp == 0
    assert "using default handover_date" not in out_exp
    assert "handover_date=2031-04-01" in out_exp
    db_session.expire_all()
    acc2 = (
        db_session.query(FeedConnectionAccount)
        .filter_by(connection_id=conn2.id, source_account_id=NEW_SRC)
        .one()
    )
    assert acc2.handover_date == date(2031, 4, 1)

    sync_rows(
        db_session,
        cipher,
        conn2,
        page(
            [
                tx("0000-exp-before", 22.0, "2031-03-31", account=NEW_SRC),
                tx("0000-exp-on", 28.0, "2031-04-01", account=NEW_SRC),
            ],
            cursor="0000-cur-exp-01",
        ),
        today=date(2031, 4, 15),
    )
    stored = by_provider_id(db_session, conn2.id)
    assert stored["0000-exp-before"].state == "out_of_scope"
    assert stored["0000-exp-on"].state == "review"


def test_same_connection_relink_unchanged(db_session, cipher, run_cli):
    card = make_account(
        db_session,
        name="0000 Relink Card",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    entry_may_01 = make_entry(
        db_session,
        card,
        "-34.00",
        kind="expense",
        entry_date=date(2031, 5, 1),
        posted_date=date(2031, 5, 1),
        merchant="0000 Pine Books",
    )
    entry_may_10 = make_entry(
        db_session,
        card,
        "-56.00",
        kind="expense",
        entry_date=date(2031, 5, 10),
        posted_date=date(2031, 5, 10),
        merchant="0000 Oak Diner",
    )
    db_session.commit()

    conn = _make_verified_connection(db_session, cipher, label="0000 Same Conn", source_account_id=OLD_SRC)
    map_account(db_session, conn, OLD_SRC, card.id)
    set_account_enabled(db_session, conn, OLD_SRC, True)

    sync_rows(
        db_session,
        cipher,
        conn,
        page([tx("0000-rel-01", 56.0, "2031-05-10", account=OLD_SRC, merchant="0000 Oak Diner")], cursor="0000-r-1"),
        today=date(2031, 5, 12),
    )
    assert by_provider_id(db_session, conn.id)["0000-rel-01"].ledger_entry_id == entry_may_10.id

    # Update-mode relink on the same connection followed by verify keeps handover_date=None.
    conn = db_session.get(FeedConnection, conn.id)
    conn.status = "login_required"
    db_session.commit()

    code_relink, _ = run_cli("relink", "--connection", str(conn.id), feed=FakeFeed(link_created()))
    assert code_relink == 0

    code_verify, _ = run_cli(
        "verify",
        "--connection",
        str(conn.id),
        feed=FakeFeed(
            item_get(),
            accounts_get([plaid_account(account_id=OLD_SRC, mask="0001", name="0000 Relink Card")]),
        ),
    )
    assert code_verify == 0
    assert db_session.query(FeedConnection).count() == 1
    acc = db_session.query(FeedConnectionAccount).filter_by(connection_id=conn.id, source_account_id=OLD_SRC).one()
    assert acc.handover_date is None and acc.enabled is True

    # Syncing an earlier row on the same connection still matches normally (no handover cutoff, no resent state).
    res = sync_rows(
        db_session,
        cipher,
        conn,
        page([tx("0000-rel-02", 34.0, "2031-05-01", account=OLD_SRC, merchant="0000 Pine Books")], cursor="0000-r-2"),
        today=date(2031, 5, 12),
    )
    assert res.match is not None and res.match.matched == 1 and res.match.resent_from_previous == 0
    assert (
        by_provider_id(db_session, conn.id)["0000-rel-02"].state,
        by_provider_id(db_session, conn.id)["0000-rel-02"].ledger_entry_id,
    ) == ("matched", entry_may_01.id)


def test_split_group_claim_and_overlap_multiplicity_across_connections(db_session, cipher, client):
    card = make_account(
        db_session,
        name="0000 Split Mult Card",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    group = EntryGroup(kind="split", name="0000 Split Store", merchant="0000 Split Store")
    db_session.add(group)
    db_session.flush()
    member_a = make_entry(
        db_session,
        card,
        "-30.00",
        kind="expense",
        entry_date=date(2031, 6, 10),
        posted_date=date(2031, 6, 10),
        merchant="0000 Split Store",
        group_id=group.id,
    )
    member_b = make_entry(
        db_session,
        card,
        "-20.00",
        kind="expense",
        entry_date=date(2031, 6, 10),
        posted_date=date(2031, 6, 10),
        merchant="0000 Split Store",
        group_id=group.id,
    )
    first_coffee_entry = make_entry(
        db_session,
        card,
        "-15.00",
        kind="expense",
        entry_date=date(2031, 6, 10),
        posted_date=date(2031, 6, 10),
        merchant="0000 Coffee Bar",
    )
    db_session.commit()

    conn1 = _make_verified_connection(db_session, cipher, label="0000 Old Split", source_account_id=OLD_SRC)
    map_account(db_session, conn1, OLD_SRC, card.id)
    set_account_enabled(db_session, conn1, OLD_SRC, True)

    sync_rows(
        db_session,
        cipher,
        conn1,
        page(
            [
                tx("0000-old-split", 50.0, "2031-06-10", account=OLD_SRC, merchant="0000 Split Store"),
                tx("0000-old-coffee-1", 15.0, "2031-06-10", account=OLD_SRC, merchant="0000 Coffee Bar"),
            ],
            cursor="0000-sp-1",
        ),
        today=date(2031, 6, 12),
    )
    old_rows = by_provider_id(db_session, conn1.id)
    assert old_rows["0000-old-split"].ledger_entry_id == member_a.id
    assert old_rows["0000-old-coffee-1"].ledger_entry_id == first_coffee_entry.id

    # Owner records the second same-day -15.00 entry and hands the card over to conn2.
    second_coffee = make_entry(
        db_session,
        card,
        "-15.00",
        kind="expense",
        entry_date=date(2031, 6, 10),
        posted_date=date(2031, 6, 10),
        merchant="0000 Tea Stand",
    )
    db_session.commit()

    set_account_enabled(db_session, conn1, OLD_SRC, False)
    conn2 = _make_verified_connection(
        db_session, cipher, label="0000 New Split", source_account_id=NEW_SRC, mask="0002"
    )
    map_account(db_session, conn2, NEW_SRC, card.id, handover_date=date(2031, 6, 5))
    set_account_enabled(db_session, conn2, NEW_SRC, True)

    sync_rows(
        db_session,
        cipher,
        conn2,
        page(
            [
                tx("0000-new-coffee-dup", 15.0, "2031-06-10", account=NEW_SRC, merchant="0000 Coffee Bar"),
                tx("0000-new-coffee-second", 15.0, "2031-06-10", account=NEW_SRC, merchant="0000 Tea Stand"),
                tx("0000-new-unrec", 20.0, "2031-06-12", account=NEW_SRC, merchant="0000 Other Shop"),
            ],
            cursor="0000-sp-2",
        ),
        today=date(2031, 6, 25),
    )

    new_rows = by_provider_id(db_session, conn2.id)
    assert new_rows["0000-new-coffee-dup"].state == "resent_from_previous"
    assert (new_rows["0000-new-coffee-second"].state, new_rows["0000-new-coffee-second"].ledger_entry_id) == (
        "matched",
        second_coffee.id,
    )
    assert new_rows["0000-new-unrec"].state == "review"

    # Re-running matcher is idempotent.
    again = match_connection(db_session, conn2, today=date(2031, 6, 25))
    assert (again.matched, again.resent_from_previous, again.review) == (0, 0, 0)

    # Manual link on conn2 cannot claim member_b of the split group claimed by conn1.
    resp = client.post(
        f"/card-feed/review/{new_rows['0000-new-unrec'].id}/link",
        json={"entry_id": member_b.id},
    )
    assert resp.status_code == 409
    assert resp.json()["message"] == "entry already claimed by another feed row"


def test_migration_d4f9b2e6a1c8_upgrade_and_downgrade(database_factory, alembic_config):
    url = database_factory()
    cfg = alembic_config(url)
    assert ScriptDirectory.from_config(cfg).get_heads() == [HANDOVER_HEAD]

    def inspect_feed():
        engine = create_engine(url)
        try:
            insp = inspect(engine)
            acc_cols = {c["name"]: c for c in insp.get_columns("feed_connection_account")}
            tx_cols = {c["name"]: c for c in insp.get_columns("feed_transaction")}
            tx_indexes = {i["name"] for i in insp.get_indexes("feed_transaction")}
            with engine.connect() as conn:
                version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            return version, acc_cols, tx_cols, tx_indexes
        finally:
            engine.dispose()

    command.upgrade(cfg, PREV_HEAD)
    version, acc_cols, tx_cols, tx_indexes = inspect_feed()
    assert version == PREV_HEAD
    assert "handover_date" not in acc_cols
    assert "ux_feed_transaction_connection_ledger_entry" in tx_indexes
    assert "ux_feed_transaction_ledger_entry" not in tx_indexes

    command.upgrade(cfg, "head")
    version, acc_cols, tx_cols, tx_indexes = inspect_feed()
    assert version == HANDOVER_HEAD
    assert acc_cols["handover_date"]["nullable"] is True
    assert str(acc_cols["handover_date"]["type"]) == "DATE"
    assert tx_cols["state"]["type"].length == 32
    assert "ux_feed_transaction_ledger_entry" in tx_indexes
    assert "ux_feed_transaction_connection_ledger_entry" not in tx_indexes

    # Insert resent_from_previous row and verify cross-connection claim uniqueness at DB level.
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            c1 = conn.execute(
                text("INSERT INTO feed_connection (label, environment) VALUES ('0000 Mig 1', 'sandbox') RETURNING id")
            ).scalar_one()
            c2 = conn.execute(
                text("INSERT INTO feed_connection (label, environment) VALUES ('0000 Mig 2', 'sandbox') RETURNING id")
            ).scalar_one()
            r1 = conn.execute(
                text("INSERT INTO feed_sync_run (connection_id) VALUES (:c) RETURNING id"), {"c": c1}
            ).scalar_one()
            r2 = conn.execute(
                text("INSERT INTO feed_sync_run (connection_id) VALUES (:c) RETURNING id"), {"c": c2}
            ).scalar_one()
            conn.execute(
                text(
                    "INSERT INTO feed_transaction ("
                    "connection_id, provider_transaction_id, provider_account_id, pending, provider_pending, "
                    "provider_date, posted_date, amount, currency, first_seen_run_id, last_seen_run_id, "
                    "state, ledger_entry_id"
                    ") VALUES ("
                    ":c, '0000-mig-claim-1', '0000-acct-1', false, false, "
                    "'2031-03-14', '2031-03-14', -120.00, 'USD', :r, :r, 'matched', 501"
                    ")"
                ),
                {"c": c1, "r": r1},
            )
            conn.execute(
                text(
                    "INSERT INTO feed_transaction ("
                    "connection_id, provider_transaction_id, provider_account_id, pending, provider_pending, "
                    "provider_date, posted_date, amount, currency, first_seen_run_id, last_seen_run_id, state"
                    ") VALUES ("
                    ":c, '0000-mig-resent-1', '0000-acct-2', false, false, "
                    "'2031-03-14', '2031-03-14', -120.00, 'USD', :r, :r, 'resent_from_previous'"
                    ")"
                ),
                {"c": c2, "r": r2},
            )
        with pytest.raises(IntegrityError, match="ux_feed_transaction_ledger_entry"):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO feed_transaction ("
                        "connection_id, provider_transaction_id, provider_account_id, pending, provider_pending, "
                        "provider_date, posted_date, amount, currency, first_seen_run_id, last_seen_run_id, "
                        "state, ledger_entry_id"
                        ") VALUES ("
                        ":c, '0000-mig-claim-2', '0000-acct-2', false, false, "
                        "'2031-03-15', '2031-03-15', -120.00, 'USD', :r, :r, 'matched', 501"
                        ")"
                    ),
                    {"c": c2, "r": r2},
                )
    finally:
        engine.dispose()

    # Downgrade fails while a resent_from_previous row exists.
    with pytest.raises(IntegrityError, match="ck_feed_transaction_state"):
        command.downgrade(cfg, PREV_HEAD)
    assert inspect_feed()[0] == HANDOVER_HEAD

    # Clearing resent_from_previous rows lets downgrade succeed cleanly.
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE feed_transaction SET state = 'out_of_scope' "
                    "WHERE state = 'resent_from_previous'"
                )
            )
    finally:
        engine.dispose()

    command.downgrade(cfg, PREV_HEAD)
    version, acc_cols, tx_cols, tx_indexes = inspect_feed()
    assert version == PREV_HEAD
    assert "handover_date" not in acc_cols
    assert tx_cols["state"]["type"].length == 16
    assert "ux_feed_transaction_connection_ledger_entry" in tx_indexes
    assert "ux_feed_transaction_ledger_entry" not in tx_indexes

    command.upgrade(cfg, "head")
    version, acc_cols, tx_cols, tx_indexes = inspect_feed()
    assert version == HANDOVER_HEAD
    assert "handover_date" in acc_cols
    assert "ux_feed_transaction_ledger_entry" in tx_indexes


def test_concurrent_same_entry_claim_across_connections(pg_engine, db_session, cipher, monkeypatch):
    """Two sessions manually linking the same ledger entry across two connections serialize on the per-card
    claim lock: exactly one succeeds and the loser raises ConflictError."""
    card = make_account(
        db_session,
        name="0000 Race Same Card",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    entry = make_entry(
        db_session,
        card,
        "-120.00",
        kind="expense",
        entry_date=date(2031, 8, 10),
        posted_date=date(2031, 8, 10),
        merchant="0000 Race Diner",
    )
    db_session.commit()

    conn1 = _make_verified_connection(db_session, cipher, label="0000 Race Conn 1", source_account_id=OLD_SRC)
    map_account(db_session, conn1, OLD_SRC, card.id)
    set_account_enabled(db_session, conn1, OLD_SRC, True)
    sync_rows(
        db_session,
        cipher,
        conn1,
        page([tx("0000-race-old-1", 120.0, "2031-08-01", account=OLD_SRC, merchant="0000 Race Diner")], cursor="0000-rc-1"),
        today=date(2031, 8, 25),
    )
    set_account_enabled(db_session, conn1, OLD_SRC, False)

    conn2 = _make_verified_connection(
        db_session, cipher, label="0000 Race Conn 2", source_account_id=NEW_SRC, mask="0002"
    )
    map_account(db_session, conn2, NEW_SRC, card.id, handover_date=date(2031, 8, 5))
    set_account_enabled(db_session, conn2, NEW_SRC, True)
    sync_rows(
        db_session,
        cipher,
        conn2,
        page([tx("0000-race-new-1", 120.0, "2031-08-18", account=NEW_SRC, merchant="0000 Race Diner")], cursor="0000-rc-2"),
        today=date(2031, 8, 30),
    )

    row1 = by_provider_id(db_session, conn1.id)["0000-race-old-1"]
    row2 = by_provider_id(db_session, conn2.id)["0000-race-new-1"]
    assert row1.state == "review" and row2.state == "review"

    real_claimed = card_feed_actions.claimed_ledger_entry_ids
    t1_holds_lock = threading.Event()
    t2_attempting = threading.Event()
    order: list[str] = []

    def gated_claimed(db, ledger_account_id, *, exclude_row_ids=()):
        if row1.id in exclude_row_ids:
            order.append("t1_claimed")
            t1_holds_lock.set()
            t2_attempting.wait(timeout=5)
            time.sleep(0.15)
        else:
            order.append("t2_claimed")
        return real_claimed(db, ledger_account_id, exclude_row_ids=exclude_row_ids)

    monkeypatch.setattr(card_feed_actions, "claimed_ledger_entry_ids", gated_claimed)

    SessionLocal = sessionmaker(bind=pg_engine, autoflush=False)
    results: dict[str, object] = {}

    def run_t1():
        s = SessionLocal()
        try:
            results["t1"] = card_feed_actions.link(s, row1.id, entry.id, actor="api")
            order.append("t1_committed")
        except Exception as exc:
            results["t1_err"] = exc
        finally:
            s.close()

    def run_t2():
        assert t1_holds_lock.wait(timeout=5)
        t2_attempting.set()
        s = SessionLocal()
        try:
            results["t2"] = card_feed_actions.link(s, row2.id, entry.id, actor="api")
        except Exception as exc:
            results["t2_err"] = exc
        finally:
            s.close()

    th1 = threading.Thread(target=run_t1)
    th2 = threading.Thread(target=run_t2)
    th1.start()
    th2.start()
    th1.join(timeout=10)
    th2.join(timeout=10)
    assert not th1.is_alive() and not th2.is_alive()

    assert "t1_err" not in results
    assert isinstance(results.get("t2_err"), ConflictError)
    assert "entry already claimed by another feed row" in str(results["t2_err"])
    # t2 must not read claims until t1 has released the card claim lock at commit.
    assert order.index("t1_claimed") < order.index("t2_claimed")

    db_session.expire_all()
    r1_after = db_session.get(FeedTransaction, row1.id)
    r2_after = db_session.get(FeedTransaction, row2.id)
    assert (r1_after.state, r1_after.ledger_entry_id) == ("matched", entry.id)
    assert (r2_after.state, r2_after.ledger_entry_id) == ("review", None)


def test_concurrent_split_group_different_members_across_connections(pg_engine, db_session, cipher, monkeypatch):
    """Two sessions racing on different members of one split group (manual link on disabled old connection vs
    automatic whole-group match on new connection) serialize on the per-card claim lock: the split group is
    claimed at most once."""
    card = make_account(
        db_session,
        name="0000 Race Split Card",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    group = EntryGroup(kind="split", name="0000 Split Market", merchant="0000 Split Market")
    db_session.add(group)
    db_session.flush()
    member_a = make_entry(
        db_session,
        card,
        "-30.00",
        kind="expense",
        entry_date=date(2031, 8, 12),
        posted_date=date(2031, 8, 12),
        merchant="0000 Split Market",
        group_id=group.id,
    )
    member_b = make_entry(
        db_session,
        card,
        "-20.00",
        kind="expense",
        entry_date=date(2031, 8, 12),
        posted_date=date(2031, 8, 12),
        merchant="0000 Split Market",
        group_id=group.id,
    )
    db_session.commit()
    assert member_a.id < member_b.id

    conn1 = _make_verified_connection(db_session, cipher, label="0000 Split Old", source_account_id=OLD_SRC)
    map_account(db_session, conn1, OLD_SRC, card.id)
    set_account_enabled(db_session, conn1, OLD_SRC, True)
    sync_rows(
        db_session,
        cipher,
        conn1,
        page([tx("0000-sp-old-row", 20.0, "2031-08-01", account=OLD_SRC, merchant="0000 Split Market")], cursor="0000-sr-1"),
        today=date(2031, 8, 25),
    )
    set_account_enabled(db_session, conn1, OLD_SRC, False)

    conn2 = _make_verified_connection(
        db_session, cipher, label="0000 Split New", source_account_id=NEW_SRC, mask="0002"
    )
    map_account(db_session, conn2, NEW_SRC, card.id, handover_date=date(2031, 8, 5))
    set_account_enabled(db_session, conn2, NEW_SRC, True)
    # Seed conn2 row directly as staged (not yet matched) so match_connection races with manual link on conn1.
    sync_rows(
        db_session,
        cipher,
        conn2,
        page([tx("0000-sp-new-whole", 50.0, "2031-08-12", account=NEW_SRC, merchant="0000 Split Market")], cursor="0000-sr-2"),
        today=date(2031, 8, 13),
    )
    row_old = by_provider_id(db_session, conn1.id)["0000-sp-old-row"]
    row_new = by_provider_id(db_session, conn2.id)["0000-sp-new-whole"]
    # Reset row_new back to staged so both sides start with an empty claim set.
    row_new.state = "staged"
    row_new.ledger_entry_id = None
    row_new.matched_at = None
    row_new.review_reason = None
    row_new.reason = None
    db_session.commit()
    assert row_old.state == "review" and row_new.state == "staged"

    real_actions_claimed = card_feed_actions.claimed_ledger_entry_ids
    t1_holds_lock = threading.Event()
    t2_attempting = threading.Event()

    def gated_actions_claimed(db, ledger_account_id, *, exclude_row_ids=()):
        t1_holds_lock.set()
        t2_attempting.wait(timeout=5)
        time.sleep(0.15)
        return real_actions_claimed(db, ledger_account_id, exclude_row_ids=exclude_row_ids)

    monkeypatch.setattr(card_feed_actions, "claimed_ledger_entry_ids", gated_actions_claimed)

    SessionLocal = sessionmaker(bind=pg_engine, autoflush=False)
    results: dict[str, object] = {}

    def run_manual_link():
        s = SessionLocal()
        try:
            results["manual"] = card_feed_actions.link(s, row_old.id, member_b.id, actor="api")
        except Exception as exc:
            results["manual_err"] = exc
        finally:
            s.close()

    def run_auto_match():
        assert t1_holds_lock.wait(timeout=5)
        t2_attempting.set()
        s = SessionLocal()
        try:
            c2 = s.get(FeedConnection, conn2.id)
            results["match"] = match_connection(s, c2, today=date(2031, 8, 25))
        except Exception as exc:
            results["match_err"] = exc
        finally:
            s.close()

    th1 = threading.Thread(target=run_manual_link)
    th2 = threading.Thread(target=run_auto_match)
    th1.start()
    th2.start()
    th1.join(timeout=10)
    th2.join(timeout=10)
    assert not th1.is_alive() and not th2.is_alive()

    assert "manual_err" not in results
    assert "match_err" not in results
    assert results["match"].status == "ok" and results["match"].matched == 0

    db_session.expire_all()
    r_old_after = db_session.get(FeedTransaction, row_old.id)
    r_new_after = db_session.get(FeedTransaction, row_new.id)
    assert (r_old_after.state, r_old_after.ledger_entry_id) == ("matched", member_b.id)
    assert r_new_after.state != "matched" and r_new_after.ledger_entry_id is None


def test_auto_vs_manual_race_leaves_other_batch_rows_matched(pg_engine, db_session, cipher, monkeypatch):
    """In an auto-vs-manual race (both under the shared card lock and if a unique-index conflict slips into
    the savepoint), the losing auto-match row is skipped and the batch's other rows still match and commit."""
    card = make_account(
        db_session,
        name="0000 Batch Race Card",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    entry_contested = make_entry(
        db_session,
        card,
        "-120.00",
        kind="expense",
        entry_date=date(2031, 8, 14),
        posted_date=date(2031, 8, 14),
        merchant="0000 Contested Shop",
    )
    entry_other = make_entry(
        db_session,
        card,
        "-88.50",
        kind="expense",
        entry_date=date(2031, 8, 15),
        posted_date=date(2031, 8, 15),
        merchant="0000 Safe Shop",
    )
    entry_savepoint_contested = make_entry(
        db_session,
        card,
        "-64.00",
        kind="expense",
        entry_date=date(2031, 8, 16),
        posted_date=date(2031, 8, 16),
        merchant="0000 Savepoint Shop",
    )
    entry_savepoint_other = make_entry(
        db_session,
        card,
        "-45.00",
        kind="expense",
        entry_date=date(2031, 8, 17),
        posted_date=date(2031, 8, 17),
        merchant="0000 Savepoint Other",
    )
    db_session.commit()

    conn1 = _make_verified_connection(db_session, cipher, label="0000 Batch Old", source_account_id=OLD_SRC)
    map_account(db_session, conn1, OLD_SRC, card.id)
    set_account_enabled(db_session, conn1, OLD_SRC, True)
    sync_rows(
        db_session,
        cipher,
        conn1,
        page(
            [
                tx("0000-bo-1", 120.0, "2031-08-01", account=OLD_SRC, merchant="0000 Contested Shop"),
                tx("0000-bo-2", 64.0, "2031-08-02", account=OLD_SRC, merchant="0000 Savepoint Shop"),
            ],
            cursor="0000-br-1",
        ),
        today=date(2031, 8, 25),
    )
    set_account_enabled(db_session, conn1, OLD_SRC, False)

    conn2 = _make_verified_connection(
        db_session, cipher, label="0000 Batch New", source_account_id=NEW_SRC, mask="0002"
    )
    map_account(db_session, conn2, NEW_SRC, card.id, handover_date=date(2031, 8, 10))
    set_account_enabled(db_session, conn2, NEW_SRC, True)

    # Part 1: locked auto-vs-manual race on entry_contested while entry_other is in the same batch.
    sync_rows(
        db_session,
        cipher,
        conn2,
        page(
            [
                tx("0000-bn-contested", 120.0, "2031-08-14", account=NEW_SRC, merchant="0000 Contested Shop"),
                tx("0000-bn-other", 88.5, "2031-08-15", account=NEW_SRC, merchant="0000 Safe Shop"),
            ],
            cursor="0000-br-2",
        ),
        today=date(2031, 8, 16),
    )
    row_old_1 = by_provider_id(db_session, conn1.id)["0000-bo-1"]
    row_old_2 = by_provider_id(db_session, conn1.id)["0000-bo-2"]
    row_bn_contested = by_provider_id(db_session, conn2.id)["0000-bn-contested"]
    row_bn_other = by_provider_id(db_session, conn2.id)["0000-bn-other"]
    for r in (row_bn_contested, row_bn_other):
        r.state = "staged"
        r.ledger_entry_id = None
        r.matched_at = None
    db_session.commit()

    real_actions_claimed = card_feed_actions.claimed_ledger_entry_ids
    t1_holds_lock = threading.Event()
    t2_attempting = threading.Event()

    def gated_actions_claimed(db, ledger_account_id, *, exclude_row_ids=()):
        t1_holds_lock.set()
        t2_attempting.wait(timeout=5)
        time.sleep(0.15)
        return real_actions_claimed(db, ledger_account_id, exclude_row_ids=exclude_row_ids)

    monkeypatch.setattr(card_feed_actions, "claimed_ledger_entry_ids", gated_actions_claimed)
    SessionLocal = sessionmaker(bind=pg_engine, autoflush=False)
    results: dict[str, object] = {}

    def run_manual():
        s = SessionLocal()
        try:
            results["manual"] = card_feed_actions.link(s, row_old_1.id, entry_contested.id, actor="api")
        except Exception as exc:
            results["manual_err"] = exc
        finally:
            s.close()

    def run_match():
        assert t1_holds_lock.wait(timeout=5)
        t2_attempting.set()
        s = SessionLocal()
        try:
            c2 = s.get(FeedConnection, conn2.id)
            results["match"] = match_connection(s, c2, today=date(2031, 8, 16))
        except Exception as exc:
            results["match_err"] = exc
        finally:
            s.close()

    th1 = threading.Thread(target=run_manual)
    th2 = threading.Thread(target=run_match)
    th1.start()
    th2.start()
    th1.join(timeout=10)
    th2.join(timeout=10)
    assert not th1.is_alive() and not th2.is_alive()
    assert "manual_err" not in results and "match_err" not in results
    assert results["match"].status == "ok" and results["match"].matched == 1

    db_session.expire_all()
    assert db_session.get(FeedTransaction, row_old_1.id).ledger_entry_id == entry_contested.id
    assert db_session.get(FeedTransaction, row_bn_contested.id).state == "staged"
    assert db_session.get(FeedTransaction, row_bn_contested.id).ledger_entry_id is None
    assert (
        db_session.get(FeedTransaction, row_bn_other.id).state,
        db_session.get(FeedTransaction, row_bn_other.id).ledger_entry_id,
    ) == ("matched", entry_other.id)

    # Part 2: savepoint fallback when an unlocked write inserts a competing claim after claimed_ledger_entry_ids.
    monkeypatch.setattr(card_feed_actions, "claimed_ledger_entry_ids", real_actions_claimed)
    sync_rows(
        db_session,
        cipher,
        conn2,
        page(
            [
                tx("0000-bn-sp-contested", 64.0, "2031-08-16", account=NEW_SRC, merchant="0000 Savepoint Shop"),
                tx("0000-bn-sp-other", 45.0, "2031-08-17", account=NEW_SRC, merchant="0000 Savepoint Other"),
            ],
            cursor="0000-br-3",
        ),
        today=date(2031, 8, 18),
    )
    row_sp_contested = by_provider_id(db_session, conn2.id)["0000-bn-sp-contested"]
    row_sp_other = by_provider_id(db_session, conn2.id)["0000-bn-sp-other"]
    for r in (row_sp_contested, row_sp_other):
        r.state = "staged"
        r.ledger_entry_id = None
        r.matched_at = None
    db_session.commit()

    real_matcher_claimed = card_feed_matcher.claimed_ledger_entry_ids
    injected = {"done": False}

    def inject_after_read(db, ledger_account_id, *, exclude_row_ids=()):
        seen = real_matcher_claimed(db, ledger_account_id, exclude_row_ids=exclude_row_ids)
        if not injected["done"]:
            injected["done"] = True
            s_ext = SessionLocal()
            try:
                ext_row = s_ext.get(FeedTransaction, row_old_2.id)
                ext_row.state = "matched"
                ext_row.ledger_entry_id = entry_savepoint_contested.id
                ext_row.matched_at = datetime(2031, 8, 18, 1, 0, tzinfo=timezone.utc)
                s_ext.commit()
            finally:
                s_ext.close()
        return seen

    monkeypatch.setattr(card_feed_matcher, "claimed_ledger_entry_ids", inject_after_read)
    summary = match_connection(db_session, conn2, today=date(2031, 8, 18))
    assert summary.status == "ok" and summary.matched == 1 and summary.staged >= 1

    db_session.expire_all()
    assert (
        db_session.get(FeedTransaction, row_sp_contested.id).state,
        db_session.get(FeedTransaction, row_sp_contested.id).ledger_entry_id,
    ) == ("staged", None)
    assert (
        db_session.get(FeedTransaction, row_sp_other.id).state,
        db_session.get(FeedTransaction, row_sp_other.id).ledger_entry_id,
    ) == ("matched", entry_savepoint_other.id)


def test_repeated_connection_changes_a_to_b_to_c_and_currency_rule(db_session, cipher):
    """A -> B -> C with one resend in B plus one resend and one genuine twin in C: B's resent row does not
    inflate the pool, so exactly one C row is marked resent and the genuine twin reaches matching/review.
    A different currency on the same date and amount is never marked resent."""
    card = make_account(
        db_session,
        name="0000 Multi Gen Card",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    entry_a_first = make_entry(
        db_session,
        card,
        "-88.50",
        kind="expense",
        entry_date=date(2031, 7, 10),
        posted_date=date(2031, 7, 10),
        merchant="0000 Gen Cafe",
    )
    entry_c_twin = make_entry(
        db_session,
        card,
        "-88.50",
        kind="expense",
        entry_date=date(2031, 7, 10),
        posted_date=date(2031, 7, 10),
        merchant="0000 Gen Cafe 2",
    )
    db_session.commit()

    src_a, src_b, src_c = "0000-acct-gen-a", "0000-acct-gen-b", "0000-acct-gen-c"
    conn_a = _make_verified_connection(db_session, cipher, label="0000 Gen A", source_account_id=src_a, mask="0001")
    map_account(db_session, conn_a, src_a, card.id)
    set_account_enabled(db_session, conn_a, src_a, True)
    sync_rows(
        db_session,
        cipher,
        conn_a,
        page(
            [
                tx("0000-a-cafe", 88.5, "2031-07-10", account=src_a, merchant="0000 Gen Cafe"),
                tx("0000-a-unrec", 42.0, "2031-07-10", account=src_a, merchant="0000 Gen Shop"),
            ],
            cursor="0000-ga-1",
        ),
        today=date(2031, 7, 25),
    )
    assert by_provider_id(db_session, conn_a.id)["0000-a-cafe"].state == "review"
    # Link A's first cafe row so only entry_c_twin remains unclaimed.
    card_feed_actions.link(db_session, by_provider_id(db_session, conn_a.id)["0000-a-cafe"].id, entry_a_first.id)
    set_account_enabled(db_session, conn_a, src_a, False)

    # Connection B receives the resends from A (both marked resent_from_previous).
    conn_b = _make_verified_connection(db_session, cipher, label="0000 Gen B", source_account_id=src_b, mask="0002")
    map_account(db_session, conn_b, src_b, card.id, handover_date=date(2031, 7, 5))
    set_account_enabled(db_session, conn_b, src_b, True)
    sync_rows(
        db_session,
        cipher,
        conn_b,
        page(
            [
                tx("0000-b-cafe-resent", 88.5, "2031-07-10", account=src_b, merchant="0000 Gen Cafe"),
                tx("0000-b-unrec-resent", 42.0, "2031-07-10", account=src_b, merchant="0000 Gen Shop"),
            ],
            cursor="0000-gb-1",
        ),
        today=date(2031, 7, 25),
    )
    b_rows = by_provider_id(db_session, conn_b.id)
    assert b_rows["0000-b-cafe-resent"].state == "resent_from_previous"
    assert b_rows["0000-b-unrec-resent"].state == "resent_from_previous"
    set_account_enabled(db_session, conn_b, src_b, False)

    # Connection C receives resends PLUS genuine twins on the same date & amount, plus a different-currency charge.
    conn_c = _make_verified_connection(db_session, cipher, label="0000 Gen C", source_account_id=src_c, mask="0003")
    map_account(db_session, conn_c, src_c, card.id, handover_date=date(2031, 7, 5))
    set_account_enabled(db_session, conn_c, src_c, True)
    res_c = sync_rows(
        db_session,
        cipher,
        conn_c,
        page(
            [
                tx("0000-c-cafe-1", 88.5, "2031-07-10", account=src_c, merchant="0000 Gen Cafe"),
                tx("0000-c-cafe-2", 88.5, "2031-07-10", account=src_c, merchant="0000 Gen Cafe 2"),
                tx("0000-c-unrec-1", 42.0, "2031-07-10", account=src_c, merchant="0000 Gen Shop"),
                tx("0000-c-unrec-2", 42.0, "2031-07-10", account=src_c, merchant="0000 Gen Shop 2"),
                tx("0000-c-diff-ccy", 88.5, "2031-07-10", account=src_c, currency="EUR", merchant="0000 Euro Shop"),
            ],
            cursor="0000-gc-1",
        ),
        today=date(2031, 7, 25),
    )
    assert res_c.match is not None
    assert (res_c.match.resent_from_previous, res_c.match.matched, res_c.match.review) == (2, 1, 2)

    c_rows = by_provider_id(db_session, conn_c.id)
    assert c_rows["0000-c-cafe-1"].state == "resent_from_previous"
    assert (c_rows["0000-c-cafe-2"].state, c_rows["0000-c-cafe-2"].ledger_entry_id) == ("matched", entry_c_twin.id)
    assert c_rows["0000-c-unrec-1"].state == "resent_from_previous"
    assert (c_rows["0000-c-unrec-2"].state, c_rows["0000-c-unrec-2"].review_reason) == ("review", REASON_UNRECORDED)
    assert (c_rows["0000-c-diff-ccy"].state, c_rows["0000-c-diff-ccy"].review_reason) == ("review", REASON_UNRECORDED)


def test_previous_provider_pending_rows_excluded_from_overlap_pool_and_upper_bound(db_session, cipher):
    """Provider-pending rows on an old connection (both ordinary pending rows and linked rows that reverted to
    pending with posted_date still set) are excluded from the overlap pool and from last_old_row_date."""
    card = make_account(
        db_session,
        name="0000 Pending Overlap Card",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    entry_linked = make_entry(
        db_session,
        card,
        "-120.00",
        kind="expense",
        entry_date=date(2031, 7, 18),
        posted_date=date(2031, 7, 18),
        merchant="0000 Revert Shop",
    )
    db_session.commit()

    conn1 = _make_verified_connection(db_session, cipher, label="0000 Pend Old", source_account_id=OLD_SRC)
    map_account(db_session, conn1, OLD_SRC, card.id)
    set_account_enabled(db_session, conn1, OLD_SRC, True)
    sync_rows(
        db_session,
        cipher,
        conn1,
        page(
            [
                tx("0000-po-posted", 60.0, "2031-07-10", account=OLD_SRC, merchant="0000 Posted Shop"),
                tx("0000-po-pend", 35.0, "2031-07-15", account=OLD_SRC, pending=True, merchant="0000 Pend Shop"),
                tx("0000-po-revert", 120.0, "2031-07-18", account=OLD_SRC, merchant="0000 Revert Shop"),
            ],
            cursor="0000-po-1",
        ),
        today=date(2031, 7, 25),
    )
    assert by_provider_id(db_session, conn1.id)["0000-po-revert"].ledger_entry_id == entry_linked.id

    # Provider turns the linked row back to pending: sync keeps pending=False and posted_date set, but sets
    # provider_pending=True (sync.py:243-264).
    sync_rows(
        db_session,
        cipher,
        conn1,
        page(
            modified=[
                tx("0000-po-revert", 120.0, "2031-07-18", account=OLD_SRC, pending=True, merchant="0000 Revert Shop"),
            ],
            cursor="0000-po-2",
        ),
        today=date(2031, 7, 25),
    )
    reverted = by_provider_id(db_session, conn1.id)["0000-po-revert"]
    assert reverted.pending is False and reverted.provider_pending is True
    assert reverted.posted_date == date(2031, 7, 18) and reverted.ledger_entry_id is None
    set_account_enabled(db_session, conn1, OLD_SRC, False)

    conn2 = _make_verified_connection(
        db_session, cipher, label="0000 Pend New", source_account_id=NEW_SRC, mask="0002"
    )
    map_account(db_session, conn2, NEW_SRC, card.id, handover_date=date(2031, 7, 8))
    set_account_enabled(db_session, conn2, NEW_SRC, True)
    res = sync_rows(
        db_session,
        cipher,
        conn2,
        page(
            [
                tx("0000-pn-resent", 60.0, "2031-07-10", account=NEW_SRC, merchant="0000 Posted Shop"),
                tx("0000-pn-from-pend", 35.0, "2031-07-15", account=NEW_SRC, merchant="0000 Pend Shop"),
                tx("0000-pn-from-revert", 120.0, "2031-07-18", account=NEW_SRC, merchant="0000 Revert Shop"),
            ],
            cursor="0000-pn-1",
        ),
        today=date(2031, 7, 30),
    )
    assert res.match is not None
    assert (res.match.resent_from_previous, res.match.matched, res.match.review) == (1, 1, 1)

    new_rows = by_provider_id(db_session, conn2.id)
    assert new_rows["0000-pn-resent"].state == "resent_from_previous"
    assert (new_rows["0000-pn-from-pend"].state, new_rows["0000-pn-from-pend"].review_reason) == (
        "review",
        REASON_UNRECORDED,
    )
    assert (new_rows["0000-pn-from-revert"].state, new_rows["0000-pn-from-revert"].ledger_entry_id) == (
        "matched",
        entry_linked.id,
    )


def test_resent_row_reevaluated_on_correction_removal_and_idempotent_resync(db_session, cipher, client):
    """Provider corrections to a resent_from_previous row re-evaluate cutoff and resent eligibility;
    removal keeps removed_at and stops counting it as resent; an unchanged re-sync is idempotent."""
    card = make_account(
        db_session,
        name="0000 Correct Resent Card",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    entry_corrected = make_entry(
        db_session,
        card,
        "-135.00",
        kind="expense",
        entry_date=date(2031, 8, 14),
        posted_date=date(2031, 8, 14),
        merchant="0000 Corrected Match",
    )
    db_session.commit()

    conn1 = _make_verified_connection(db_session, cipher, label="0000 Corr Old", source_account_id=OLD_SRC)
    map_account(db_session, conn1, OLD_SRC, card.id)
    set_account_enabled(db_session, conn1, OLD_SRC, True)
    sync_rows(
        db_session,
        cipher,
        conn1,
        page(
            [
                tx("0000-co-1", 120.0, "2031-08-14", account=OLD_SRC),
                tx("0000-co-2", 88.5, "2031-08-14", account=OLD_SRC),
                tx("0000-co-3", 55.0, "2031-08-14", account=OLD_SRC),
                tx("0000-co-4", 44.0, "2031-08-14", account=OLD_SRC),
                tx("0000-co-5", 33.0, "2031-08-14", account=OLD_SRC),
            ],
            cursor="0000-co-c1",
        ),
        today=date(2031, 8, 25),
    )
    set_account_enabled(db_session, conn1, OLD_SRC, False)

    conn2 = _make_verified_connection(
        db_session, cipher, label="0000 Corr New", source_account_id=NEW_SRC, mask="0002"
    )
    map_account(db_session, conn2, NEW_SRC, card.id, handover_date=date(2031, 8, 12))
    set_account_enabled(db_session, conn2, NEW_SRC, True)
    sync_rows(
        db_session,
        cipher,
        conn2,
        page(
            [
                tx("0000-cn-break-rev", 120.0, "2031-08-14", account=NEW_SRC, merchant="0000 Break Rev"),
                tx("0000-cn-break-match", 88.5, "2031-08-14", account=NEW_SRC, merchant="0000 Corrected Match"),
                tx("0000-cn-pre-handover", 55.0, "2031-08-14", account=NEW_SRC, merchant="0000 Pre Move"),
                tx("0000-cn-remove", 44.0, "2031-08-14", account=NEW_SRC, merchant="0000 Remove Me"),
                tx("0000-cn-same", 33.0, "2031-08-14", account=NEW_SRC, merchant="0000 Stay Same"),
            ],
            cursor="0000-cn-c1",
        ),
        today=date(2031, 8, 25),
    )
    resp_before = client.get("/card-feed/review", params={"connection_id": conn2.id, "include_all": "true"})
    assert resp_before.status_code == 200 and resp_before.json()["counts"]["resent_from_previous"] == 5

    snap_before = snapshot_ledger_tables(db_session)

    # Sync 2: corrections (break match -> review; break match -> matched; move before handover -> out_of_scope;
    # unchanged keys -> idempotent resent) plus one removal.
    res2 = sync_rows(
        db_session,
        cipher,
        conn2,
        page(
            modified=[
                tx("0000-cn-break-rev", 125.0, "2031-08-14", account=NEW_SRC, merchant="0000 Break Rev"),
                tx("0000-cn-break-match", 135.0, "2031-08-14", account=NEW_SRC, merchant="0000 Corrected Match"),
                tx("0000-cn-pre-handover", 55.0, "2031-08-10", account=NEW_SRC, merchant="0000 Pre Move"),
                tx("0000-cn-same", 33.0, "2031-08-14", account=NEW_SRC, merchant="0000 Stay Same Renamed"),
            ],
            removed=[{"transaction_id": "0000-cn-remove", "account_id": NEW_SRC}],
            cursor="0000-cn-c2",
        ),
        today=date(2031, 8, 25),
    )
    assert res2.result == "ok" and res2.match is not None
    assert (res2.match.matched, res2.match.review, res2.match.resent_from_previous) == (1, 1, 0)

    rows = by_provider_id(db_session, conn2.id)
    assert (rows["0000-cn-break-rev"].state, rows["0000-cn-break-rev"].review_reason) == ("review", REASON_UNRECORDED)
    assert (rows["0000-cn-break-match"].state, rows["0000-cn-break-match"].ledger_entry_id) == (
        "matched",
        entry_corrected.id,
    )
    assert (rows["0000-cn-pre-handover"].state, rows["0000-cn-pre-handover"].reason) == (
        "out_of_scope",
        HANDOVER_OUT_OF_SCOPE_REASON,
    )
    assert rows["0000-cn-remove"].removed_at is not None and rows["0000-cn-remove"].ledger_entry_id is None
    assert (rows["0000-cn-same"].state, rows["0000-cn-same"].reason) == (
        "resent_from_previous",
        RESENT_FROM_PREVIOUS_REASON,
    )

    resp_after = client.get("/card-feed/review", params={"connection_id": conn2.id, "include_all": "true"})
    assert resp_after.status_code == 200
    body_after = resp_after.json()
    assert body_after["total"] == 1
    assert [item["id"] for item in body_after["items"]] == [rows["0000-cn-break-rev"].id]
    # Removed resent row is NOT counted; only 0000-cn-same remains counted as resent_from_previous.
    assert body_after["counts"]["resent_from_previous"] == 1
    assert body_after["counts"]["out_of_scope"] == 1
    assert body_after["counts"]["matched"] == 1
    assert body_after["counts"]["review"] == 1
    assert snapshot_ledger_tables(db_session) == snap_before

    # Currency change also breaks resent eligibility and makes the row visible.
    sync_rows(
        db_session,
        cipher,
        conn2,
        page(
            modified=[tx("0000-cn-same", 33.0, "2031-08-14", account=NEW_SRC, currency="EUR")],
            cursor="0000-cn-c3",
        ),
        today=date(2031, 8, 25),
    )
    rows_c3 = by_provider_id(db_session, conn2.id)
    assert (rows_c3["0000-cn-same"].state, rows_c3["0000-cn-same"].review_reason) == ("review", REASON_UNRECORDED)
    resp_c3 = client.get("/card-feed/review", params={"connection_id": conn2.id, "include_all": "true"})
    assert resp_c3.json()["counts"]["resent_from_previous"] == 0
    assert snapshot_ledger_tables(db_session) == snap_before


def test_manual_link_refuses_provider_pending_and_pre_cutoff_known_date(db_session, cipher, client):
    """Manual link returns HTTP 409 for provider-pending review rows and for rows whose known date
    (provider_date, else authorized_date) is before handover_date or statement_live_from, even when posted_date
    is empty."""
    card = make_account(
        db_session,
        name="0000 Link Guard Card",
        currency="USD",
        is_credit=True,
        statement_live_from=date(2031, 3, 1),
    )
    entry = make_entry(
        db_session,
        card,
        "-120.00",
        kind="expense",
        entry_date=date(2031, 3, 16),
        posted_date=date(2031, 3, 16),
        merchant="0000 Guard Shop",
    )
    db_session.commit()

    conn1 = _make_verified_connection(db_session, cipher, label="0000 Guard Old", source_account_id=OLD_SRC)
    map_account(db_session, conn1, OLD_SRC, card.id)

    conn2 = _make_verified_connection(
        db_session, cipher, label="0000 Guard New", source_account_id=NEW_SRC, mask="0002"
    )
    map_account(db_session, conn2, NEW_SRC, card.id, handover_date=date(2031, 3, 13))
    set_account_enabled(db_session, conn2, NEW_SRC, True)

    sync_rows(
        db_session,
        cipher,
        conn2,
        page(
            [
                tx("0000-lg-pend", 88.5, "2031-03-16", account=NEW_SRC, merchant="0000 Back To Pend"),
                tx("0000-lg-pre-ho", 88.5, "2031-03-16", account=NEW_SRC, merchant="0000 Pre Handover"),
                tx("0000-lg-pre-live", 88.5, "2031-03-16", account=NEW_SRC, merchant="0000 Pre Live"),
                tx("0000-lg-pre-auth", 88.5, "2031-03-16", account=NEW_SRC, merchant="0000 Pre Auth"),
            ],
            cursor="0000-lg-1",
        ),
        today=date(2031, 3, 28),
    )

    rows = by_provider_id(db_session, conn2.id)
    # 1. Decided (ignored) row turns pending again -> enters review with provider_pending=True, posted_date=None.
    card_feed_actions.ignore(db_session, rows["0000-lg-pend"].id, "0000 test ignore", actor="api")
    sync_rows(
        db_session,
        cipher,
        conn2,
        page(
            modified=[tx("0000-lg-pend", 88.5, "2031-03-16", account=NEW_SRC, pending=True, merchant="0000 Back To Pend")],
            cursor="0000-lg-2",
        ),
        today=date(2031, 3, 28),
    )
    rows = by_provider_id(db_session, conn2.id)
    pend_row = rows["0000-lg-pend"]
    assert pend_row.state == "review" and pend_row.provider_pending is True and pend_row.posted_date is None

    resp_pend = client.post(f"/card-feed/review/{pend_row.id}/link", json={"entry_id": entry.id})
    assert resp_pend.status_code == 409
    assert "pending" in resp_pend.json()["message"].lower()

    # 2. Review rows with posted_date empty whose known date (provider_date, else authorized_date) is before
    # handover_date or statement_live_from.
    pre_ho = db_session.get(FeedTransaction, rows["0000-lg-pre-ho"].id)
    pre_ho.posted_date = None
    pre_ho.provider_date = date(2031, 3, 10)  # before handover_date=2031-03-13
    pre_ho.provider_pending = False

    pre_live = db_session.get(FeedTransaction, rows["0000-lg-pre-live"].id)
    pre_live.posted_date = None
    pre_live.provider_date = date(2031, 2, 20)  # before statement_live_from=2031-03-01
    pre_live.provider_pending = False

    pre_auth = db_session.get(FeedTransaction, rows["0000-lg-pre-auth"].id)
    pre_auth.posted_date = None
    pre_auth.provider_date = None
    pre_auth.authorized_date = date(2031, 3, 10)  # fallback known date before handover_date=2031-03-13
    pre_auth.provider_pending = False
    db_session.commit()

    resp_ho = client.post(f"/card-feed/review/{pre_ho.id}/link", json={"entry_id": entry.id})
    assert resp_ho.status_code == 409 and "handover_date" in resp_ho.json()["message"].lower()

    resp_live = client.post(f"/card-feed/review/{pre_live.id}/link", json={"entry_id": entry.id})
    assert resp_live.status_code == 409 and "statement_live_from" in resp_live.json()["message"].lower()

    resp_auth = client.post(f"/card-feed/review/{pre_auth.id}/link", json={"entry_id": entry.id})
    assert resp_auth.status_code == 409 and "handover_date" in resp_auth.json()["message"].lower()

    db_session.expire_all()
    for row_id in (pend_row.id, pre_ho.id, pre_live.id, pre_auth.id):
        stored = db_session.get(FeedTransaction, row_id)
        assert stored.state == "review" and stored.ledger_entry_id is None


def test_remap_provider_account_refused_while_holding_active_claims(db_session, cipher, run_cli):
    """map_account refuses to move a provider account to a different ledger account while any of its rows holds
    an active claim (matched or created), and succeeds once those rows are reopened or ignored."""
    card_x = make_account(
        db_session,
        name="0000 Active Claim Card X",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    card_y = make_account(
        db_session,
        name="0000 Empty Card Y",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    entry = make_entry(
        db_session,
        card_x,
        "-120.00",
        kind="expense",
        entry_date=date(2031, 9, 10),
        posted_date=date(2031, 9, 10),
        merchant="0000 Claim Lock Shop",
    )
    db_session.commit()

    conn = _make_verified_connection(db_session, cipher, label="0000 Claim Lock Conn", source_account_id=OLD_SRC)
    map_account(db_session, conn, OLD_SRC, card_x.id)
    set_account_enabled(db_session, conn, OLD_SRC, True)
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [tx("0000-cl-row-1", 120.0, "2031-09-10", account=OLD_SRC, merchant="0000 Claim Lock Shop")],
            cursor="0000-cl-1",
        ),
        today=date(2031, 9, 12),
    )
    matched_row = by_provider_id(db_session, conn.id)["0000-cl-row-1"]
    assert (matched_row.state, matched_row.ledger_entry_id) == ("matched", entry.id)

    set_account_enabled(db_session, conn, OLD_SRC, False)

    # Active matched claim refuses moving OLD_SRC to card_y via service and CLI.
    with pytest.raises(AccountConfigError, match="reopen or ignore"):
        map_account(db_session, conn, OLD_SRC, card_y.id)

    code_cli, out_cli = run_cli("accounts", "--connection", str(conn.id), "--map", f"{OLD_SRC}={card_y.id}")
    assert code_cli == 2 and "reopen or ignore" in out_cli

    acc = db_session.query(FeedConnectionAccount).filter_by(connection_id=conn.id, source_account_id=OLD_SRC).one()
    assert acc.ledger_account_id == card_x.id

    # Active created claim is also refused.
    row_orm = db_session.get(FeedTransaction, matched_row.id)
    row_orm.state = "created"
    db_session.commit()
    with pytest.raises(AccountConfigError, match="reopen or ignore"):
        map_account(db_session, conn, OLD_SRC, card_y.id)

    # Reopening the active claim releases the block so re-mapping to card_y succeeds.
    row_orm = db_session.get(FeedTransaction, matched_row.id)
    row_orm.state = "matched"
    db_session.commit()
    card_feed_actions.reopen(db_session, matched_row.id, actor="api", today=date(2031, 9, 12))

    moved = map_account(db_session, conn, OLD_SRC, card_y.id)
    assert moved.ledger_account_id == card_y.id


def test_claims_survive_changed_mapping_history_for_split_group(db_session, cipher, client):
    """Even if an old provider account's mapping was later moved or cleared in the database, its active claim on
    one member of a split group on card X still blocks auto-matching and manual linking of another member of that
    split group from card X's new connection."""
    card_x = make_account(
        db_session,
        name="0000 History Card X",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    card_y = make_account(
        db_session,
        name="0000 History Card Y",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    group = EntryGroup(kind="split", name="0000 History Split", merchant="0000 History Split")
    db_session.add(group)
    db_session.flush()
    member_a = make_entry(
        db_session,
        card_x,
        "-30.00",
        kind="expense",
        entry_date=date(2031, 9, 10),
        posted_date=date(2031, 9, 10),
        merchant="0000 History Split",
        group_id=group.id,
    )
    member_b = make_entry(
        db_session,
        card_x,
        "-20.00",
        kind="expense",
        entry_date=date(2031, 9, 10),
        posted_date=date(2031, 9, 10),
        merchant="0000 History Split",
        group_id=group.id,
    )
    db_session.commit()

    conn1 = _make_verified_connection(db_session, cipher, label="0000 Hist Old", source_account_id=OLD_SRC)
    map_account(db_session, conn1, OLD_SRC, card_x.id)
    set_account_enabled(db_session, conn1, OLD_SRC, True)
    sync_rows(
        db_session,
        cipher,
        conn1,
        page(
            [tx("0000-mh-old-split", 50.0, "2031-09-10", account=OLD_SRC, merchant="0000 History Split")],
            cursor="0000-mh-1",
        ),
        today=date(2031, 9, 12),
    )
    old_row = by_provider_id(db_session, conn1.id)["0000-mh-old-split"]
    assert (old_row.state, old_row.ledger_entry_id) == ("matched", member_a.id)
    set_account_enabled(db_session, conn1, OLD_SRC, False)

    # Set up changed mapping history directly (map_account now refuses moving an account with active claims).
    acc1 = (
        db_session.query(FeedConnectionAccount)
        .filter_by(connection_id=conn1.id, source_account_id=OLD_SRC)
        .one()
    )
    acc1.ledger_account_id = card_y.id
    db_session.commit()

    conn2 = _make_verified_connection(
        db_session, cipher, label="0000 Hist New", source_account_id=NEW_SRC, mask="0002"
    )
    map_account(db_session, conn2, NEW_SRC, card_x.id)
    set_account_enabled(db_session, conn2, NEW_SRC, True)

    snap_before = snapshot_ledger_tables(db_session)
    res = sync_rows(
        db_session,
        cipher,
        conn2,
        page(
            [
                tx("0000-mh-new-whole", 50.0, "2031-09-10", account=NEW_SRC, merchant="0000 History Split"),
                tx("0000-mh-new-member-b", 20.0, "2031-09-12", account=NEW_SRC, merchant="0000 Other Shop"),
            ],
            cursor="0000-mh-2",
        ),
        today=date(2031, 9, 20),
    )
    assert res.result == "ok" and res.match is not None and res.match.matched == 0

    new_rows = by_provider_id(db_session, conn2.id)
    row_whole = new_rows["0000-mh-new-whole"]
    row_member_b = new_rows["0000-mh-new-member-b"]
    assert (row_whole.state, row_whole.ledger_entry_id) == ("review", None)
    assert (row_member_b.state, row_member_b.ledger_entry_id) == ("review", None)

    # Manual link to the other member of the same split group is blocked with 409.
    resp_b = client.post(f"/card-feed/review/{row_member_b.id}/link", json={"entry_id": member_b.id})
    assert resp_b.status_code == 409
    assert resp_b.json()["message"] == "entry already claimed by another feed row"

    resp_a = client.post(f"/card-feed/review/{row_whole.id}/link", json={"entry_id": member_a.id})
    assert resp_a.status_code == 409
    assert resp_a.json()["message"] == "entry already claimed by another feed row"

    # Even if the old mapping is cleared completely (ledger_account_id = None), the claim still blocks member_b.
    acc1 = (
        db_session.query(FeedConnectionAccount)
        .filter_by(connection_id=conn1.id, source_account_id=OLD_SRC)
        .one()
    )
    acc1.ledger_account_id = None
    db_session.commit()

    resp_b_unmapped = client.post(f"/card-feed/review/{row_member_b.id}/link", json={"entry_id": member_b.id})
    assert resp_b_unmapped.status_code == 409
    assert resp_b_unmapped.json()["message"] == "entry already claimed by another feed row"
    assert snapshot_ledger_tables(db_session) == snap_before


def test_default_handover_date_uses_direct_predecessor_across_three_generations(db_session, cipher, run_cli):
    """Across A -> B -> C, if A keeps syncing other cards after B's last sync, C's default handover date comes
    from its direct predecessor B (highest feed_connection_account.id), so real charges after B are kept in scope."""
    card = make_account(
        db_session,
        name="0000 Three Gen Card",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    entry_july_11 = make_entry(
        db_session,
        card,
        "-88.50",
        kind="expense",
        entry_date=date(2031, 7, 11),
        posted_date=date(2031, 7, 11),
        merchant="0000 July Eleven Cafe",
    )
    db_session.commit()

    src_a, src_b, src_c = "0000-acct-3g-a", "0000-acct-3g-b", "0000-acct-3g-c"
    conn_a = _make_verified_connection(db_session, cipher, label="0000 3G A", source_account_id=src_a, mask="0001")
    map_account(db_session, conn_a, src_a, card.id)
    conn_a = db_session.get(FeedConnection, conn_a.id)
    conn_a.last_sync_at = datetime(2031, 7, 5, 4, 0, tzinfo=timezone.utc)
    db_session.commit()

    conn_b = _make_verified_connection(db_session, cipher, label="0000 3G B", source_account_id=src_b, mask="0002")
    map_account(db_session, conn_b, src_b, card.id)
    conn_b = db_session.get(FeedConnection, conn_b.id)
    # B last synced on 2031-07-10 (Taipei date) -> direct predecessor default for C is 2031-07-03.
    conn_b.last_sync_at = datetime(2031, 7, 10, 4, 0, tzinfo=timezone.utc)
    # A kept syncing other cards until 2031-07-30 (Taipei date); max across all earlier connections would wrongly
    # yield 2031-07-23 and drop the 2031-07-11 charge.
    conn_a = db_session.get(FeedConnection, conn_a.id)
    conn_a.last_sync_at = datetime(2031, 7, 30, 4, 0, tzinfo=timezone.utc)
    db_session.commit()

    conn_c = _make_verified_connection(db_session, cipher, label="0000 3G C", source_account_id=src_c, mask="0003")
    code_c, out_c = run_cli(
        "accounts",
        "--connection",
        str(conn_c.id),
        "--map",
        f"{src_c}={card.id}",
        "--enable",
        src_c,
    )
    assert code_c == 0
    assert "using default handover_date=2031-07-03" in out_c
    acc_c = db_session.query(FeedConnectionAccount).filter_by(connection_id=conn_c.id, source_account_id=src_c).one()
    assert acc_c.handover_date == date(2031, 7, 3)

    res = sync_rows(
        db_session,
        cipher,
        conn_c,
        page(
            [
                tx("0000-3g-pre", 25.0, "2031-07-02", account=src_c, merchant="0000 Pre Handover"),
                tx("0000-3g-real", 88.5, "2031-07-11", account=src_c, merchant="0000 July Eleven Cafe"),
            ],
            cursor="0000-3g-c1",
        ),
        today=date(2031, 7, 25),
    )
    assert res.result == "ok" and res.match is not None and res.match.matched == 1

    c_rows = by_provider_id(db_session, conn_c.id)
    assert (c_rows["0000-3g-pre"].state, c_rows["0000-3g-pre"].reason) == (
        "out_of_scope",
        HANDOVER_OUT_OF_SCOPE_REASON,
    )
    assert (c_rows["0000-3g-real"].state, c_rows["0000-3g-real"].ledger_entry_id) == ("matched", entry_july_11.id)


def test_default_handover_refuses_unsynced_or_ambiguous_predecessor_and_explicit_date_wins(
    db_session, cipher, run_cli
):
    """If the direct predecessor never synced successfully (even if an older generation did) or cannot be
    determined unambiguously, mapping without --handover-date is refused; an explicit --handover-date wins."""
    card = make_account(
        db_session,
        name="0000 Unsynced Pred Card",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    db_session.commit()

    src_a, src_b, src_c = "0000-acct-up-a", "0000-acct-up-b", "0000-acct-up-c"
    conn_a = _make_verified_connection(db_session, cipher, label="0000 UP A", source_account_id=src_a, mask="0001")
    map_account(db_session, conn_a, src_a, card.id)
    conn_a = db_session.get(FeedConnection, conn_a.id)
    conn_a.last_sync_at = datetime(2031, 7, 5, 4, 0, tzinfo=timezone.utc)
    db_session.commit()

    # B is the direct predecessor (higher FeedConnectionAccount.id) and has never synced successfully.
    conn_b = _make_verified_connection(db_session, cipher, label="0000 UP B", source_account_id=src_b, mask="0002")
    map_account(db_session, conn_b, src_b, card.id, handover_date=date(2031, 7, 1))

    conn_c = _make_verified_connection(db_session, cipher, label="0000 UP C", source_account_id=src_c, mask="0003")
    with pytest.raises(AccountConfigError, match="already mapped.*no successful sync"):
        map_account(db_session, conn_c, src_c, card.id)

    code_refused, out_refused = run_cli("accounts", "--connection", str(conn_c.id), "--map", f"{src_c}={card.id}")
    assert code_refused == 2 and "already mapped" in out_refused and "--handover-date" in out_refused

    # Explicit --handover-date still wins.
    code_exp, out_exp = run_cli(
        "accounts",
        "--connection",
        str(conn_c.id),
        "--map",
        f"{src_c}={card.id}",
        "--handover-date",
        "2031-07-02",
    )
    assert code_exp == 0
    assert "using default handover_date" not in out_exp
    acc_c = db_session.query(FeedConnectionAccount).filter_by(connection_id=conn_c.id, source_account_id=src_c).one()
    assert acc_c.handover_date == date(2031, 7, 2)

    # Ambiguous predecessor: an earlier-created provider account was mapped second (has handover_date) while a
    # later-created provider account was mapped first (handover_date is None).
    card_amb = make_account(
        db_session,
        name="0000 Ambiguous Pred Card",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )
    db_session.commit()

    src_1, src_2, src_3 = "0000-acct-amb-1", "0000-acct-amb-2", "0000-acct-amb-3"
    conn_1 = _make_verified_connection(db_session, cipher, label="0000 Amb 1", source_account_id=src_1, mask="0001")
    conn_2 = _make_verified_connection(db_session, cipher, label="0000 Amb 2", source_account_id=src_2, mask="0002")
    conn_3 = _make_verified_connection(db_session, cipher, label="0000 Amb 3", source_account_id=src_3, mask="0003")

    # Map conn_2 (higher FeedConnectionAccount.id) first, then conn_1 (lower id) second.
    map_account(db_session, conn_2, src_2, card_amb.id)
    conn_2 = db_session.get(FeedConnection, conn_2.id)
    conn_2.last_sync_at = datetime(2031, 7, 5, 4, 0, tzinfo=timezone.utc)
    db_session.commit()

    map_account(db_session, conn_1, src_1, card_amb.id)
    conn_1 = db_session.get(FeedConnection, conn_1.id)
    conn_1.last_sync_at = datetime(2031, 7, 10, 4, 0, tzinfo=timezone.utc)
    db_session.commit()

    with pytest.raises(AccountConfigError, match="already mapped.*direct predecessor"):
        map_account(db_session, conn_3, src_3, card_amb.id)

    mapped_exp = map_account(db_session, conn_3, src_3, card_amb.id, handover_date=date(2031, 7, 3))
    assert mapped_exp.handover_date == date(2031, 7, 3)


def test_cross_account_split_group_claim_blocks_card_member_and_children(pg_engine, db_session, cipher, client):
    """A split group whose stored ``ledger_entry_id`` is a member on another account (e.g. a wallet) still counts
    as claimed on the card when another member (or a member's child) is on the card account: ``claimed_ledger_entry_ids``
    reports the card member in a fixed number of queries, a second row cannot auto-match (nor hint) it, and manual
    ``link`` returns 409."""
    wallet = make_account(db_session, name="0000 Cross Wallet", currency="USD", is_credit=False)
    card = make_account(
        db_session,
        name="0000 Cross Split Card",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )

    # Split group 1: member A on wallet, member B on card.
    group = EntryGroup(kind="split", name="0000 Cross Split Shop", merchant="0000 Cross Split Shop")
    db_session.add(group)
    db_session.flush()
    member_a = make_entry(
        db_session,
        wallet,
        "-30.00",
        kind="expense",
        entry_date=date(2031, 10, 10),
        posted_date=date(2031, 10, 10),
        merchant="0000 Cross Split Shop",
        group_id=group.id,
    )
    member_b = make_entry(
        db_session,
        card,
        "-20.00",
        kind="expense",
        entry_date=date(2031, 10, 10),
        posted_date=date(2031, 10, 10),
        merchant="0000 Cross Split Shop",
        group_id=group.id,
    )

    # Split group 2: both top-level members on wallet, with a fee child on the card.
    child_group = EntryGroup(kind="split", name="0000 Cross Child Shop", merchant="0000 Cross Child Shop")
    db_session.add(child_group)
    db_session.flush()
    cg_member_a = make_entry(
        db_session,
        wallet,
        "-40.00",
        kind="expense",
        entry_date=date(2031, 10, 10),
        posted_date=date(2031, 10, 10),
        merchant="0000 Cross Child Shop",
        group_id=child_group.id,
    )
    cg_member_b = make_entry(
        db_session,
        wallet,
        "-10.00",
        kind="expense",
        entry_date=date(2031, 10, 10),
        posted_date=date(2031, 10, 10),
        merchant="0000 Cross Child Shop",
        group_id=child_group.id,
    )
    cg_card_child = make_entry(
        db_session,
        card,
        "-1.50",
        kind="fee",
        entry_date=date(2031, 10, 10),
        posted_date=date(2031, 10, 10),
        parent_entry_id=cg_member_b.id,
    )

    # Unrelated split group entirely on wallet: must NOT appear in card's claimed set.
    wallet_only_group = EntryGroup(kind="split", name="0000 Wallet Only Shop", merchant="0000 Wallet Only Shop")
    db_session.add(wallet_only_group)
    db_session.flush()
    wo_member_a = make_entry(
        db_session,
        wallet,
        "-25.00",
        kind="expense",
        entry_date=date(2031, 10, 10),
        posted_date=date(2031, 10, 10),
        group_id=wallet_only_group.id,
    )
    wo_member_b = make_entry(
        db_session,
        wallet,
        "-15.00",
        kind="expense",
        entry_date=date(2031, 10, 10),
        posted_date=date(2031, 10, 10),
        group_id=wallet_only_group.id,
    )
    db_session.commit()

    conn = _make_verified_connection(db_session, cipher, label="0000 Cross Conn", source_account_id=OLD_SRC)
    map_account(db_session, conn, OLD_SRC, card.id)
    set_account_enabled(db_session, conn, OLD_SRC, True)

    run = FeedSyncRun(connection_id=conn.id, result="ok")
    db_session.add(run)
    db_session.flush()
    # Feed row on the card claiming split group 1 via ledger_entry_id = member_a.id (on wallet).
    claim_row = FeedTransaction(
        connection_id=conn.id,
        provider_transaction_id="0000-cross-claim-1",
        provider_account_id=OLD_SRC,
        pending=False,
        provider_pending=False,
        provider_date=date(2031, 10, 10),
        posted_date=date(2031, 10, 10),
        amount=Decimal("-50.00"),
        currency="USD",
        merchant="0000 Cross Split Shop",
        first_seen_run_id=run.id,
        last_seen_run_id=run.id,
        state="matched",
        kind="purchase",
        ledger_entry_id=member_a.id,
    )
    child_claim_row = FeedTransaction(
        connection_id=conn.id,
        provider_transaction_id="0000-cross-claim-child",
        provider_account_id=OLD_SRC,
        pending=False,
        provider_pending=False,
        provider_date=date(2031, 10, 10),
        posted_date=date(2031, 10, 10),
        amount=Decimal("-51.50"),
        currency="USD",
        merchant="0000 Cross Child Shop",
        first_seen_run_id=run.id,
        last_seen_run_id=run.id,
        state="created",
        kind="purchase",
        ledger_entry_id=cg_member_a.id,
    )
    wallet_only_claim = FeedTransaction(
        connection_id=conn.id,
        provider_transaction_id="0000-cross-claim-wallet-only",
        provider_account_id=OLD_SRC,
        pending=False,
        provider_pending=False,
        provider_date=date(2031, 10, 10),
        posted_date=date(2031, 10, 10),
        amount=Decimal("-40.00"),
        currency="USD",
        merchant="0000 Wallet Only Shop",
        first_seen_run_id=run.id,
        last_seen_run_id=run.id,
        state="matched",
        kind="purchase",
        ledger_entry_id=wo_member_a.id,
    )
    db_session.add_all([claim_row, child_claim_row, wallet_only_claim])
    db_session.commit()

    card_id = card.id
    select_queries: list[str] = []

    def _count_select(_conn, _cursor, statement, _parameters, _context, _executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            select_queries.append(statement)

    event.listen(pg_engine, "before_cursor_execute", _count_select)
    try:
        claimed = card_feed_matcher.claimed_ledger_entry_ids(db_session, card_id)
    finally:
        event.remove(pg_engine, "before_cursor_execute", _count_select)

    assert len(select_queries) <= 4
    assert {member_a.id, member_b.id} <= claimed
    assert {cg_member_a.id, cg_member_b.id, cg_card_child.id} <= claimed
    assert wo_member_a.id not in claimed and wo_member_b.id not in claimed

    claimed_without = card_feed_matcher.claimed_ledger_entry_ids(
        db_session, card.id, exclude_row_ids=(claim_row.id,)
    )
    assert member_a.id not in claimed_without and member_b.id not in claimed_without
    assert cg_card_child.id in claimed_without

    snap_before = snapshot_ledger_tables(db_session)

    # A second feed row on the card matching B's amount (or the group total) cannot auto-match or hint B.
    res = sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-cross-second-b", 20.0, "2031-10-10", account=OLD_SRC, merchant="0000 Cross Split Shop"),
                tx("0000-cross-second-whole", 50.0, "2031-10-10", account=OLD_SRC, merchant="0000 Cross Split Shop"),
            ],
            cursor="0000-cross-c1",
        ),
        today=date(2031, 10, 20),
    )
    assert res.result == "ok" and res.match is not None and res.match.matched == 0

    rows = by_provider_id(db_session, conn.id)
    row_second_b = rows["0000-cross-second-b"]
    row_second_whole = rows["0000-cross-second-whole"]
    assert (
        row_second_b.state,
        row_second_b.review_reason,
        row_second_b.ledger_entry_id,
        row_second_b.hint_entry_id,
    ) == ("review", REASON_UNRECORDED, None, None)
    assert (
        row_second_whole.state,
        row_second_whole.review_reason,
        row_second_whole.ledger_entry_id,
        row_second_whole.hint_entry_id,
    ) == ("review", REASON_UNRECORDED, None, None)

    # Manual link of the second row to B must return 409.
    resp = client.post(
        f"/card-feed/review/{row_second_b.id}/link",
        json={"entry_id": member_b.id},
    )
    assert resp.status_code == 409
    assert resp.json()["message"] == "entry already claimed by another feed row"
    assert snapshot_ledger_tables(db_session) == snap_before


def test_timestamped_cross_account_split_group_claim_survives_sync_revalidation(db_session, cipher, client):
    """A timestamped (`matched_at` set) whole-group claim stored against a wallet member survives sync
    re-validation when another member of its entry group — or a child of a member — is on the mapped card
    account: `links_dropped == 0`, the original claim stays `matched`, a second row neither matches nor hints
    the card member, and manual `link` to the card member still returns 409."""
    wallet = make_account(db_session, name="0000 Stamp Wallet", currency="USD", is_credit=False)
    card = make_account(
        db_session,
        name="0000 Stamp Split Card",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )

    # Split group 1: member A on wallet, member B on card.
    group = EntryGroup(kind="split", name="0000 Stamp Split Shop", merchant="0000 Stamp Split Shop")
    db_session.add(group)
    db_session.flush()
    member_a = make_entry(
        db_session,
        wallet,
        "-30.00",
        kind="expense",
        entry_date=date(2031, 10, 12),
        posted_date=date(2031, 10, 12),
        merchant="0000 Stamp Split Shop",
        group_id=group.id,
    )
    member_b = make_entry(
        db_session,
        card,
        "-20.00",
        kind="expense",
        entry_date=date(2031, 10, 12),
        posted_date=date(2031, 10, 12),
        merchant="0000 Stamp Split Shop",
        group_id=group.id,
    )

    # Split group 2: both top-level members on wallet, with a fee child on the card.
    child_group = EntryGroup(kind="split", name="0000 Stamp Child Shop", merchant="0000 Stamp Child Shop")
    db_session.add(child_group)
    db_session.flush()
    cg_member_a = make_entry(
        db_session,
        wallet,
        "-40.00",
        kind="expense",
        entry_date=date(2031, 10, 12),
        posted_date=date(2031, 10, 12),
        merchant="0000 Stamp Child Shop",
        group_id=child_group.id,
    )
    cg_member_b = make_entry(
        db_session,
        wallet,
        "-10.00",
        kind="expense",
        entry_date=date(2031, 10, 12),
        posted_date=date(2031, 10, 12),
        merchant="0000 Stamp Child Shop",
        group_id=child_group.id,
    )
    make_entry(
        db_session,
        card,
        "-1.50",
        kind="fee",
        entry_date=date(2031, 10, 12),
        posted_date=date(2031, 10, 12),
        parent_entry_id=cg_member_b.id,
    )
    db_session.commit()

    conn = _make_verified_connection(db_session, cipher, label="0000 Stamp Conn", source_account_id=OLD_SRC)
    map_account(db_session, conn, OLD_SRC, card.id)
    set_account_enabled(db_session, conn, OLD_SRC, True)

    run = FeedSyncRun(connection_id=conn.id, result="ok")
    db_session.add(run)
    db_session.flush()
    matched_ts = datetime(2031, 10, 12, 12, 0, tzinfo=timezone.utc)
    claim_row = FeedTransaction(
        connection_id=conn.id,
        provider_transaction_id="0000-stamp-claim-1",
        provider_account_id=OLD_SRC,
        pending=False,
        provider_pending=False,
        provider_date=date(2031, 10, 12),
        posted_date=date(2031, 10, 12),
        amount=Decimal("-50.00"),
        currency="USD",
        merchant="0000 Stamp Split Shop",
        first_seen_run_id=run.id,
        last_seen_run_id=run.id,
        state="matched",
        kind="purchase",
        ledger_entry_id=member_a.id,
        matched_at=matched_ts,
    )
    child_claim_row = FeedTransaction(
        connection_id=conn.id,
        provider_transaction_id="0000-stamp-claim-child",
        provider_account_id=OLD_SRC,
        pending=False,
        provider_pending=False,
        provider_date=date(2031, 10, 12),
        posted_date=date(2031, 10, 12),
        amount=Decimal("-51.50"),
        currency="USD",
        merchant="0000 Stamp Child Shop",
        first_seen_run_id=run.id,
        last_seen_run_id=run.id,
        state="matched",
        kind="purchase",
        ledger_entry_id=cg_member_a.id,
        matched_at=matched_ts,
    )
    db_session.add_all([claim_row, child_claim_row])
    db_session.commit()

    snap_before = snapshot_ledger_tables(db_session)

    res = sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-stamp-second-b", 20.0, "2031-10-12", account=OLD_SRC, merchant="0000 Stamp Split Shop"),
                tx("0000-stamp-second-whole", 50.0, "2031-10-12", account=OLD_SRC, merchant="0000 Stamp Split Shop"),
            ],
            cursor="0000-stamp-c1",
        ),
        today=date(2031, 10, 22),
    )
    assert res.result == "ok" and res.match is not None
    assert res.match.links_dropped == 0
    assert res.match.matched == 0

    rows = by_provider_id(db_session, conn.id)
    persisted_claim = rows["0000-stamp-claim-1"]
    assert (
        persisted_claim.state,
        persisted_claim.ledger_entry_id,
        persisted_claim.matched_at,
        persisted_claim.review_reason,
        persisted_claim.hint_entry_id,
    ) == ("matched", member_a.id, matched_ts, None, None)

    persisted_child_claim = rows["0000-stamp-claim-child"]
    assert (
        persisted_child_claim.state,
        persisted_child_claim.ledger_entry_id,
        persisted_child_claim.matched_at,
        persisted_child_claim.review_reason,
        persisted_child_claim.hint_entry_id,
    ) == ("matched", cg_member_a.id, matched_ts, None, None)

    row_second_b = rows["0000-stamp-second-b"]
    row_second_whole = rows["0000-stamp-second-whole"]
    assert (
        row_second_b.state,
        row_second_b.review_reason,
        row_second_b.ledger_entry_id,
        row_second_b.hint_entry_id,
    ) == ("review", REASON_UNRECORDED, None, None)
    assert (
        row_second_whole.state,
        row_second_whole.review_reason,
        row_second_whole.ledger_entry_id,
        row_second_whole.hint_entry_id,
    ) == ("review", REASON_UNRECORDED, None, None)

    resp = client.post(
        f"/card-feed/review/{row_second_b.id}/link",
        json={"entry_id": member_b.id},
    )
    assert resp.status_code == 409
    assert resp.json()["message"] == "entry already claimed by another feed row"
    assert snapshot_ledger_tables(db_session) == snap_before


def test_timestamped_unrelated_group_claim_is_dropped_by_sync_revalidation(db_session, cipher):
    """A timestamped (`matched_at` set) matched row whose entire entry group (all members and children) lives
    on unrelated accounts is still dropped by sync re-validation."""
    wallet = make_account(db_session, name="0000 Unrelated Wallet", currency="USD", is_credit=False)
    card = make_account(
        db_session,
        name="0000 Unrelated Card",
        currency="USD",
        is_credit=True,
        statement_live_from=LIVE_FROM_2031,
    )

    wallet_only_group = EntryGroup(kind="split", name="0000 Unrelated Shop", merchant="0000 Unrelated Shop")
    db_session.add(wallet_only_group)
    db_session.flush()
    wo_member_a = make_entry(
        db_session,
        wallet,
        "-25.00",
        kind="expense",
        entry_date=date(2031, 10, 14),
        posted_date=date(2031, 10, 14),
        merchant="0000 Unrelated Shop",
        group_id=wallet_only_group.id,
    )
    wo_member_b = make_entry(
        db_session,
        wallet,
        "-15.00",
        kind="expense",
        entry_date=date(2031, 10, 14),
        posted_date=date(2031, 10, 14),
        merchant="0000 Unrelated Shop",
        group_id=wallet_only_group.id,
    )
    make_entry(
        db_session,
        wallet,
        "-1.00",
        kind="fee",
        entry_date=date(2031, 10, 14),
        posted_date=date(2031, 10, 14),
        parent_entry_id=wo_member_b.id,
    )
    db_session.commit()

    conn = _make_verified_connection(db_session, cipher, label="0000 Unrelated Conn", source_account_id=OLD_SRC)
    map_account(db_session, conn, OLD_SRC, card.id)
    set_account_enabled(db_session, conn, OLD_SRC, True)

    run = FeedSyncRun(connection_id=conn.id, result="ok")
    db_session.add(run)
    db_session.flush()
    unrelated_claim = FeedTransaction(
        connection_id=conn.id,
        provider_transaction_id="0000-unrelated-group-claim",
        provider_account_id=OLD_SRC,
        pending=False,
        provider_pending=False,
        provider_date=date(2031, 10, 14),
        posted_date=date(2031, 10, 14),
        amount=Decimal("-41.00"),
        currency="USD",
        merchant="0000 Unrelated Shop",
        first_seen_run_id=run.id,
        last_seen_run_id=run.id,
        state="matched",
        kind="purchase",
        ledger_entry_id=wo_member_a.id,
        matched_at=datetime(2031, 10, 14, 12, 0, tzinfo=timezone.utc),
    )
    db_session.add(unrelated_claim)
    db_session.commit()

    snap_before = snapshot_ledger_tables(db_session)

    res = sync_rows(
        db_session,
        cipher,
        conn,
        page([], cursor="0000-unrelated-c1"),
        today=date(2031, 10, 24),
    )
    assert res.result == "ok" and res.match is not None
    assert res.match.links_dropped == 1
    assert res.match.review_count(REASON_CHANGED_AFTER_LINK) == 1

    dropped = by_provider_id(db_session, conn.id)["0000-unrelated-group-claim"]
    assert (
        dropped.state,
        dropped.ledger_entry_id,
        dropped.matched_at,
        dropped.review_reason,
        dropped.hint_entry_id,
    ) == ("review", None, None, REASON_CHANGED_AFTER_LINK, wo_member_a.id)
    assert snapshot_ledger_tables(db_session) == snap_before
