"""The card feed's provider side: the allow-list, one page, a whole update. No database, no network."""
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from shared_lib.plaid_link.client import EndpointNotAllowed, PlaidClient, PlaidTransportError

from app.services.card_feed import settings
from app.services.card_feed.source import (
    BAD_RESPONSE, HISTORY_DAYS_REQUESTED, MAX_PAGES, PAGE_SIZE, TOO_MANY_PAGES, UNKEYED_ROW, parse_row, read_changes,
)
from tests.card_feed_fakes import (
    ACCESS_TOKEN, CARD, HOSTED_URL, LINK_TOKEN, FakeFeed, api_error, link_created, make_source, page, tx,
)

MUTATION = "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"
APP = Path(__file__).resolve().parents[2] / "app"
FEED_CODE = [
    *(APP / "services" / "card_feed").glob("*.py"), APP / "cli" / "card_feed.py", APP / "models" / "card_feed.py",
]


# --- Allow-list ---

def test_the_allow_list_is_exactly_the_link_item_account_and_feed_endpoints():
    assert settings.ALLOWED_PATHS == frozenset({
        "/link/token/create", "/link/token/get", "/item/public_token/exchange", "/item/get", "/accounts/get",
        "/transactions/sync",
    })


@pytest.mark.parametrize("path", [
    "/identity/get", "/auth/get", "/item/remove", "/transactions/get", "/transactions/refresh",
    "/investments/holdings/get", "/investments/transactions/get", "/liabilities/get", "/asset_report/create",
    "/credit/bank_income/get", "/institutions/get_by_id", "/sandbox/public_token/create",
    "/item/access_token/invalidate",
])
def test_a_path_outside_the_list_raises_before_any_request(path):
    feed = FakeFeed()
    client = settings.build_client(
        environ={
            "PLAID_ENV": "sandbox", "PLAID_CLIENT_ID": "client-test-0001", "PLAID_SANDBOX_SECRET": "secret-test-0001",
        },
        transport=feed,
    )
    with pytest.raises(EndpointNotAllowed):
        client.post(path, {"access_token": ACCESS_TOKEN})
    assert feed.requests == []


def test_the_feed_code_names_no_endpoint_outside_its_purpose():
    forbidden = ("/identity", "/auth/", "/item/remove", "/transactions/get", "/transactions/refresh", "/investments",
                 "/liabilities", "/asset", "/income", "/sandbox/", "/processor", "/transfer/", "/signal/",
                 "/item/access_token")
    assert len(FEED_CODE) >= 7
    for path in FEED_CODE:
        text = path.read_text(encoding="utf-8")
        assert [word for word in forbidden if word in text] == [], path.name


def test_the_shared_default_client_still_refuses_the_feed_endpoint():
    feed = FakeFeed()
    client = PlaidClient(env="sandbox", client_id="client-test-0001", secret="secret-test-0001", transport=feed)
    with pytest.raises(EndpointNotAllowed):
        client.post(settings.SYNC_ENDPOINT, {})
    assert feed.requests == []


# --- Settings ---

def test_scheduled_sync_is_off_unless_switched_on():
    assert settings.is_sync_enabled({}) is False
    assert settings.is_sync_enabled({"CARD_FEED_SYNC_ENABLED": "0"}) is False
    assert settings.is_sync_enabled({"CARD_FEED_SYNC_ENABLED": "enabled"}) is False
    assert settings.is_sync_enabled({"CARD_FEED_SYNC_ENABLED": " TRUE "}) is True


def test_settings_errors_name_the_variable_and_never_a_value():
    with pytest.raises(settings.CardFeedConfigError, match="CARD_FEED_TOKEN_KEY_FILE"):
        settings.build_cipher({})
    with pytest.raises(settings.CardFeedConfigError, match="PLAID_SECRET") as caught:
        settings.build_client(environ={"PLAID_ENV": "production", "PLAID_CLIENT_ID": "client-test-0001",
                                       "PLAID_SANDBOX_SECRET": "secret-test-0001"})
    assert "secret-test-0001" not in str(caught.value) and "client-test-0001" not in str(caught.value)
    with pytest.raises(settings.CardFeedConfigError, match="PLAID_ENV"):
        settings.get_plaid_env({"PLAID_ENV": "development"})
    assert settings.get_plaid_env({}) == "sandbox"


# --- One page ---

