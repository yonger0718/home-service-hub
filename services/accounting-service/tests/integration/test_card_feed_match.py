"""Card feed step 2 integration tests: matching against the ledger, CLI match, and GET /card-feed/review.

Every id, account, merchant and amount here is invented (identifiers start with ``0000``).
"""
from __future__ import annotations

import hashlib
import io
import logging
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import pytest
from shared_lib.plaid_link.cipher import TokenCipher, generate_key_file
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import sessionmaker

from app import auth
from app.cli import card_feed as cli
from app.models import (
    Account,
    CoverageDirty,
    EntryGroup,
    FeedConnection,
    FeedConnectionAccount,
    FeedSyncRun,
    FeedTransaction,
)
from app.services import statement_ingest_service as ing
from app.services.card_feed.matcher import (
    REASON_AMBIGUOUS,
    REASON_CHANGED_AFTER_LINK,
    REASON_NEAR,
    REASON_REMOVED_AFTER_LINK,
    REASON_UNPAIRED_PAYMENT,
    REASON_UNRECORDED,
    match_connection,
)
from app.services.card_feed.sync import sync_connection
from tests.card_feed_fakes import ACCESS_TOKEN, FakeFeed, make_source, page, tx
from tests.helpers import make_account, make_entry
from tests.integration.statement_fixtures import _active, _line, _submit

CARD_SRC = "0000-acct-card-01"
CARD_SRC_2 = "0000-acct-card-02"
LIVE_FROM = date(2026, 3, 1)

FEED_TABLES = frozenset(
    {
        "feed_connection",
        "feed_connection_account",
        "feed_sync_run",
        "feed_sync_raw",
        "feed_transaction",
    }
)

# Every non-feed table in the database: ledger, statement, revision, event, reconciliation, schedule, and einvoice.
LEDGER_SNAPSHOT_TABLES = (
    "account",
    "account_group",
    "account_logo_image",
    "account_statement",
    "budget",
    "category",
    "counterparty",
    "coverage_dirty",
    "debt_state_event",
    "einvoice",
    "einvoice_item",
    "einvoice_link",
    "einvoice_seller_mute",
    "entry_group",
    "entry_reward_rule",
    "fx_rate",
    "import_run",
    "ingest_run",
    "installment_plan_map",
    "ledger_entry",
    "line_lineage",
    "policy_budget",
    "preference",
    "project",
    "reconciliation_action",
    "reconciliation_audit",
    "reconciliation_case",
    "reconciliation_owner_rule",
    "reconciliation_proposal",
    "reconciliation_settings",
    "reward_accrual",
    "reward_rule",
    "saved_report",
    "schedule_definition",
    "schedule_instance",
    "settlement_booking",
    "settlement_booking_item",
    "statement_auto_pay",
    "statement_coverage",
    "statement_event",
    "statement_file",
    "statement_line",
    "statement_revision",
    "statement_source",
)


@pytest.fixture()
def cipher(tmp_path):
    key = tmp_path / "feed.key"
    generate_key_file(str(key))
    return TokenCipher.from_key_file(str(key))


@pytest.fixture(autouse=True)
def matcher_loggers(monkeypatch):
    for name in ("app.services.card_feed.matcher", "app.services.card_feed.sync"):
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


def make_live_card(
    db,
    cipher,
    *,
    label: str = "Vellmoor Card",
    account_name: str = "Vellmoor Gold",
    source_account_id: str = CARD_SRC,
    mask: str = "00001",
    currency: str = "USD",
    live_from: date | None = LIVE_FROM,
    enabled: bool = True,
    acc_type: str = "credit",
    ledger_account: Account | None = None,
) -> tuple[FeedConnection, Account, FeedConnectionAccount]:
    connection = FeedConnection(
        label=label,
        environment="sandbox",
        status="active",
        access_token_enc=cipher.encrypt(ACCESS_TOKEN),
        item_id_enc=cipher.encrypt("0000-item-invented-01"),
    )
    db.add(connection)
    db.flush()
    if ledger_account is None:
        ledger_account = make_account(
            db,
            name=account_name,
            currency=currency,
            is_credit=True,
            statement_live_from=live_from,
        )
    feed_account = FeedConnectionAccount(
        connection_id=connection.id,
        source_account_id=source_account_id,
        mask=mask,
        name=f"{account_name} Feed",
        type=acc_type,
        subtype="credit card" if acc_type == "credit" else "checking",
        ledger_account_id=ledger_account.id,
        enabled=enabled,
    )
    db.add(feed_account)
    db.commit()
    return connection, ledger_account, feed_account


def sync_rows(db, cipher, connection, *answers, today: date = date(2026, 3, 10)):
    feed = FakeFeed(*answers)
    res = sync_connection(db, make_source(feed), cipher, connection, today=today)
    db.expire_all()
    return res


def by_provider_id(db, connection_id: int | None = None) -> dict[str, FeedTransaction]:
    db.expire_all()
    q = db.query(FeedTransaction)
    if connection_id is not None:
        q = q.filter(FeedTransaction.connection_id == connection_id)
    return {row.provider_transaction_id: row for row in q.all()}


def snapshot_ledger_tables(db) -> dict[str, tuple[int, str]]:
    """Return ``{table: (row_count, sha256_of_sorted_rows)}`` for every non-feed table in the database."""
    db.expire_all()
    out: dict[str, tuple[int, str]] = {}
    for table in LEDGER_SNAPSHOT_TABLES:
        raw_rows = sorted(db.execute(text(f'SELECT row_to_json(t)::text FROM "{table}" AS t')).scalars().all())
        digest = hashlib.sha256("\n".join(raw_rows).encode("utf-8")).hexdigest()
        out[table] = (len(raw_rows), digest)
    return out


@contextmanager
def _forbid_writes_on(db, tables: tuple[str, ...] = LEDGER_SNAPSHOT_TABLES):
    """Install temporary BEFORE INSERT/UPDATE/DELETE FOR EACH STATEMENT triggers on every listed table so any write
    (including identical rewrites and 0-row updates) immediately fails with a DB error. Always removed on exit."""
    db.execute(
        text(
            """
            CREATE OR REPLACE FUNCTION test_card_feed_forbid_write() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'card feed write guard: % on % is forbidden', TG_OP, TG_TABLE_NAME;
            END;
            $$ LANGUAGE plpgsql
            """
        )
    )
    for table in tables:
        db.execute(text(f'DROP TRIGGER IF EXISTS trg_test_card_feed_no_write ON "{table}"'))
        db.execute(
            text(
                f'CREATE TRIGGER trg_test_card_feed_no_write '
                f'BEFORE INSERT OR UPDATE OR DELETE ON "{table}" '
                f'FOR EACH STATEMENT EXECUTE FUNCTION test_card_feed_forbid_write()'
            )
        )
    db.commit()
    try:
        yield
    finally:
        try:
            db.rollback()
            for table in tables:
                db.execute(text(f'DROP TRIGGER IF EXISTS trg_test_card_feed_no_write ON "{table}"'))
            db.execute(text("DROP FUNCTION IF EXISTS test_card_feed_forbid_write()"))
            db.commit()
        except Exception:
            db.rollback()
            raise


# --- Exact matching per kind & source ---


@pytest.mark.parametrize(
    ("entry_kind", "feed_amount", "entry_amount", "expected_kind"),
    [
        ("expense", 42.5, "-42.50", "purchase"),
        ("receivable", 35.0, "-35.00", "purchase"),
        ("refund", -18.75, "18.75", "refund"),
    ],
    ids=["expense", "receivable", "refund"],
)
def test_exact_one_to_one_match_per_kind(db_session, cipher, entry_kind, feed_amount, entry_amount, expected_kind):
    conn, card, _ = make_live_card(db_session, cipher)
    entry = make_entry(
        db_session,
        card,
        entry_amount,
        kind=entry_kind,
        entry_date=date(2026, 3, 5),
        posted_date=date(2026, 3, 6),
        merchant="Quillfern Books",
    )
    db_session.commit()

    res = sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [tx("0000-tx-kind", feed_amount, "2026-03-07", account=CARD_SRC, authorized="2026-03-05")],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 10),
    )

    assert res.result == "ok" and res.match is not None and res.match.matched == 1
    row = by_provider_id(db_session)["0000-tx-kind"]
    assert (row.state, row.kind, row.ledger_entry_id, row.review_reason, row.hint_entry_id) == (
        "matched",
        expected_kind,
        entry.id,
        None,
        None,
    )
    assert row.matched_at is not None


def test_refund_does_not_match_expense_and_currency_must_match(db_session, cipher):
    conn, card, _ = make_live_card(db_session, cipher)
    make_entry(db_session, card, "-15.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5))
    make_entry(
        db_session, card, "-20.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5)
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-ref", -15.0, "2026-03-05", account=CARD_SRC, merchant="Quillfern Books"),
                tx("0000-tx-eur", 20.0, "2026-03-05", account=CARD_SRC, currency="EUR"),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 7),
    )

    stored = by_provider_id(db_session)
    assert (stored["0000-tx-ref"].state, stored["0000-tx-ref"].kind, stored["0000-tx-ref"].ledger_entry_id) == (
        "staged",
        "refund",
        None,
    )
    assert (stored["0000-tx-eur"].state, stored["0000-tx-eur"].ledger_entry_id) == ("staged", None)


