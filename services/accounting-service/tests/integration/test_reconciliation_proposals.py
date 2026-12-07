"""Agent proposals (R1c Task 9; rulings 21, 27, 31): create, list with supersession on read, apply through the
engine, reject, the locking races and `agent` coverage surviving reconcile. Synthetic data only."""
import queue
import threading
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app import auth
from app.models import (
    AccountStatement, EntryGroup, LedgerEntry, ReconciliationAction, ReconciliationAudit, ReconciliationCase,
    ReconciliationProposal,
)
from app.schemas.reconciliation import ProposalIn
from app.services import proposal_service
from app.services import reconciliation_service as rec
from app.services.errors import CodedConflictError, CodedValidationError
from app.services.reconciliation_actions import engine
from app.services.reconciliation_actions.coverage_actions import MatchAction
from tests.helpers import race, wait_until_blocked
from tests.integration.statement_fixtures import (  # noqa: F401  (run is a fixture)
    _active, _card, _cases, _open_beside_gap, _code, _line, _reconcile, _submit, run,
)

TOKENS = "spa:spa-token,hermes:hermes-token,hermes2:hermes2-token"
SCOPES = "spa=legacy; hermes=read,propose; hermes2=read,propose"
S = {"Authorization": "Bearer spa-token"}
H = {"Authorization": "Bearer hermes-token"}
H2 = {"Authorization": "Bearer hermes2-token"}
DAY = date(2026, 9, 3)


@pytest.fixture(autouse=True)
def recon_env(monkeypatch):
    monkeypatch.setenv(auth.TOKENS_ENV, TOKENS)
    monkeypatch.setenv(auth.SCOPES_ENV, SCOPES)
    monkeypatch.setenv(auth.FEATURE_ENV, "true")


@pytest.fixture
def unmatched(seed, db_session, run):
    """An open line_unmatched case whose candidates name a booked entry (the matcher found none; the entry is
    booked afterwards and listed by hand)."""
    card = _card(seed, db_session)
    stmt, (line,), _ = _submit(db_session, run, card, [_line(1, DAY, "全聯", 580)])
    (case,) = _open_beside_gap(db_session, stmt.id, "-580.0000")
    seed.entry(card, "-1", day=DAY, merchant="墊高編號")  # keeps entry ids apart from the line id
    entry = seed.entry(card, "-580", day=DAY, merchant="全聯")
    stray = seed.entry(card, "-999", day=DAY, merchant="別的")
    db_session.commit()
    case.candidates = [{"entry_id": entry.id, "reason": "test"}]
    db_session.commit()
    return SimpleNamespace(card=card, stmt=stmt, line=line, case=case, entry=entry, stray=stray)


def _url(case):
    return f"/reconciliation/cases/{case.id}/proposals"


def _body(s, **extra):
    return {"action": "match", "params": {"line_id": s.line.id, "entry_id": s.entry.id},
            "rationale": "same amount and day", "confidence": "0.9", **extra}


def _reload(db, model, pk):
    db.expire_all()
    return db.get(model, pk)


def _audit(db, event):
    db.expire_all()
    return db.execute(select(ReconciliationAudit).where(ReconciliationAudit.event == event)
                      .order_by(ReconciliationAudit.id)).scalars().all()


def _propose(client, s, headers=H, **extra):
    response = client.post(_url(s.case), headers=headers, json=_body(s, **extra))
    assert response.status_code == 201, response.text
    return response.json()


# --- API -----------------------------------------------------------------------------------------------------------

def test_hermes_proposes_and_the_case_becomes_proposed(client, db_session, unmatched):
    s = unmatched
    body = _propose(client, s)
    assert body["status"] == "pending" and body["author"] == "hermes" and body["case_id"] == s.case.id
    assert body["case_version"] == s.case.version and body["event_id"] == s.case.event_id
    assert body["action"] == "match" and body["params"]["entry_id"] == s.entry.id
    assert _reload(db_session, ReconciliationCase, s.case.id).status == "proposed"
    detail = client.get(f"/reconciliation/cases/{s.case.id}", headers=S).json()
    assert [p["id"] for p in detail["pending_proposals"]] == [body["id"]]
    assert len(_audit(db_session, "proposal_created")) == 1


def test_hermes_cannot_apply_or_reject(client, unmatched):
    pid = _propose(client, unmatched)["id"]
    assert client.post(f"/reconciliation/proposals/{pid}/apply", headers=H).status_code == 403
    assert client.post(f"/reconciliation/proposals/{pid}/reject", headers=H, json={}).status_code == 403


