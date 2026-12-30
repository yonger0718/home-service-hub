"""Card feed sync against PostgreSQL with a scripted provider. Every id, merchant and amount is invented."""
import logging
from datetime import date
from decimal import Decimal

import pytest
from shared_lib.plaid_link.cipher import TokenCipher, generate_key_file
from sqlalchemy import func, select, text

from app.models import (
    CoverageDirty, FeedConnection, FeedConnectionAccount, FeedSyncRaw, FeedSyncRun, FeedTransaction, LedgerEntry,
)
from app.services.card_feed import sync as feed_sync
from app.services.card_feed.locks import connection_sync_lock
from app.services.card_feed.sync import EnvironmentMismatch, sync_all, sync_connection
from tests.card_feed_fakes import ACCESS_TOKEN, CARD, OTHER_CARD, FakeFeed, api_error, make_source, page, tx
from tests.helpers import make_account, make_entry

MUTATION = "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"


@pytest.fixture()
def cipher(tmp_path):
    key = tmp_path / "feed.key"
    generate_key_file(str(key))
    return TokenCipher.from_key_file(str(key))


@pytest.fixture(autouse=True)
def feed_loggers(monkeypatch):
    """alembic's logging setup (run once for the test database) switches off every logger that existed then."""
    for name in ("app.services.card_feed.sync", "shared_lib.plaid_link.client"):
        monkeypatch.setattr(logging.getLogger(name), "disabled", False)


def make_connection(db, cipher, *, environment="sandbox", status="active", automatic=False, accounts=(CARD,),
                    label="Vellmoor Card", cursor=None):
    connection = FeedConnection(
        label=label, environment=environment, status=status, automatic=automatic, sync_cursor=cursor,
        access_token_enc=cipher.encrypt(ACCESS_TOKEN), item_id_enc=cipher.encrypt("item-invented-0001"),
    )
    db.add(connection)
    db.flush()
    for source_id in accounts:
        ledger = make_account(db, name=f"{label} {source_id[-2:]}", currency="USD", is_credit=True)
        db.add(FeedConnectionAccount(
            connection_id=connection.id, source_account_id=source_id, mask=source_id[-2:] + "01",
            name="Vellmoor Rewards", type="credit", subtype="credit card", ledger_account_id=ledger.id, enabled=True,
        ))
    db.commit()
    return connection


def rows(db) -> dict[str, FeedTransaction]:
    db.expire_all()
    return {row.provider_transaction_id: row for row in db.query(FeedTransaction)}


def run_sync(db, cipher, connection, *answers, env="sandbox", **kwargs):
    feed = FakeFeed(*answers)
    result = sync_connection(db, make_source(feed, env), cipher, connection, **kwargs)
    db.expire_all()
    return result, feed


def ledger_snapshot(db):
    """Everything a feed run must leave alone: the ledger rows and the reconciliation engine's work queue."""
    db.expire_all()
    entries = db.execute(
        select(LedgerEntry.id, LedgerEntry.amount, LedgerEntry.updated_at).order_by(LedgerEntry.id)
    ).all()
    return entries, db.scalar(select(func.count()).select_from(CoverageDirty))


# --- Sync ---

def test_every_page_is_applied_and_the_cursor_stored_with_it(db_session, cipher):
    connection = make_connection(db_session, cipher)
    result, feed = run_sync(
        db_session, cipher, connection,
        page([tx("tx-1", 12.5, "2026-03-01", authorized="2026-02-28")], cursor="cursor-01", more=True,
             status="INITIAL_UPDATE_COMPLETE"),
        page([tx("tx-2", -4, "2026-03-02", merchant=None, name="PAYMENT RECEIVED")], cursor="cursor-02"),
    )

    assert (result.result, result.pages, result.rows_added) == ("ok", 2, 2)
    assert feed.cursors == [None, "cursor-01"]
    stored = rows(db_session)
    first, second = stored["tx-1"], stored["tx-2"]
    assert (first.amount, first.currency, first.state, first.pending) == (Decimal("-12.5000"), "USD", "staged", False)
    assert (first.provider_date, first.posted_date, first.authorized_date) == (
        date(2026, 3, 1), date(2026, 3, 1), date(2026, 2, 28))
    assert (first.merchant, first.description) == ("Quillfern Books", "QUILLFERN BOOKS 0042")
    assert (first.provider_category, first.provider_account_id) == ("GENERAL_MERCHANDISE", CARD)
    assert (second.amount, second.merchant, second.description) == (Decimal("4.0000"), None, "PAYMENT RECEIVED")
    assert first.ledger_entry_id is None and first.removed_at is None and first.superseded_by is None

    assert connection.sync_cursor == "cursor-02" and connection.last_sync_at is not None
    assert connection.update_status == "HISTORICAL_UPDATE_COMPLETE" and connection.history_ready_at is not None
    assert connection.history_status == "partial"  # only the owner calls the history complete
    run = db_session.query(FeedSyncRun).one()
    assert (run.start_cursor, run.end_cursor, run.pages, run.result) == (None, "cursor-02", 2, "ok")
    assert (run.rows_added, run.rows_modified, run.rows_removed, run.update_status) == (
        2, 0, 0, "HISTORICAL_UPDATE_COMPLETE")
    assert first.first_seen_run_id == run.id == first.last_seen_run_id
    raw = db_session.query(FeedSyncRaw).order_by(FeedSyncRaw.seq).all()
    assert [(r.seq, r.endpoint, len(r.sha256)) for r in raw] == [
        (0, "/transactions/sync", 64), (1, "/transactions/sync", 64)]
    assert '"tx-1"' in raw[0].body and ACCESS_TOKEN not in raw[0].body + raw[1].body


def test_the_next_run_starts_from_the_stored_cursor(db_session, cipher):
    connection = make_connection(db_session, cipher, cursor="cursor-07")
    result, feed = run_sync(db_session, cipher, connection, page(cursor="cursor-08", status="INITIAL_UPDATE_COMPLETE"))

    assert result.result == "ok" and feed.cursors == ["cursor-07"]
    assert connection.sync_cursor == "cursor-08" and connection.history_ready_at is None