def test_date_distance_uses_smaller_of_posted_and_authorized(db_session, cipher):
    conn, card, _ = make_live_card(db_session, cipher)
    # entry_date=Mar 1, posted_date=Mar 1; feed authorized_date=Mar 2 (dist 1) while posted_date=Mar 8 (dist 7).
    entry = make_entry(
        db_session, card, "-19.00", kind="expense", entry_date=date(2026, 3, 1), posted_date=date(2026, 3, 1)
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [tx("0000-tx-auth", 19.0, "2026-03-08", account=CARD_SRC, authorized="2026-03-02")],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 10),
    )

    row = by_provider_id(db_session)["0000-tx-auth"]
    assert (row.state, row.ledger_entry_id) == ("matched", entry.id)


@pytest.mark.parametrize("source", ["manual", "hermes", "schedule", "statement", "rule", "moze_import", "moze_backup"])
def test_entry_from_every_existing_source_is_a_candidate(db_session, cipher, source):
    conn, card, _ = make_live_card(db_session, cipher, account_name=f"Card {source}")
    entry = make_entry(
        db_session, card, "-11.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5), source=source
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page([tx("0000-tx-src", 11.0, "2026-03-05", account=CARD_SRC)], cursor="0000-cur-01"),
        today=date(2026, 3, 6),
    )

    row = by_provider_id(db_session)["0000-tx-src"]
    assert (row.state, row.ledger_entry_id) == ("matched", entry.id)


# --- Entry groups (split / shared / advanced-payment) ---


def _make_split_group(db, card, amounts_and_kinds, *, entry_date=date(2026, 3, 5), merchant="Shared Bistro"):
    group = EntryGroup(kind="split", name=merchant, merchant=merchant)
    db.add(group)
    db.flush()
    members = [
        make_entry(
            db,
            acc,
            amount,
            kind=kind,
            entry_date=entry_date,
            posted_date=entry_date,
            merchant=merchant,
            group_id=group.id,
        )
        for acc, amount, kind in amounts_and_kinds
    ]
    return group, members


def test_whole_split_group_charge_matches_group(db_session, cipher):
    conn, card, _ = make_live_card(db_session, cipher)
    _, (e_exp, e_rec) = _make_split_group(
        db_session,
        card,
        [(card, "-60.00", "expense"), (card, "-40.00", "receivable")],
    )
    db_session.commit()

    res = sync_rows(
        db_session,
        cipher,
        conn,
        page([tx("0000-tx-whole", 100.0, "2026-03-05", account=CARD_SRC, merchant="Shared Bistro")], cursor="0000-cur-01"),
        today=date(2026, 3, 7),
    )

    row = by_provider_id(db_session)["0000-tx-whole"]
    assert res.match is not None and res.match.matched == 1 and res.match.review == 0
    assert (row.state, row.ledger_entry_id, row.review_reason, row.hint_entry_id) == ("matched", e_exp.id, None, None)
    assert row.matched_at is not None

    # On a subsequent sync, every member of the matched group stays claimed (no duplicate group or member claim).
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-dup-whole", 100.0, "2026-03-05", account=CARD_SRC, merchant="Shared Bistro"),
                tx("0000-tx-dup-rec", 40.0, "2026-03-05", account=CARD_SRC, merchant="Shared Bistro"),
            ],
            cursor="0000-cur-02",
        ),
        today=date(2026, 3, 7),
    )
    stored = by_provider_id(db_session)
    assert stored["0000-tx-dup-whole"].ledger_entry_id is None and stored["0000-tx-dup-whole"].state == "staged"
    assert stored["0000-tx-dup-rec"].ledger_entry_id is None and stored["0000-tx-dup-rec"].state == "staged"
    assert e_rec.id != e_exp.id


def test_split_group_member_only_match_goes_to_review_with_hint(db_session, cipher):
    conn, card, _ = make_live_card(db_session, cipher)
    _, (e_exp, _e_rec) = _make_split_group(
        db_session,
        card,
        [(card, "-60.00", "expense"), (card, "-40.00", "receivable")],
    )
    reward_group = EntryGroup(kind="reward_claim", name="Points Group")
    db_session.add(reward_group)
    db_session.flush()
    e_reward_grp = make_entry(
        db_session,
        card,
        "-22.00",
        kind="expense",
        entry_date=date(2026, 3, 5),
        posted_date=date(2026, 3, 5),
        group_id=reward_group.id,
    )
    db_session.commit()

    res = sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-part-60", 60.0, "2026-03-05", account=CARD_SRC, merchant="Shared Bistro"),
                tx("0000-tx-non-split", 22.0, "2026-03-05", account=CARD_SRC, merchant="Points Shop"),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 7),
    )

    stored = by_provider_id(db_session)
    assert res.match is not None and res.match.matched == 0 and res.match.review == 2
    assert (
        stored["0000-tx-part-60"].state,
        stored["0000-tx-part-60"].review_reason,
        stored["0000-tx-part-60"].ledger_entry_id,
        stored["0000-tx-part-60"].hint_entry_id,
    ) == ("review", REASON_AMBIGUOUS, None, e_exp.id)
    assert (
        stored["0000-tx-non-split"].state,
        stored["0000-tx-non-split"].review_reason,
        stored["0000-tx-non-split"].ledger_entry_id,
        stored["0000-tx-non-split"].hint_entry_id,
    ) == ("review", REASON_AMBIGUOUS, None, e_reward_grp.id)


def test_split_group_with_both_whole_and_member_charges_claims_nothing_wrongly(db_session, cipher):
    conn, card, _ = make_live_card(db_session, cipher)
    _, (e_exp1, _e_rec1) = _make_split_group(
        db_session,
        card,
        [(card, "-60.00", "expense"), (card, "-40.00", "receivable")],
        entry_date=date(2026, 3, 5),
    )
    _, (e_exp2, _e_rec2) = _make_split_group(
        db_session,
        card,
        [(card, "-60.00", "expense"), (card, "-40.00", "receivable")],
        entry_date=date(2026, 3, 15),
    )
    db_session.commit()

    # Same batch with $60 ordered before $100: $60 must not claim the $60 member; $100 claims the whole group.
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-60-first", 60.0, "2026-03-05", account=CARD_SRC, merchant="Shared Bistro"),
                tx("0000-tx-100-second", 100.0, "2026-03-05", account=CARD_SRC, merchant="Shared Bistro"),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 7),
    )
    stored = by_provider_id(db_session)
    assert (stored["0000-tx-100-second"].state, stored["0000-tx-100-second"].ledger_entry_id) == ("matched", e_exp1.id)
    assert (
        stored["0000-tx-60-first"].state,
        stored["0000-tx-60-first"].review_reason,
        stored["0000-tx-60-first"].ledger_entry_id,
        stored["0000-tx-60-first"].hint_entry_id,
    ) == ("review", REASON_AMBIGUOUS, None, e_exp1.id)

    # Separate syncs: $60 arrives first (goes to review with hint, claims nothing), then $100 arrives and matches whole.
    sync_rows(
        db_session,
        cipher,
        conn,
        page([tx("0000-tx-early-60", 60.0, "2026-03-15", account=CARD_SRC, merchant="Shared Bistro")], cursor="0000-cur-02"),
        today=date(2026, 3, 16),
    )
    stored = by_provider_id(db_session)
    assert (
        stored["0000-tx-early-60"].state,
        stored["0000-tx-early-60"].ledger_entry_id,
        stored["0000-tx-early-60"].hint_entry_id,
    ) == ("review", None, e_exp2.id)

    sync_rows(
        db_session,
        cipher,
        conn,
        page([tx("0000-tx-late-100", 100.0, "2026-03-15", account=CARD_SRC, merchant="Shared Bistro")], cursor="0000-cur-03"),
        today=date(2026, 3, 17),
    )
    stored = by_provider_id(db_session)
    assert (stored["0000-tx-late-100"].state, stored["0000-tx-late-100"].ledger_entry_id) == ("matched", e_exp2.id)
    assert stored["0000-tx-early-60"].state == "review" and stored["0000-tx-early-60"].ledger_entry_id is None


def test_uncertain_cross_account_split_group_goes_to_review_with_hint(db_session, cipher):
    conn, card, _ = make_live_card(db_session, cipher)
    cash = make_account(db_session, name="Cash USD", currency="USD", is_credit=False)
    _, (e_card, _e_cash) = _make_split_group(
        db_session,
        card,
        [(card, "-60.00", "expense"), (cash, "-40.00", "expense")],
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-cross-100", 100.0, "2026-03-05", account=CARD_SRC, merchant="Shared Bistro"),
                tx("0000-tx-cross-60", 60.0, "2026-03-05", account=CARD_SRC, merchant="Shared Bistro"),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 7),
    )
    stored = by_provider_id(db_session)
    for tx_id in ("0000-tx-cross-100", "0000-tx-cross-60"):
        assert (stored[tx_id].state, stored[tx_id].review_reason, stored[tx_id].ledger_entry_id, stored[tx_id].hint_entry_id) == (
            "review",
            REASON_AMBIGUOUS,
            None,
            e_card.id,
        )


def test_uncertain_cross_account_split_blocks_exact_standalone_claim_and_keeps_hint(db_session, cipher):
    conn, card, _ = make_live_card(db_session, cipher)
    cash = make_account(db_session, name="Cash USD", currency="USD", is_credit=False)
    _, (e_card, _e_cash) = _make_split_group(
        db_session,
        card,
        [(card, "-60.00", "expense"), (cash, "-40.00", "expense")],
        entry_date=date(2026, 3, 5),
        merchant="Shared Bistro",
    )
    e_standalone = make_entry(
        db_session,
        card,
        "-100.00",
        kind="expense",
        entry_date=date(2026, 3, 5),
        posted_date=date(2026, 3, 5),
        merchant="Solo Market",
    )
    db_session.commit()

    res = sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [tx("0000-tx-cross-vs-solo-100", 100.0, "2026-03-05", account=CARD_SRC, merchant="Solo Market")],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 7),
    )

    row = by_provider_id(db_session)["0000-tx-cross-vs-solo-100"]
    assert res.match is not None and res.match.matched == 0 and res.match.review == 1
    assert (row.state, row.review_reason, row.ledger_entry_id, row.matched_at, row.hint_entry_id) == (
        "review",
        REASON_AMBIGUOUS,
        None,
        None,
        e_card.id,
    )
    assert row.ledger_entry_id != e_standalone.id