def test_owner_applies_the_proposal(client, db_session, unmatched):
    s = unmatched
    pid = _propose(client, s)["id"]
    response = client.post(f"/reconciliation/proposals/{pid}/apply", headers={**S, "x-request-id": "rq-1"})
    assert response.status_code == 201, response.text
    action = response.json()
    assert action["proposal_id"] == pid and action["actor"] == "owner" and action["action"] == "match"
    proposal = _reload(db_session, ReconciliationProposal, pid)
    assert proposal.status == "applied" and proposal.applied_action_id == action["id"]
    assert proposal.decided_at is not None
    assert _reload(db_session, ReconciliationCase, s.case.id).status == "resolved"
    assert [r.match_kind for r in _active(db_session, s.stmt.id)] == ["manual"]  # the owner decided
    (applied,) = _audit(db_session, "proposal_applied")
    assert applied.action_id == action["id"] and applied.request_id == "rq-1"
    # a second apply is refused: no longer pending
    again = client.post(f"/reconciliation/proposals/{pid}/apply", headers=S)
    assert again.status_code == 409 and again.json()["message"].startswith("proposal_not_pending")


def test_apply_unknown_proposal_is_404(client):
    assert client.post("/reconciliation/proposals/9999/apply", headers=S).status_code == 404
    assert client.post("/reconciliation/proposals/9999/reject", headers=S, json={}).status_code == 404


def test_an_entry_outside_the_candidates_is_id_out_of_scope(client, unmatched):
    s = unmatched
    response = client.post(_url(s.case), headers=H, json={
        **_body(s), "params": {"line_id": s.line.id, "entry_id": s.stray.id}})
    assert response.status_code == 422 and "id_out_of_scope" in response.text
    response = client.post(_url(s.case), headers=H, json={
        **_body(s), "params": {"line_id": s.line.id + 100, "entry_id": s.entry.id}})
    assert response.status_code == 422 and "id_out_of_scope" in response.text


def test_sibling_candidates_never_widen_the_scope(client, db_session, unmatched):
    s = unmatched
    case = _reload(db_session, ReconciliationCase, s.case.id)
    case.context = {**(case.context or {}), "sibling_candidates": [{"entry_id": s.stray.id, "account_id": 1}]}
    db_session.commit()
    response = client.post(_url(s.case), headers=H, json={
        **_body(s), "params": {"line_id": s.line.id, "entry_id": s.stray.id}})
    assert response.status_code == 422 and "id_out_of_scope" in response.text


def test_allow_sibling_is_never_proposable(client, unmatched):
    s = unmatched
    response = client.post(_url(s.case), headers=H, json={
        **_body(s), "params": {"line_id": s.line.id, "entry_id": s.entry.id, "allow_sibling": True}})
    assert response.status_code == 422 and "sibling_not_proposable" in response.text


def test_invalid_actions_and_params_are_422(client, unmatched):
    s = unmatched
    assert client.post(_url(s.case), headers=H, json={**_body(s), "action": "nope"}).status_code == 422
    assert client.post(_url(s.case), headers=H, json={**_body(s), "action": "revert"}).status_code == 422
    assert client.post(_url(s.case), headers=H, json={**_body(s), "params": {"line_id": s.line.id}}).status_code == 422
    assert client.post(_url(s.case), headers=H, json={**_body(s), "confidence": "1.5"}).status_code == 422
    assert client.post(_url(s.case), headers=H, json={**_body(s), "rationale": ""}).status_code == 422
    assert client.post("/reconciliation/cases/9999/proposals", headers=H, json=_body(s)).status_code == 404


def test_a_dismissed_case_takes_no_proposals(client, unmatched):
    s = unmatched
    assert client.post(f"/reconciliation/cases/{s.case.id}/dismiss", headers=S, json={"note": "x"}).status_code == 201
    response = client.post(_url(s.case), headers=H, json=_body(s))
    assert response.status_code == 409 and response.json()["message"].startswith("case_closed")


def test_a_second_proposal_by_the_same_author_supersedes_the_first(client, db_session, unmatched):
    s = unmatched
    first = _propose(client, s)
    other = _propose(client, s, headers=H2)
    second = _propose(client, s)
    assert _reload(db_session, ReconciliationProposal, first["id"]).status == "superseded"
    assert _reload(db_session, ReconciliationProposal, other["id"]).status == "pending"
    assert _reload(db_session, ReconciliationProposal, second["id"]).status == "pending"
    assert len(_audit(db_session, "proposal_superseded")) == 1
    listed = client.get("/reconciliation/proposals", params={"status": "pending", "case_id": s.case.id}, headers=H)
    assert sorted(p["id"] for p in listed.json()) == sorted([other["id"], second["id"]])
    assert client.get("/reconciliation/proposals", params={"status": "bogus"}, headers=H).status_code == 422