def test_a_change_during_paging_restarts_once_and_then_applies(db_session, cipher):
    connection = make_connection(db_session, cipher, cursor="cursor-00")
    result, feed = run_sync(
        db_session, cipher, connection,
        page([tx("tx-1", 1, "2026-03-01")], cursor="cursor-01", more=True),
        api_error(MUTATION),
        page([tx("tx-1", 1, "2026-03-01"), tx("tx-3", 3, "2026-03-03")], cursor="cursor-05"),
    )

    assert (result.result, result.restarts) == ("ok", 1) and feed.cursors == ["cursor-00", "cursor-01", "cursor-00"]
    assert sorted(rows(db_session)) == ["tx-1", "tx-3"] and connection.sync_cursor == "cursor-05"
    run = db_session.query(FeedSyncRun).one()
    assert (run.restarts, run.pages, run.rows_added) == (1, 1, 2)
    assert db_session.query(FeedSyncRaw).count() == 2  # the abandoned page is kept too


@pytest.mark.parametrize("answer, code", [
    (api_error(MUTATION), MUTATION),  # a second change in one run
    (api_error("INTERNAL_SERVER_ERROR", "API_ERROR", 500), "INTERNAL_SERVER_ERROR"),
    (TimeoutError(), "timeout"),
    ((200, "{"), "bad_response"),
])
def test_a_failed_run_leaves_the_cursor_and_stores_nothing(db_session, cipher, answer, code):
    connection = make_connection(db_session, cipher, cursor="cursor-00")
    answers = [page([tx("tx-1", 1, "2026-03-01")], cursor="cursor-01", more=True), answer]
    if code == MUTATION:
        answers.insert(0, api_error(MUTATION))
    result, _feed = run_sync(db_session, cipher, connection, *answers)

    assert (result.result, result.error_code) == ("error", code)
    assert rows(db_session) == {} and connection.sync_cursor == "cursor-00" and connection.last_sync_at is None
    assert connection.status == "active" and connection.last_error_code == code
    run = db_session.query(FeedSyncRun).one()
    assert (run.result, run.error_code, run.end_cursor, run.rows_added) == ("error", code, None, 0)
    assert run.finished_at is not None and db_session.query(FeedSyncRaw).count() == 1


def test_rows_that_come_without_a_final_cursor_are_not_stored(db_session, cipher):
    connection = make_connection(db_session, cipher, cursor="cursor-00")
    result, _feed = run_sync(db_session, cipher, connection, page([tx("tx-1", 1, "2026-03-01")], cursor=""))

    assert (result.result, result.error_code) == ("error", "bad_response")
    assert rows(db_session) == {} and connection.sync_cursor == "cursor-00" and connection.last_sync_at is None
    run = db_session.query(FeedSyncRun).one()
    assert (run.result, run.error_code, run.end_cursor, run.rows_added) == ("error", "bad_response", None, 0)


def test_not_ready_is_a_wait_state(db_session, cipher):
    connection = make_connection(db_session, cipher)
    result, _feed = run_sync(db_session, cipher, connection, page(cursor="", status="NOT_READY"))

    assert (result.result, result.error_code) == ("not_ready", "NOT_READY")
    assert connection.sync_cursor is None and connection.last_sync_at is None and connection.last_error_code is None
    assert connection.status == "active"
    assert db_session.query(FeedSyncRun).one().result == "not_ready"


def test_waiting_looks_again_until_the_provider_is_ready(db_session, cipher):
    connection = make_connection(db_session, cipher)
    naps = []
    result, feed = run_sync(
        db_session, cipher, connection,
        page(cursor="", status="NOT_READY"), page(cursor="", status="NOT_READY"),
        page([tx("tx-1", 1, "2026-03-01")], cursor="cursor-01", status="INITIAL_UPDATE_COMPLETE"),
        wait=True, sleep=naps.append,
    )

    assert result.result == "ok" and naps == list(feed_sync.WAIT_STEPS[:2]) and feed.cursors == [None, None, None]
    assert connection.sync_cursor == "cursor-01" and sorted(rows(db_session)) == ["tx-1"]
    assert [r.seq for r in db_session.query(FeedSyncRaw).order_by(FeedSyncRaw.seq)] == [0, 1, 2]


def test_a_database_error_rolls_the_whole_run_back_and_shows_no_row(db_session, cipher, monkeypatch, caplog):
    connection = make_connection(db_session, cipher, cursor="cursor-00")

    def broken(db, connection_id, touched, earlier_refs=()):
        db.execute(
            text("INSERT INTO feed_transaction (connection_id, provider_transaction_id, merchant) VALUES (:c, :p, :m)"),
            {"c": connection_id, "p": "tx-broken", "m": "MARROWGATE PHARMACY 77.31"},
        )

    monkeypatch.setattr(feed_sync, "_link_successors", broken)
    with caplog.at_level(logging.DEBUG):
        result, _feed = run_sync(
            db_session, cipher, connection, page([tx("tx-1", 1, "2026-03-01")], cursor="cursor-01"))

    assert result.result == "error" and result.error_code == "db_error:IntegrityError:23502"
    assert rows(db_session) == {} and connection.sync_cursor == "cursor-00" and connection.last_sync_at is None
    run = db_session.query(FeedSyncRun).one()
    assert (run.result, run.error_code, run.end_cursor) == ("error", "db_error:IntegrityError:23502", None)
    assert connection.last_error_code == run.error_code and db_session.query(FeedSyncRaw).count() == 1
    assert "MARROWGATE" not in caplog.text and "77.31" not in caplog.text and "tx-broken" not in caplog.text
    assert "card_feed.db_error" in caplog.text


# --- Pending ---

def test_a_pending_row_then_its_posted_row_with_a_link(db_session, cipher):
    connection = make_connection(db_session, cipher)
    run_sync(db_session, cipher, connection, page([tx("tx-p1", 20, "2026-03-04", pending=True)], cursor="cursor-01"))
    pending = rows(db_session)["tx-p1"]
    assert (pending.state, pending.pending, pending.posted_date, pending.provider_date) == (
        "pending", True, None, date(2026, 3, 4))

    result, _ = run_sync(db_session, cipher, connection, page(
        [tx("tx-s1", 21.5, "2026-03-06", pending_id="tx-p1")], removed=["tx-p1"], cursor="cursor-02"))

    stored = rows(db_session)
    pending, posted = stored["tx-p1"], stored["tx-s1"]
    assert (result.rows_added, result.rows_removed) == (1, 1)
    assert pending.superseded_by == posted.id and pending.removed_at is not None and pending.state == "pending"
    assert (posted.state, posted.pending, posted.pending_transaction_id, posted.amount) == (
        "staged", False, "tx-p1", Decimal("-21.5000"))
    assert posted.superseded_by is None and posted.removed_at is None