def test_split_group_member_evidence_survives_whole_claim_in_same_batch(db_session, cipher):
    conn, card, _ = make_live_card(db_session, cipher)
    _, (e_81_a, _e_40_a) = _make_split_group(
        db_session,
        card,
        [(card, "-81.00", "expense"), (card, "-40.00", "receivable")],
        entry_date=date(2026, 3, 5),
        merchant="Split Harbor",
    )
    _, (e_81_b, _e_40_b) = _make_split_group(
        db_session,
        card,
        [(card, "-81.00", "expense"), (card, "-40.00", "receivable")],
        entry_date=date(2026, 3, 15),
        merchant="Split Harbor",
    )
    db_session.commit()

    # $81 before $121 on Mar 5, evaluated Mar 7: $121 matches whole group; $81 -> review with $81 member as hint.
    res1 = sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-81-a", 81.0, "2026-03-05", account=CARD_SRC, merchant="Split Harbor"),
                tx("0000-tx-121-a", 121.0, "2026-03-05", account=CARD_SRC, merchant="Split Harbor"),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 7),
    )
    stored = by_provider_id(db_session)
    assert res1.match is not None and res1.match.matched == 1 and res1.match.review == 1
    assert (
        stored["0000-tx-121-a"].state,
        stored["0000-tx-121-a"].ledger_entry_id,
        stored["0000-tx-121-a"].review_reason,
        stored["0000-tx-121-a"].hint_entry_id,
    ) == ("matched", e_81_a.id, None, None)
    assert (
        stored["0000-tx-81-a"].state,
        stored["0000-tx-81-a"].review_reason,
        stored["0000-tx-81-a"].ledger_entry_id,
        stored["0000-tx-81-a"].hint_entry_id,
    ) == ("review", REASON_AMBIGUOUS, None, e_81_a.id)

    # Reversed batch order ($121 before $81) produces the same result.
    res2 = sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-121-b", 121.0, "2026-03-15", account=CARD_SRC, merchant="Split Harbor"),
                tx("0000-tx-81-b", 81.0, "2026-03-15", account=CARD_SRC, merchant="Split Harbor"),
            ],
            cursor="0000-cur-02",
        ),
        today=date(2026, 3, 17),
    )
    stored = by_provider_id(db_session)
    assert res2.match is not None and res2.match.matched == 1 and res2.match.review == 1
    assert (
        stored["0000-tx-121-b"].state,
        stored["0000-tx-121-b"].ledger_entry_id,
        stored["0000-tx-121-b"].review_reason,
        stored["0000-tx-121-b"].hint_entry_id,
    ) == ("matched", e_81_b.id, None, None)
    assert (
        stored["0000-tx-81-b"].state,
        stored["0000-tx-81-b"].review_reason,
        stored["0000-tx-81-b"].ledger_entry_id,
        stored["0000-tx-81-b"].hint_entry_id,
    ) == ("review", REASON_AMBIGUOUS, None, e_81_b.id)


# --- Statement coverage coexistence ---


def test_entry_already_covered_by_statement_is_linked_and_nothing_written(db_session, cipher, dirty_on):
    conn, card, _ = make_live_card(db_session, cipher)
    entry = make_entry(
        db_session,
        card,
        "-25.00",
        kind="expense",
        entry_date=date(2026, 3, 5),
        posted_date=date(2026, 3, 5),
        merchant="Quillfern Books",
    )
    db_session.commit()

    r = ing.create_worker_run(db_session, trigger="timer", initiator_hint=None, mode="live")
    run_pair = ing.claim_run(db_session, r.id, label="worker")
    stmt, _, _ = _submit(
        db_session,
        run_pair,
        card,
        [_line(1, date(2026, 3, 5), "QUILLFERN BOOKS", "25.00")],
        period=(date(2026, 3, 1), date(2026, 3, 31)),
    )
    cov = _active(db_session, stmt.id)
    assert len(cov) == 1 and cov[0].entry_id == entry.id

    before = snapshot_ledger_tables(db_session)

    sync_rows(
        db_session,
        cipher,
        conn,
        page([tx("0000-tx-cov", 25.0, "2026-03-05", account=CARD_SRC)], cursor="0000-cur-01"),
        today=date(2026, 3, 10),
    )

    row = by_provider_id(db_session)["0000-tx-cov"]
    assert (row.state, row.ledger_entry_id) == ("matched", entry.id)
    assert snapshot_ledger_tables(db_session) == before


# --- Ambiguous & Near ---


def test_two_exact_candidates_go_to_review_ambiguous_even_when_merchant_matches_one(db_session, cipher):
    conn, card, _ = make_live_card(db_session, cipher)
    make_entry(
        db_session, card, "-14.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5),
        merchant="Quillfern Books",
    )
    make_entry(
        db_session, card, "-14.00", kind="expense", entry_date=date(2026, 3, 6), posted_date=date(2026, 3, 6),
        merchant="Other Shop",
    )
    db_session.commit()

    res = sync_rows(
        db_session,
        cipher,
        conn,
        page([tx("0000-tx-amb", 14.0, "2026-03-05", account=CARD_SRC, merchant="Quillfern Books")], cursor="0000-cur-01"),
        today=date(2026, 3, 7),
    )

    row = by_provider_id(db_session)["0000-tx-amb"]
    assert (row.state, row.review_reason, row.ledger_entry_id, row.hint_entry_id) == (
        "review",
        REASON_AMBIGUOUS,
        None,
        None,
    )
    assert res.match is not None and res.match.review_count(REASON_AMBIGUOUS) == 1


@pytest.mark.parametrize(
    ("feed_amount", "entry_amount", "entry_merchant", "expected_state", "expected_reason"),
    [
        # 0.99 diff on 20.00 -> near (<= max(1.00, 2%))
        (20.00, "-20.99", "Unrelated Store", "review", REASON_NEAR),
        # 1.01 diff on 20.00 -> not near (just above 1.00)
        (20.00, "-21.01", "Unrelated Store", "staged", None),
        # 2% (8.00) on 400.00 -> near
        (400.00, "-392.00", "Unrelated Store", "review", REASON_NEAR),
        # 8.01 on 400.00 -> not near (just above 2%)
        (400.00, "-391.99", "Unrelated Store", "staged", None),
        # same merchant with 20% higher amount (tip) -> near, not claimed
        (60.00, "-50.00", "Quillfern Bistro", "review", REASON_NEAR),
        # different merchant with 20% difference -> not near
        (60.00, "-50.00", "Harbor Market", "staged", None),
    ],
    ids=["within_1_abs", "above_1_abs", "within_2_pct", "above_2_pct", "same_merchant_tip_20pct", "diff_merchant_20pct"],
)
def test_near_amount_and_tip_rules(
    db_session, cipher, feed_amount, entry_amount, entry_merchant, expected_state, expected_reason
):
    conn, card, _ = make_live_card(db_session, cipher)
    entry = make_entry(
        db_session,
        card,
        entry_amount,
        kind="expense",
        entry_date=date(2026, 3, 5),
        posted_date=date(2026, 3, 5),
        merchant=entry_merchant,
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx(
                    "0000-tx-near",
                    feed_amount,
                    "2026-03-05",
                    account=CARD_SRC,
                    merchant="Quillfern Bistro",
                    name="QUILLFERN BISTRO 0000",
                )
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 8),
    )

    row = by_provider_id(db_session)["0000-tx-near"]
    assert (row.state, row.review_reason, row.ledger_entry_id) == (expected_state, expected_reason, None)
    assert row.hint_entry_id == (entry.id if expected_reason == REASON_NEAR else None)


def test_exact_amount_outside_3_inside_7_days_is_near_and_day_8_is_not(db_session, cipher):
    conn, card, _ = make_live_card(db_session, cipher)
    e_near4 = make_entry(
        db_session, card, "-33.00", kind="expense", entry_date=date(2026, 3, 1), posted_date=date(2026, 3, 1)
    )
    e_near7 = make_entry(
        db_session, card, "-37.00", kind="expense", entry_date=date(2026, 3, 1), posted_date=date(2026, 3, 1)
    )
    make_entry(
        db_session, card, "-44.00", kind="expense", entry_date=date(2026, 3, 1), posted_date=date(2026, 3, 1)
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-d4", 33.0, "2026-03-05", account=CARD_SRC),  # 4 days apart, exact amount -> near
                tx("0000-tx-d7", 37.0, "2026-03-08", account=CARD_SRC),  # 7 days apart, exact amount -> near
                tx("0000-tx-d8", 44.0, "2026-03-09", account=CARD_SRC),  # 8 days apart -> outside ±7
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 10),
    )

    stored = by_provider_id(db_session)
    assert (stored["0000-tx-d4"].state, stored["0000-tx-d4"].review_reason, stored["0000-tx-d4"].hint_entry_id) == (
        "review",
        REASON_NEAR,
        e_near4.id,
    )
    assert (stored["0000-tx-d7"].state, stored["0000-tx-d7"].review_reason, stored["0000-tx-d7"].hint_entry_id) == (
        "review",
        REASON_NEAR,
        e_near7.id,
    )
    assert stored["0000-tx-d4"].ledger_entry_id is None and stored["0000-tx-d7"].ledger_entry_id is None
    assert (stored["0000-tx-d8"].state, stored["0000-tx-d8"].review_reason, stored["0000-tx-d8"].hint_entry_id) == (
        "staged",
        None,
        None,
    )