def test_a_case_version_bump_supersedes_on_read_and_apply_is_409(client, db_session, unmatched):
    s = unmatched
    pid = _propose(client, s)["id"]
    db_session.execute(update(ReconciliationCase).where(ReconciliationCase.id == s.case.id)
                       .values(version=ReconciliationCase.version + 1))
    db_session.commit()
    listed = client.get("/reconciliation/proposals", headers=H).json()
    assert [(p["id"], p["status"]) for p in listed] == [(pid, "superseded")]
    assert _reload(db_session, ReconciliationProposal, pid).status == "superseded"  # durable
    assert len(_audit(db_session, "proposal_superseded")) == 1
    response = client.post(f"/reconciliation/proposals/{pid}/apply", headers=S)
    assert response.status_code == 409 and response.json()["message"].startswith("proposal_not_pending")


def test_apply_of_a_stale_pending_proposal_is_superseded_and_durable(client, db_session, unmatched):
    s = unmatched
    pid = _propose(client, s)["id"]
    db_session.execute(update(ReconciliationCase).where(ReconciliationCase.id == s.case.id)
                       .values(version=ReconciliationCase.version + 1))
    db_session.commit()
    # skip the route's read-time sweep: call the service pre-check directly, then the route-level handling
    with pytest.raises(CodedConflictError) as info:
        proposal_service.apply_proposal(db_session, proposal_id=pid, label="t", request_id=None)
    db_session.rollback()
    assert info.value.code == "proposal_superseded"
    assert client.post(f"/reconciliation/proposals/{pid}/apply", headers=S).status_code == 409
    assert _reload(db_session, ReconciliationProposal, pid).status == "superseded"
    assert _actions(db_session) == []


def test_reject_reopens_the_case_when_it_was_the_only_pending(client, db_session, unmatched):
    s = unmatched
    first = _propose(client, s)
    second = _propose(client, s, headers=H2)
    done = client.post(f"/reconciliation/proposals/{first['id']}/reject", headers=S, json={"note": "no"})
    assert done.status_code == 200 and done.json()["status"] == "rejected" and done.json()["decided_at"]
    assert _reload(db_session, ReconciliationCase, s.case.id).status == "proposed"  # another is pending
    assert client.post(f"/reconciliation/proposals/{second['id']}/reject", headers=S).status_code == 200
    assert _reload(db_session, ReconciliationCase, s.case.id).status == "open"
    assert len(_audit(db_session, "proposal_rejected")) == 2
    again = client.post(f"/reconciliation/proposals/{second['id']}/reject", headers=S, json={})
    assert again.status_code == 409 and again.json()["message"].startswith("proposal_not_pending")


def test_applying_supersedes_the_other_pending_proposals(client, db_session, unmatched):
    s = unmatched
    mine = _propose(client, s)
    theirs = _propose(client, s, headers=H2)
    assert client.post(f"/reconciliation/proposals/{mine['id']}/apply", headers=S).status_code == 201
    assert _reload(db_session, ReconciliationProposal, theirs["id"]).status == "superseded"


# --- agent coverage (ruling 31, ruling 16) ---------------------------------------------------------------------------

def test_a_policy_applied_proposal_writes_agent_coverage_that_reconcile_keeps(client, db_session, unmatched):
    s = unmatched
    pid = _propose(client, s)["id"]
    row, _ = engine.apply_action(db_session, case_id=s.case.id, action="match",
                                 params={"line_id": s.line.id, "entry_id": s.entry.id}, actor="policy",
                                 label="policy", proposal_id=pid, budget=(date(2026, 10, 1), "TWD", Decimal("580")))
    db_session.commit()
    (claim,) = _active(db_session, s.stmt.id)
    assert claim.match_kind == "agent" and row.proposal_id == pid
    assert _reload(db_session, ReconciliationProposal, pid).status == "applied"
    _reconcile(db_session, s.stmt.id)
    (kept,) = _active(db_session, s.stmt.id)
    assert kept.id == claim.id and kept.match_kind == "agent"


def test_a_policy_match_without_a_proposal_still_writes_agent_coverage(db_session, unmatched):
    s = unmatched
    engine.apply_action(db_session, case_id=s.case.id, action="match",
                        params={"line_id": s.line.id, "entry_id": s.entry.id}, actor="policy",
                        label="policy", budget=(date(2026, 10, 1), "TWD", Decimal("580")))
    db_session.commit()
    (claim,) = _active(db_session, s.stmt.id)
    assert claim.match_kind == "agent"


# --- races ---------------------------------------------------------------------------------------------------------

def _actions(db):
    db.expire_all()
    return db.execute(select(ReconciliationAction)).scalars().all()


def _pending(db, case_id):
    db.expire_all()
    return db.execute(select(ReconciliationProposal).where(
        ReconciliationProposal.case_id == case_id, ReconciliationProposal.status == "pending")).scalars().all()