def test_a_posted_row_without_a_link_leaves_the_pending_row_alone(db_session, cipher):
    connection = make_connection(db_session, cipher)
    run_sync(db_session, cipher, connection, page([tx("tx-p1", 20, "2026-03-04", pending=True)], cursor="cursor-01"))
    run_sync(db_session, cipher, connection, page([tx("tx-s1", 20, "2026-03-06")], cursor="cursor-02"))

    stored = rows(db_session)
    assert stored["tx-p1"].superseded_by is None and stored["tx-p1"].removed_at is None
    assert stored["tx-p1"].state == "pending" and stored["tx-s1"].state == "staged"


def test_a_pending_row_that_is_removed_with_no_successor(db_session, cipher):
    connection = make_connection(db_session, cipher)
    run_sync(db_session, cipher, connection, page([tx("tx-p1", 20, "2026-03-04", pending=True)], cursor="cursor-01"))
    result, _ = run_sync(db_session, cipher, connection, page(removed=["tx-p1", "tx-never-seen"], cursor="cursor-02"))

    pending = rows(db_session)["tx-p1"]
    assert result.rows_removed == 1
    assert pending.removed_at is not None and pending.superseded_by is None and pending.state == "pending"
    assert pending.ledger_entry_id is None


def test_a_successor_on_a_later_page_of_the_same_run(db_session, cipher):
    connection = make_connection(db_session, cipher)
    run_sync(db_session, cipher, connection, page([tx("tx-p1", 20, "2026-03-04", pending=True)], cursor="cursor-01"))
    run_sync(
        db_session, cipher, connection,
        page(removed=["tx-p1"], cursor="cursor-02", more=True),
        page([tx("tx-s1", 20, "2026-03-06", pending_id="tx-p1")], cursor="cursor-03"),
    )
    stored = rows(db_session)
    assert stored["tx-p1"].superseded_by == stored["tx-s1"].id and stored["tx-p1"].removed_at is not None


def test_a_pending_row_and_its_successor_in_one_run_and_a_successor_in_a_later_run(db_session, cipher):
    connection = make_connection(db_session, cipher)
    run_sync(db_session, cipher, connection, page(
        [tx("tx-s1", 9, "2026-03-06", pending_id="tx-p1"), tx("tx-p1", 9, "2026-03-04", pending=True),
         tx("tx-p2", 30, "2026-03-05", pending=True)],
        cursor="cursor-01"))
    stored = rows(db_session)
    assert stored["tx-p1"].superseded_by == stored["tx-s1"].id and stored["tx-p2"].superseded_by is None

    # The removal arrives in one run, the posted row only in the next.
    run_sync(db_session, cipher, connection, page(removed=["tx-p2"], cursor="cursor-02"))
    assert rows(db_session)["tx-p2"].superseded_by is None
    run_sync(db_session, cipher, connection, page(
        [tx("tx-s2", 31, "2026-03-07", pending_id="tx-p2")], cursor="cursor-03"))
    stored = rows(db_session)
    assert stored["tx-p2"].superseded_by == stored["tx-s2"].id


def pending_and_successor(db, cipher):
    connection = make_connection(db, cipher)
    run_sync(db, cipher, connection, page(
        [tx("tx-p1", 20, "2026-03-04", pending=True), tx("tx-s1", 20, "2026-03-06", pending_id="tx-p1")],
        cursor="cursor-01"))
    stored = rows(db)
    assert stored["tx-p1"].superseded_by == stored["tx-s1"].id
    return connection


def test_a_successor_that_takes_its_reference_back_is_no_successor(db_session, cipher):
    connection = pending_and_successor(db_session, cipher)
    run_sync(db_session, cipher, connection, page(modified=[tx("tx-s1", 20, "2026-03-06")], cursor="cursor-02"))
    stored = rows(db_session)
    assert stored["tx-p1"].superseded_by is None and stored["tx-s1"].state == "staged"

    # Another posted row then names the pending row: the pointer follows it, not the first one.
    run_sync(db_session, cipher, connection, page(
        [tx("tx-s2", 20, "2026-03-07", pending_id="tx-p1")], cursor="cursor-03"))
    stored = rows(db_session)
    assert stored["tx-p1"].superseded_by == stored["tx-s2"].id
    assert (stored["tx-s1"].state, stored["tx-s2"].state) == ("staged", "staged")


def test_a_successor_that_turns_pending_is_no_successor(db_session, cipher):
    connection = pending_and_successor(db_session, cipher)
    run_sync(db_session, cipher, connection, page(
        modified=[tx("tx-s1", 20, "2026-03-06", pending=True, pending_id="tx-p1")], cursor="cursor-02"))
    stored = rows(db_session)
    assert stored["tx-p1"].superseded_by is None and stored["tx-s1"].state == "pending"

    run_sync(db_session, cipher, connection, page(
        [tx("tx-s2", 20, "2026-03-07", pending_id="tx-p1")], cursor="cursor-03"))
    stored = rows(db_session)
    assert stored["tx-p1"].superseded_by == stored["tx-s2"].id and stored["tx-s2"].state == "staged"


@pytest.mark.parametrize("settle", ["ignored", "out_of_scope", "matched", "created"])
def test_a_decided_or_linked_successor_the_provider_turns_pending_is_no_successor(db_session, cipher, settle):
    """Such a row keeps its place here (never state `pending` again), but the provider calls it pending: it must
    not count as the posted row that took the pending row's place, nor make a real replacement look ambiguous."""
    connection = pending_and_successor(db_session, cipher)
    if settle in ("matched", "created"):
        db_session.execute(
            text("UPDATE feed_transaction SET state = :s, ledger_entry_id = 4242 WHERE provider_transaction_id = 'tx-s1'"),
            {"s": settle},
        )
    else:
        db_session.execute(
            text("UPDATE feed_transaction SET state = :s, reason = 'not mine' WHERE provider_transaction_id = 'tx-s1'"),
            {"s": settle},
        )
    db_session.commit()

    run_sync(db_session, cipher, connection, page(
        modified=[tx("tx-s1", 20, "2026-03-06", pending=True, pending_id="tx-p1")], cursor="cursor-02"))
    stored = rows(db_session)
    first = stored["tx-s1"]
    assert (first.state, first.pending, first.provider_pending) == ("review", False, True)
    assert stored["tx-p1"].superseded_by is None

    run_sync(db_session, cipher, connection, page(
        [tx("tx-s2", 20, "2026-03-07", pending_id="tx-p1")], cursor="cursor-03"))
    stored = rows(db_session)
    assert stored["tx-p1"].superseded_by == stored["tx-s2"].id
    assert (stored["tx-s2"].state, stored["tx-s2"].reason) == ("staged", None)  # one live successor: no ambiguity
    assert stored["tx-s1"].state == "review"

    # The provider posts the first one after all: now two posted rows name the pending row.
    run_sync(db_session, cipher, connection, page(
        modified=[tx("tx-s1", 20, "2026-03-06", pending_id="tx-p1")], cursor="cursor-04"))
    stored = rows(db_session)
    assert stored["tx-p1"].superseded_by is None
    assert (stored["tx-s2"].state, stored["tx-s2"].reason) == ("review", feed_sync.AMBIGUOUS_SUCCESSOR)
    assert stored["tx-s1"].provider_pending is False


