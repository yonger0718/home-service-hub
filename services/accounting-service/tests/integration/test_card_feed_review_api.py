"""Card feed review API integration tests (decisions 1-12).

Every account, merchant, amount, date (in 2031), and identifier (prefix ``0000``) here is invented. No network.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import date
from decimal import Decimal

import pytest
from shared_lib.plaid_link.cipher import TokenCipher, generate_key_file
from sqlalchemy import event, func, select

from app import auth
from app.models import (
    Category,
    FeedSyncRun,
    FeedTransaction,
    LedgerEntry,
    RewardAccrual,
    RewardRule,
)
from app.services import entry_write_service as ews
from app.services import reward_engine, reward_posting
from app.services.card_feed.matcher import (
    REASON_AMBIGUOUS,
    REASON_CHANGED_AFTER_LINK,
    REASON_NEAR,
    REASON_REMOVED_AFTER_LINK,
    REASON_UNRECORDED,
)
from app.services.entry_write_service import write_rule_links
from tests.card_feed_fakes import page, tx
from tests.helpers import make_account, make_entry
from tests.integration.statement_fixtures import (  # noqa: F401  (run is a pytest fixture)
    _active,
    _cases,
    _line,
    _submit,
    run,
)
from tests.integration.test_card_feed_match import (
    CARD_SRC,
    CARD_SRC_2,
    _forbid_writes_on,
    by_provider_id,
    make_live_card,
    snapshot_ledger_tables,
    sync_rows,
)

LIVE_2031 = date(2031, 1, 1)
TODAY_2031 = date(2031, 3, 25)


@pytest.fixture()
def cipher(tmp_path):
    key = tmp_path / "feed.key"
    generate_key_file(str(key))
    return TokenCipher.from_key_file(str(key))


@pytest.fixture(autouse=True)
def review_api_loggers(monkeypatch):
    for name in (
        "app.services.card_feed.actions",
        "app.services.card_feed.matcher",
        "app.services.card_feed.sync",
    ):
        monkeypatch.setattr(logging.getLogger(name), "disabled", False)


def _payment_tx(tx_id: str, amount: float, day: str, *, account: str = CARD_SRC, currency: str = "USD") -> dict:
    return tx(
        tx_id,
        -abs(amount),
        day,
        account=account,
        merchant=None,
        name="AUTOPAY PAYMENT - THANK YOU",
        currency=currency,
        personal_finance_category={
            "primary": "LOAN_PAYMENTS",
            "detailed": "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT",
        },
    )


def _credit_tx(
    tx_id: str,
    amount: float,
    day: str,
    *,
    account: str = CARD_SRC,
    authorized: str | None = None,
    merchant: str | None = None,
    name: str = "STATEMENT CREDIT 0000",
    currency: str = "USD",
    category: dict | None = None,
) -> dict:
    return tx(
        tx_id,
        -abs(amount),
        day,
        account=account,
        authorized=authorized,
        merchant=merchant,
        name=name,
        currency=currency,
        personal_finance_category=category,
    )


def _count_queries(engine):
    queries: list[str] = []

    def _listener(_conn, _cursor, statement, _parameters, _context, _executemany):
        queries.append(statement)

    class _Counter:
        def __enter__(self):
            event.listen(engine, "before_cursor_execute", _listener)
            return queries

        def __exit__(self, *_exc):
            event.remove(engine, "before_cursor_execute", _listener)

    return _Counter()


def _parse_existing_credit(resp) -> list[dict]:
    assert resp.status_code == 409, resp.text
    code, sep, detail = resp.json()["message"].partition(": ")
    assert code == "existing_credit" and sep == ": ", resp.text
    body = json.loads(detail)
    assert isinstance(body.get("entries"), list)
    return body["entries"]


# --- Decision 1: candidates shape, ordering, cap at 5, refundable_amount, and batching ---


def test_candidates_shape_ordering_cap_and_refundable_amount(db_session, cipher, client, today):
    today(TODAY_2031)
    conn, card, _ = make_live_card(
        db_session, cipher, account_name="0000 Amex Gold", currency="USD", live_from=LIVE_2031
    )

    # Create 7 near/exact candidates for a -$100.00 purchase on 2031-03-10 (authorized 2031-03-09):
    # - 1 claimed exact entry (must be excluded!)
    # - 2 unclaimed exact entries (so feed row lands in review as ambiguous)
    # - 5 unclaimed near entries at different deltas/distances (so total unclaimed = 7 -> capped at 5)
    e_claimed = make_entry(
        db_session, card, "-100.00", kind="expense", entry_date=date(2031, 3, 9), posted_date=date(2031, 3, 10),
        name="Claimed Book", merchant="Quillfern Books",
    )
    e_exact_best = make_entry(
        db_session, card, "-100.00", kind="expense", entry_date=date(2031, 3, 9), posted_date=date(2031, 3, 10),
        name="Quillfern Books", merchant="Quillfern Books",
    )
    # Partial refund of $30.00 on e_exact_best -> refundable_amount should be $70.00.
    make_entry(
        db_session, card, "30.00", kind="refund", entry_date=date(2031, 3, 12), posted_date=date(2031, 3, 12),
        refunds_entry_id=e_exact_best.id,
    )
    e_exact_second = make_entry(
        db_session, card, "-100.00", kind="receivable", entry_date=date(2031, 3, 11), posted_date=date(2031, 3, 11),
        name="Split Lunch", merchant="Other Place",
    )
    e_near_fx = make_entry(
        db_session, card, "-99.50", kind="expense", entry_date=date(2031, 3, 9), posted_date=date(2031, 3, 10),
        name="Tokyo Book", merchant="Quillfern Books",
        original_amount=Decimal("-15000"), original_currency="JPY",
    )
    e_near_2 = make_entry(
        db_session, card, "-99.20", kind="expense", entry_date=date(2031, 3, 9), posted_date=date(2031, 3, 10),
        name="Near Two", merchant="Corner Shop",
    )
    e_near_3 = make_entry(
        db_session, card, "-99.10", kind="expense", entry_date=date(2031, 3, 9), posted_date=date(2031, 3, 10),
        name="Near Three", merchant="Corner Shop",
    )
    e_near_4 = make_entry(
        db_session, card, "-98.80", kind="expense", entry_date=date(2031, 3, 8), posted_date=date(2031, 3, 8),
        name="Near Four", merchant="Corner Shop",
    )
    e_near_5 = make_entry(
        db_session, card, "-98.50", kind="expense", entry_date=date(2031, 3, 8), posted_date=date(2031, 3, 8),
        name="Near Five", merchant="Corner Shop",
    )
    # Claim e_claimed via a matched feed row.
    run_row = FeedSyncRun(connection_id=conn.id)
    db_session.add(run_row)
    db_session.flush()
    db_session.add(
        FeedTransaction(
            connection_id=conn.id,
            provider_transaction_id="0000-tx-already-claimed",
            provider_account_id=CARD_SRC,
            pending=False,
            provider_pending=False,
            provider_date=date(2031, 3, 10),
            posted_date=date(2031, 3, 10),
            amount=Decimal("-100.00"),
            currency="USD",
            first_seen_run_id=run_row.id,
            last_seen_run_id=run_row.id,
            state="matched",
            kind="purchase",
            ledger_entry_id=e_claimed.id,
        )
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx(
                    "0000-tx-cand-order",
                    100.0,
                    "2031-03-10",
                    authorized="2031-03-09",
                    account=CARD_SRC,
                    merchant="Quillfern Books",
                    name="QUILLFERN BOOKS 0000",
                )
            ],
            cursor="0000-cur-01",
        ),
        today=TODAY_2031,
    )
    review_row = by_provider_id(db_session)["0000-tx-cand-order"]
    assert review_row.state == "review" and review_row.review_reason == REASON_AMBIGUOUS

    resp = client.get("/card-feed/review")
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert len(items) == 1
    cands = items[0]["candidates"]
    assert len(cands) == 5

    cand_ids = [c["entry_id"] for c in cands]
    assert e_claimed.id not in cand_ids
    # Exact matches first (better date/merchant first), then near matches sorted by amount delta.
    assert cand_ids == [e_exact_best.id, e_exact_second.id, e_near_fx.id, e_near_2.id, e_near_3.id]
    assert e_near_4.id not in cand_ids and e_near_5.id not in cand_ids

    first = cands[0]
    assert first["entry_id"] == e_exact_best.id
    assert first["entry_date"] == "2031-03-09"
    assert first["posted_date"] == "2031-03-10"
    assert first["name"] == "Quillfern Books"
    assert first["merchant"] == "Quillfern Books"
    assert Decimal(first["amount"]) == Decimal("-100.0000")
    assert first["currency"] == "USD"
    assert first["original_amount"] is None and first["original_currency"] is None
    assert first["kind"] == "expense"
    assert Decimal(first["refundable_amount"]) == Decimal("70.0000")
    assert first["day_diff"] == 0
    assert Decimal(first["amount_diff"]) == Decimal("0.0000")

    second = cands[1]
    assert second["kind"] == "receivable"
    assert second["refundable_amount"] is None
    assert second["day_diff"] == 2  # 2031-03-11 minus bank date 2031-03-09
    assert Decimal(second["amount_diff"]) == Decimal("0.0000")

    third = cands[2]
    assert Decimal(third["original_amount"]) == Decimal("-15000.0000")
    assert third["original_currency"] == "JPY"
    assert Decimal(third["amount_diff"]) == Decimal("0.5000")  # -99.50 - (-100.00) = +0.50

    # Non-review states (matched, ignored) return empty candidates list.
    matched_resp = client.get("/card-feed/review", params={"state": "matched"})
    assert matched_resp.status_code == 200
    assert all(i["candidates"] == [] for i in matched_resp.json()["items"])


def test_review_list_batch_loads_candidates_in_fixed_queries(db_session, pg_engine, cipher, client, today):
    today(TODAY_2031)
    conn, card, _ = make_live_card(
        db_session, cipher, account_name="0000 Batch Card", currency="USD", live_from=LIVE_2031
    )

    def _seed_batch(start_idx: int, count: int, cursor: str):
        txs = []
        for idx in range(start_idx, start_idx + count):
            amt = Decimal("40.00") + Decimal(idx)
            # Near entry (amount differs by $0.40) so every row lands in review with a candidate.
            exp = make_entry(
                db_session,
                card,
                f"-{amt - Decimal('0.40')}",
                kind="expense",
                entry_date=date(2031, 3, 1 + (idx % 20)),
                posted_date=date(2031, 3, 1 + (idx % 20)),
                merchant=f"Batch Shop {idx}",
            )
            if idx % 2 == 0:
                make_entry(
                    db_session,
                    card,
                    "5.00",
                    kind="refund",
                    entry_date=date(2031, 3, 22),
                    posted_date=date(2031, 3, 22),
                    refunds_entry_id=exp.id,
                )
            txs.append(
                tx(
                    f"0000-tx-batch-{idx:02d}",
                    float(amt),
                    date(2031, 3, 1 + (idx % 20)).isoformat(),
                    account=CARD_SRC,
                    merchant=f"Batch Shop {idx}",
                )
            )
        db_session.commit()
        sync_rows(db_session, cipher, conn, page(txs, cursor=cursor), today=TODAY_2031)

    _seed_batch(0, 3, "0000-cur-b1")
    with _count_queries(pg_engine) as q_small:
        r_small = client.get("/card-feed/review", params={"limit": 50})
    assert r_small.status_code == 200 and len(r_small.json()["items"]) == 3
    assert all(len(item["candidates"]) >= 1 for item in r_small.json()["items"])

    _seed_batch(3, 12, "0000-cur-b2")
    with _count_queries(pg_engine) as q_large:
        r_large = client.get("/card-feed/review", params={"limit": 50})
    assert r_large.status_code == 200 and len(r_large.json()["items"]) == 15
    assert all(len(item["candidates"]) >= 1 for item in r_large.json()["items"])

    # Query count does NOT scale with item count (fixed number of queries).
    assert len(q_large) == len(q_small), f"3 items: {len(q_small)} queries, 15 items: {len(q_large)} queries"
    assert len(q_large) <= 15


# --- Decision 2: reason groups, cross-page group_counts, and group filter ---


def test_reason_groups_cross_page_group_counts_and_filter(db_session, cipher, client, today):
    today(TODAY_2031)
    conn, card, _ = make_live_card(
        db_session, cipher, account_name="0000 Group Card", currency="USD", live_from=LIVE_2031
    )

    # 1. date_close: exact amount -$60.00, 5 days apart (Mar 1 vs Mar 6).
    make_entry(
        db_session, card, "-60.00", kind="expense", entry_date=date(2031, 3, 1), posted_date=date(2031, 3, 1),
        merchant="Date Close Diner",
    )
    # 2. amount_close: FX expense -$88.00 USD (original -13200 JPY) vs bank -$88.50 USD on same day.
    make_entry(
        db_session, card, "-88.00", kind="expense", entry_date=date(2031, 3, 10), posted_date=date(2031, 3, 10),
        merchant="FX Hotel", original_amount=Decimal("-13200"), original_currency="JPY",
    )
    # 3. ambiguous: two identical -$45.00 entries on Mar 11.
    make_entry(
        db_session, card, "-45.00", kind="expense", entry_date=date(2031, 3, 11), posted_date=date(2031, 3, 11),
        merchant="Twin Coffee",
    )
    make_entry(
        db_session, card, "-45.00", kind="expense", entry_date=date(2031, 3, 11), posted_date=date(2031, 3, 11),
        merchant="Twin Coffee",
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-grp-date", 60.0, "2031-03-06", account=CARD_SRC, merchant="Date Close Diner"),
                tx("0000-tx-grp-fx", 88.5, "2031-03-10", account=CARD_SRC, merchant="FX Hotel"),
                tx("0000-tx-grp-amb", 45.0, "2031-03-11", account=CARD_SRC, merchant="Twin Coffee"),
                tx("0000-tx-grp-unrec", 120.0, "2031-03-02", account=CARD_SRC, merchant="Unknown Store"),
                _payment_tx("0000-tx-grp-pay", 250.0, "2031-03-03"),
            ],
            cursor="0000-cur-grp",
        ),
        today=TODAY_2031,
    )

    expected_counts = {
        "date_close": 1,
        "amount_close": 1,
        "ambiguous": 1,
        "unrecorded": 1,
        "other": 1,
    }

    # Cross-page group_counts stays identical across pages of limit=2.
    p1 = client.get("/card-feed/review", params={"limit": 2, "offset": 0}).json()
    p2 = client.get("/card-feed/review", params={"limit": 2, "offset": 2}).json()
    p3 = client.get("/card-feed/review", params={"limit": 2, "offset": 4}).json()
    assert p1["total"] == 5 and p1["group_counts"] == expected_counts
    assert p2["group_counts"] == expected_counts
    assert p3["group_counts"] == expected_counts

    # Filtering by group= returns only that group while group_counts keeps all groups.
    for group_name in ("date_close", "amount_close", "ambiguous", "unrecorded", "other"):
        r = client.get("/card-feed/review", params={"group": group_name})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["total"] == 1
        assert len(body["items"]) == 1
        assert body["items"][0]["group"] == group_name
        assert body["group_counts"] == expected_counts

    # amount_close item exposes candidate with original_amount & original_currency.
    fx_item = client.get("/card-feed/review", params={"group": "amount_close"}).json()["items"][0]
    assert fx_item["reason"] == REASON_NEAR
    assert len(fx_item["candidates"]) == 1
    assert Decimal(fx_item["candidates"][0]["original_amount"]) == Decimal("-13200.0000")
    assert fx_item["candidates"][0]["original_currency"] == "JPY"
    assert Decimal(fx_item["candidates"][0]["amount_diff"]) == Decimal("0.5000")


# --- Decision 3: matched tab linked_entry + match_source + filter ---


def test_matched_tab_returns_auto_and_manual_with_linked_entry_and_filter(db_session, cipher, client, today):
    today(TODAY_2031)
    conn, card, _ = make_live_card(
        db_session, cipher, account_name="0000 Matched Card", currency="USD", live_from=LIVE_2031
    )
    e_auto = make_entry(
        db_session, card, "-32.00", kind="expense", entry_date=date(2031, 3, 5), posted_date=date(2031, 3, 5),
        name="Auto Lunch", merchant="Auto Bistro",
    )
    e_manual = make_entry(
        db_session, card, "-75.00", kind="expense", entry_date=date(2031, 3, 6), posted_date=date(2031, 3, 6),
        name="Manual Dinner", merchant="Manual Grill",
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-m-auto", 32.0, "2031-03-05", account=CARD_SRC, merchant="Auto Bistro"),
                tx("0000-tx-m-manual", 75.5, "2031-03-06", account=CARD_SRC, merchant="Manual Grill"),
            ],
            cursor="0000-cur-m",
        ),
        today=TODAY_2031,
    )
    stored = by_provider_id(db_session)
    auto_row = stored["0000-tx-m-auto"]
    manual_row = stored["0000-tx-m-manual"]
    assert auto_row.state == "matched" and manual_row.state == "review"

    link_resp = client.post(f"/card-feed/review/{manual_row.id}/link", json={"entry_id": e_manual.id})
    assert link_resp.status_code == 200
    assert link_resp.json()["match_source"] == "manual"
    assert link_resp.json()["linked_entry"]["entry_id"] == e_manual.id

    all_matched = client.get("/card-feed/review", params={"state": "matched"}).json()
    assert all_matched["total"] == 2
    by_id = {item["id"]: item for item in all_matched["items"]}
    assert by_id[auto_row.id]["match_source"] == "auto"
    assert by_id[auto_row.id]["linked_entry"]["entry_id"] == e_auto.id
    assert by_id[auto_row.id]["linked_entry"]["name"] == "Auto Lunch"
    assert by_id[manual_row.id]["match_source"] == "manual"
    assert by_id[manual_row.id]["linked_entry"]["entry_id"] == e_manual.id
    assert Decimal(by_id[manual_row.id]["linked_entry"]["amount_diff"]) == Decimal("0.5000")

    only_auto = client.get("/card-feed/review", params={"state": "matched", "match_source": "auto"}).json()
    assert only_auto["total"] == 1 and only_auto["items"][0]["id"] == auto_row.id

    only_manual = client.get("/card-feed/review", params={"state": "matched", "match_source": "manual"}).json()
    assert only_manual["total"] == 1 and only_manual["items"][0]["id"] == manual_row.id


# --- Decisions 4 & 9: search endpoint (q, date window, amount, kind=expense 90d, all_dates, claimed) ---


def test_search_filters_claimed_exclusion_expense_lookback_and_all_dates(db_session, cipher, client, today):
    today(TODAY_2031)
    conn, card, _ = make_live_card(
        db_session, cipher, account_name="0000 Search Card", currency="USD", live_from=date(2030, 1, 1)
    )
    other_card = make_account(db_session, name="0000 Other Card", currency="USD", is_credit=True)

    # Entries around bank date 2031-03-15.
    e_in_window = make_entry(
        db_session, card, "-54.00", kind="expense", entry_date=date(2031, 3, 10), posted_date=date(2031, 3, 10),
        name="Alpha Coffee", merchant="Alpha Roasters",
    )
    e_claimed = make_entry(
        db_session, card, "-21.00", kind="expense", entry_date=date(2031, 3, 14), posted_date=date(2031, 3, 14),
        name="Alpha Claimed", merchant="Alpha Roasters",
    )
    e_other_card = make_entry(
        db_session, other_card, "-54.00", kind="expense", entry_date=date(2031, 3, 10), posted_date=date(2031, 3, 10),
        name="Alpha Coffee", merchant="Alpha Roasters",
    )
    e_60d_ago = make_entry(
        db_session, card, "-120.00", kind="expense", entry_date=date(2031, 1, 15), posted_date=date(2031, 1, 15),
        name="Winter Coat", merchant="Nordic Goods",
    )
    # Partial refund of $20 on e_60d_ago -> refundable_amount = $100.00.
    make_entry(
        db_session, card, "20.00", kind="refund", entry_date=date(2031, 1, 20), posted_date=date(2031, 1, 20),
        refunds_entry_id=e_60d_ago.id,
    )
    e_150d_ago = make_entry(
        db_session, card, "-90.00", kind="expense", entry_date=date(2030, 10, 15), posted_date=date(2030, 10, 15),
        name="Old Jacket", merchant="Nordic Goods",
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-s-claim", 21.0, "2031-03-14", account=CARD_SRC, merchant="Alpha Roasters"),
                tx("0000-tx-s-claim60", 120.0, "2031-01-15", account=CARD_SRC, merchant="Nordic Goods"),
                tx("0000-tx-s-purch", 65.0, "2031-03-15", account=CARD_SRC, merchant="Search Target"),
                tx("0000-tx-s-ref", -100.0, "2031-03-15", account=CARD_SRC, name="NORDIC GOODS REFUND"),
            ],
            cursor="0000-cur-s",
        ),
        today=TODAY_2031,
    )
    stored = by_provider_id(db_session)
    purch_row = stored["0000-tx-s-purch"]
    ref_row = stored["0000-tx-s-ref"]
    assert stored["0000-tx-s-claim"].ledger_entry_id == e_claimed.id
    assert stored["0000-tx-s-claim60"].ledger_entry_id == e_60d_ago.id

    # Default ±14d search on purchase row with q="alpha": finds e_in_window, excludes e_claimed and other_card.
    r_q = client.get(f"/card-feed/review/{purch_row.id}/search", params={"q": "ALPHA"})
    assert r_q.status_code == 200, r_q.text
    ids_q = [c["entry_id"] for c in r_q.json()]
    assert ids_q == [e_in_window.id]
    assert e_claimed.id not in ids_q and e_other_card.id not in ids_q

    # Amount filter.
    r_amt = client.get(
        f"/card-feed/review/{purch_row.id}/search",
        params={"amount_min": "-60.00", "amount_max": "-50.00"},
    )
    assert [c["entry_id"] for c in r_amt.json()] == [e_in_window.id]
    r_amt_empty = client.get(
        f"/card-feed/review/{purch_row.id}/search",
        params={"amount_min": "-40.00", "amount_max": "-30.00"},
    )
    assert r_amt_empty.json() == []

    # Invalid bounds -> 422; unknown row -> 404.
    assert client.get(
        f"/card-feed/review/{purch_row.id}/search", params={"amount_min": "10", "amount_max": "5"}
    ).status_code == 422
    assert client.get("/card-feed/review/99999/search").status_code == 404

    # all_dates=true on purchase row finds 150-day-old unclaimed entry, newest first, still excludes claimed.
    r_all = client.get(f"/card-feed/review/{purch_row.id}/search", params={"all_dates": "true"})
    assert r_all.status_code == 200
    all_ids = [c["entry_id"] for c in r_all.json()]
    assert e_in_window.id in all_ids and e_150d_ago.id in all_ids
    assert e_claimed.id not in all_ids and e_60d_ago.id not in all_ids and e_other_card.id not in all_ids
    assert all_ids.index(e_in_window.id) < all_ids.index(e_150d_ago.id)  # newest first

    # Refund row with kind=expense: 90-day lookback finds e_60d_ago (even though claimed by its original purchase
    # feed row!) with refundable_amount=100.00, and excludes e_150d_ago (outside 90d).
    r_exp = client.get(f"/card-feed/review/{ref_row.id}/search", params={"kind": "expense"})
    assert r_exp.status_code == 200, r_exp.text
    exp_by_id = {c["entry_id"]: c for c in r_exp.json()}
    assert e_60d_ago.id in exp_by_id
    assert Decimal(exp_by_id[e_60d_ago.id]["refundable_amount"]) == Decimal("100.0000")
    assert e_150d_ago.id not in exp_by_id


# --- Decision 5: identical_key and atomic bulk-link ---


def test_identical_key_and_bulk_link_success_and_all_or_nothing_failure(db_session, cipher, client, today):
    today(TODAY_2031)
    conn, card, _ = make_live_card(
        db_session, cipher, account_name="0000 Bulk Card", currency="USD", live_from=LIVE_2031
    )
    e1 = make_entry(db_session, card, "-15.00", kind="expense", entry_date=date(2031, 3, 5), merchant="Subway Pass")
    e2 = make_entry(db_session, card, "-15.00", kind="expense", entry_date=date(2031, 3, 5), merchant="Subway Pass")
    e3 = make_entry(db_session, card, "-15.00", kind="expense", entry_date=date(2031, 3, 5), merchant="Subway Pass")
    e_wrong_kind = make_entry(db_session, card, "15.00", kind="refund", entry_date=date(2031, 3, 5))
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-dup-a", 15.0, "2031-03-05", account=CARD_SRC, merchant="Subway Pass"),
                tx("0000-tx-dup-b", 15.0, "2031-03-05", account=CARD_SRC, merchant="Subway Pass"),
                tx("0000-tx-dup-c", 15.0, "2031-03-05", account=CARD_SRC, merchant="Subway Pass"),
                tx("0000-tx-single", 42.0, "2031-03-05", account=CARD_SRC, merchant="Single Store"),
            ],
            cursor="0000-cur-blk",
        ),
        today=TODAY_2031,
    )
    stored = by_provider_id(db_session)
    r_a, r_b, r_c, r_single = (
        stored["0000-tx-dup-a"],
        stored["0000-tx-dup-b"],
        stored["0000-tx-dup-c"],
        stored["0000-tx-single"],
    )

    list_body = client.get("/card-feed/review").json()
    items_by_id = {item["id"]: item for item in list_body["items"]}
    keys = {items_by_id[r_a.id]["identical_key"], items_by_id[r_b.id]["identical_key"], items_by_id[r_c.id]["identical_key"]}
    assert len(keys) == 1 and next(iter(keys)) is not None
    assert items_by_id[r_single.id]["identical_key"] is None

    # All-or-nothing failure: pair 0 valid, pair 1 wrong kind -> 409 naming pair 1, NOTHING linked.
    resp_fail = client.post(
        "/card-feed/review/bulk-link",
        json={"pairs": [{"row_id": r_a.id, "entry_id": e1.id}, {"row_id": r_b.id, "entry_id": e_wrong_kind.id}]},
    )
    assert resp_fail.status_code == 409, resp_fail.text
    msg = resp_fail.json()["message"]
    assert "pair 1" in msg and str(r_b.id) in msg and str(e_wrong_kind.id) in msg
    assert by_provider_id(db_session)["0000-tx-dup-a"].state == "review"
    assert by_provider_id(db_session)["0000-tx-dup-b"].state == "review"

    # Duplicate row or entry -> 422, nothing linked.
    resp_dup_entry = client.post(
        "/card-feed/review/bulk-link",
        json={"pairs": [{"row_id": r_a.id, "entry_id": e1.id}, {"row_id": r_b.id, "entry_id": e1.id}]},
    )
    assert resp_dup_entry.status_code == 422
    assert client.post(
        "/card-feed/review/bulk-link",
        json={"pairs": [{"row_id": r_a.id, "entry_id": e1.id}]},
    ).status_code == 422

    # Valid bulk link of all three identical rows writes NO ledger table and marks all matched/manual.
    snap_before = snapshot_ledger_tables(db_session)
    with _forbid_writes_on(db_session):
        resp_ok = client.post(
            "/card-feed/review/bulk-link",
            json={
                "pairs": [
                    {"row_id": r_a.id, "entry_id": e1.id},
                    {"row_id": r_b.id, "entry_id": e2.id},
                    {"row_id": r_c.id, "entry_id": e3.id},
                ]
            },
        )
    assert resp_ok.status_code == 200, resp_ok.text
    linked_items = resp_ok.json()["items"]
    assert [(i["id"], i["ledger_entry_id"], i["match_source"]) for i in linked_items] == [
        (r_a.id, e1.id, "manual"),
        (r_b.id, e2.id, "manual"),
        (r_c.id, e3.id, "manual"),
    ]
    assert snapshot_ledger_tables(db_session) == snap_before


# --- Decision 6: currency follows card & currency_mismatch ---


def test_currency_follows_card_and_flags_mismatch(db_session, cipher, client, today):
    today(TODAY_2031)
    conn, card, _ = make_live_card(
        db_session, cipher, account_name="0000 USD Card", currency="USD", live_from=LIVE_2031
    )
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-cur-ok", 40.0, "2031-03-01", account=CARD_SRC, currency="USD"),
                tx("0000-tx-cur-bad", 40.0, "2031-03-02", account=CARD_SRC, currency="EUR"),
            ],
            cursor="0000-cur-c",
        ),
        today=TODAY_2031,
    )
    stored = by_provider_id(db_session)
    items = {i["id"]: i for i in client.get("/card-feed/review").json()["items"]}
    ok_item = items[stored["0000-tx-cur-ok"].id]
    bad_item = items[stored["0000-tx-cur-bad"].id]
    assert ok_item["currency"] == "USD" and ok_item["currency_mismatch"] is False
    assert bad_item["currency"] == "EUR" and bad_item["currency_mismatch"] is True


# --- Decisions 10 & 12: change_before (stored, legacy parsed, legacy unparseable fallback) & linked_entry ---


def test_change_before_stored_legacy_parsed_fallback_and_removed_linked_entry(db_session, cipher, client, today):
    today(TODAY_2031)
    conn, card, _ = make_live_card(
        db_session, cipher, account_name="0000 Change Card", currency="USD", live_from=LIVE_2031
    )
    e_changed = make_entry(
        db_session, card, "-50.00", kind="expense", entry_date=date(2031, 3, 4), posted_date=date(2031, 3, 5),
        name="Changed Purchase", merchant="Harbor Mart",
    )
    e_removed = make_entry(
        db_session, card, "-62.00", kind="expense", entry_date=date(2031, 3, 6), posted_date=date(2031, 3, 6),
        name="Removed Purchase", merchant="Pier Books",
    )
    e_legacy = make_entry(
        db_session, card, "-88.50", kind="expense", entry_date=date(2031, 3, 7), posted_date=date(2031, 3, 7),
        name="Legacy Purchase", merchant="Legacy Mart",
    )
    db_session.commit()

    # Sync and auto-match two rows.
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-chg", 50.0, "2031-03-05", authorized="2031-03-04", account=CARD_SRC, merchant="Harbor Mart"),
                tx("0000-tx-rem", 62.0, "2031-03-06", account=CARD_SRC, merchant="Pier Books"),
            ],
            cursor="0000-cur-ch1",
        ),
        today=date(2031, 3, 10),
    )
    assert by_provider_id(db_session)["0000-tx-chg"].ledger_entry_id == e_changed.id
    assert by_provider_id(db_session)["0000-tx-rem"].ledger_entry_id == e_removed.id

    # Provider modifies first row and removes second row.
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            modified=[tx("0000-tx-chg", 53.25, "2031-03-06", authorized="2031-03-04", account=CARD_SRC, merchant="Harbor Mart")],
            removed=[{"transaction_id": "0000-tx-rem", "account_id": CARD_SRC}],
            cursor="0000-cur-ch2",
        ),
        today=date(2031, 3, 11),
    )

    # Seed two legacy rows (change_before IS NULL): one parseable, one unparseable (3c fallback).
    run_row = db_session.query(FeedSyncRun).first()
    legacy_ok = FeedTransaction(
        connection_id=conn.id,
        provider_transaction_id="0000-tx-legacy-ok",
        provider_account_id=CARD_SRC,
        pending=False,
        provider_pending=False,
        provider_date=date(2031, 3, 8),
        posted_date=date(2031, 3, 8),
        amount=Decimal("-91.00"),
        currency="USD",
        merchant="Legacy Mart",
        first_seen_run_id=run_row.id,
        last_seen_run_id=run_row.id,
        state="review",
        kind="purchase",
        review_reason=REASON_CHANGED_AFTER_LINK,
        reason="the provider changed this row after it was linked (was -88.5000 USD on 2031-03-07, authorized 2031-03-06)",
        hint_entry_id=e_legacy.id,
        change_before=None,
    )
    legacy_bad = FeedTransaction(
        connection_id=conn.id,
        provider_transaction_id="0000-tx-legacy-bad",
        provider_account_id=CARD_SRC,
        pending=False,
        provider_pending=False,
        provider_date=date(2031, 3, 9),
        posted_date=date(2031, 3, 9),
        amount=Decimal("-19.00"),
        currency="USD",
        merchant="Weird Legacy",
        first_seen_run_id=run_row.id,
        last_seen_run_id=run_row.id,
        state="review",
        kind="purchase",
        review_reason=REASON_CHANGED_AFTER_LINK,
        reason="the provider changed this row after it was linked (was approx nineteen USD earlier)",
        change_before=None,
    )
    db_session.add_all([legacy_ok, legacy_bad])
    db_session.commit()

    stored = by_provider_id(db_session)
    assert stored["0000-tx-chg"].change_before == {
        "amount": "-50.0000",
        "currency": "USD",
        "posted_date": "2031-03-05",
        "authorized_date": "2031-03-04",
    }

    items = {i["id"]: i for i in client.get("/card-feed/review").json()["items"]}

    chg_item = items[stored["0000-tx-chg"].id]
    assert chg_item["reason"] == REASON_CHANGED_AFTER_LINK
    assert chg_item["group"] == "other"
    assert chg_item["change_before"] == {
        "amount": "-50.0000",
        "currency": "USD",
        "posted_date": "2031-03-05",
        "authorized_date": "2031-03-04",
    }
    assert chg_item["change_before_text"] is None
    assert chg_item["linked_entry"] is not None and chg_item["linked_entry"]["entry_id"] == e_changed.id

    rem_item = items[stored["0000-tx-rem"].id]
    assert rem_item["reason"] == REASON_REMOVED_AFTER_LINK
    assert rem_item["linked_entry"] is not None and rem_item["linked_entry"]["entry_id"] == e_removed.id

    leg_ok_item = items[legacy_ok.id]
    assert leg_ok_item["change_before"] == {
        "amount": "-88.5000",
        "currency": "USD",
        "posted_date": "2031-03-07",
        "authorized_date": "2031-03-06",
    }
    assert leg_ok_item["change_before_text"] is None
    assert leg_ok_item["linked_entry"] is not None and leg_ok_item["linked_entry"]["entry_id"] == e_legacy.id

    leg_bad_item = items[legacy_bad.id]
    assert leg_bad_item["change_before"] is None
    assert leg_bad_item["change_before_text"] == "was approx nineteen USD earlier"


# --- Decision 11: add_actions, reward linking, book-credit, scopes, idempotency, unlink, reward engine, statement ---


def test_add_actions_and_reward_kind_linking(db_session, cipher, client, today):
    today(TODAY_2031)
    conn, card, _ = make_live_card(
        db_session, cipher, account_name="0000 Actions Card", currency="USD", live_from=LIVE_2031
    )
    reward_entry = make_entry(
        db_session, card, "25.00", kind="reward", entry_date=date(2031, 3, 5), posted_date=date(2031, 3, 5),
        name="Promo Credit",
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                tx("0000-tx-act-purch", 30.0, "2031-03-01", account=CARD_SRC, merchant="Shop A"),
                tx("0000-tx-act-ref", -25.0, "2031-03-01", account=CARD_SRC, name="SHOP A REFUND"),
                _credit_tx("0000-tx-act-unk", 25.0, "2031-03-01", name="AMEX STATEMENT CREDIT"),
                _payment_tx("0000-tx-act-pay", 25.0, "2031-03-01"),
            ],
            cursor="0000-cur-act",
        ),
        today=TODAY_2031,
    )
    stored = by_provider_id(db_session)
    # Seed a reward-kind review row directly (matcher never auto-classifies reward).
    run_row = db_session.query(FeedSyncRun).first()
    rew_row = FeedTransaction(
        connection_id=conn.id,
        provider_transaction_id="0000-tx-act-rew",
        provider_account_id=CARD_SRC,
        pending=False,
        provider_pending=False,
        provider_date=date(2031, 3, 5),
        posted_date=date(2031, 3, 5),
        amount=Decimal("25.00"),
        currency="USD",
        description="CREDIT 0000",
        first_seen_run_id=run_row.id,
        last_seen_run_id=run_row.id,
        state="review",
        kind="reward",
        review_reason=REASON_UNRECORDED,
    )
    db_session.add(rew_row)
    db_session.commit()

    # Matcher must never auto-classify reward.
    assert stored["0000-tx-act-unk"].kind is None
    assert stored["0000-tx-act-ref"].kind == "refund"

    items = {i["id"]: i for i in client.get("/card-feed/review").json()["items"]}
    assert items[stored["0000-tx-act-purch"].id]["add_actions"] == ["entry"]
    assert items[stored["0000-tx-act-ref"].id]["add_actions"] == ["refund", "credit"]
    assert items[stored["0000-tx-act-unk"].id]["add_actions"] == ["refund", "credit"]
    assert items[rew_row.id]["add_actions"] == ["credit"]
    assert items[stored["0000-tx-act-pay"].id]["add_actions"] == []

    # Purchase and payment rows can NEVER link to a reward entry.
    assert client.post(
        f"/card-feed/review/{stored['0000-tx-act-purch'].id}/link", json={"entry_id": reward_entry.id}
    ).status_code == 409
    assert client.post(
        f"/card-feed/review/{stored['0000-tx-act-pay'].id}/link", json={"entry_id": reward_entry.id}
    ).status_code == 409

    # Positive non-payment row (refund) links to reward entry and sets row kind="reward".
    r_link = client.post(
        f"/card-feed/review/{stored['0000-tx-act-ref'].id}/link", json={"entry_id": reward_entry.id}
    )
    assert r_link.status_code == 200, r_link.text
    assert r_link.json()["kind"] == "reward" and r_link.json()["ledger_entry_id"] == reward_entry.id


def test_book_credit_scopes_existing_conflict_idempotency_and_unlink(db_session, cipher, client, monkeypatch, today):
    today(TODAY_2031)
    conn, card, _ = make_live_card(
        db_session, cipher, account_name="0000 Credit Card", currency="USD", live_from=LIVE_2031
    )
    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                _credit_tx("0000-tx-bc-1", 15.0, "2031-03-10", authorized="2031-03-09", name="DINING CREDIT 0000"),
                _credit_tx("0000-tx-bc-2", 20.0, "2031-03-12", name="TRAVEL CREDIT 0000"),
                tx("0000-tx-bc-purch", 30.0, "2031-03-01", account=CARD_SRC, merchant="Shop B"),
            ],
            cursor="0000-cur-bc",
        ),
        today=TODAY_2031,
    )
    stored = by_provider_id(db_session)
    row1 = stored["0000-tx-bc-1"]
    row2 = stored["0000-tx-bc-2"]
    purch_row = stored["0000-tx-bc-purch"]

    # Configure scopes: read, write (Hermes), admin, legacy (App).
    monkeypatch.setenv(
        auth.TOKENS_ENV,
        "rd:0000-rd-tok,hermes:0000-wr-tok,adm:0000-adm-tok,spa:0000-spa-tok",
    )
    monkeypatch.setenv(auth.SCOPES_ENV, "rd=read; hermes=read,write; adm=read,write,admin; spa=legacy")
    rd_h = {"Authorization": "Bearer 0000-rd-tok"}
    wr_h = {"Authorization": "Bearer 0000-wr-tok"}
    adm_h = {"Authorization": "Bearer 0000-adm-tok"}
    spa_h = {"Authorization": "Bearer 0000-spa-tok"}

    tok1 = str(uuid.uuid4())
    tok2 = str(uuid.uuid4())

    # Scope enforcement across read / write / admin routes.
    assert client.get(f"/card-feed/review/{row1.id}/search", headers=rd_h).status_code == 200
    assert client.post(
        "/card-feed/review/bulk-link",
        json={"pairs": [{"row_id": row1.id, "entry_id": 1}, {"row_id": row2.id, "entry_id": 2}]},
        headers=rd_h,
    ).status_code == 403
    assert client.post(
        f"/card-feed/review/{row1.id}/book-credit", json={"client_token": tok1}
    ).status_code == 401
    assert client.post(
        f"/card-feed/review/{row1.id}/book-credit", json={"client_token": tok1}, headers=rd_h
    ).status_code == 403
    r_hermes = client.post(
        f"/card-feed/review/{row1.id}/book-credit", json={"client_token": tok1}, headers=wr_h
    )
    assert r_hermes.status_code == 403 and r_hermes.json()["message"] == "scope"

    # Purchase row cannot book a credit.
    assert client.post(
        f"/card-feed/review/{purch_row.id}/book-credit", json={"client_token": str(uuid.uuid4())}, headers=adm_h
    ).status_code == 409

    # Pre-existing unclaimed reward entry within ±7 days -> 409 existing_credit, NO new entry created.
    existing = make_entry(
        db_session, card, "20.00", kind="reward", entry_date=date(2031, 3, 14), posted_date=date(2031, 3, 14),
        name="Existing Travel Credit",
    )
    db_session.commit()
    count_before = int(db_session.scalar(select(func.count()).select_from(LedgerEntry)))
    r_exist = client.post(
        f"/card-feed/review/{row2.id}/book-credit", json={"client_token": tok2}, headers=adm_h
    )
    found_entries = _parse_existing_credit(r_exist)
    assert [e["entry_id"] for e in found_entries] == [existing.id]
    assert int(db_session.scalar(select(func.count()).select_from(LedgerEntry))) == count_before

    # Admin books credit for row1: creates ONE manual reward entry in the system reward category and links row1.
    r_book = client.post(
        f"/card-feed/review/{row1.id}/book-credit",
        json={"name": "Dining Statement Credit", "client_token": tok1},
        headers=adm_h,
    )
    assert r_book.status_code == 200, r_book.text
    booked = r_book.json()
    assert booked["state"] == "matched"
    assert booked["kind"] == "reward"
    assert booked["match_source"] == "manual"
    assert booked["decided_by"] == "adm"
    booked_entry_id = booked["ledger_entry_id"]
    assert booked_entry_id is not None and booked["linked_entry"]["entry_id"] == booked_entry_id

    db_session.expire_all()
    entry_row = db_session.get(LedgerEntry, booked_entry_id)
    assert entry_row is not None
    assert (entry_row.kind, entry_row.source, entry_row.needs_review, entry_row.currency) == (
        "reward",
        "manual",
        False,
        "USD",
    )
    assert Decimal(entry_row.amount) == Decimal("15.0000")
    assert entry_row.entry_date == date(2031, 3, 9)  # authorized date preferred over posted date
    assert entry_row.posted_date == date(2031, 3, 10)
    assert entry_row.name == "Dining Statement Credit"
    assert entry_row.category_id == ews.system_category_id(db_session, "reward")
    assert db_session.get(Category, entry_row.category_id).name == "紅利回饋"
    assert entry_row.reward_rule_id is None and entry_row.reward_source_entry_id is None

    count_after_book = int(db_session.scalar(select(func.count()).select_from(LedgerEntry)))
    assert count_after_book == count_before + 1

    # Idempotent resend with SAME client_token returns the same result and creates NO second entry.
    r_replay = client.post(
        f"/card-feed/review/{row1.id}/book-credit",
        json={"name": "Dining Statement Credit", "client_token": tok1},
        headers=spa_h,
    )
    assert r_replay.status_code == 200, r_replay.text
    assert r_replay.json()["ledger_entry_id"] == booked_entry_id
    assert int(db_session.scalar(select(func.count()).select_from(LedgerEntry))) == count_after_book

    # Second booking on same matched row with DIFFERENT client_token -> 409, no second entry.
    r_diff_tok = client.post(
        f"/card-feed/review/{row1.id}/book-credit",
        json={"client_token": str(uuid.uuid4())},
        headers=adm_h,
    )
    assert r_diff_tok.status_code == 409
    assert int(db_session.scalar(select(func.count()).select_from(LedgerEntry))) == count_after_book

    # Unlink (reopen) keeps the reward entry; a new book-credit finds it via 409 existing_credit.
    r_reopen = client.post(f"/card-feed/review/{row1.id}/reopen", headers=wr_h)
    assert r_reopen.status_code == 200 and r_reopen.json()["state"] == "review"
    db_session.expire_all()
    assert db_session.get(LedgerEntry, booked_entry_id) is not None

    r_after_unlink = client.post(
        f"/card-feed/review/{row1.id}/book-credit",
        json={"client_token": str(uuid.uuid4())},
        headers=adm_h,
    )
    found_after_unlink = _parse_existing_credit(r_after_unlink)
    assert [e["entry_id"] for e in found_after_unlink] == [booked_entry_id]
    assert int(db_session.scalar(select(func.count()).select_from(LedgerEntry))) == count_after_book


def test_booked_credit_isolated_from_reward_engine_and_reconciles_with_statement(
    db_session, cipher, client, run, today
):
    today(TODAY_2031)
    card = make_account(
        db_session,
        name="0000 Recon Credit Card",
        currency="USD",
        is_credit=True,
        statement_live_from=date(2031, 3, 1),
        closing_day=31,
    )
    conn, _, _ = make_live_card(db_session, cipher, ledger_account=card)

    # 1. Statement reconciliation with NO open case: purchase + card-feed-booked statement credit.
    purchase = make_entry(
        db_session, card, "-120.00", kind="expense", entry_date=date(2031, 3, 5), posted_date=date(2031, 3, 5),
        merchant="Test Grocer",
    )
    db_session.commit()

    sync_rows(
        db_session,
        cipher,
        conn,
        page(
            [
                _credit_tx("0000-tx-stmt-cred", 25.0, "2031-03-15", name="PROMO STATEMENT CREDIT 0000"),
            ],
            cursor="0000-cur-sc1",
        ),
        today=TODAY_2031,
    )
    cred_row = by_provider_id(db_session)["0000-tx-stmt-cred"]
    r_book = client.post(
        f"/card-feed/review/{cred_row.id}/book-credit",
        json={"client_token": str(uuid.uuid4())},
    )
    assert r_book.status_code == 200, r_book.text
    credit_entry_id = r_book.json()["ledger_entry_id"]

    # Add a reward rule + an estimated accrual (due after period) to verify reward_posting and bank_wins never
    # treat the card-feed-booked credit as a bank-confirmed reward (no accrual confirmed, forfeited, or moved).
    rule = RewardRule(
        account_id=card.id,
        name="0000 Test 1%",
        method="percent",
        rate=Decimal("1"),
        posting="after_transaction",
        delay_days=30,
    )
    db_session.add(rule)
    db_session.flush()
    write_rule_links(db_session, purchase.id, [rule.id])
    reward_engine.sync_entry(db_session, purchase.id)
    db_session.commit()

    accrual_before = db_session.scalars(
        select(RewardAccrual).where(RewardAccrual.source_entry_id == purchase.id)
    ).one()
    assert accrual_before.state == "estimated" and accrual_before.post_on == date(2031, 4, 4)

    # Running reward_posting on 2031-03-20 leaves the future accrual untouched.
    assert reward_posting.post_due_accrual(db_session, accrual_before.id, date(2031, 3, 20)) == "skipped"
    db_session.commit()

    entry_count_before_stmt = int(db_session.scalar(select(func.count()).select_from(LedgerEntry)))

    # Ingest statement containing the purchase and the same $25.00 credit as a reward line.
    stmt, (line_purch, line_reward), _ = _submit(
        db_session,
        run,
        card,
        [
            _line(1, date(2031, 3, 5), "TEST GROCER", "120.00", kind="purchase"),
            _line(2, date(2031, 3, 15), "PROMO STATEMENT CREDIT", "-25.00", kind="reward"),
        ],
        period=(date(2031, 3, 1), date(2031, 3, 31)),
    )

    # Pairs with that one card-feed-booked reward entry, creates NO new entry, NO open cases.
    assert int(db_session.scalar(select(func.count()).select_from(LedgerEntry))) == entry_count_before_stmt
    assert _cases(db_session, stmt.id, "open") == []
    active_by_line = {c.line_id: c for c in _active(db_session, stmt.id)}
    assert active_by_line[line_purch.id].entry_id == purchase.id
    assert active_by_line[line_reward.id].entry_id == credit_entry_id

    # The engine accrual was NOT confirmed, forfeited, or moved by the card-feed-booked credit.
    db_session.expire_all()
    accrual_after = db_session.get(RewardAccrual, accrual_before.id)
    assert (accrual_after.state, accrual_after.post_on, accrual_after.confirmed_statement_id, accrual_after.ledger_entry_id) == (
        "estimated",
        date(2031, 4, 4),
        None,
        None,
    )

    # Also test an in-period posted (unconfirmed) accrual alongside a second card-feed-booked credit on another card:
    # bank_wins leaves the credit line in the matcher and neither confirms, forfeits, nor moves the posted accrual.
    card2 = make_account(
        db_session,
        name="0000 BankWins Card",
        currency="USD",
        is_credit=True,
        statement_live_from=date(2031, 3, 1),
        closing_day=31,
    )
    conn2, _, _ = make_live_card(
        db_session, cipher, label="0000 BankWins Conn", source_account_id=CARD_SRC_2, ledger_account=card2
    )
    rule2 = RewardRule(
        account_id=card2.id,
        name="0000 Fast 1%",
        method="percent",
        rate=Decimal("1"),
        posting="after_transaction",
        delay_days=5,
    )
    db_session.add(rule2)
    db_session.flush()
    p2 = make_entry(
        db_session, card2, "-1000.00", kind="expense", entry_date=date(2031, 3, 5), posted_date=date(2031, 3, 5),
        merchant="Fast Shop",
    )
    write_rule_links(db_session, p2.id, [rule2.id])
    reward_engine.sync_entry(db_session, p2.id)
    db_session.commit()
    acc2 = db_session.scalars(select(RewardAccrual).where(RewardAccrual.source_entry_id == p2.id)).one()
    assert reward_posting.post_due_accrual(db_session, acc2.id, date(2031, 3, 15)) == "posted"
    db_session.commit()
    db_session.expire_all()
    acc2 = db_session.get(RewardAccrual, acc2.id)
    posted_reward_id = acc2.ledger_entry_id
    assert posted_reward_id is not None

    sync_rows(
        db_session,
        cipher,
        conn2,
        page(
            [_credit_tx("0000-tx-bw-cred", 40.0, "2031-03-18", account=CARD_SRC_2, name="OFFER CREDIT 0000")],
            cursor="0000-cur-bw",
        ),
        today=TODAY_2031,
    )
    bw_row = by_provider_id(db_session, conn2.id)["0000-tx-bw-cred"]
    r_book2 = client.post(
        f"/card-feed/review/{bw_row.id}/book-credit",
        json={"client_token": str(uuid.uuid4())},
    )
    assert r_book2.status_code == 200
    bw_credit_id = r_book2.json()["ledger_entry_id"]

    entries_before_bw = int(db_session.scalar(select(func.count()).select_from(LedgerEntry)))
    stmt2, (_lp2, lr2), _ = _submit(
        db_session,
        run,
        card2,
        [
            _line(1, date(2031, 3, 5), "FAST SHOP", "1000.00", kind="purchase"),
            _line(2, date(2031, 3, 18), "OFFER CREDIT", "-40.00", kind="reward"),
        ],
        period=(date(2031, 3, 1), date(2031, 3, 31)),
    )
    assert int(db_session.scalar(select(func.count()).select_from(LedgerEntry))) == entries_before_bw
    active2 = {c.line_id: c for c in _active(db_session, stmt2.id)}
    assert active2[lr2.id].entry_id == bw_credit_id
    assert [c for c in _cases(db_session, stmt2.id, "open") if c.kind != "balance_gap"] == []

    # The posted engine accrual was NOT confirmed, forfeited, or moved by the card-feed-booked credit.
    db_session.expire_all()
    acc2_after = db_session.get(RewardAccrual, acc2.id)
    assert (acc2_after.state, acc2_after.post_on, acc2_after.confirmed_statement_id) == (
        "posted",
        date(2031, 3, 10),
        None,
    )
    assert Decimal(db_session.get(LedgerEntry, posted_reward_id).amount) == Decimal("10.0000")