def _payload(s):
    return ProposalIn(action="match", params={"line_id": s.line.id, "entry_id": s.entry.id}, rationale="r",
                      confidence="0.5")


def test_two_creates_by_one_author_leave_one_pending(unmatched, db_session, pg_engine):
    s = unmatched
    case_id, payload = s.case.id, _payload(s)
    outcome = race(pg_engine,
                   lambda db: proposal_service.create_proposal(db, case_id=case_id, payload=payload, author="a"),
                   lambda db: proposal_service.create_proposal(db, case_id=case_id, payload=payload, author="a"))
    assert outcome == "committed"
    assert len(_pending(db_session, case_id)) == 1
    assert len(db_session.execute(select(ReconciliationProposal)).scalars().all()) == 2


def _make(db_session, s):
    row = proposal_service.create_proposal(db_session, case_id=s.case.id, payload=_payload(s), author="a")
    db_session.commit()
    return row.id


def test_apply_vs_reject_the_loser_is_not_pending(unmatched, db_session, pg_engine):
    s = unmatched
    pid, case_id = _make(db_session, s), s.case.id
    apply = lambda db: proposal_service.apply_proposal(db, proposal_id=pid, label="t", request_id=None)  # noqa: E731
    reject = lambda db: proposal_service.reject_proposal(db, proposal_id=pid, label="t", note=None)  # noqa: E731
    outcome = race(pg_engine, apply, reject)
    assert isinstance(outcome, CodedConflictError) and outcome.code == "proposal_not_pending"
    assert _reload(db_session, ReconciliationProposal, pid).status == "applied"
    assert len(_actions(db_session)) == 1


def test_reject_vs_apply_the_loser_is_not_pending(unmatched, db_session, pg_engine):
    s = unmatched
    pid = _make(db_session, s)
    outcome = race(pg_engine,
                   lambda db: proposal_service.reject_proposal(db, proposal_id=pid, label="t", note=None),
                   lambda db: proposal_service.apply_proposal(db, proposal_id=pid, label="t", request_id=None))
    assert isinstance(outcome, CodedConflictError) and outcome.code == "proposal_not_pending"
    assert _reload(db_session, ReconciliationProposal, pid).status == "rejected"
    assert _actions(db_session) == []


def test_a_reject_committing_while_apply_is_in_prepare_wins(unmatched, db_session, pg_engine, monkeypatch):
    s = unmatched
    pid = _make(db_session, s)
    real = MatchAction.prepare

    def prepare_then_reject(self, ctx, params):
        prepared = real(self, ctx, params)
        other = sessionmaker(bind=pg_engine, autoflush=False)()
        try:
            proposal_service.reject_proposal(other, proposal_id=pid, label="t", note=None)
            other.commit()
        finally:
            other.close()
        return prepared

    monkeypatch.setattr(MatchAction, "prepare", prepare_then_reject)
    with pytest.raises(CodedConflictError) as info:
        proposal_service.apply_proposal(db_session, proposal_id=pid, label="t", request_id=None)
    db_session.rollback()
    assert info.value.code == "proposal_not_pending"
    assert _actions(db_session) == [] and _active(db_session, s.stmt.id) == []
    assert _reload(db_session, ReconciliationProposal, pid).status == "rejected"


def test_a_version_bump_vs_apply_is_proposal_superseded(unmatched, db_session, pg_engine):
    s = unmatched
    pid, stmt_id, case_id = _make(db_session, s), s.stmt.id, s.case.id

    def bump(db):  # what a reconcile holding the statement lock does to the case
        db.execute(select(AccountStatement).where(AccountStatement.id == stmt_id).with_for_update())
        db.execute(update(ReconciliationCase).where(ReconciliationCase.id == case_id)
                   .values(version=ReconciliationCase.version + 1))

    outcome = race(pg_engine, bump,
                   lambda db: proposal_service.apply_proposal(db, proposal_id=pid, label="t", request_id=None))
    assert _code(outcome) == "proposal_superseded", outcome
    assert _actions(db_session) == [] and _active(db_session, stmt_id) == []
    assert proposal_service.supersede_stale(db_session) == 1
    db_session.commit()
    assert _reload(db_session, ReconciliationProposal, pid).status == "superseded"


def test_create_service_refuses_out_of_scope_ids(unmatched, db_session):
    s = unmatched
    payload = ProposalIn(action="match", params={"line_id": s.line.id, "entry_id": s.stray.id}, rationale="r",
                         confidence="0.5")
    with pytest.raises(CodedValidationError) as info:
        proposal_service.create_proposal(db_session, case_id=s.case.id, payload=payload, author="a")
    assert info.value.code == "id_out_of_scope"