@pytest.mark.parametrize("settle", [None, "ignored", "out_of_scope", "matched", "created"])
@pytest.mark.parametrize("successor_removed", [True, False])
def test_a_predecessor_the_provider_posts_again_keeps_no_pointer(db_session, cipher, settle, successor_removed):
    """A row turns pending, another row takes its place, then the provider posts the first one again under its own
    id: it is nobody's predecessor any more, whether or not the row that had replaced it is taken away."""
    connection = make_connection(db_session, cipher)
    run_sync(db_session, cipher, connection, page([tx("tx-a", 20, "2026-03-04")], cursor="cursor-01"))
    if settle in ("matched", "created"):
        db_session.execute(
            text("UPDATE feed_transaction SET state = :s, ledger_entry_id = 4242 WHERE provider_transaction_id = 'tx-a'"),
            {"s": settle},
        )
    elif settle:
        db_session.execute(
            text("UPDATE feed_transaction SET state = :s, reason = 'not mine' WHERE provider_transaction_id = 'tx-a'"),
            {"s": settle},
        )
    db_session.commit()

    run_sync(db_session, cipher, connection, page(
        modified=[tx("tx-a", 20, "2026-03-04", pending=True)], cursor="cursor-02"))
    run_sync(db_session, cipher, connection, page(
        [tx("tx-b", 20, "2026-03-06", pending_id="tx-a")], cursor="cursor-03"))
    stored = rows(db_session)
    assert stored["tx-a"].provider_pending is True and stored["tx-a"].superseded_by == stored["tx-b"].id

    run_sync(db_session, cipher, connection, page(
        modified=[tx("tx-a", 20, "2026-03-04")], removed=["tx-b"] if successor_removed else [], cursor="cursor-04"))
    stored = rows(db_session)
    assert stored["tx-a"].provider_pending is False and stored["tx-a"].superseded_by is None
    assert (stored["tx-b"].removed_at is not None) is successor_removed
    if settle:
        assert stored["tx-a"].state == "review"  # the owner's earlier decision is looked at again, not restaged
    else:
        assert stored["tx-a"].state == "staged"


def test_the_provider_pending_flag_follows_the_provider_for_every_row(db_session, cipher):
    connection = make_connection(db_session, cipher)
    run_sync(db_session, cipher, connection, page(
        [tx("tx-a", 5, "2026-03-01", pending=True), tx("tx-b", 6, "2026-03-01")], cursor="cursor-01"))
    stored = rows(db_session)
    assert (stored["tx-a"].pending, stored["tx-a"].provider_pending) == (True, True)
    assert (stored["tx-b"].pending, stored["tx-b"].provider_pending) == (False, False)

    run_sync(db_session, cipher, connection, page(
        modified=[tx("tx-a", 5, "2026-03-02"), tx("tx-b", 6, "2026-03-01", pending=True)], cursor="cursor-02"))
    stored = rows(db_session)
    assert (stored["tx-a"].state, stored["tx-a"].provider_pending) == ("staged", False)
    assert (stored["tx-b"].state, stored["tx-b"].provider_pending) == ("pending", True)


def test_a_removed_successor_is_no_successor_until_it_is_listed_again(db_session, cipher):
    connection = pending_and_successor(db_session, cipher)
    run_sync(db_session, cipher, connection, page(removed=["tx-s1"], cursor="cursor-02"))
    assert rows(db_session)["tx-p1"].superseded_by is None

    run_sync(db_session, cipher, connection, page(
        [tx("tx-s1", 20, "2026-03-06", pending_id="tx-p1")], cursor="cursor-03"))
    stored = rows(db_session)
    assert stored["tx-p1"].superseded_by == stored["tx-s1"].id and stored["tx-s1"].state == "staged"


@pytest.mark.parametrize("together", [False, True])
def test_two_posted_rows_naming_one_pending_row_are_not_chosen_between(db_session, cipher, together):
    if together:
        connection = make_connection(db_session, cipher)
        run_sync(db_session, cipher, connection, page(
            [tx("tx-s2", 20, "2026-03-07", pending_id="tx-p1"), tx("tx-p1", 20, "2026-03-04", pending=True),
             tx("tx-s1", 20, "2026-03-06", pending_id="tx-p1")],
            cursor="cursor-02"))
    else:
        connection = pending_and_successor(db_session, cipher)
        run_sync(db_session, cipher, connection, page(
            [tx("tx-s2", 20, "2026-03-07", pending_id="tx-p1")], cursor="cursor-02"))

    stored = rows(db_session)
    assert stored["tx-p1"].superseded_by is None and stored["tx-p1"].state == "pending"
    for key in ("tx-s1", "tx-s2"):
        assert (stored[key].state, stored[key].reason) == ("review", feed_sync.AMBIGUOUS_SUCCESSOR)

    # One of them lets go: the other is the successor; both stay with the owner.
    run_sync(db_session, cipher, connection, page(modified=[tx("tx-s2", 20, "2026-03-07")], cursor="cursor-03"))
    stored = rows(db_session)
    assert stored["tx-p1"].superseded_by == stored["tx-s1"].id
    assert (stored["tx-s1"].state, stored["tx-s2"].state) == ("review", "review")


