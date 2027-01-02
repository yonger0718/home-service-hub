"""Review Focus 2 across every write endpoint: MOZE rows answer 409 locked_until_cutover until
ACCOUNTING_IMPORT_LOCKED=true; account settings and new manual rows are always allowed."""

import uuid

import pytest
from sqlalchemy import select

from app.main import app
from app.models import Account, EntryGroup, LedgerEntry
from tests.split_confirmation import confirmed_split_put

DAY = "2026-09-10"


@pytest.fixture()
def books(seed, db_session) -> dict:
    """Imported rows of every shape a write endpoint can target (synthetic)."""
    imported = {"source": "moze_backup"}
    wallet = seed.account("錢包", opening="1000", moze_id="acc-1")
    bank = seed.account("銀行", moze_id="acc-2")
    alan = seed.counterparty("Alan")
    expense = seed.entry(wallet, "-1200", moze_id="rec-1", **imported)
    receivable = seed.entry(wallet, "-420", kind="receivable", counterparty_id=alan.id, moze_id="rec-2", **imported)
    transfer = uuid.uuid4()
    out_leg = seed.entry(wallet, "-300", kind="transfer_out", transfer_group_id=transfer, moze_id="rec-3", **imported)
    seed.entry(bank, "300", kind="transfer_in", transfer_group_id=transfer, moze_id="rec-4", **imported)
    split = seed.group(moze_id="pkg-1", name="聚餐")
    member = seed.entry(wallet, "-60", group_id=split.id, moze_id="rec-5", **imported)
    seed.entry(bank, "-40", group_id=split.id, moze_id="rec-6", **imported)
    manual = seed.entry(wallet, "-10")
    db_session.commit()
    return {
        "wallet": wallet.id, "bank": bank.id, "expense": expense.id, "receivable": receivable.id,
        "transfer": str(transfer), "out_leg": out_leg.id, "split": split.id, "member": member.id, "manual": manual.id,
    }


def _entry_body(books: dict, **fields) -> dict:
    body = {"account_id": books["wallet"], "kind": "expense", "amount": "80", "entry_date": DAY}
    body.update(fields)
    return body


CASES = {
    "put_entry": lambda b: ("PUT", f"/entries/{b['expense']}", _entry_body(b), 200),
    "delete_entry": lambda b: ("DELETE", f"/entries/{b['expense']}", None, 200),
    "reward_reprice": lambda b: ("POST", f"/entries/{b['expense']}/reward-reprice", {"keep": True}, 200),
    "put_group_member": lambda b: ("PUT", f"/entries/{b['member']}", _entry_body(b), 200),
    "settle": lambda b: (
        "POST", f"/entries/{b['receivable']}/settle", {"account_id": b["wallet"], "amount": "100", "entry_date": DAY}, 201,
    ),
    "reopen_debt": lambda b: ("POST", f"/entries/{b['receivable']}/reopen", None, 200),
    "close_debt": lambda b: ("POST", f"/entries/{b['receivable']}/close", None, 200),
    "refund": lambda b: ("POST", f"/entries/{b['expense']}/refund", {"amount": "50", "entry_date": DAY}, 201),
    "refund_group_member": lambda b: ("POST", f"/entries/{b['member']}/refund", {"amount": "10", "entry_date": DAY}, 201),
    "put_transfer": lambda b: (
        "PUT", f"/transfers/{b['transfer']}",
        {"from_account_id": b["wallet"], "to_account_id": b["bank"], "out_amount": "250", "entry_date": DAY}, 200,
    ),
    "delete_transfer_leg": lambda b: ("DELETE", f"/entries/{b['out_leg']}", None, 200),
    "put_split": lambda b: (
        "PUT", f"/splits/{b['split']}",
        {"entry_date": DAY, "members": [_entry_body(b, amount="40"), _entry_body(b, amount="20")]}, 200,
    ),
    "convert_entry": lambda b: (
        "PUT", f"/entries/{b['expense']}/split",
        {"entry_date": DAY, "members": [_entry_body(b, id=b["expense"]), _entry_body(b, amount="20")]}, 200,
    ),
    "delete_split": lambda b: ("DELETE", f"/splits/{b['split']}", None, 204),
    "merge_entries": lambda b: ("POST", "/splits/merge", {"entry_ids": [b["expense"], b["manual"]]}, 201),
    "release_split": lambda b: ("POST", f"/splits/{b['split']}/release", None, 200),
}