def test_lineage_supersession_writes_an_audit_row(unmatched, db_session):
    from app.services import statement_revision_service as revs
    s = unmatched
    pid = _make(db_session, s)
    revs._supersede_pending_proposals(db_session, s.case.event_id)
    db_session.commit()
    assert _reload(db_session, ReconciliationProposal, pid).status == "superseded"
    (row,) = _audit(db_session, "proposal_superseded")
    assert row.case_id == s.case.id and row.detail["proposal_id"] == pid


# --- fix round 1: typed id scoping, proposal mismatch, check order, no dangling `proposed` -------------------------

def _scoped(client, s, **params):
    return client.post(_url(s.case), headers=H, json={**_body(s), "params": {"line_id": s.line.id, **params}})


def test_entry_id_equal_to_a_candidates_account_id_is_out_of_scope(client, db_session, unmatched):
    s = unmatched
    case = _reload(db_session, ReconciliationCase, s.case.id)
    case.candidates = [{"entry_id": s.entry.id, "account_id": s.stray.id}]
    db_session.commit()
    response = _scoped(client, s, entry_id=s.stray.id)
    assert response.status_code == 422 and "id_out_of_scope" in response.text
    assert _scoped(client, s, entry_id=s.entry.id).status_code == 201  # the real candidate still passes


def test_entry_id_equal_to_the_cases_line_id_is_out_of_scope(client, unmatched):
    s = unmatched
    response = _scoped(client, s, entry_id=s.line.id)
    assert response.status_code == 422 and "id_out_of_scope" in response.text


def test_entry_id_equal_to_a_context_statement_id_is_out_of_scope(client, db_session, unmatched):
    s = unmatched
    case = _reload(db_session, ReconciliationCase, s.case.id)
    case.context = {"statement_id": s.stray.id, "old_line_id": 424242}
    db_session.commit()
    assert "id_out_of_scope" in _scoped(client, s, entry_id=s.stray.id).text
    assert _scoped(client, s, entry_id=s.entry.id).status_code == 201


def test_line_id_scope_accepts_old_and_new_line_ids(client, db_session, unmatched):
    s = unmatched
    case = _reload(db_session, ReconciliationCase, s.case.id)
    case.context = {"old_line_id": 424242}
    db_session.commit()
    ok = client.post(_url(s.case), headers=H, json={
        **_body(s), "params": {"line_id": 424242, "entry_id": s.entry.id}})
    assert ok.status_code == 201, ok.text


def test_the_engine_refuses_an_action_that_is_not_the_proposals(unmatched, db_session):
    s = unmatched
    pid = _make(db_session, s)
    with pytest.raises(CodedConflictError) as info:
        engine.apply_action(db_session, case_id=s.case.id, action="match",
                            params={"line_id": s.line.id, "entry_id": s.entry.id, "with_children": True},
                            actor="policy", label="policy", proposal_id=pid,
                            budget=(date(2026, 10, 1), "TWD", Decimal("580")))
    db_session.rollback()
    assert info.value.code == "proposal_mismatch"
    with pytest.raises(CodedConflictError) as info:
        engine.apply_action(db_session, case_id=s.case.id, action="dismiss", params={"note": "x"},
                            actor="owner", label="policy", proposal_id=pid)
    db_session.rollback()
    assert info.value.code == "proposal_mismatch"
    assert _actions(db_session) == [] and _reload(db_session, ReconciliationProposal, pid).status == "pending"


def test_a_rejected_proposal_is_409_even_when_the_identical_action_already_exists(unmatched, db_session):
    s = unmatched
    pid = _make(db_session, s)
    params = {"line_id": s.line.id, "entry_id": s.entry.id}
    proposal_service.reject_proposal(db_session, proposal_id=pid, label="t", note=None)
    db_session.commit()
    engine.apply_action(db_session, case_id=s.case.id, action="match", params=params, actor="owner", label="o")
    db_session.commit()
    with pytest.raises(CodedConflictError) as info:
        engine.apply_action(db_session, case_id=s.case.id, action="match", params=params, actor="owner",
                            label="o", proposal_id=pid)
    db_session.rollback()
    assert info.value.code == "proposal_not_pending"


def test_supersede_stale_reopens_a_case_left_proposed(unmatched, db_session):
    s = unmatched
    _make(db_session, s)
    db_session.execute(update(ReconciliationCase).where(ReconciliationCase.id == s.case.id)
                       .values(version=ReconciliationCase.version + 1))
    db_session.commit()
    assert proposal_service.supersede_stale(db_session) == 1
    db_session.commit()
    assert _reload(db_session, ReconciliationCase, s.case.id).status == "open"