def test_a_second_claim_leaves_a_linked_or_decided_successor_as_it_is(db_session, cipher):
    connection = make_connection(db_session, cipher)
    run_sync(db_session, cipher, connection, page(
        [tx("tx-p1", 20, "2026-03-04", pending=True), tx("tx-s1", 20, "2026-03-06", pending_id="tx-p1"),
         tx("tx-p2", 9, "2026-03-04", pending=True), tx("tx-s3", 9, "2026-03-06", pending_id="tx-p2")],
        cursor="cursor-01"))
    link(db_session, "tx-s1")
    decide(db_session, "tx-s3", "ignored", "owner")
    run_sync(db_session, cipher, connection, page(
        [tx("tx-s2", 20, "2026-03-07", pending_id="tx-p1"), tx("tx-s4", 9, "2026-03-07", pending_id="tx-p2")],
        cursor="cursor-02"))

    stored = rows(db_session)
    assert stored["tx-p1"].superseded_by is None and stored["tx-p2"].superseded_by is None
    assert (stored["tx-s1"].state, stored["tx-s1"].reason, stored["tx-s1"].ledger_entry_id) == ("matched", None, 4242)
    assert (stored["tx-s3"].state, stored["tx-s3"].reason) == ("ignored", "owner")
    for key in ("tx-s2", "tx-s4"):
        assert (stored[key].state, stored[key].reason) == ("review", feed_sync.AMBIGUOUS_SUCCESSOR)


def test_a_pointer_at_a_row_that_does_not_name_the_pending_row_is_put_right_when_that_row_is_touched(
    db_session, cipher
):
    connection = make_connection(db_session, cipher)
    run_sync(db_session, cipher, connection, page(
        [tx("tx-p1", 20, "2026-03-04", pending=True), tx("tx-1", 5, "2026-03-01")], cursor="cursor-01"))
    db_session.execute(text(
        "UPDATE feed_transaction SET superseded_by = (SELECT id FROM feed_transaction "
        "WHERE provider_transaction_id = 'tx-1') WHERE provider_transaction_id = 'tx-p1'"))
    db_session.commit()

    run_sync(db_session, cipher, connection, page(modified=[tx("tx-1", 5, "2026-03-02")], cursor="cursor-02"))
    assert rows(db_session)["tx-p1"].superseded_by is None


def test_no_run_writes_a_ledger_row_or_marks_a_statement_dirty(db_session, cipher):
    connection = make_connection(db_session, cipher)
    ledger_account_id = db_session.query(FeedConnectionAccount).one().ledger_account_id
    make_entry(db_session, db_session.get(type(make_account(db_session, name="spare")), ledger_account_id), "-20")
    db_session.commit()
    before = ledger_snapshot(db_session)
    assert len(before[0]) == 1

    run_sync(db_session, cipher, connection, page(
        [tx("tx-p1", 20, "2026-03-04", pending=True), tx("tx-1", 5, "2026-03-01")], cursor="cursor-01"))
    run_sync(db_session, cipher, connection, page(
        [tx("tx-s1", 20, "2026-03-06", pending_id="tx-p1")], [tx("tx-1", 6, "2026-03-02")], ["tx-p1"],
        cursor="cursor-02"))
    run_sync(db_session, cipher, connection, page(removed=["tx-1"], cursor="cursor-03"))
    run_sync(db_session, cipher, connection, api_error("INTERNAL_SERVER_ERROR", "API_ERROR", 500))

    assert db_session.query(FeedTransaction).count() == 3
    assert ledger_snapshot(db_session) == before


# --- Changes to rows that are already staged ---

def test_a_modified_row_is_rewritten_while_nothing_was_decided_about_it(db_session, cipher):
    connection = make_connection(db_session, cipher)
    run_sync(db_session, cipher, connection, page([tx("tx-1", 5, "2026-03-01")], cursor="cursor-01"))
    result, _ = run_sync(db_session, cipher, connection, page(
        modified=[tx("tx-1", 6.25, "2026-03-02", merchant="Quillfern Books & Cafe")], cursor="cursor-02"))

    row = rows(db_session)["tx-1"]
    assert (result.rows_added, result.rows_modified) == (0, 1)
    assert (row.amount, row.provider_date, row.merchant, row.state) == (
        Decimal("-6.2500"), date(2026, 3, 2), "Quillfern Books & Cafe", "staged")
    runs = db_session.query(FeedSyncRun).order_by(FeedSyncRun.id).all()
    assert (row.first_seen_run_id, row.last_seen_run_id) == (runs[0].id, runs[1].id)


def link(db, tx_id: str, state: str = "matched", entry_id: int = 4242) -> None:
    """What a later step will do: tie a staged row to a ledger entry."""
    db.execute(
        text("UPDATE feed_transaction SET state = :s, ledger_entry_id = :e WHERE provider_transaction_id = :p"),
        {"s": state, "e": entry_id, "p": tx_id},
    )
    db.commit()


@pytest.mark.parametrize("change", [
    {"amount": 6}, {"day": "2026-03-02"}, {"account": OTHER_CARD}, {"pending": True}, {"currency": None},
    {"currency": "CAD"},
])
def test_a_linked_row_the_provider_changes_goes_to_review(db_session, cipher, change):
    connection = make_connection(db_session, cipher, accounts=(CARD, OTHER_CARD))
    run_sync(db_session, cipher, connection, page([tx("tx-1", 5, "2026-03-01")], cursor="cursor-01"))
    link(db_session, "tx-1", "created")
    fields = {"amount": 5, "day": "2026-03-01", **change}
    modified = tx("tx-1", fields.pop("amount"), fields.pop("day"), **fields)
    run_sync(db_session, cipher, connection, page(modified=[modified], cursor="cursor-02"))

    row = rows(db_session)["tx-1"]
    assert (row.state, row.ledger_entry_id) == ("review", 4242)
    assert row.reason == f"{feed_sync.CHANGED_AFTER_LINK} (was -5.0000 USD on 2026-03-01)"
    assert row.pending is False  # a linked row never goes back to pending