@pytest.mark.parametrize(
    ("feed_day", "feed_amount", "entry_amount", "entry_merchant", "expected_state", "expected_reason"),
    [
        # Amount tolerance (max(1.00, 2%)) applies at day 3, NOT at day 4.
        ("2026-03-04", 20.50, "-20.00", "Unrelated Store", "review", REASON_NEAR),
        ("2026-03-05", 20.50, "-20.00", "Unrelated Store", "staged", None),
        ("2026-03-04", 400.00, "-392.00", "Unrelated Store", "review", REASON_NEAR),
        ("2026-03-05", 400.00, "-392.00", "Unrelated Store", "staged", None),
        # Same-merchant 25% tip tolerance applies at day 3, NOT at day 4.
        ("2026-03-04", 60.00, "-50.00", "Quillfern Bistro", "review", REASON_NEAR),
        ("2026-03-05", 60.00, "-50.00", "Quillfern Bistro", "staged", None),
    ],
    ids=[
        "abs_tol_day3_near",
        "abs_tol_day4_not_near",
        "pct_tol_day3_near",
        "pct_tol_day4_not_near",
        "tip_day3_near",
        "tip_day4_not_near",
    ],
)
def test_near_amount_and_tip_tolerances_apply_only_within_3_days(
    db_session, cipher, feed_day, feed_amount, entry_amount, entry_merchant, expected_state, expected_reason
):
    conn, card, _ = make_live_card(db_session, cipher)
    entry = make_entry(
        db_session,
        card,
        entry_amount,
        kind="expense",
        entry_date=date(2026, 3, 1),
        posted_date=date(2026, 3, 1),
        merchant=entry_merchant,
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx(
                    "0000-tx-near-win",
                    feed_amount,
                    feed_day,
                    account=CARD_SRC,
                    merchant="Quillfern Bistro",
                    name="QUILLFERN BISTRO 0000",
                )
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 7),
    )

    row = by_provider_id(db_session)["0000-tx-near-win"]
    assert (row.state, row.review_reason, row.ledger_entry_id) == (expected_state, expected_reason, None)
    assert row.hint_entry_id == (entry.id if expected_reason == REASON_NEAR else None)


# --- Pending -> posted -> matched ---


def test_pending_row_never_matches_then_posted_successor_matches(db_session, cipher):
    conn, card, _ = make_live_card(db_session, cipher)
    entry = make_entry(
        db_session, card, "-28.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5)
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page([tx("0000-tx-p1", 28.0, "2026-03-05", account=CARD_SRC, pending=True)], cursor="0000-cur-01"),
        today=date(2026, 3, 6),
    )
    pending = by_provider_id(db_session)["0000-tx-p1"]
    assert (pending.state, pending.pending, pending.ledger_entry_id) == ("pending", True, None)

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [tx("0000-tx-s1", 28.0, "2026-03-06", account=CARD_SRC, pending_id="0000-tx-p1")],
            removed=[{"transaction_id": "0000-tx-p1", "account_id": CARD_SRC}],
            cursor="0000-cur-02",
        ),
        today=date(2026, 3, 7),
    )
    stored = by_provider_id(db_session)
    assert stored["0000-tx-p1"].state == "pending" and stored["0000-tx-p1"].superseded_by == stored["0000-tx-s1"].id
    assert (stored["0000-tx-s1"].state, stored["0000-tx-s1"].ledger_entry_id) == ("matched", entry.id)


# --- Provider modifies / removes a matched row ---


def test_provider_modifies_matched_row_goes_to_review_with_old_hint_and_no_rematch(db_session, cipher, caplog):
    conn, card, _ = make_live_card(db_session, cipher)
    first_entry = make_entry(
        db_session, card, "-25.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5),
        merchant="First Shop",
    )
    second_entry = make_entry(
        db_session, card, "-40.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5),
        merchant="Second Shop",
    )
    date_entry = make_entry(
        db_session, card, "-31.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5),
        merchant="Date Shop",
    )
    acct_entry = make_entry(
        db_session, card, "-32.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5),
        merchant="Account Shop",
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-mod-amt", 25.0, "2026-03-05", account=CARD_SRC, merchant="First Shop"),
                tx("0000-tx-mod-date", 31.0, "2026-03-05", account=CARD_SRC, merchant="Date Shop"),
                tx("0000-tx-mod-acct", 32.0, "2026-03-05", account=CARD_SRC, merchant="Account Shop"),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 6),
    )
    stored = by_provider_id(db_session)
    assert stored["0000-tx-mod-amt"].ledger_entry_id == first_entry.id
    assert stored["0000-tx-mod-date"].ledger_entry_id == date_entry.id
    assert stored["0000-tx-mod-acct"].ledger_entry_id == acct_entry.id

    before_ledger = snapshot_ledger_tables(db_session)

    # Provider modifies amount $25 -> $40 (even though $40 second_entry exists), date, and account:
    # every modified link is dropped into review (changed_after_link) with its old entry id as hint, never rematched.
    with caplog.at_level(logging.WARNING):
        res = sync_rows(
            db_session,
            cipher,
            conn,
            page(
                modified=[
                    tx("0000-tx-mod-amt", 40.0, "2026-03-05", account=CARD_SRC, merchant="Secret Merchant"),
                    tx("0000-tx-mod-date", 31.0, "2026-03-20", account=CARD_SRC, merchant="Date Shop"),
                    tx("0000-tx-mod-acct", 32.0, "2026-03-05", account=CARD_SRC_2, merchant="Account Shop"),
                ],
                cursor="0000-cur-02",
            ),
            today=date(2026, 3, 7),
        )

    stored = by_provider_id(db_session)
    for tx_id, old_entry in (
        ("0000-tx-mod-amt", first_entry),
        ("0000-tx-mod-date", date_entry),
        ("0000-tx-mod-acct", acct_entry),
    ):
        row = stored[tx_id]
        assert (row.state, row.review_reason, row.ledger_entry_id, row.matched_at, row.hint_entry_id) == (
            "review",
            REASON_CHANGED_AFTER_LINK,
            None,
            None,
            old_entry.id,
        )
    assert res.match is not None
    assert res.match.links_dropped == 3 and res.match.matched == 0
    assert res.match.review_count(REASON_CHANGED_AFTER_LINK) == 3
    # Neither second_entry nor any other entry is claimed.
    assert all(r.ledger_entry_id != second_entry.id for r in stored.values())
    assert snapshot_ledger_tables(db_session) == before_ledger
    assert "card_feed.match_link_dropped" in caplog.text
    assert "Secret Merchant" not in caplog.text and "40.0" not in caplog.text and "0000-tx-mod-amt" not in caplog.text

    # Re-running the matcher never rematches a changed_after_link row.
    again = match_connection(db_session, conn, today=date(2026, 3, 8))
    assert (again.matched, again.links_dropped) == (0, 0)
    row_amt = by_provider_id(db_session)["0000-tx-mod-amt"]
    assert (row_amt.state, row_amt.review_reason, row_amt.ledger_entry_id, row_amt.hint_entry_id) == (
        "review",
        REASON_CHANGED_AFTER_LINK,
        None,
        first_entry.id,
    )
    assert snapshot_ledger_tables(db_session) == before_ledger


def test_provider_removes_matched_row_drops_link_keeps_removed_flag_and_logs(db_session, cipher, caplog):
    conn, card, _ = make_live_card(db_session, cipher)
    entry = make_entry(
        db_session, card, "-25.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5)
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page([tx("0000-tx-rm", 25.0, "2026-03-05", account=CARD_SRC)], cursor="0000-cur-01"),
        today=date(2026, 3, 6),
    )
    assert by_provider_id(db_session)["0000-tx-rm"].ledger_entry_id == entry.id

    before_ledger = snapshot_ledger_tables(db_session)
    with caplog.at_level(logging.WARNING):
        res = sync_rows(
            db_session,
            cipher,
            conn,
            page(removed=[{"transaction_id": "0000-tx-rm", "account_id": CARD_SRC}], cursor="0000-cur-02"),
            today=date(2026, 3, 7),
        )

    row = by_provider_id(db_session)["0000-tx-rm"]
    assert row.removed_at is not None
    assert (row.state, row.review_reason, row.ledger_entry_id, row.matched_at, row.hint_entry_id) == (
        "review",
        REASON_REMOVED_AFTER_LINK,
        None,
        None,
        entry.id,
    )
    assert res.match is not None and res.match.links_dropped == 1
    assert "card_feed.match_link_dropped" in caplog.text
    assert snapshot_ledger_tables(db_session) == before_ledger


# --- Payments left staged & classified ---