def test_lineage_supersession_reopens_a_proposed_case(unmatched, db_session):
    from app.services import statement_revision_service as revs
    s = unmatched
    _make(db_session, s)
    revs._supersede_pending_proposals(db_session, s.case.event_id)
    db_session.commit()
    assert _reload(db_session, ReconciliationCase, s.case.id).status == "open"


def test_reject_ignores_stale_pending_rows_when_reopening(unmatched, db_session):
    s = unmatched
    first = proposal_service.create_proposal(db_session, case_id=s.case.id, payload=_payload(s), author="a")
    second = proposal_service.create_proposal(db_session, case_id=s.case.id, payload=_payload(s), author="b")
    db_session.commit()
    first_id, second_id = first.id, second.id
    db_session.execute(update(ReconciliationCase).where(ReconciliationCase.id == s.case.id)
                       .values(version=ReconciliationCase.version + 1))
    db_session.commit()
    proposal_service.reject_proposal(db_session, proposal_id=first_id, label="t", note=None)
    db_session.commit()
    assert _reload(db_session, ReconciliationCase, s.case.id).status == "open"
    assert second_id  # the other row is stale, not a live proposal


def test_case_detail_supersedes_stale_proposals_first(client, db_session, unmatched):
    s = unmatched
    _make(db_session, s)
    db_session.execute(update(ReconciliationCase).where(ReconciliationCase.id == s.case.id)
                       .values(version=ReconciliationCase.version + 1))
    db_session.commit()
    detail = client.get(f"/reconciliation/cases/{s.case.id}", headers=S).json()
    assert detail["pending_proposals"] == [] and detail["status"] == "open"


def test_a_version_bump_during_prepare_is_persisted_as_superseded_by_the_route(client, db_session, pg_engine,
                                                                                unmatched, monkeypatch):
    s = unmatched
    pid = _propose(client, s)["id"]
    real = MatchAction.prepare

    def prepare_then_bump(self, ctx, params):
        prepared = real(self, ctx, params)
        other = sessionmaker(bind=pg_engine, autoflush=False)()
        try:
            other.execute(update(ReconciliationCase).where(ReconciliationCase.id == s.case.id)
                          .values(version=ReconciliationCase.version + 1))
            other.commit()
        finally:
            other.close()
        return prepared

    monkeypatch.setattr(MatchAction, "prepare", prepare_then_bump)
    response = client.post(f"/reconciliation/proposals/{pid}/apply", headers=S)
    assert response.status_code == 409 and response.json()["message"].startswith("proposal_superseded")
    assert _reload(db_session, ReconciliationProposal, pid).status == "superseded"
    assert _reload(db_session, ReconciliationCase, s.case.id).status == "open"
    assert _actions(db_session) == []


def _proposals(db, **where):
    db.expire_all()
    return db.execute(select(ReconciliationProposal).filter_by(**where)
                      .order_by(ReconciliationProposal.id)).scalars().all()


def _stale_pending(db, s):
    """A pending proposal on s.case made at the previous version (the case moved on); returns its id."""
    pid = _make(db, s)
    db.execute(update(ReconciliationCase).where(ReconciliationCase.id == s.case.id)
               .values(version=ReconciliationCase.version + 1))
    db.commit()
    return pid


def _hold_case(db, s):
    db.execute(select(ReconciliationCase).where(ReconciliationCase.id == s.case.id).with_for_update())


def _hold_statement(db, s):
    rec._lock_statement(db, s.stmt.id)


def _global_supersede_while(pg_engine, hold, s):
    """Run the global helper while `hold(session, s)` keeps a row locked; returns (its result, whether it waited)."""
    factory = sessionmaker(bind=pg_engine, autoflush=False)
    holder, other = factory(), factory()
    out: queue.Queue = queue.Queue()
    try:
        hold(holder, s)
        def work():
            try:
                out.put(proposal_service.supersede_stale(other))
            except Exception as exc:  # noqa: BLE001  (re-raised below)
                out.put(exc)

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        thread.join(2)
        waited = thread.is_alive()
        holder.commit()
        thread.join(5)
        assert not thread.is_alive()
        result = out.get_nowait()
        if isinstance(result, Exception):
            raise result
        other.commit()
        return result, waited
    finally:
        holder.close()
        other.close()


@pytest.mark.parametrize("hold", [_hold_case, _hold_statement], ids=["case", "statement"])
def test_global_supersede_skips_a_locked_row(unmatched, db_session, pg_engine, hold):
    s = unmatched
    _stale_pending(db_session, s)
    result, waited = _global_supersede_while(pg_engine, hold, s)
    assert (result, waited) == (0, False), "the global helper must neither wait nor supersede a held row"
    assert proposal_service.supersede_stale(db_session) == 1  # released: the next call does it durably
    db_session.commit()
    assert _reload(db_session, ReconciliationCase, s.case.id).status == "open"


