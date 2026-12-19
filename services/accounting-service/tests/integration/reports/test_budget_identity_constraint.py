"""Database-enforced uniqueness for live budgets (`uq_budget_identity_live`) and saved report names
(`saved_report_name_key`): racing duplicates become 409 ConflictError instead of 500 IntegrityError (#252)."""

from decimal import Decimal
import queue
import threading
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.models import Budget, SavedReport
from app.schemas.reports import BudgetAmendIn, BudgetIn, SavedReportIn
from app.services import budget_service, saved_report_service
from app.services.errors import ConflictError, violates
from tests.helpers import wait_until_blocked


def _report_payload(name: str = "測試報表", **over) -> dict:
    config = {"v": 1, "period": {"preset": "last_6_months"}, "metric": "expense", "group_by": "category",
              "filters": {}}
    return {"name": name, "config": config, "chart": "bar", "pinned": False, **over}


def _saved_report_in(name: str = "測試報表", **over) -> SavedReportIn:
    return SavedReportIn.model_validate(_report_payload(name=name, **over))


def _budgets(db_session) -> list[Budget]:
    db_session.expire_all()
    return list(db_session.scalars(select(Budget).order_by(Budget.id)))


def _saved_reports(db_session) -> list[SavedReport]:
    db_session.expire_all()
    return list(db_session.scalars(select(SavedReport).order_by(SavedReport.id)))


# --- partial unique index `uq_budget_identity_live` --------------------------------------------------------------


def test_index_rejects_duplicate_live_category_budget_and_allows_archived_and_other_month(db_session, seed):
    cat = seed.category("測試餐飲")
    db_session.commit()

    db_session.add(Budget(scope="category", category_id=cat.id, amount=Decimal("1000"), effective_from="2026-10"))
    db_session.commit()

    db_session.add(Budget(scope="category", category_id=cat.id, amount=Decimal("2000"), effective_from="2026-10"))
    with pytest.raises(IntegrityError) as excinfo:
        db_session.commit()
    assert excinfo.value.orig.diag.constraint_name == "uq_budget_identity_live"
    db_session.rollback()

    # An archived row beside a live row of the same identity is allowed.
    db_session.add(Budget(scope="category", category_id=cat.id, amount=Decimal("1500"), effective_from="2026-10",
                          archived=True))
    # The same category in a different month is allowed.
    db_session.add(Budget(scope="category", category_id=cat.id, amount=Decimal("1800"), effective_from="2026-11"))
    db_session.commit()
    assert len(_budgets(db_session)) == 3


def test_index_rejects_duplicate_live_project_budget(db_session, seed):
    project = seed.project("測試專案")
    db_session.commit()

    db_session.add(Budget(scope="project", project_id=project.id, amount=Decimal("5000")))
    db_session.commit()

    db_session.add(Budget(scope="project", project_id=project.id, amount=Decimal("6000")))
    with pytest.raises(IntegrityError) as excinfo:
        db_session.commit()
    assert excinfo.value.orig.diag.constraint_name == "uq_budget_identity_live"
    db_session.rollback()

    # Archived project budget beside the live one is allowed.
    db_session.add(Budget(scope="project", project_id=project.id, amount=Decimal("4000"), archived=True))
    db_session.commit()
    assert len(_budgets(db_session)) == 2


def test_index_coalesces_null_identity_columns(db_session):
    # Total budget: both category_id and project_id are NULL.
    db_session.add(Budget(scope="total", amount=Decimal("10000"), effective_from="2026-10"))
    db_session.commit()

    db_session.add(Budget(scope="total", amount=Decimal("12000"), effective_from="2026-10"))
    with pytest.raises(IntegrityError) as excinfo:
        db_session.commit()
    assert excinfo.value.orig.diag.constraint_name == "uq_budget_identity_live"
    db_session.rollback()

    # All three nullable identity columns NULL (category_id, project_id, effective_from).
    db_session.add(Budget(scope="total", amount=Decimal("9000"), effective_from=None))
    db_session.commit()

    db_session.add(Budget(scope="total", amount=Decimal("8000"), effective_from=None))
    with pytest.raises(IntegrityError) as excinfo:
        db_session.commit()
    assert excinfo.value.orig.diag.constraint_name == "uq_budget_identity_live"
    db_session.rollback()


# --- budget_service constraint mapping & savepoint ---------------------------------------------------------------