@pytest.mark.parametrize("before, after, was", [
    ("2026-02-28", "2026-02-27", "-5.0000 USD on 2026-03-01, authorized 2026-02-28"),  # changed
    ("2026-02-28", None, "-5.0000 USD on 2026-03-01, authorized 2026-02-28"),          # lost
    (None, "2026-02-28", "-5.0000 USD on 2026-03-01"),                                 # only now given
])
def test_a_linked_row_whose_authorized_date_changes_goes_to_review(db_session, cipher, before, after, was):
    """The match may rest on the authorized date alone (the smaller of the two distances)."""
    connection = make_connection(db_session, cipher)
    run_sync(db_session, cipher, connection, page(
        [tx("tx-1", 5, "2026-03-01", authorized=before)], cursor="cursor-01"))
    link(db_session, "tx-1")
    run_sync(db_session, cipher, connection, page(
        modified=[tx("tx-1", 5, "2026-03-01", authorized=after)], cursor="cursor-02"))

    row = rows(db_session)["tx-1"]
    assert (row.state, row.ledger_entry_id) == ("review", 4242)
    assert row.reason == f"{feed_sync.CHANGED_AFTER_LINK} (was {was})"
    assert row.authorized_date == (date.fromisoformat(after) if after else None)


def test_a_linked_row_whose_text_alone_changes_stays_linked(db_session, cipher):
    connection = make_connection(db_session, cipher)
    run_sync(db_session, cipher, connection, page([tx("tx-1", 5, "2026-03-01")], cursor="cursor-01"))
    link(db_session, "tx-1")
    run_sync(db_session, cipher, connection, page(
        modified=[tx("tx-1", 5, "2026-03-01", merchant="Quillfern", name="QUILLFERN BKS")], cursor="cursor-02"))

    row = rows(db_session)["tx-1"]
    assert (row.state, row.reason, row.ledger_entry_id, row.merchant) == ("matched", None, 4242, "Quillfern")


def test_a_removed_posted_row_goes_to_review_only_when_it_was_linked(db_session, cipher):
    connection = make_connection(db_session, cipher)
    run_sync(db_session, cipher, connection, page(
        [tx("tx-1", 5, "2026-03-01"), tx("tx-2", 8, "2026-03-02")], cursor="cursor-01"))
    link(db_session, "tx-1")
    result, _ = run_sync(db_session, cipher, connection, page(removed=["tx-1", "tx-2"], cursor="cursor-02"))

    stored = rows(db_session)
    assert result.rows_removed == 2
    assert (stored["tx-1"].state, stored["tx-1"].reason, stored["tx-1"].ledger_entry_id) == (
        "review", feed_sync.REMOVED_AFTER_LINK, 4242)
    assert stored["tx-1"].removed_at is not None
    assert (stored["tx-2"].state, stored["tx-2"].reason) == ("staged", None) and stored["tx-2"].removed_at is not None

    # Listed again later: the removal mark goes, the owner's review of the linked row stays.
    run_sync(db_session, cipher, connection, page(
        [tx("tx-1", 5, "2026-03-01"), tx("tx-2", 8, "2026-03-02")], cursor="cursor-03"))
    stored = rows(db_session)
    assert stored["tx-1"].removed_at is None and stored["tx-1"].state == "review"
    assert stored["tx-2"].removed_at is None and stored["tx-2"].state == "staged"


DECISIONS = [
    ("ignored", "owner", "ignored: owner"),
    ("out_of_scope", None, "out_of_scope"),
    ("review", "the owner wants a look", "review: the owner wants a look"),
]


def decide(db, tx_id: str, state: str, reason: str | None) -> None:
    """What a person, or a later step on a person's word, will do to an unlinked row."""
    db.execute(
        text("UPDATE feed_transaction SET state = :s, reason = :r WHERE provider_transaction_id = :p"),
        {"s": state, "r": reason, "p": tx_id},
    )
    db.commit()


@pytest.mark.parametrize("state, reason, _was", DECISIONS)
def test_a_decision_about_an_unlinked_row_survives_a_readable_change(db_session, cipher, state, reason, _was):
    connection = make_connection(db_session, cipher)
    run_sync(db_session, cipher, connection, page([tx("tx-1", 5, "2026-03-01")], cursor="cursor-01"))
    decide(db_session, "tx-1", state, reason)
    run_sync(db_session, cipher, connection, page(modified=[tx("tx-1", 5.5, "2026-03-02")], cursor="cursor-02"))

    row = rows(db_session)["tx-1"]
    assert (row.state, row.reason, row.amount, row.provider_date) == (
        state, reason, Decimal("-5.5000"), date(2026, 3, 2))


@pytest.mark.parametrize("state, reason, was", DECISIONS)
@pytest.mark.parametrize("change, now", [
    ({"pending": True}, "pending again"),
    ({"currency": None}, "unreadable: currency"),
    ({"pending": True, "currency": None}, "pending again, unreadable: currency"),
])
def test_a_decided_row_is_never_restaged_by_a_sync(db_session, cipher, state, reason, was, change, now):
    """Unreadable or pending again: it waits for the owner with the earlier decision in the reason, and a later
    readable resend does not turn it into a fresh staged row."""
    connection = make_connection(db_session, cipher)
    run_sync(db_session, cipher, connection, page([tx("tx-1", 5, "2026-03-01")], cursor="cursor-01"))
    decide(db_session, "tx-1", state, reason)
    run_sync(db_session, cipher, connection, page(
        modified=[tx("tx-1", 5, "2026-03-01", **change)], cursor="cursor-02"))

    row = rows(db_session)["tx-1"]
    waiting = f"{feed_sync.CHANGED_AFTER_DECISION} (was {was}); now {now}"
    assert (row.state, row.reason, row.pending, row.ledger_entry_id) == ("review", waiting, False, None)

    run_sync(db_session, cipher, connection, page(modified=[tx("tx-1", 5, "2026-03-01")], cursor="cursor-03"))
    row = rows(db_session)["tx-1"]
    assert (row.state, row.reason, row.amount, row.currency) == ("review", waiting, Decimal("-5.0000"), "USD")

    # Changed once more: the first decision stays the one named, the reason does not wrap itself.
    run_sync(db_session, cipher, connection, page(
        modified=[tx("tx-1", 5, "2026-03-01", pending=True)], cursor="cursor-04"))
    row = rows(db_session)["tx-1"]
    assert (row.state, row.reason, row.pending) == ("review", waiting, False)