@pytest.mark.parametrize("hold", [_hold_case, _hold_statement], ids=["case", "statement"])
def test_scoped_supersede_waits_for_the_lock(unmatched, db_session, pg_engine, hold):
    s = unmatched
    _stale_pending(db_session, s)
    outcome = race(pg_engine, first=lambda db: hold(db, s),
                   second=lambda db: proposal_service.supersede_stale(db, case_id=s.case.id))
    assert outcome == "committed"
    (proposal,) = _proposals(db_session, case_id=s.case.id)
    assert proposal.status == "superseded"
    assert _reload(db_session, ReconciliationCase, s.case.id).status == "open"


def test_listing_hides_a_stale_pending_proposal_it_could_not_supersede(unmatched, db_session, pg_engine):
    s = unmatched
    pid = _stale_pending(db_session, s)
    factory = sessionmaker(bind=pg_engine, autoflush=False)
    holder = factory()
    out: queue.Queue = queue.Queue()

    def list_in_worker():
        worker = factory()
        try:
            listed = proposal_service.list_proposals(worker)  # global supersede skips the held case
            worker.commit()
            out.put([p.id for p in listed])
        except Exception as exc:  # noqa: BLE001  (asserted below)
            out.put(exc)
        finally:
            worker.close()

    try:
        _hold_case(holder, s)
        thread = threading.Thread(target=list_in_worker, daemon=True)
        thread.start()
        thread.join(2)
        assert not thread.is_alive(), "the listing must not wait for a held case"
        assert out.get_nowait() == []
        assert _proposals(db_session, case_id=s.case.id)[0].status == "pending"  # still pending in the table
    finally:
        holder.commit()
        holder.close()
        thread.join(5)
    listed = proposal_service.list_proposals(db_session)
    db_session.commit()
    assert [(p.id, p.status) for p in listed] == [(pid, "superseded")]


def test_scoped_supersede_holds_nothing_while_it_waits_for_the_statement(unmatched, db_session, pg_engine):
    """AGENT-109 Must 1: a scoped helper waiting for the statement must not already hold the case or the proposal."""
    s = unmatched
    pid = _stale_pending(db_session, s)
    factory = sessionmaker(bind=pg_engine, autoflush=False)
    holder, worker = factory(), factory()
    out: queue.Queue = queue.Queue()

    def work():
        try:
            proposal_service.supersede_stale(worker, case_id=s.case.id)
            worker.commit()
            out.put("committed")
        except Exception as exc:  # noqa: BLE001  (asserted below)
            out.put(exc)

    thread = None
    try:
        rec._lock_statement(holder, s.stmt.id)
        holder_pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        worker_pid = worker.execute(text("SELECT pg_backend_pid()")).scalar_one()
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        wait_until_blocked(pg_engine, worker_pid, blocker_pid=holder_pid)
        try:
            holder.execute(select(ReconciliationCase).where(ReconciliationCase.id == s.case.id)
                           .with_for_update(nowait=True))
            holder.execute(select(ReconciliationProposal).where(ReconciliationProposal.id == pid)
                           .with_for_update(nowait=True))
        except OperationalError as exc:
            pytest.fail(f"the waiting scoped helper already holds the case or the proposal: {exc}")
    finally:
        holder.commit()
        holder.close()
        if thread is not None:
            thread.join(5)
    assert not thread.is_alive()
    assert out.get_nowait() == "committed"
    worker.close()
    (proposal,) = _proposals(db_session, case_id=s.case.id)
    assert proposal.status == "superseded"
    assert _reload(db_session, ReconciliationCase, s.case.id).status == "open"


# --- R6c pair_transfer: peer_line_id is scoped by the live peer candidates ------------------------------------------

from tests.integration.test_reconciliation_actions_transfer import _needs_peer, orphan_pair  # noqa: E402,F401


def test_pair_transfer_proposal_validates_peer_line_id_against_the_live_candidates(orphan_pair, db_session):
    case = _needs_peer(db_session, orphan_pair.cstmt)

    def propose(peer_line_id):
        return proposal_service.create_proposal(
            db_session, case_id=case.id, author="hermes",
            payload=ProposalIn(action="pair_transfer", params={"peer_line_id": peer_line_id},
                               rationale="the bank line pays the card", confidence=Decimal("0.8")))

    ok = propose(orphan_pair.bline.id)
    db_session.commit()
    assert ok.status == "pending" and ok.params == {"peer_line_id": orphan_pair.bline.id}
    for out_of_range in (999999, orphan_pair.cline.id):  # no such line; the case's own line is no peer
        with pytest.raises(CodedValidationError) as exc:
            propose(out_of_range)
        db_session.rollback()
        assert exc.value.code == "id_out_of_scope"