def test_payment_rows_are_classified_and_left_staged(db_session, cipher):
    conn, card, _ = make_live_card(db_session, cipher)
    # One-legged transfer_in (no transfer_group_id / peer leg) is never a valid payment candidate.
    make_entry(db_session, card, "200.00", kind="transfer_in", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5))
    db_session.commit()

    # Inside the 7-day grace period, unmatched payments are classified and stay staged.
    res = sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx(
                    "0000-tx-pay-pfc",
                    -200.0,
                    "2026-03-05",
                    account=CARD_SRC,
                    merchant=None,
                    name="AUTOPAY PAYMENT - THANK YOU",
                    personal_finance_category={
                        "primary": "LOAN_PAYMENTS",
                        "detailed": "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT",
                    },
                ),
                tx(
                    "0000-tx-pay-txt",
                    -150.0,
                    "2026-03-05",
                    account=CARD_SRC,
                    merchant=None,
                    name="PAYMENT RECEIVED",
                ),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 10),
    )

    stored = by_provider_id(db_session)
    for tx_id in ("0000-tx-pay-pfc", "0000-tx-pay-txt"):
        assert (stored[tx_id].state, stored[tx_id].kind, stored[tx_id].ledger_entry_id, stored[tx_id].review_reason) == (
            "staged",
            "payment",
            None,
            None,
        )
    assert res.match is not None and res.match.staged_payments == 2 and res.match.review == 0

    # Once past the 7-day grace period, unpaired payments move to review (unpaired_payment).
    after = match_connection(db_session, conn, today=date(2026, 3, 25))
    stored = by_provider_id(db_session)
    for tx_id in ("0000-tx-pay-pfc", "0000-tx-pay-txt"):
        assert (stored[tx_id].state, stored[tx_id].kind, stored[tx_id].ledger_entry_id, stored[tx_id].review_reason) == (
            "review",
            "payment",
            None,
            REASON_UNPAIRED_PAYMENT,
        )
    assert after.review == 2 and after.review_count(REASON_UNPAIRED_PAYMENT) == 2


def test_unknown_credits_go_to_review_and_never_claim_refund_while_identified_refund_matches(db_session, cipher):
    conn, card, _ = make_live_card(db_session, cipher)
    unclaimed_refund = make_entry(
        db_session, card, "45.00", kind="refund", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5),
        merchant="Quillfern Books",
    )
    matched_refund = make_entry(
        db_session, card, "19.50", kind="refund", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5),
        merchant="Quillfern Books",
    )
    db_session.commit()

    res = sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                # Positive credit with no category and no merchant/description -> unknown, must go to review, not claim.
                tx(
                    "0000-tx-unk-blank",
                    -45.0,
                    "2026-03-05",
                    account=CARD_SRC,
                    merchant=None,
                    name="",
                    personal_finance_category=None,
                ),
                # Positive credit with generic category and unrecognised text -> unknown, goes to review.
                tx(
                    "0000-tx-unk-other",
                    -45.0,
                    "2026-03-05",
                    account=CARD_SRC,
                    merchant=None,
                    name="ONLINE CREDIT 0000",
                    personal_finance_category={"primary": "OTHER", "detailed": "OTHER"},
                ),
                # Positively identified refund by explicit text even without category -> claims matched_refund.
                tx(
                    "0000-tx-id-refund",
                    -19.5,
                    "2026-03-05",
                    account=CARD_SRC,
                    merchant=None,
                    name="QUILLFERN BOOKS REFUND",
                    personal_finance_category=None,
                ),
                # Recognised payment still stays staged.
                tx(
                    "0000-tx-rec-pay",
                    -120.0,
                    "2026-03-05",
                    account=CARD_SRC,
                    merchant=None,
                    name="PAYMENT RECEIVED",
                    personal_finance_category=None,
                ),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 7),
    )

    stored = by_provider_id(db_session)
    for tx_id in ("0000-tx-unk-blank", "0000-tx-unk-other"):
        assert (
            stored[tx_id].state,
            stored[tx_id].kind,
            stored[tx_id].review_reason,
            stored[tx_id].ledger_entry_id,
            stored[tx_id].hint_entry_id,
        ) == ("review", None, REASON_AMBIGUOUS, None, None)
    assert all(r.ledger_entry_id != unclaimed_refund.id for r in stored.values())
    assert (stored["0000-tx-id-refund"].state, stored["0000-tx-id-refund"].kind, stored["0000-tx-id-refund"].ledger_entry_id) == (
        "matched",
        "refund",
        matched_refund.id,
    )
    assert (stored["0000-tx-rec-pay"].state, stored["0000-tx-rec-pay"].kind, stored["0000-tx-rec-pay"].ledger_entry_id) == (
        "staged",
        "payment",
        None,
    )
    assert res.match is not None and (res.match.matched, res.match.staged_payments, res.match.review) == (1, 1, 2)


# --- Scope in time (statement_live_from) ---


def test_rows_before_statement_live_from_become_out_of_scope_and_are_never_listed(db_session, cipher, client, today):
    today(date(2026, 3, 20))
    conn, card, _ = make_live_card(db_session, cipher, live_from=date(2026, 3, 10))
    # Matching ledger entry exists on Mar 5, before statement_live_from -> row must still become out_of_scope.
    make_entry(db_session, card, "-50.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5))
    on_live_entry = make_entry(
        db_session, card, "-60.00", kind="expense", entry_date=date(2026, 3, 10), posted_date=date(2026, 3, 10)
    )
    db_session.commit()

    res = sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-old", 50.0, "2026-03-09", account=CARD_SRC),
                tx("0000-tx-on", 60.0, "2026-03-10", account=CARD_SRC),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 20),
    )

    stored = by_provider_id(db_session)
    assert (stored["0000-tx-old"].state, stored["0000-tx-old"].ledger_entry_id) == ("out_of_scope", None)
    assert (stored["0000-tx-on"].state, stored["0000-tx-on"].ledger_entry_id) == ("matched", on_live_entry.id)
    assert res.match is not None and res.match.matched == 1

    resp = client.get("/card-feed/review", params={"include_all": "true"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["items"] == [] and body["total"] == 0 and body["counts"]["out_of_scope"] == 1


def test_pre_live_unreadable_rows_become_out_of_scope_before_review_including_include_all(
    db_session, cipher, client, today
):
    today(date(2026, 3, 20))
    conn, card, _ = make_live_card(db_session, cipher, live_from=date(2026, 3, 10))
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                # Dated unreadable rows before live_from -> out_of_scope immediately, never review.
                tx("0000-tx-old-bad-amt", "not-a-number", "2026-03-05", account=CARD_SRC),
                tx("0000-tx-old-no-ccy", 15.0, "2026-03-06", account=CARD_SRC, currency=None),
                tx("0000-tx-old-auth-only", 15.0, "not-a-date", account=CARD_SRC, authorized="2026-03-07"),
                # Undated unreadable row (no known date) -> review (unreadable).
                tx("0000-tx-nodate-bad", "not-a-number", "not-a-date", account=CARD_SRC, authorized=None),
                # In-scope unreadable row -> review (unreadable).
                tx("0000-tx-live-bad", "not-a-number", "2026-03-12", account=CARD_SRC),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 20),
    )

    stored = by_provider_id(db_session)
    for old_id in ("0000-tx-old-bad-amt", "0000-tx-old-no-ccy", "0000-tx-old-auth-only"):
        assert (stored[old_id].state, stored[old_id].review_reason) == ("out_of_scope", None)
    assert (stored["0000-tx-nodate-bad"].state, stored["0000-tx-nodate-bad"].review_reason) == ("review", "unreadable")
    assert (stored["0000-tx-live-bad"].state, stored["0000-tx-live-bad"].review_reason) == ("review", "unreadable")

    # Even if a pre-live dated unreadable row was already in state='review' in DB, review listing excludes it even
    # with include_all=true.
    run = db_session.query(FeedSyncRun).first()
    db_session.add(
        FeedTransaction(
            connection_id=conn.id,
            provider_transaction_id="0000-tx-legacy-prelive-rev",
            provider_account_id=CARD_SRC,
            pending=False,
            provider_pending=False,
            provider_date=date(2026, 3, 1),
            posted_date=date(2026, 3, 1),
            amount=None,
            currency=None,
            first_seen_run_id=run.id,
            last_seen_run_id=run.id,
            state="review",
            reason="unreadable: amount, currency",
            review_reason="unreadable",
        )
    )
    db_session.commit()

    for params in ({}, {"include_all": "true"}):
        resp = client.get("/card-feed/review", params=params)
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 2
        returned_ids = {item["id"] for item in body["items"]}
        assert returned_ids == {stored["0000-tx-nodate-bad"].id, stored["0000-tx-live-bad"].id}

    # Matcher also sweeps pre-live automatic review rows into out_of_scope.
    summary = match_connection(db_session, conn, today=date(2026, 3, 20))
    assert summary.out_of_scope == 1
    assert by_provider_id(db_session)["0000-tx-legacy-prelive-rev"].state == "out_of_scope"