def test_an_undecided_row_still_follows_the_provider_to_pending_and_back(db_session, cipher):
    connection = make_connection(db_session, cipher)
    run_sync(db_session, cipher, connection, page([tx("tx-1", 5, "2026-03-01")], cursor="cursor-01"))
    run_sync(db_session, cipher, connection, page(
        modified=[tx("tx-1", 5, "2026-03-01", pending=True)], cursor="cursor-02"))
    row = rows(db_session)["tx-1"]
    assert (row.state, row.reason, row.pending, row.posted_date) == ("pending", None, True, None)

    run_sync(db_session, cipher, connection, page(modified=[tx("tx-1", 5, "2026-03-03")], cursor="cursor-03"))
    row = rows(db_session)["tx-1"]
    assert (row.state, row.reason, row.pending, row.posted_date) == ("staged", None, False, date(2026, 3, 3))


def test_an_unreadable_row_waits_for_the_owner_and_heals_when_resent(db_session, cipher):
    connection = make_connection(db_session, cipher)
    result, _ = run_sync(db_session, cipher, connection, page(
        [tx("tx-1", "12.00", "2026-03-01"), tx("tx-2", 8, "2026-03-02", currency=None),
         tx("tx-p1", None, "2026-03-03", pending=True)],
        cursor="cursor-01"))

    stored = rows(db_session)
    assert result.result == "ok" and result.rows_unreadable == 3 and connection.sync_cursor == "cursor-01"
    first = stored["tx-1"]
    assert (first.state, first.reason, first.amount) == ("review", "unreadable: amount", None)
    assert (stored["tx-2"].state, stored["tx-2"].reason) == ("review", "unreadable: currency")
    assert (stored["tx-p1"].state, stored["tx-p1"].amount) == ("pending", None)

    run_sync(db_session, cipher, connection, page(modified=[tx("tx-1", 12, "2026-03-01")], cursor="cursor-02"))
    healed = rows(db_session)["tx-1"]
    assert (healed.state, healed.reason, healed.amount) == ("staged", None, Decimal("-12.0000"))


# --- Which accounts and which connections ---

def test_rows_of_an_account_that_is_not_enabled_are_counted_not_stored(db_session, cipher):
    connection = make_connection(db_session, cipher)
    result, _ = run_sync(db_session, cipher, connection, page(
        [tx("tx-1", 5, "2026-03-01"), tx("tx-x1", 70, "2026-03-01", account="acct-checking-vell-09")],
        [tx("tx-x2", 71, "2026-03-01", account="acct-checking-vell-09")], ["tx-x3"], cursor="cursor-01"))

    assert (result.rows_added, result.rows_skipped, result.rows_modified, result.rows_removed) == (1, 2, 0, 0)
    assert sorted(rows(db_session)) == ["tx-1"] and connection.sync_cursor == "cursor-01"
    assert db_session.query(FeedSyncRun).one().requested_accounts == f'["{CARD}"]'


def test_a_connection_with_no_enabled_account_asks_the_provider_nothing(db_session, cipher):
    connection = make_connection(db_session, cipher)
    db_session.execute(text("UPDATE feed_connection_account SET enabled = false"))
    db_session.commit()
    result, feed = run_sync(db_session, cipher, connection)

    assert result.result == "no_enabled_accounts" and feed.requests == []
    assert db_session.query(FeedSyncRun).count() == 0


def test_sync_selection_skips_enabled_non_credit_account(db_session, cipher):
    connection = make_connection(db_session, cipher, accounts=(CARD, OTHER_CARD))
    # Simulate a stale enabled non-credit row directly in the database.
    db_session.execute(
        text(
            "UPDATE feed_connection_account SET type = 'depository', subtype = 'checking' "
            "WHERE source_account_id = :acc"
        ),
        {"acc": OTHER_CARD},
    )
    db_session.commit()

    result, _ = run_sync(
        db_session,
        cipher,
        connection,
        page(
            [
                tx("tx-0000-credit", 5, "2026-03-01", account=CARD),
                tx("tx-0000-noncredit", 70, "2026-03-01", account=OTHER_CARD),
            ],
            cursor="cursor-0000-1",
        ),
    )

    assert (result.result, result.rows_added, result.rows_skipped) == ("ok", 1, 1)
    assert sorted(rows(db_session)) == ["tx-0000-credit"]
    assert db_session.query(FeedSyncRun).one().requested_accounts == f'["{CARD}"]'

    # When the only enabled rows are non-credit, sync makes no provider call at all.
    db_session.execute(
        text(
            "UPDATE feed_connection_account SET type = 'depository', subtype = 'checking' "
            "WHERE source_account_id = :acc"
        ),
        {"acc": CARD},
    )
    db_session.commit()

    result2, feed2 = run_sync(db_session, cipher, connection)
    assert result2.result == "no_enabled_accounts" and feed2.requests == []


@pytest.mark.parametrize("status", ["pending", "choice_pending", "unverified", "login_required", "disabled"])
def test_only_an_active_connection_is_synced(db_session, cipher, status):
    connection = make_connection(db_session, cipher, status=status)
    result, feed = run_sync(db_session, cipher, connection)
    assert (result.result, result.reason) == ("skipped", f"status={status}") and feed.requests == []


def test_the_job_does_not_run_a_connection_that_stopped_being_automatic(db_session, cipher):
    connection = make_connection(db_session, cipher, environment="production")  # manual by the time the lock is held
    result, feed = run_sync(db_session, cipher, connection, env="production", require_automatic=True)
    assert (result.result, result.reason) == ("skipped", "not_automatic") and feed.requests == []
    assert db_session.query(FeedSyncRun).count() == 0


def test_a_connection_of_another_environment_is_refused(db_session, cipher):
    connection = make_connection(db_session, cipher, environment="production")
    with pytest.raises(EnvironmentMismatch) as caught:
        run_sync(db_session, cipher, connection)
    assert ACCESS_TOKEN not in str(caught.value)


def test_a_second_run_at_the_same_time_does_nothing(db_session, cipher):
    connection = make_connection(db_session, cipher)
    with connection_sync_lock(db_session, connection.id) as held:
        assert held
        result, feed = run_sync(db_session, cipher, connection)
    assert result.result == "already_running" and feed.requests == []
    assert db_session.query(FeedSyncRun).count() == 0

    result, _ = run_sync(db_session, cipher, connection, page(cursor="cursor-01"))
    assert result.result == "ok"  # the lock was released