def _snapshot(db) -> list[tuple]:
    db.expire_all()
    entries = db.execute(
        select(
            LedgerEntry.id, LedgerEntry.amount, LedgerEntry.source, LedgerEntry.account_id,
            LedgerEntry.settles_entry_id, LedgerEntry.refunds_entry_id, LedgerEntry.group_id,
        ).order_by(LedgerEntry.id)
    ).all()
    groups = db.execute(select(EntryGroup.id, EntryGroup.name).order_by(EntryGroup.id)).all()
    return [tuple(row) for row in entries] + [tuple(row) for row in groups]


@pytest.mark.parametrize("case", sorted(CASES))
def test_write_on_a_moze_row_is_refused_before_cutover(client, books, case):
    method, path, body, _ = CASES[case](books)

    response = client.request(method, path, json=body)

    assert (response.status_code, response.json()["message"]) == (409, "locked_until_cutover")


def test_refused_writes_change_nothing(client, db_session, books):
    before = _snapshot(db_session)

    for case in CASES.values():
        method, path, body, _ = case(books)
        assert client.request(method, path, json=body).status_code == 409

    assert _snapshot(db_session) == before


@pytest.mark.parametrize("case", sorted(CASES))
def test_write_on_a_moze_row_succeeds_after_cutover(client, books, case, monkeypatch):
    monkeypatch.setenv("ACCOUNTING_IMPORT_LOCKED", "true")
    method, path, body, expected = CASES[case](books)

    response = confirmed_split_put(client, path, body) if case == "put_split" else client.request(method, path, json=body)

    assert response.status_code == expected, response.text


@pytest.mark.parametrize(
    "marks",
    [{"source": "moze_import"}, {"source": "moze_backup"}, {"source": "manual", "moze_id": "rec-77"}],
    ids=["moze_import", "moze_backup", "moze_id_only"],
)
def test_every_moze_marker_locks(client, db_session, seed, marks):
    wallet = seed.account("錢包")
    entry = seed.entry(wallet, "-100", **marks)
    db_session.commit()

    response = client.put(
        f"/entries/{entry.id}", json={"account_id": wallet.id, "kind": "expense", "amount": "1", "entry_date": DAY}
    )

    assert (response.status_code, response.json()["message"]) == (409, "locked_until_cutover")


def test_account_settings_are_editable_on_an_imported_account_while_unlocked(client, db_session, books):
    response = client.put(
        f"/accounts/{books['wallet']}",
        json={"name": "錢包", "currency": "TWD", "opening_balance": "1000", "icon": "👛", "closing_day": 5},
    )

    assert response.status_code == 200
    db_session.expire_all()
    account = db_session.get(Account, books["wallet"])
    assert (account.icon, account.closing_day, account.settings_locally_edited, account.moze_id) == (
        "👛", 5, True, "acc-1",
    )


def test_manual_rows_stay_writable_while_unlocked(client, db_session, books):
    created = client.post("/entries", json=_entry_body(books))
    edited = client.put(f"/entries/{books['manual']}", json=_entry_body(books, amount="12"))
    deleted = client.delete(f"/entries/{created.json()['id']}")

    assert created.status_code == 201
    assert edited.status_code == 200 and edited.json()["amount"] == "-12.0000"
    assert deleted.status_code == 200