def test_date_correction_across_statement_live_from_reevaluates_auto_scope_but_keeps_owner_decisions(
    db_session, cipher, client, today
):
    today(date(2026, 3, 25))
    conn, card, _ = make_live_card(db_session, cipher, live_from=date(2026, 3, 10))
    entry_moved_in = make_entry(
        db_session, card, "-55.00", kind="expense", entry_date=date(2026, 3, 12), posted_date=date(2026, 3, 12)
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                # Automatically out_of_scope (Mar 5 < Mar 10); will move to Mar 12 -> should stage & match.
                tx("0000-tx-auto-oos", 55.0, "2026-03-05", account=CARD_SRC),
                # Automatically in-scope unrecorded -> review on Mar 25; will move to Mar 5 -> should become out_of_scope.
                tx("0000-tx-auto-rev", 77.0, "2026-03-12", account=CARD_SRC),
                # Owner-decided out_of_scope & ignored rows: must NEVER be overridden when date crosses boundary.
                tx("0000-tx-owner-oos", 55.0, "2026-03-05", account=CARD_SRC),
                tx("0000-tx-owner-ign", 88.0, "2026-03-12", account=CARD_SRC),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 25),
    )

    stored = by_provider_id(db_session)
    assert stored["0000-tx-auto-oos"].state == "out_of_scope"
    assert (stored["0000-tx-auto-rev"].state, stored["0000-tx-auto-rev"].review_reason) == ("review", REASON_UNRECORDED)

    # Mark owner decisions directly (owner out_of_scope with owner reason, and owner ignored).
    db_session.execute(
        text(
            "UPDATE feed_transaction SET state = 'out_of_scope', reason = 'owner' "
            "WHERE provider_transaction_id = '0000-tx-owner-oos'"
        )
    )
    db_session.execute(
        text(
            "UPDATE feed_transaction SET state = 'ignored', reason = 'owner', review_reason = NULL "
            "WHERE provider_transaction_id = '0000-tx-owner-ign'"
        )
    )
    db_session.commit()

    # Provider corrects dates across statement_live_from in both directions.
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            modified=[
                tx("0000-tx-auto-oos", 55.0, "2026-03-12", account=CARD_SRC),
                tx("0000-tx-auto-rev", 77.0, "2026-03-05", account=CARD_SRC),
                tx("0000-tx-owner-oos", 55.0, "2026-03-12", account=CARD_SRC),
                tx("0000-tx-owner-ign", 88.0, "2026-03-05", account=CARD_SRC),
            ],
            cursor="0000-cur-02",
        ),
        today=date(2026, 3, 25),
    )

    stored = by_provider_id(db_session)
    # Automatic out_of_scope -> moved into scope -> matched!
    assert (stored["0000-tx-auto-oos"].state, stored["0000-tx-auto-oos"].ledger_entry_id) == (
        "matched",
        entry_moved_in.id,
    )
    # Automatic review -> moved before live_from -> out_of_scope!
    assert (stored["0000-tx-auto-rev"].state, stored["0000-tx-auto-rev"].review_reason) == ("out_of_scope", None)
    # Owner decisions untouched in both directions!
    assert (stored["0000-tx-owner-oos"].state, stored["0000-tx-owner-oos"].reason, stored["0000-tx-owner-oos"].ledger_entry_id) == (
        "out_of_scope",
        "owner",
        None,
    )
    assert (stored["0000-tx-owner-ign"].state, stored["0000-tx-owner-ign"].reason) == ("ignored", "owner")

    resp = client.get("/card-feed/review", params={"include_all": "true"})
    assert resp.status_code == 200 and resp.json()["items"] == [] and resp.json()["total"] == 0


def test_linked_and_decided_review_rows_respect_statement_live_from_both_directions(
    db_session, cipher, client, today
):
    today(date(2026, 3, 25))
    conn, card, _ = make_live_card(db_session, cipher, live_from=date(2026, 3, 10))
    linked_entry = make_entry(
        db_session, card, "-45.00", kind="expense", entry_date=date(2026, 3, 12), posted_date=date(2026, 3, 12)
    )
    db_session.commit()

    # Initial sync: linked row matches on Mar 12; second row is unrecorded -> owner marks it ignored.
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-linked-cut", 45.0, "2026-03-12", account=CARD_SRC),
                tx("0000-tx-decided-cut", 62.0, "2026-03-12", account=CARD_SRC),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 25),
    )
    assert by_provider_id(db_session)["0000-tx-linked-cut"].ledger_entry_id == linked_entry.id

    db_session.execute(
        text(
            "UPDATE feed_transaction SET state = 'ignored', reason = 'owner', review_reason = NULL "
            "WHERE provider_transaction_id = '0000-tx-decided-cut'"
        )
    )
    db_session.commit()

    # Provider turns the owner-ignored row pending again -> review with changed_after_decision preserving decision.
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            modified=[tx("0000-tx-decided-cut", 62.0, "2026-03-12", account=CARD_SRC, pending=True)],
            cursor="0000-cur-02",
        ),
        today=date(2026, 3, 25),
    )
    decided_before = by_provider_id(db_session)["0000-tx-decided-cut"]
    assert (decided_before.state, decided_before.review_reason) == ("review", "changed_after_decision")
    assert decided_before.reason is not None and "was ignored: owner" in decided_before.reason
    decided_reason_text = decided_before.reason

    # Direction 1: provider moves both dates before statement_live_from (Mar 12 -> Mar 5).
    # Link drops with old hint preserved; owner decision stays stored; neither row is listed (include_all included).
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            modified=[
                tx("0000-tx-linked-cut", 45.0, "2026-03-05", account=CARD_SRC),
                tx("0000-tx-decided-cut", 62.0, "2026-03-05", account=CARD_SRC, pending=False),
            ],
            cursor="0000-cur-03",
        ),
        today=date(2026, 3, 25),
    )
    stored = by_provider_id(db_session)
    row_linked = stored["0000-tx-linked-cut"]
    row_decided = stored["0000-tx-decided-cut"]
    assert (
        row_linked.state,
        row_linked.review_reason,
        row_linked.ledger_entry_id,
        row_linked.hint_entry_id,
        row_linked.posted_date,
    ) == ("review", REASON_CHANGED_AFTER_LINK, None, linked_entry.id, date(2026, 3, 5))
    assert (
        row_decided.state,
        row_decided.review_reason,
        row_decided.reason,
        row_decided.posted_date,
    ) == ("review", "changed_after_decision", decided_reason_text, date(2026, 3, 5))

    for params in ({}, {"include_all": "true"}):
        resp = client.get("/card-feed/review", params=params)
        assert resp.status_code == 200
        body = resp.json()
        assert body["items"] == [] and body["total"] == 0

    # Direction 2: provider corrects both dates back on/after statement_live_from (Mar 5 -> Mar 12).
    # Both rows reappear in the listing with their old hint and owner decision unchanged.
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            modified=[
                tx("0000-tx-linked-cut", 45.0, "2026-03-12", account=CARD_SRC),
                tx("0000-tx-decided-cut", 62.0, "2026-03-12", account=CARD_SRC, pending=False),
            ],
            cursor="0000-cur-04",
        ),
        today=date(2026, 3, 25),
    )
    stored = by_provider_id(db_session)
    row_linked = stored["0000-tx-linked-cut"]
    row_decided = stored["0000-tx-decided-cut"]
    assert (
        row_linked.state,
        row_linked.review_reason,
        row_linked.ledger_entry_id,
        row_linked.hint_entry_id,
        row_linked.posted_date,
    ) == ("review", REASON_CHANGED_AFTER_LINK, None, linked_entry.id, date(2026, 3, 12))
    assert (
        row_decided.state,
        row_decided.review_reason,
        row_decided.reason,
        row_decided.posted_date,
    ) == ("review", "changed_after_decision", decided_reason_text, date(2026, 3, 12))

    for params in ({}, {"include_all": "true"}):
        resp = client.get("/card-feed/review", params=params)
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 2
        items_by_id = {item["id"]: item for item in body["items"]}
        assert set(items_by_id) == {row_linked.id, row_decided.id}
        assert (items_by_id[row_linked.id]["reason"], items_by_id[row_linked.id]["hint_entry_id"]) == (
            REASON_CHANGED_AFTER_LINK,
            linked_entry.id,
        )
        assert (items_by_id[row_decided.id]["reason"], items_by_id[row_decided.id]["hint_entry_id"]) == (
            "changed_after_decision",
            None,
        )


# --- Grace period: day 5 match vs day 8 unrecorded ---


def test_grace_period_day_5_entry_is_matched_and_day_8_unrecorded_opens_review(db_session, cipher):
    conn, card, _ = make_live_card(db_session, cipher)
    # Two unrecorded charges posted on Mar 1.
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-late-entry", 17.0, "2026-03-01", account=CARD_SRC, merchant="Day Five Cafe"),
                tx("0000-tx-missing", 29.0, "2026-03-01", account=CARD_SRC, merchant="Unrecorded Shop"),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 4),  # day 3: both stay staged
    )
    stored = by_provider_id(db_session)
    assert (stored["0000-tx-late-entry"].state, stored["0000-tx-missing"].state) == ("staged", "staged")

    # On day 5 (Mar 6), the owner records the first charge; matching matches it and leaves the second staged.
    arrived = make_entry(
        db_session, card, "-17.00", kind="expense", entry_date=date(2026, 3, 1), posted_date=date(2026, 3, 1)
    )
    db_session.commit()
    day5 = match_connection(db_session, conn, today=date(2026, 3, 6))
    stored = by_provider_id(db_session)
    assert (day5.matched, day5.staged, day5.review) == (1, 1, 0)
    assert (stored["0000-tx-late-entry"].state, stored["0000-tx-late-entry"].ledger_entry_id) == ("matched", arrived.id)
    assert stored["0000-tx-missing"].state == "staged"

    # On day 6 (Mar 7), still staged.
    day6 = match_connection(db_session, conn, today=date(2026, 3, 7))
    assert (day6.staged, day6.review) == (1, 0)
    assert by_provider_id(db_session)["0000-tx-missing"].state == "staged"

    # On day 8 (Mar 9), still nothing -> review (unrecorded).
    day8 = match_connection(db_session, conn, today=date(2026, 3, 9))
    row = by_provider_id(db_session)["0000-tx-missing"]
    assert (day8.review, day8.review_count(REASON_UNRECORDED)) == (1, 1)
    assert (row.state, row.review_reason, row.ledger_entry_id, row.hint_entry_id) == (
        "review",
        REASON_UNRECORDED,
        None,
        None,
    )


# --- One-to-one claim & new connection with all-new provider ids ---