def test_a_run_that_never_finished_is_closed_by_the_next_run_of_its_connection(db_session, cipher):
    """A process that stopped mid-run leaves a run without an end; nothing else would ever close it."""
    connection = make_connection(db_session, cipher)
    other = make_connection(db_session, cipher, label="Orrin Card", accounts=(OTHER_CARD,))
    db_session.add_all([FeedSyncRun(connection_id=connection.id), FeedSyncRun(connection_id=other.id)])
    db_session.commit()

    result, _ = run_sync(db_session, cipher, connection, page(cursor="cursor-01"))

    left, others, new = db_session.query(FeedSyncRun).order_by(FeedSyncRun.id).all()
    assert (left.result, left.error_code) == ("error", "abandoned") and left.finished_at is not None
    assert (others.result, others.finished_at) == (None, None)  # another connection's run is not this run's to close
    assert (new.id, new.result) == (result.run_id, "ok") and new.finished_at is not None


def test_a_run_left_open_is_closed_even_when_the_connection_is_then_skipped(db_session, cipher):
    connection = make_connection(db_session, cipher, status="disabled")
    db_session.add(FeedSyncRun(connection_id=connection.id))
    db_session.commit()

    result, feed = run_sync(db_session, cipher, connection)
    db_session.rollback()  # what was not committed by the run is not there

    run = db_session.query(FeedSyncRun).one()
    assert result.result == "skipped" and feed.requests == []
    assert (run.result, run.error_code) == ("error", "abandoned") and run.finished_at is not None


def test_a_login_error_parks_the_connection_and_warns_once(db_session, cipher, caplog):
    connection = make_connection(db_session, cipher, cursor="cursor-00")
    with caplog.at_level(logging.INFO):
        result, _ = run_sync(db_session, cipher, connection, api_error("ITEM_LOGIN_REQUIRED", "ITEM_ERROR"))
        assert (result.result, result.error_code) == ("error", "ITEM_LOGIN_REQUIRED")
        assert connection.status == "login_required" and connection.sync_cursor == "cursor-00"
        assert connection.login_alerted_at is not None

        # Re-authorised (a later step sets it active again), refused again before any run applied: no second warning.
        connection.status = "active"
        db_session.commit()
        run_sync(db_session, cipher, connection, api_error("ITEM_LOGIN_REQUIRED", "ITEM_ERROR"))
    warnings = [r for r in caplog.records if r.getMessage().startswith("card_feed.login_required")]
    assert len(warnings) == 1 and warnings[0].levelno == logging.WARNING

    connection.status = "active"
    db_session.commit()
    run_sync(db_session, cipher, connection, page(cursor="cursor-01"))
    assert connection.login_alerted_at is None and connection.last_error_code is None


def test_nothing_logged_or_stored_holds_the_token_or_a_transaction(db_session, cipher, caplog):
    connection = make_connection(db_session, cipher)
    with caplog.at_level(logging.DEBUG):
        ok, _ = run_sync(db_session, cipher, connection, page([tx("tx-1", 5, "2026-03-01")], cursor="cursor-01"))
        failed, _ = run_sync(db_session, cipher, connection, api_error("ITEM_LOGIN_REQUIRED", "ITEM_ERROR"))

    for secret in (ACCESS_TOKEN, "item-invented-0001", "secret-test-0001", "client-test-0001"):
        assert secret not in caplog.text and secret not in repr(ok) + repr(failed)
        holding = select(func.count()).select_from(FeedSyncRaw).where(FeedSyncRaw.body.contains(secret))
        assert db_session.scalar(holding) == 0
    assert "QUILLFERN" not in caplog.text.upper() and "tx-1" not in caplog.text
    assert caplog.text.count("plaid.request path=/transactions/sync") == 2  # the lines were there to be checked
    assert connection.access_token_enc != ACCESS_TOKEN and ACCESS_TOKEN not in connection.access_token_enc


# --- The scheduled job ---

def test_the_job_syncs_automatic_production_connections_and_one_failure_does_not_stop_the_next(
    db_session, cipher, caplog
):
    failing = make_connection(db_session, cipher, environment="production", automatic=True, label="Vellmoor Card")
    working = make_connection(db_session, cipher, environment="production", automatic=True, label="Orrin Card",
                              accounts=(OTHER_CARD,))
    manual = make_connection(db_session, cipher, environment="production", label="Manual", accounts=("acct-m-03",))
    sandbox = make_connection(db_session, cipher, label="Sandbox", accounts=("acct-s-04",))
    parked = make_connection(db_session, cipher, environment="production", automatic=True, status="login_required",
                             label="Parked", accounts=("acct-k-05",))
    feed = FakeFeed(
        api_error("INTERNAL_SERVER_ERROR", "API_ERROR", 500),
        page([tx("tx-1", 5, "2026-03-01", account=OTHER_CARD)], cursor="cursor-01"),
    )
    with caplog.at_level(logging.INFO):
        summary = sync_all(db_session, make_source(feed, "production"), cipher)
    db_session.expire_all()

    assert [(r.connection_id, r.result) for r in summary.results] == [(failing.id, "error"), (working.id, "ok")]
    assert (summary.total, summary.ok_count, summary.failed_count) == (2, 1, 1)
    assert [url for url, _ in feed.requests] == ["https://production.plaid.com/transactions/sync"] * 2
    assert working.sync_cursor == "cursor-01" and failing.sync_cursor is None
    assert [c.last_sync_at for c in (manual, sandbox, parked)] == [None, None, None]
    lines = [r.getMessage() for r in caplog.records if r.name == feed_sync.__name__]
    assert lines == [
        f"card_feed.sync_failed connection_id={failing.id} state=error error_code=INTERNAL_SERVER_ERROR",
        "card_feed.finished total=2 ok=1 failed=1",
    ]


def test_the_job_carries_on_after_a_connection_whose_token_cannot_be_read(db_session, cipher, tmp_path):
    other_key = tmp_path / "other.key"
    generate_key_file(str(other_key))
    broken = make_connection(db_session, cipher, environment="production", automatic=True)
    broken.access_token_enc = TokenCipher.from_key_file(str(other_key)).encrypt(ACCESS_TOKEN)
    working = make_connection(db_session, cipher, environment="production", automatic=True, label="Orrin Card",
                              accounts=(OTHER_CARD,))
    db_session.commit()
    feed = FakeFeed(page(cursor="cursor-01"))
    summary = sync_all(db_session, make_source(feed, "production"), cipher)

    assert [(r.connection_id, r.result, r.error_code) for r in summary.results] == [
        (broken.id, "error", "TokenDecryptError"), (working.id, "ok", None)]
    assert len(feed.requests) == 1