EXPECTED_WRITES = {
    ("/entries", "POST"), ("/entries/{entry_id}", "PUT"), ("/entries/{entry_id}", "DELETE"),
    ("/entries/{entry_id}/split", "PUT"), ("/entries/{entry_id}/reward-rules", "PUT"),
    ("/entries/{entry_id}/reward-reprice", "POST"),
    ("/entries/{entry_id}/settle", "POST"), ("/entries/{entry_id}/refund", "POST"),
    ("/entries/{entry_id}/reopen", "POST"), ("/entries/{entry_id}/close", "POST"),
    # Not a ledger write: the owner's confirmation of a close event (#401); the cutover lock does not apply.
    ("/debt-events/{event_id}/review", "POST"),
    ("/transfers", "POST"), ("/transfers/{group_id}", "PUT"),
    ("/splits", "POST"), ("/splits/{group_id}", "PUT"), ("/splits/{group_id}", "DELETE"),
    # Merge existing entries into a new split / release a split: the group link only; an imported member or group
    # answers locked_until_cutover.
    ("/splits/merge", "POST"), ("/splits/{group_id}/release", "POST"),
    ("/balance-adjustments", "POST"),
    ("/accounts", "POST"), ("/accounts/{account_id}", "PUT"), ("/accounts/{account_id}", "PATCH"), ("/accounts/{account_id}", "DELETE"),
    ("/accounts/{account_id}/reset-settings-flag", "POST"),
    ("/account-groups", "POST"), ("/account-groups/order", "PUT"),
    ("/account-groups/{group_id}", "PUT"), ("/account-groups/{group_id}", "DELETE"),
    ("/categories", "POST"), ("/categories/order", "PUT"),
    ("/categories/{category_id}", "PUT"), ("/categories/{category_id}", "DELETE"),
    ("/projects", "POST"), ("/projects/{project_id}", "PUT"), ("/projects/{project_id}", "DELETE"),
    ("/counterparties", "POST"), ("/counterparties/{counterparty_id}", "PUT"),
    ("/counterparties/{counterparty_id}", "DELETE"),
    ("/preference", "PUT"),
    ("/imports/moze", "POST"), ("/imports/moze-backup", "POST"),
    # Schedules: PUT / DELETE of an imported definition answer locked_until_cutover (schedule_service, D36).
    ("/schedules/definitions", "POST"), ("/schedules/definitions/{definition_id}", "PUT"),
    ("/schedules/definitions/{definition_id}", "DELETE"),
    # State actions are allowed on imported definitions before cutover (spec "Imported definitions before cutover").
    ("/schedules/definitions/{definition_id}/pause", "POST"), ("/schedules/definitions/{definition_id}/resume", "POST"),
    ("/schedules/definitions/{definition_id}/end", "POST"), ("/schedules/definitions/{definition_id}/mode", "PUT"),
    ("/schedules/definitions/{definition_id}/catch-up", "POST"),
    # Attach a loan to an installment (spec 2026-10-23 §4.1): payable + balance adjustment under the definition lock.
    ("/schedules/definitions/{definition_id}/loan", "POST"),
    # Instance actions; repost / reopen of a MOZE-booked period answer locked_until_cutover (spec "Instance endpoints").
    ("/schedules/instances/{instance_id}", "PUT"), ("/schedules/instances/{instance_id}/post", "POST"),
    ("/schedules/instances/{instance_id}/skip", "POST"), ("/schedules/instances/{instance_id}/reopen", "POST"),
    ("/schedules/instances/{instance_id}/repost", "POST"),
    ("/schedules/instances/{instance_id}/accept-partial", "POST"),
    # The daily job, now (acted_by auto; the job posts without the cutover check, D34).
    ("/schedules/run-now", "POST"),
    # Statement ingest and reconciliation settings (feature-gated): statement tables only, never ledger rows.
    ("/statements/ingest/run", "POST"), ("/statements/ingest-runs", "POST"),
    ("/statements/ingest-runs/{run_id}/claim", "POST"), ("/statements/ingest-runs/{run_id}/renew", "POST"),
    ("/statements/ingest-runs/{run_id}/finish", "POST"),
    ("/statements/files", "POST"), ("/statements/files/{file_id}", "PATCH"),
    ("/statements/sources", "POST"), ("/statements/sources/mark-removed", "POST"),
    ("/statements/revisions", "POST"), ("/settings/reconciliation", "PUT"),
    ("/accounts/{account_id}/statements/{statement_id}/reconcile", "POST"), ("/reconciliation/sweep", "POST"),
    ("/reconciliation/settlements/run", "POST"),
    # Owner statements: a manual statement (statement tables, reconcile) and the confirm (case and statement rows).
    ("/accounts/{account_id}/statements", "POST"), ("/accounts/{account_id}/statements/{statement_id}/confirm", "POST"),
    # Retire a duplicate statement (admin): statement, event, case, coverage and audit rows, never ledger rows.
    ("/accounts/{account_id}/statements/{statement_id}/retire", "POST"),
    # Reconciliation actions (engine: ledger writes under the action's own locks) and proposals (proposal rows only).
    ("/reconciliation/cases/{case_id}/actions", "POST"), ("/reconciliation/cases/{case_id}/dismiss", "POST"),
    ("/reconciliation/actions/{action_id}/revert", "POST"), ("/reconciliation/cases/{case_id}/proposals", "POST"),
    ("/reconciliation/proposals/{proposal_id}/apply", "POST"), ("/reconciliation/proposals/{proposal_id}/reject", "POST"),
    # Inbox (spec 2026-10-21): batch apply = engine actions under the engine's own locks; owner rules = rule rows only.
    ("/reconciliation/inbox/apply", "POST"), ("/reconciliation/owner-rules/{rule_id}", "PATCH"),
    ("/reconciliation/owner-rules/{rule_id}", "DELETE"),
    # Reports (openspec add-accounting-reports): budget and saved_report rows only, never ledger rows.
    ("/reports/budgets", "POST"), ("/reports/budgets/{budget_id}", "PUT"), ("/reports/budgets/{budget_id}", "DELETE"),
    ("/reports/saved", "POST"), ("/reports/saved/{report_id}", "PUT"), ("/reports/saved/{report_id}", "DELETE"),
    # Reward rules (spec 2026-10-31 §5.3): account settings — MOZE-imported rules are editable; never locked_until_cutover.
    ("/accounts/{account_id}/reward-rules", "POST"), ("/accounts/{account_id}/reward-rules/order", "PUT"),
    ("/accounts/{account_id}/reward-rules/{rule_id}", "PUT"), ("/accounts/{account_id}/reward-rules/{rule_id}", "DELETE"),
    # Account logo image (spec 2026-11-02 §5): account settings — never locked_until_cutover.
    ("/accounts/{account_id}/logo", "PUT"), ("/accounts/{account_id}/logo", "DELETE"),
    # 釘選 (add-pinned-accounts-categories): sets `is_pinned` on an account or a category and nothing else; settings,
    # never locked_until_cutover (and the account one does not set settings_locally_edited).
    ("/accounts/{account_id}/pin", "PUT"), ("/categories/{category_id}/pin", "PUT"),
    # Reward engine (spec 2026-11-03 §6): posts a manual rule's accrual by INSERTing a new engine reward row
    # (source 'rule'); it edits no imported row, so it is never locked_until_cutover.
    ("/reward-accruals/{accrual_id}/post", "POST"),
    # E-invoice import (worker, ingest scope): writes only einvoice tables, never an imported ledger row.
    ("/einvoices/import", "POST"),
    # E-invoice matcher run (worker, ingest scope): writes einvoice tables and stamps a NULL invoice_number only.
    ("/einvoices/match", "POST"),
    # E-invoice owner actions (write scope, spec §7.5; replace = D12 換一張發票): einvoice tables plus a NULL-only
    # invoice_number stamp / its clear; mutes and the runbook dismiss write einvoice tables only; preferences merge one settings key.
    ("/einvoices/{invoice_id}/link", "POST"), ("/einvoices/{invoice_id}/unlink", "POST"),
    ("/einvoices/{invoice_id}/replace", "POST"),
    ("/einvoices/{invoice_id}/dismiss", "POST"), ("/einvoices/{invoice_id}/undismiss", "POST"),
    # restore (#454) = the 復原 of a link or dismissal: the same stamp clear as unlink, nothing else on the entry.
    ("/einvoices/{invoice_id}/restore", "POST"),
    ("/einvoices/mutes/{tax_id}", "POST"), ("/einvoices/mutes/{tax_id}", "DELETE"), ("/einvoices/preferences", "PATCH"),
    ("/einvoices/runbook-dismiss", "POST"),
    # Auto-pay switch (write scope, notification center E3a): merges auto_pay.enabled / enabled_from into the settings
    # row only; no ledger row.
    ("/settings/reconciliation/auto-pay", "PATCH"),
    # Card feed review actions (write scope, AMEX step 3): change only the feed row's state / match and its decision
    # columns (decided_at, decided_by, decision_note); link points the row at an existing entry and never edits or
    # creates a ledger row, so none is locked_until_cutover.
    ("/card-feed/review/{row_id}/link", "POST"), ("/card-feed/review/{row_id}/ignore", "POST"),
    ("/card-feed/review/{row_id}/reopen", "POST"),
    # Card feed review page API: bulk-link is the single link applied to several rows in one transaction (no ledger
    # row edited or created); book-credit INSERTs a new manual reward row on the card and links the feed row to it,
    # editing no imported row, so neither is locked_until_cutover.
    ("/card-feed/review/bulk-link", "POST"), ("/card-feed/review/{row_id}/book-credit", "POST"),
}


def test_write_routes_inventory():
    writes = {
        (route.path, method)
        for route in app.routes
        for method in (getattr(route, "methods", None) or set()) & {"POST", "PUT", "PATCH", "DELETE"}
    }
    assert writes == EXPECTED_WRITES