def test_one_to_one_claim_prevents_double_claiming_same_entry(db_session, cipher):
    conn, card, _ = make_live_card(db_session, cipher)
    entry = make_entry(
        db_session, card, "-9.50", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5)
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-dup-1", 9.5, "2026-03-05", account=CARD_SRC),
                tx("0000-tx-dup-2", 9.5, "2026-03-05", account=CARD_SRC),
            ],
            cursor="0000-cur-01",
        ),
        today=date(2026, 3, 6),
    )

    stored = by_provider_id(db_session)
    assert (stored["0000-tx-dup-1"].state, stored["0000-tx-dup-1"].ledger_entry_id) == ("matched", entry.id)
    assert (stored["0000-tx-dup-2"].state, stored["0000-tx-dup-2"].ledger_entry_id) == ("staged", None)

    # The partial unique index also prevents a second active claim at the DB level.
    stored["0000-tx-dup-2"].state = "matched"
    stored["0000-tx-dup-2"].ledger_entry_id = entry.id
    with pytest.raises(IntegrityError, match="ux_feed_transaction_ledger_entry"):
        db_session.flush()
    db_session.rollback()


def test_new_connection_with_all_new_provider_ids_matches_by_content_and_creates_nothing(db_session, cipher):
    conn1, card, acc1 = make_live_card(db_session, cipher, label="Old Item", source_account_id=CARD_SRC)
    entry = make_entry(
        db_session, card, "-73.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5)
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn1,
        page([tx("0000-tx-old-item", 73.0, "2026-03-05", account=CARD_SRC)], cursor="0000-cur-01"),
        today=date(2026, 3, 6),
    )
    assert by_provider_id(db_session, conn1.id)["0000-tx-old-item"].ledger_entry_id == entry.id

    # Replace with a new Item pointing at the same ledger card account with a handover date.
    acc1.enabled = False
    conn1.status = "disabled"
    db_session.commit()
    conn2, _, acc2 = make_live_card(
        db_session,
        cipher,
        label="New Item",
        source_account_id=CARD_SRC_2,
        ledger_account=card,
    )
    acc2.handover_date = date(2026, 3, 1)
    db_session.commit()
    before_ledger = snapshot_ledger_tables(db_session)

    sync_rows(
        db_session,
        cipher,
        conn2,
        page([tx("0000-tx-new-item", 73.0, "2026-03-05", account=CARD_SRC_2)], cursor="0000-cur-02"),
        today=date(2026, 3, 6),
    )

    row2 = by_provider_id(db_session, conn2.id)["0000-tx-new-item"]
    assert (row2.state, row2.ledger_entry_id) == ("resent_from_previous", None)
    assert snapshot_ledger_tables(db_session) == before_ledger


# --- CLI match & --dry-run ---


def test_cli_match_dry_run_writes_nothing_and_prints_only_counts(db_session, pg_engine, cipher, run_cli):
    conn, card, _ = make_live_card(db_session, cipher)
    run = FeedSyncRun(connection_id=conn.id)
    db_session.add(run)
    db_session.flush()
    e_exact = make_entry(
        db_session, card, "-15.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5)
    )
    e_near = make_entry(
        db_session, card, "-50.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5)
    )
    db_session.add_all(
        [
            FeedTransaction(
                connection_id=conn.id,
                provider_transaction_id="0000-tx-dry-exact",
                provider_account_id=CARD_SRC,
                pending=False,
                provider_pending=False,
                provider_date=date(2026, 3, 5),
                posted_date=date(2026, 3, 5),
                amount=Decimal("-15.00"),
                currency="USD",
                merchant="Secret Dryrun Merchant",
                description="SECRET DRYRUN 15.00",
                first_seen_run_id=run.id,
                last_seen_run_id=run.id,
                state="staged",
            ),
            FeedTransaction(
                connection_id=conn.id,
                provider_transaction_id="0000-tx-dry-near",
                provider_account_id=CARD_SRC,
                pending=False,
                provider_pending=False,
                provider_date=date(2026, 3, 5),
                posted_date=date(2026, 3, 5),
                amount=Decimal("-50.50"),
                currency="USD",
                merchant="Another Secret Shop",
                description="ANOTHER SECRET 50.50",
                first_seen_run_id=run.id,
                last_seen_run_id=run.id,
                state="staged",
            ),
        ]
    )
    db_session.commit()

    before_ledger = snapshot_ledger_tables(db_session)
    # No Plaid credentials or source needed for CLI match.
    out = io.StringIO()
    code = cli.main(
        ["match", "--connection", str(conn.id), "--dry-run"],
        db_factory=sessionmaker(bind=pg_engine, autoflush=False),
        environ={},
        today=date(2026, 3, 10),
        out=out,
    )
    text_out = out.getvalue()

    assert code == 0
    assert text_out.splitlines()[0].startswith(f"database: {pg_engine.url.database} @ ")
    assert f"connection {conn.id}: dry_run matched=1 staged=0 staged_payments=0 out_of_scope=0 review=1 links_dropped=0" in text_out
    assert "near=1" in text_out
    for hidden in ("Secret", "50.50", "15.00", "0000-tx-dry-exact", "0000-tx-dry-near"):
        assert hidden not in text_out

    # Dry-run rolled back completely: both feed rows stay staged and untouched.
    stored = by_provider_id(db_session)
    assert all(r.state == "staged" and r.ledger_entry_id is None and r.hint_entry_id is None for r in stored.values())
    assert snapshot_ledger_tables(db_session) == before_ledger

    # Real run commits only feed_transaction match columns and leaves ledger tables untouched.
    code2, text_out2 = run_cli("match", "--connection", str(conn.id), today=date(2026, 3, 10))
    assert code2 == 0 and f"connection {conn.id}: ok matched=1" in text_out2
    stored = by_provider_id(db_session)
    assert (stored["0000-tx-dry-exact"].state, stored["0000-tx-dry-exact"].ledger_entry_id) == ("matched", e_exact.id)
    assert (stored["0000-tx-dry-near"].state, stored["0000-tx-dry-near"].review_reason, stored["0000-tx-dry-near"].hint_entry_id) == (
        "review",
        REASON_NEAR,
        e_near.id,
    )
    assert snapshot_ledger_tables(db_session) == before_ledger


# --- Full match run leaves every ledger table unchanged ---