def test_budget_create_maps_constraint_and_keeps_session_usable(db_session, seed, monkeypatch):
    cat = seed.category("測試購物")
    project = seed.project("測試旅程")
    db_session.commit()

    budget_service.create(db_session, BudgetIn(scope="category", category_id=cat.id, amount=Decimal("3000"),
                                               effective_from="2026-10"))
    budget_service.create(db_session, BudgetIn(scope="project", project_id=project.id, amount=Decimal("8000")))
    db_session.commit()

    monkeypatch.setattr(budget_service, "_starting_in", lambda *args, **kwargs: None)

    # work of the same transaction done before the refusals, not yet committed
    earlier_id = budget_service.create(db_session, BudgetIn(scope="total", amount=Decimal("15000"),
                                                            effective_from="2026-09"))

    with pytest.raises(ConflictError, match="^budget already starts in 2026-10$"):
        budget_service.create(db_session, BudgetIn(scope="category", category_id=cat.id, amount=Decimal("3500"),
                                                   effective_from="2026-10"))

    with pytest.raises(ConflictError, match="^project already has a budget$"):
        budget_service.create(db_session, BudgetIn(scope="project", project_id=project.id, amount=Decimal("9000")))

    # The savepoint took back the refused insert only: the earlier uncommitted write is kept, and another
    # non-conflicting write commits with it.
    created_id = budget_service.create(db_session, BudgetIn(scope="total", amount=Decimal("20000"),
                                                            effective_from="2026-10"))
    db_session.commit()
    rows = _budgets(db_session)
    assert len(rows) == 4
    assert {earlier_id, created_id} <= {r.id for r in rows if r.scope == "total"}


def test_budget_amend_maps_constraint_and_keeps_session_usable(db_session, seed, monkeypatch):
    cat = seed.category("測試交通")
    db_session.commit()

    first_id = budget_service.create(db_session, BudgetIn(scope="category", category_id=cat.id, amount=Decimal("2000"),
                                                          effective_from="2026-10"))
    budget_service.amend(db_session, first_id, BudgetAmendIn(amount=Decimal("2500"), effective_from="2026-11"))
    db_session.commit()

    monkeypatch.setattr(budget_service, "_starting_in", lambda *args, **kwargs: None)

    with pytest.raises(ConflictError, match="^budget already starts in 2026-11$"):
        budget_service.amend(db_session, first_id, BudgetAmendIn(amount=Decimal("2800"), effective_from="2026-11"))

    # Savepoint kept the session usable: amending a new month succeeds and commits cleanly.
    dec_id = budget_service.amend(db_session, first_id, BudgetAmendIn(amount=Decimal("3000"), effective_from="2026-12"))
    db_session.commit()
    rows = _budgets(db_session)
    assert len(rows) == 3
    assert [r.effective_from for r in rows] == ["2026-10", "2026-11", "2026-12"]
    assert rows[-1].id == dec_id


def test_budget_other_integrity_error_propagates(db_session):
    bad = SimpleNamespace(scope="total", category_id=None, project_id=None, amount=Decimal("-10"),
                          effective_from="2026-10")
    with pytest.raises(IntegrityError) as excinfo:
        budget_service.create(db_session, bad)
    assert excinfo.value.orig.diag.constraint_name == "ck_budget_amount_positive"


# --- saved_report_service constraint mapping & savepoint ---------------------------------------------------------


def test_saved_report_create_and_update_map_constraint_and_keep_session_usable(db_session, monkeypatch):
    first_id = saved_report_service.create(db_session, _saved_report_in(name="月度報表"))
    second_id = saved_report_service.create(db_session, _saved_report_in(name="年度報表"))
    db_session.commit()

    monkeypatch.setattr(saved_report_service, "_check_name", lambda *args, **kwargs: None)

    with pytest.raises(ConflictError, match="^a saved report with this name already exists$"):
        saved_report_service.create(db_session, _saved_report_in(name="月度報表"))

    with pytest.raises(ConflictError, match="^a saved report with this name already exists$"):
        saved_report_service.update(db_session, second_id, _saved_report_in(name="月度報表"))

    # Savepoint kept the session usable and left the existing row untouched.
    third_id = saved_report_service.create(db_session, _saved_report_in(name="季度報表"))
    db_session.commit()
    rows = _saved_reports(db_session)
    assert [(r.id, r.name) for r in rows] == [(first_id, "月度報表"), (second_id, "年度報表"), (third_id, "季度報表")]


@pytest.mark.parametrize("name", ["無效圖表", "saved_report_name_key"])
def test_saved_report_other_integrity_error_propagates(db_session, name):
    """A NOT NULL violation carries no constraint name and quotes the row in its detail: a report that is itself
    named like the constraint must not turn it into a duplicate-name conflict (review of PR #525)."""
    bad = SimpleNamespace(name=name, config=SimpleNamespace(stored=lambda: {"filters": {}}),
                          chart=None, pinned=False, sort_order=0)
    with pytest.raises(IntegrityError) as excinfo:
        saved_report_service.create(db_session, bad)
    assert excinfo.value.orig.pgcode == "23502"