# --- group_entries: the listed sets are the scope ------------------------------------------------------------------

GDAY = date(2026, 9, 5)


def test_hermes_proposes_group_entries_only_for_a_listed_set(client, seed, db_session, run):
    card = _card(seed, db_session)
    friend = seed.counterparty("阿明")
    a = seed.entry(card, "-300", day=GDAY, name="晚餐")
    b = seed.entry(card, "-280", day=GDAY, kind="receivable", name="代墊晚餐", counterparty_id=friend.id)
    stray = seed.entry(card, "-1", day=GDAY, name="別的")
    db_session.commit()
    stmt, (line,), _ = _submit(db_session, run, card, [_line(1, GDAY, "餐廳", 580)])
    (case,) = [c for c in _cases(db_session, stmt.id, "open") if c.line_id == line.id]
    assert case.context == {"hint": "group_candidates"}

    def body(ids):
        return {"action": "group_entries", "params": {"entry_ids": ids}, "rationale": "the pair adds up to the line",
                "confidence": "0.8"}

    response = client.post(_url(case), headers=H, json=body([a.id, stray.id]))
    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["msg"].startswith("id_out_of_scope")
    response = client.post(_url(case), headers=H, json=body([b.id, a.id]))
    assert response.status_code == 201, response.text
    pid = response.json()["id"]
    assert _reload(db_session, ReconciliationCase, case.id).status == "proposed"
    assert client.post(f"/reconciliation/proposals/{pid}/apply", headers=H).status_code == 403
    response = client.post(f"/reconciliation/proposals/{pid}/apply", headers=S)
    assert response.status_code == 201, response.text
    group_id = _reload(db_session, LedgerEntry, a.id).group_id
    assert group_id is not None and db_session.get(LedgerEntry, b.id).group_id == group_id
    assert db_session.get(EntryGroup, group_id).kind == "split"
    assert _reload(db_session, ReconciliationCase, case.id).status == "resolved"


def test_hermes_proposes_which_member_of_the_foreign_group_absorbs_the_difference(client, seed, db_session, run):
    """After group_entries on a `group_foreign` set the line's case is the foreign-group `amount_delta` (members under
    `context.entry_ids`): a proposal may name one of those members with the case's group; any other id stays out of
    scope. The owner applies it; the next reconcile leaves nothing open."""
    card = _card(seed, db_session, "美元卡", currency="USD")
    friend = seed.counterparty("示範友人")
    fx = {"original_amount": Decimal("-3000"), "original_currency": "JPY", "fx_rate": Decimal("0.00639"),
          "fx_source": "fx_api"}
    a = seed.entry(card, "-19.17", day=GDAY, name="車票", **fx)
    b = seed.entry(card, "-19.17", day=GDAY, kind="receivable", name="代墊車票", counterparty_id=friend.id, **fx)
    stray = seed.entry(seed.account("別的帳戶"), "-5", day=GDAY, name="別的")
    db_session.commit()
    stmt, (line,), _ = _submit(db_session, run, card, [_line(1, GDAY, "YAMANEKO RAIL", Decimal("38.40"),
                                                             foreign_amount=Decimal("-6000"), foreign_currency="JPY")])
    (case,) = [c for c in _cases(db_session, stmt.id, "open") if c.line_id == line.id]
    grouped = client.post(f"/reconciliation/cases/{case.id}/actions", headers=S,
                          json={"action": "group_entries", "params": {"entry_ids": [a.id, b.id]}})
    assert grouped.status_code == 201, grouped.text
    (delta,) = [c for c in _cases(db_session, stmt.id, "open") if c.kind == "amount_delta"]
    group_id = delta.context["group_id"]

    def body(**params):
        return {"action": "adjust_amount", "params": {"line_id": line.id, **params},
                "rationale": "the expense takes the rounding", "confidence": "0.8"}

    for params in ({"entry_id": stray.id, "group_id": group_id}, {"entry_id": a.id}):
        response = client.post(_url(delta), headers=H, json=body(**params))
        assert response.status_code == 422, response.text
        assert response.json()["detail"][0]["msg"].startswith("id_out_of_scope")
    response = client.post(_url(delta), headers=H, json=body(entry_id=a.id, group_id=group_id))
    assert response.status_code == 201, response.text
    pid = response.json()["id"]
    assert client.post(f"/reconciliation/proposals/{pid}/apply", headers=H).status_code == 403
    response = client.post(f"/reconciliation/proposals/{pid}/apply", headers=S)
    assert response.status_code == 201, response.text
    assert _reload(db_session, LedgerEntry, a.id).amount == Decimal("-19.2300")
    rec.reconcile(db_session, stmt.id)
    db_session.commit()
    assert _cases(db_session, stmt.id, "open") == []