def test_full_match_run_leaves_all_ledger_tables_unchanged(db_session, cipher, dirty_on):
    """Full sync + match pass with both a hash snapshot and temporary BEFORE INSERT/UPDATE/DELETE statement triggers
    that abort any write (identical rewrites included) across every non-feed table in the database.

    Tables covered by both the snapshot and the write guard (44 tables):
    account, account_group, account_logo_image, account_statement, budget, category, counterparty, coverage_dirty,
    debt_state_event, einvoice, einvoice_item, einvoice_link, einvoice_seller_mute, entry_group, entry_reward_rule,
    fx_rate, import_run, ingest_run, installment_plan_map, ledger_entry, line_lineage, policy_budget, preference,
    project, reconciliation_action, reconciliation_audit, reconciliation_case, reconciliation_owner_rule,
    reconciliation_proposal, reconciliation_settings, reward_accrual, reward_rule, saved_report, schedule_definition,
    schedule_instance, settlement_booking, settlement_booking_item, statement_auto_pay, statement_coverage,
    statement_event, statement_file, statement_line, statement_revision, statement_source.
    """
    actual_public_tables = set(
        db_session.execute(
            text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
            )
        ).scalars().all()
    )
    assert set(LEDGER_SNAPSHOT_TABLES) == actual_public_tables - FEED_TABLES - {"alembic_version"}

    conn, card, _ = make_live_card(db_session, cipher, live_from=date(2026, 3, 1))
    e_exact = make_entry(
        db_session, card, "-20.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5),
        merchant="Quillfern Books",
    )
    make_entry(db_session, card, "-40.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5))
    make_entry(db_session, card, "-40.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5))
    make_entry(db_session, card, "-80.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5))
    make_entry(db_session, card, "12.00", kind="refund", entry_date=date(2026, 3, 6), posted_date=date(2026, 3, 6))
    _make_split_group(
        db_session,
        card,
        [(card, "-60.00", "expense"), (card, "-40.00", "receivable")],
        entry_date=date(2026, 3, 5),
    )
    db_session.commit()

    # Seed statement, revision, event, line, coverage, and reconciliation rows so every statement table is populated.
    r = ing.create_worker_run(db_session, trigger="timer", initiator_hint=None, mode="live")
    run_pair = ing.claim_run(db_session, r.id, label="worker")
    _stmt, stmt_lines, rev_res = _submit(
        db_session,
        run_pair,
        card,
        [_line(1, date(2026, 3, 5), "QUILLFERN BOOKS", "20.00")],
        period=(date(2026, 3, 1), date(2026, 3, 31)),
    )

    before = snapshot_ledger_tables(db_session)
    dirty_count_before = db_session.scalar(select(func.count()).select_from(CoverageDirty))
    dirty_rows_before = {
        (kind, row_id)
        for kind, row_id in db_session.execute(select(CoverageDirty.kind, CoverageDirty.row_id)).all()
    }

    with _forbid_writes_on(db_session):
        # Verify the guard itself rejects identical rewrites and DML across ledger, statement, and reconciliation tables.
        for sql, params in (
            ("UPDATE ledger_entry SET amount = amount WHERE id = :id", {"id": e_exact.id}),
            ("UPDATE statement_line SET flow_amount = flow_amount WHERE id = :id", {"id": stmt_lines[0].id}),
            ("UPDATE statement_revision SET revision = revision WHERE id = :id", {"id": rev_res.revision.id}),
            ("UPDATE statement_event SET status = status WHERE id = :id", {"id": stmt_lines[0].event_id}),
            ("DELETE FROM reconciliation_case WHERE false", {}),
            ("DELETE FROM coverage_dirty WHERE false", {}),
        ):
            with pytest.raises(DBAPIError, match="card feed write guard"):
                with db_session.begin_nested():
                    db_session.execute(text(sql), params)

        res = sync_rows(
            db_session,
            cipher,
            conn,
            page(
                [
                    tx("0000-tx-old", 10.0, "2026-02-20", account=CARD_SRC),
                    tx("0000-tx-exact", 20.0, "2026-03-05", account=CARD_SRC),
                    tx("0000-tx-whole", 100.0, "2026-03-05", account=CARD_SRC, merchant="Shared Bistro"),
                    tx("0000-tx-amb", 40.0, "2026-03-05", account=CARD_SRC),
                    tx("0000-tx-near", 80.5, "2026-03-05", account=CARD_SRC),
                    tx("0000-tx-ref", -12.0, "2026-03-06", account=CARD_SRC),
                    tx(
                        "0000-tx-unk-cred",
                        -18.0,
                        "2026-03-06",
                        account=CARD_SRC,
                        merchant=None,
                        name="",
                        personal_finance_category=None,
                    ),
                    tx("0000-tx-unrec", 99.0, "2026-03-01", account=CARD_SRC),
                    tx("0000-tx-pay", -300.0, "2026-03-06", account=CARD_SRC, merchant=None, name="PAYMENT RECEIVED"),
                    tx("0000-tx-pend", 15.0, "2026-03-10", account=CARD_SRC, pending=True),
                ],
                cursor="0000-cur-01",
            ),
            today=date(2026, 3, 12),
        )
        match_connection(db_session, conn, today=date(2026, 3, 12))
        match_connection(db_session, conn, dry_run=True, today=date(2026, 3, 12))

    assert res.match is not None
    assert (res.match.matched, res.match.staged_payments, res.match.review) == (3, 1, 4)
    assert by_provider_id(db_session)["0000-tx-old"].state == "out_of_scope"
    assert snapshot_ledger_tables(db_session) == before
    assert db_session.scalar(select(func.count()).select_from(CoverageDirty)) == dirty_count_before
    dirty_rows_after = {
        (kind, row_id)
        for kind, row_id in db_session.execute(select(CoverageDirty.kind, CoverageDirty.row_id)).all()
    }
    assert dirty_rows_after == dirty_rows_before


# --- Read-only GET /card-feed/review route ---


def test_review_route_default_90_days_vs_all_filters_pagination_and_redaction(db_session, cipher, client, today):
    now_day = date(2026, 6, 15)
    today(now_day)
    conn, card, _ = make_live_card(
        db_session, cipher, account_name="Vellmoor Gold", mask="00009", live_from=date(2026, 1, 1)
    )
    e_near = make_entry(
        db_session, card, "-50.00", kind="expense", entry_date=date(2026, 6, 1), posted_date=date(2026, 6, 1)
    )
    make_entry(db_session, card, "-30.00", kind="expense", entry_date=date(2026, 6, 2), posted_date=date(2026, 6, 2))
    make_entry(db_session, card, "-30.00", kind="expense", entry_date=date(2026, 6, 2), posted_date=date(2026, 6, 2))
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                # Older than 90 days from 2026-06-15 (cutoff = 2026-03-17): 2026-02-01 unrecorded -> review
                tx("0000-tx-ancient-rev", 18.0, "2026-02-01", account=CARD_SRC, merchant="Old Bakery"),
                # Inside 90 days: near (Jun 1), ambiguous (Jun 2), unrecorded (May 10), payment (Jun 10), out_of_scope (2025-12-20)
                tx("0000-tx-near", 50.5, "2026-06-01", account=CARD_SRC, authorized="2026-05-31", merchant="Quillfern Books"),
                tx("0000-tx-amb", 30.0, "2026-06-02", account=CARD_SRC, merchant="Harbor Cafe"),
                tx("0000-tx-unrec", 22.0, "2026-05-10", account=CARD_SRC, merchant="North Pier"),
                tx("0000-tx-pay", -250.0, "2026-06-10", account=CARD_SRC, merchant=None, name="PAYMENT RECEIVED"),
                tx("0000-tx-oos", 9.0, "2025-12-20", account=CARD_SRC, merchant="Before Live"),
            ],
            cursor="0000-cur-01",
        ),
        today=now_day,
    )

    # Default 90-day window excludes 2026-02-01 review item; newest first: Jun 2, Jun 1, May 10.
    resp = client.get("/card-feed/review")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["total"], body["limit"], body["offset"]) == (3, 50, 0)
    assert [(i["posted_date"], i["reason"], i["hint_entry_id"]) for i in body["items"]] == [
        ("2026-06-02", REASON_AMBIGUOUS, None),
        ("2026-06-01", REASON_NEAR, e_near.id),
        ("2026-05-10", REASON_UNRECORDED, None),
    ]
    near_item = body["items"][1]
    assert near_item["account_label"] == "Vellmoor Gold"
    assert near_item["account_mask"] == "00009"
    assert near_item["authorized_date"] == "2026-05-31"
    assert Decimal(near_item["amount"]) == Decimal("-50.5000")
    assert near_item["currency"] == "USD"
    assert near_item["merchant"] == "Quillfern Books"
    assert body["counts"]["staged_payments"] == 1
    assert body["counts"]["review"] == 4
    assert body["counts"]["out_of_scope"] == 1

    # Redaction: never raw payloads, tokens, or provider transaction/account ids.
    raw_text = resp.text
    for forbidden in (
        ACCESS_TOKEN,
        "0000-tx-near",
        CARD_SRC,
        "0000-item-invented-01",
        "access_token",
        "provider_transaction_id",
        "provider_account_id",
        "pending_transaction_id",
    ):
        assert forbidden not in raw_text

    # include_all=true returns the older-than-90-days review item too, still never out_of_scope.
    resp_all = client.get("/card-feed/review", params={"include_all": "true"})
    assert resp_all.status_code == 200
    all_body = resp_all.json()
    assert all_body["total"] == 4
    assert [i["posted_date"] for i in all_body["items"]] == ["2026-06-02", "2026-06-01", "2026-05-10", "2026-02-01"]
    assert all(i["merchant"] != "Before Live" for i in all_body["items"])

    # Filter by reason.
    resp_near = client.get("/card-feed/review", params={"reason": REASON_NEAR})
    assert resp_near.status_code == 200
    assert resp_near.json()["total"] == 1 and resp_near.json()["items"][0]["hint_entry_id"] == e_near.id

    # Pagination (limit / offset).
    page1 = client.get("/card-feed/review", params={"include_all": "true", "limit": 2, "offset": 0}).json()
    page2 = client.get("/card-feed/review", params={"include_all": "true", "limit": 2, "offset": 2}).json()
    assert (page1["total"], len(page1["items"]), page1["limit"], page1["offset"]) == (4, 2, 2, 0)
    assert (page2["total"], len(page2["items"]), page2["limit"], page2["offset"]) == (4, 2, 2, 2)
    assert [i["id"] for i in page1["items"]] + [i["id"] for i in page2["items"]] == [i["id"] for i in all_body["items"]]


def test_review_route_enforces_read_scope(db_session, client, monkeypatch):
    monkeypatch.setenv(auth.TOKENS_ENV, "rd:0000-rd-tok,web:0000-web-tok,wk:0000-wk-tok")
    monkeypatch.setenv(auth.SCOPES_ENV, "rd=read; web=legacy; wk=ingest")

    assert client.get("/card-feed/review").status_code == 401
    assert client.get("/card-feed/review", headers={"Authorization": "Bearer 0000-wk-tok"}).status_code == 403
    assert client.get("/card-feed/review", headers={"Authorization": "Bearer 0000-rd-tok"}).status_code == 200
    assert client.get("/card-feed/review", headers={"Authorization": "Bearer 0000-web-tok"}).status_code == 200


def test_disabled_or_non_credit_accounts_are_skipped_by_matcher(db_session, cipher, run_cli):
    conn, card, feed_acc = make_live_card(db_session, cipher, enabled=False)
    run = FeedSyncRun(connection_id=conn.id)
    db_session.add(run)
    db_session.flush()
    make_entry(db_session, card, "-15.00", kind="expense", entry_date=date(2026, 3, 5), posted_date=date(2026, 3, 5))
    db_session.add(
        FeedTransaction(
            connection_id=conn.id,
            provider_transaction_id="0000-tx-dis",
            provider_account_id=CARD_SRC,
            pending=False,
            provider_pending=False,
            provider_date=date(2026, 3, 5),
            posted_date=date(2026, 3, 5),
            amount=Decimal("-15.00"),
            currency="USD",
            first_seen_run_id=run.id,
            last_seen_run_id=run.id,
            state="staged",
        )
    )
    db_session.commit()

    summary = match_connection(db_session, conn, today=date(2026, 3, 20))
    assert (summary.matched, summary.review, summary.staged) == (0, 0, 0)
    assert by_provider_id(db_session)["0000-tx-dis"].state == "staged"

    # Even if enabled=True with a stale non-credit type, matcher skips it.
    db_session.execute(
        text("UPDATE feed_connection_account SET enabled = true, type = 'depository' WHERE id = :id"),
        {"id": feed_acc.id},
    )
    db_session.commit()
    summary2 = match_connection(db_session, conn, today=date(2026, 3, 20))
    assert (summary2.matched, summary2.review, summary2.staged) == (0, 0, 0)
    assert by_provider_id(db_session)["0000-tx-dis"].state == "staged"

    code, text_out = run_cli("match", "--connection", "99999")
    assert code == 2 and "connection 99999 not found" in text_out