def test_violates_names_the_constraint_exactly(db_session):
    """`violates` matches the unique violation of the named constraint only: the violation of another unique
    constraint is not a match (review of PR #525)."""
    db_session.add(SavedReport(name="重複名稱", config={"filters": {}}, chart="bar", sort_order=0))
    db_session.flush()
    with pytest.raises(IntegrityError) as excinfo:
        with db_session.begin_nested():
            db_session.add(SavedReport(name="重複名稱", config={"filters": {}}, chart="bar", sort_order=1))
            db_session.flush()
    assert violates(excinfo.value, "saved_report_name_key")
    assert not violates(excinfo.value, "uq_budget_identity_live")
    db_session.rollback()


# --- API 409 envelope with pre-checks bypassed -------------------------------------------------------------------


def test_budget_api_returns_409_envelope_when_precheck_misses(client, ledger, monkeypatch):
    created = client.post("/reports/budgets", json={
        "scope": "category", "category_id": ledger.food, "amount": "5000", "effective_from": "2026-10",
    })
    assert created.status_code == 201, created.text
    budget_id = created.json()["id"]
    amended = client.put(f"/reports/budgets/{budget_id}", json={"amount": "6000", "effective_from": "2026-11"})
    assert amended.status_code == 200, amended.text
    proj = client.post("/reports/budgets", json={"scope": "project", "project_id": ledger.trip, "amount": "20000"})
    assert proj.status_code == 201, proj.text

    monkeypatch.setattr(budget_service, "_starting_in", lambda *args, **kwargs: None)

    dup_cat = client.post("/reports/budgets", json={
        "scope": "category", "category_id": ledger.food, "amount": "5500", "effective_from": "2026-10",
    })
    assert dup_cat.status_code == 409
    assert dup_cat.json()["message"] == "budget already starts in 2026-10"

    dup_proj = client.post("/reports/budgets", json={"scope": "project", "project_id": ledger.trip, "amount": "25000"})
    assert dup_proj.status_code == 409
    assert dup_proj.json()["message"] == "project already has a budget"

    dup_amend = client.put(f"/reports/budgets/{budget_id}", json={"amount": "6500", "effective_from": "2026-11"})
    assert dup_amend.status_code == 409
    assert dup_amend.json()["message"] == "budget already starts in 2026-11"


def test_saved_report_api_returns_409_envelope_when_precheck_misses(client, ledger, monkeypatch):
    first = client.post("/reports/saved", json=_report_payload(name="同名報表"))
    assert first.status_code == 201, first.text
    other = client.post("/reports/saved", json=_report_payload(name="另一報表"))
    assert other.status_code == 201, other.text

    monkeypatch.setattr(saved_report_service, "_check_name", lambda *args, **kwargs: None)

    dup_create = client.post("/reports/saved", json=_report_payload(name="同名報表"))
    assert dup_create.status_code == 409
    assert dup_create.json()["message"] == "a saved report with this name already exists"

    dup_update = client.put(f"/reports/saved/{other.json()['id']}", json=_report_payload(name="同名報表"))
    assert dup_update.status_code == 409
    assert dup_update.json()["message"] == "a saved report with this name already exists"


# --- two-session race test for budgets ---------------------------------------------------------------------------


def test_budget_create_race_across_two_sessions_is_conflict_not_integrity_error(db_session, seed, pg_engine):
    cat = seed.category("併發類別")
    db_session.commit()
    payload = BudgetIn(scope="category", category_id=cat.id, amount=Decimal("4000"), effective_from="2026-10")

    factory = sessionmaker(bind=pg_engine, autoflush=False)
    first, second = factory(), factory()
    pids: queue.Queue = queue.Queue()
    results: queue.Queue = queue.Queue()

    def racer():  # owns the second session: nothing else touches it while the thread may be running
        try:
            pids.put(second.execute(text("SELECT pg_backend_pid()")).scalar_one())
            results.put(budget_service.create(second, payload))
        except BaseException as exc:  # noqa: BLE001
            results.put(exc)
        finally:
            second.rollback()
            second.close()

    thread = threading.Thread(target=racer)
    try:
        budget_service.create(first, payload)  # inserted and flushed, not yet committed
        first_pid = first.execute(text("SELECT pg_backend_pid()")).scalar_one()
        thread.start()
        wait_until_blocked(pg_engine, pids.get(timeout=5.0), blocker_pid=first_pid)
        first.commit()
    finally:
        first.rollback()  # a failed wait releases the blocker before the join (a no-op after the commit)
        if thread.ident is not None:
            thread.join(5.0)
        first.close()
    assert not thread.is_alive()
    outcome = results.get(timeout=5.0)

    assert not isinstance(outcome, IntegrityError), outcome
    assert isinstance(outcome, ConflictError) and str(outcome) == "budget already starts in 2026-10", outcome
    rows = _budgets(db_session)
    assert len(rows) == 1 and rows[0].category_id == cat.id and rows[0].effective_from == "2026-10"