def test_the_first_request_sends_no_cursor_and_later_ones_send_it():
    feed = FakeFeed(page(cursor="cursor-01"), page(cursor="cursor-02"))
    source = make_source(feed)
    source.fetch_page(ACCESS_TOKEN, None)
    source.fetch_page(ACCESS_TOKEN, "cursor-01")

    assert [url for url, _ in feed.requests] == ["https://sandbox.plaid.com/transactions/sync"] * 2
    assert feed.requests[0][1] == {"access_token": ACCESS_TOKEN, "count": PAGE_SIZE}
    assert feed.requests[1][1] == {"access_token": ACCESS_TOKEN, "count": PAGE_SIZE, "cursor": "cursor-01"}


def test_a_row_is_read_exactly_and_its_amount_turned_once():
    # The body as text, so the amount is exactly the digits a provider would send.
    body = json.dumps(page([tx("tx-a1", "@amount@", "2026-03-09", authorized="2026-03-07")])[1])
    feed = FakeFeed((200, body.replace('"@amount@"', "18.10")))
    row = make_source(feed).fetch_page(ACCESS_TOKEN, None).added[0]

    assert row.amount == Decimal("-18.10") and str(row.amount) == "-18.10"  # as sent, not through a float
    assert (row.provider_transaction_id, row.provider_account_id) == ("tx-a1", CARD)
    assert (row.provider_date, row.authorized_date) == (date(2026, 3, 9), date(2026, 3, 7))
    assert (row.currency, row.merchant, row.description) == ("USD", "Quillfern Books", "QUILLFERN BOOKS 0042")
    assert (row.category, row.category_detail) == ("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_BOOKSTORES")
    assert row.pending is False and row.pending_transaction_id is None and row.bad_fields == ()


def test_a_refund_becomes_positive_and_zero_stays_zero():
    assert parse_row(tx("tx-r1", Decimal("-7.25"), "2026-03-09")).amount == Decimal("7.25")
    assert str(parse_row(tx("tx-z1", 0, "2026-03-09")).amount) == "0"


@pytest.mark.parametrize("change, bad", [
    ({"amount": "18.10"}, "amount"),
    ({"amount": 18.1}, "amount"),  # a float slipped past the parser
    ({"amount": True}, "amount"),
    ({"amount": None}, "amount"),
    ({"amount": Decimal("0.12345")}, "amount"),  # more places than the column holds
    ({"amount": Decimal("1e16")}, "amount"),
    ({"amount": Decimal("NaN")}, "amount"),
    ({"date": "2026-3-9"}, "date"),
    ({"date": None}, "date"),
    ({"authorized_date": "09/03/2026"}, "authorized_date"),
    ({"iso_currency_code": None}, "currency"),
    ({"iso_currency_code": "us dollars"}, "currency"),
    ({"pending": "false"}, "pending"),
    ({"pending_transaction_id": 17}, "pending_transaction_id"),
])
def test_what_cannot_be_read_is_named_and_left_empty(change, bad):
    row = parse_row({**tx("tx-b1", Decimal("5.00"), "2026-03-09"), **change})
    assert row.bad_fields == (bad,)
    assert row.keyed


def test_an_unofficial_currency_is_used_when_there_is_no_iso_code():
    row = parse_row({**tx("tx-u1", Decimal("5.00"), "2026-03-09", currency=None), "unofficial_currency_code": "USDX"})
    assert row.currency == "USDX" and row.bad_fields == ()


@pytest.mark.parametrize("body", [
    {"modified": [], "removed": [], "next_cursor": "c", "has_more": False},
    {"added": {}, "modified": [], "removed": [], "next_cursor": "c", "has_more": False},
    {"added": ["tx"], "modified": [], "removed": [], "next_cursor": "c", "has_more": False},
    {"added": [], "modified": [], "removed": [], "next_cursor": "c", "has_more": "false"},
    {"added": [], "modified": [], "removed": [], "next_cursor": None, "has_more": False},
    {"added": [], "modified": [], "removed": [], "has_more": False},
])
def test_an_answer_without_the_fields_the_feed_depends_on_is_unreadable(body):
    with pytest.raises(PlaidTransportError) as caught:
        make_source(FakeFeed((200, body))).fetch_page(ACCESS_TOKEN, None)
    assert caught.value.kind == BAD_RESPONSE


# --- A whole update ---

