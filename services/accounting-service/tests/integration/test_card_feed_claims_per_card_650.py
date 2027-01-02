"""Integration tests for issue #650: per-card claims, handover date, and overlap resent rows.

Every merchant, amount, date, account and identifier here is invented (dates in 2031, identifiers start with ``0000``).
"""
from __future__ import annotations

import io
import logging
from datetime import date, datetime, timezone

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from shared_lib.plaid_link.cipher import TokenCipher, generate_key_file
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.cli import card_feed as cli
from app.models import (
    EntryGroup,
    FeedConnection,
    FeedConnectionAccount,
    FeedTransaction,
)
from app.services.card_feed import actions as card_feed_actions
from app.services.card_feed.connections import (
    AccountConfigError,
    map_account,
    preflight,
    set_account_enabled,
    verify,
)
from app.services.card_feed.matcher import (
    HANDOVER_OUT_OF_SCOPE_REASON,
    REASON_UNRECORDED,
    RESENT_FROM_PREVIOUS_REASON,
    match_connection,
)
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