def test_pages_are_read_until_there_is_no_more():
    feed = FakeFeed(
        page([tx("tx-1", 1, "2026-03-01")], cursor="cursor-01", more=True, status="INITIAL_UPDATE_COMPLETE"),
        page([tx("tx-2", 2, "2026-03-02")], [tx("tx-1", 3, "2026-03-01")], cursor="cursor-02", more=True),
        page(removed=["tx-0"], cursor="cursor-03"),
    )
    changes = read_changes(make_source(feed), ACCESS_TOKEN, "cursor-00")

    assert feed.cursors == ["cursor-00", "cursor-01", "cursor-02"]
    assert changes.complete and changes.next_cursor == "cursor-03" and changes.pages == 3 and changes.restarts == 0
    assert [r.provider_transaction_id for r in changes.added] == ["tx-1", "tx-2"]
    assert [r.provider_transaction_id for r in changes.modified] == ["tx-1"]
    assert [r.provider_transaction_id for r in changes.removed] == ["tx-0"]
    assert changes.update_status == "HISTORICAL_UPDATE_COMPLETE"
    assert [p.seq for p in changes.raw_pages] == [0, 1, 2]


def test_a_change_during_paging_restarts_once_from_the_first_cursor():
    feed = FakeFeed(
        page([tx("tx-1", 1, "2026-03-01")], cursor="cursor-01", more=True),
        api_error(MUTATION),
        page([tx("tx-1", 1, "2026-03-01"), tx("tx-9", 9, "2026-03-03")], cursor="cursor-05", more=True),
        page([tx("tx-2", 2, "2026-03-02")], cursor="cursor-06"),
    )
    changes = read_changes(make_source(feed), ACCESS_TOKEN, "cursor-00")

    assert feed.cursors == ["cursor-00", "cursor-01", "cursor-00", "cursor-05"]
    assert changes.complete and changes.restarts == 1 and changes.next_cursor == "cursor-06"
    # Only the second reading counts: nothing of the abandoned one is carried over.
    assert [r.provider_transaction_id for r in changes.added] == ["tx-1", "tx-9", "tx-2"]
    assert changes.pages == 2 and len(changes.raw_pages) == 3


def test_a_second_change_during_paging_ends_the_read():
    feed = FakeFeed(api_error(MUTATION), page(cursor="cursor-01", more=True), api_error(MUTATION))
    changes = read_changes(make_source(feed), ACCESS_TOKEN, None)

    assert not changes.complete and changes.error_code == MUTATION and changes.restarts == 1
    assert changes.added == () and changes.next_cursor is None
    assert len(feed.requests) == 3


@pytest.mark.parametrize("answer, code", [
    (api_error("ITEM_LOGIN_REQUIRED", "ITEM_ERROR"), "ITEM_LOGIN_REQUIRED"),
    (api_error("INTERNAL_SERVER_ERROR", "API_ERROR", 500), "INTERNAL_SERVER_ERROR"),
    (TimeoutError(), "timeout"),
    (ConnectionError(), "connection"),
    ((502, "<html>bad gateway</html>"), "server"),
    ((200, "not json"), "bad_response"),
])
def test_another_failure_ends_the_read_with_its_code(answer, code):
    feed = FakeFeed(page([tx("tx-1", 1, "2026-03-01")], cursor="cursor-01", more=True), answer)
    changes = read_changes(make_source(feed), ACCESS_TOKEN, None)

    assert not changes.complete and changes.error_code == code
    assert changes.added == () and changes.next_cursor is None and len(changes.raw_pages) == 1
    assert len(feed.requests) == 2  # no retry inside a run


def test_more_without_a_new_cursor_is_not_followed_for_ever():
    for stuck in ("", "cursor-00"):
        feed = FakeFeed(page(cursor=stuck, more=True))
        changes = read_changes(make_source(feed), ACCESS_TOKEN, "cursor-00")
        assert not changes.complete and changes.error_code == BAD_RESPONSE and len(feed.requests) == 1


def test_a_feed_that_never_ends_is_stopped():
    feed = FakeFeed(*[page(cursor=f"cursor-{n}", more=True) for n in range(MAX_PAGES + 5)])
    changes = read_changes(make_source(feed), ACCESS_TOKEN, None)
    assert not changes.complete and changes.error_code == TOO_MANY_PAGES and len(feed.requests) == MAX_PAGES


@pytest.mark.parametrize("bad_page", [
    page([{**tx("tx-1", 1, "2026-03-01"), "transaction_id": None}]),
    page([{**tx("tx-1", 1, "2026-03-01"), "account_id": ""}]),
    page(modified=[{**tx("tx-1", 1, "2026-03-01"), "transaction_id": "x" * 200}]),
    page(removed=[{"account_id": CARD}]),
])
def test_a_row_without_its_key_stops_the_update_instead_of_being_passed_over(bad_page):
    changes = read_changes(make_source(FakeFeed(bad_page)), ACCESS_TOKEN, None)
    assert not changes.complete and changes.error_code == UNKEYED_ROW and changes.next_cursor is None


def test_an_empty_cursor_with_nothing_more_means_nothing_yet():
    changes = read_changes(make_source(FakeFeed(page(cursor="", status="NOT_READY"))), ACCESS_TOKEN, None)
    assert changes.complete and changes.next_cursor is None and changes.update_status == "NOT_READY"


@pytest.mark.parametrize("answers", [
    [page([tx("tx-1", 1, "2026-03-01")], cursor="")],
    [page(modified=[tx("tx-1", 1, "2026-03-01")], cursor="")],
    [page(removed=["tx-0"], cursor="")],
    [page([tx("tx-1", 1, "2026-03-01")], cursor="cursor-01", more=True), page(cursor="")],  # rows on an earlier page
])
def test_an_update_that_holds_rows_but_ends_without_a_cursor_is_not_complete(answers):
    """Applying it would store the rows and leave the old cursor: the next run would read them as new again."""
    feed = FakeFeed(*answers)
    changes = read_changes(make_source(feed), ACCESS_TOKEN, "cursor-00")

    assert not changes.complete and changes.error_code == BAD_RESPONSE
    assert (changes.added, changes.modified, changes.removed, changes.next_cursor) == ((), (), (), None)
    assert len(changes.raw_pages) == len(answers) == len(feed.requests)


def test_reprs_hold_no_token_and_no_response_body():
    feed = FakeFeed(page([tx("tx-1", 1, "2026-03-01")]))
    source = make_source(feed)
    fetched = source.fetch_page(ACCESS_TOKEN, None)
    assert ACCESS_TOKEN not in repr(source) and "secret-test" not in repr(source)
    assert "QUILLFERN" not in repr(fetched.raw)


# --- Hosted Link ---

def test_create_link_new_mode_requests_transactions_730_days_and_no_optional_products():
    feed = FakeFeed(link_created())
    session = make_source(feed).create_link(client_user_id="homehub-card-conn-1")

    assert session.link_token == LINK_TOKEN and session.hosted_link_url == HOSTED_URL
    assert LINK_TOKEN not in repr(session) and HOSTED_URL not in repr(session)
    assert len(feed.requests) == 1
    url, body = feed.requests[0]
    assert url == "https://sandbox.plaid.com/link/token/create"
    assert body["products"] == ["transactions"]
    assert body["transactions"] == {"days_requested": HISTORY_DAYS_REQUESTED}
    assert body["hosted_link"] == {"url_lifetime_seconds": 3600}
    assert "optional_products" not in body
    assert "additional_consented_products" not in body
    assert "access_token" not in body


def test_create_link_update_mode_sends_access_token_without_products():
    feed = FakeFeed(link_created(), link_created())
    source = make_source(feed)
    source.create_link(client_user_id="homehub-card-conn-1", access_token=ACCESS_TOKEN)
    source.create_link(client_user_id="homehub-card-conn-1", access_token=ACCESS_TOKEN, select_accounts=True)

    first_body, second_body = feed.requests[0][1], feed.requests[1][1]
    assert first_body["access_token"] == ACCESS_TOKEN
    assert "products" not in first_body and "transactions" not in first_body and "update" not in first_body
    assert second_body["access_token"] == ACCESS_TOKEN
    assert second_body["update"] == {"account_selection_enabled": True}
    assert "products" not in second_body and "transactions" not in second_body

    with pytest.raises(ValueError):
        source.create_link(client_user_id="homehub-card-conn-1", select_accounts=True)


@pytest.mark.parametrize("payload", [{"hosted_link_url": HOSTED_URL}, {"link_token": LINK_TOKEN}, {}])
def test_create_link_rejects_missing_required_fields(payload):
    with pytest.raises(PlaidTransportError) as caught:
        make_source(FakeFeed((200, payload))).create_link(client_user_id="homehub-card-conn-1")
    assert caught.value.kind == BAD_RESPONSE
