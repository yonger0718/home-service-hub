# tests/integration/test_scope_enforcement.py
import pytest
from fastapi.routing import APIRoute

from app import auth
from app.main import app

TOKENS = "spa:spa-token,hermes:hermes-token,worker:worker-token,agent:agent-token,viewer:viewer-token"
# `agent` holds what the agent's label holds in production: `write` too, so a route that fell back to the
# router's `write` would let it through. `hermes` (no `write`) cannot tell such a route from an owner-only one.
SCOPES = "spa=legacy; hermes=read,propose; worker=ingest; agent=read,propose,write; viewer=read"

# Routes that ask for more than their method's scope, or for less: listed by hand, and checked against the app's
# own routes so that a renamed or removed route fails here instead of dropping out of the inventory.
OWNER_ONLY = [("POST", "/splits/merge"), ("POST", "/splits/{group_id}/release")]
READ_PREVIEWS = [("GET", "/splits/{group_id}/release-preview")]


@pytest.fixture
def scoped(monkeypatch):
    monkeypatch.setenv(auth.TOKENS_ENV, TOKENS)
    monkeypatch.setenv(auth.SCOPES_ENV, SCOPES)
    monkeypatch.setenv(auth.FEATURE_ENV, "true")


def _mutation_routes():
    for route in app.routes:
        if isinstance(route, APIRoute) and route.methods - {"GET", "HEAD", "OPTIONS"}:
            for method in sorted(route.methods - {"GET", "HEAD", "OPTIONS"}):
                yield method, route.path


def _fill(path: str) -> str:
    out = path
    for name in ("account_id", "entry_id", "group_id", "category_id", "project_id", "counterparty_id",
                 "rule_id", "definition_id", "instance_id", "run_id", "file_id", "statement_id", "sid", "case_id", "proposal_id", "action_id", "accrual_id", "invoice_id", "tax_id", "event_id"):
        out = out.replace("{" + name + "}", "1")
    return out


@pytest.mark.parametrize("method,path", list(_mutation_routes()))
def test_hermes_token_cannot_mutate_anything_except_proposals(scoped, client, method, path):
    if path.endswith("/proposals"):
        pytest.skip("propose is the one mutation hermes may perform; covered in test_reconciliation_proposals.py")
    response = client.request(method, _fill(path), headers={"Authorization": "Bearer hermes-token"}, json={})
    assert response.status_code == 403, (method, path, response.text)
    assert response.json()["message"] == "scope"


def _bearer(label: str) -> dict:
    return {"Authorization": f"Bearer {label}-token"}


def _routes(method: str) -> set[tuple[str, str]]:
    return {(method, route.path) for route in app.routes if isinstance(route, APIRoute) and method in route.methods}


def test_the_listed_routes_are_the_apps(scoped):
    assert set(OWNER_ONLY) <= _routes("POST") and set(OWNER_ONLY) <= set(_mutation_routes())
    assert set(READ_PREVIEWS) <= _routes("GET")
    assert not set(READ_PREVIEWS) & set(_mutation_routes())  # a preview is not a mutation under another method


def test_the_agent_token_does_hold_write(scoped, client):
    """The control for the test below: this token passes a `write` route (422 for its empty body, not 403)."""
    response = client.post("/entries", headers=_bearer("agent"), json={})
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("method,path", OWNER_ONLY)
@pytest.mark.parametrize("query", [{}, {"release_matches": "true"},
                                   {"release_matches": "true", "confirm_token": "0" * 64}])
def test_a_token_that_holds_write_cannot_call_the_owner_only_routes(scoped, client, method, path, query):
    """`read,propose,write` is refused: the route asks for `admin` (or the app's `legacy`), not for the `write`
    its router asks of every other mutation. A valid body, so nothing but the scope can be the reason."""
    response = client.request(method, _fill(path), headers=_bearer("agent"), params=query,
                              json={"entry_ids": [1, 2]})
    assert (response.status_code, response.json()["message"]) == (403, "scope"), (method, path, response.text)


@pytest.mark.parametrize("method,path", OWNER_ONLY)
def test_the_app_token_reaches_the_owner_only_routes(scoped, client, method, path):
    response = client.request(method, _fill(path), headers=_bearer("spa"), json={"entry_ids": [1, 2]})
    assert response.status_code == 404, (method, path, response.text)  # past the scope: the rows do not exist


@pytest.mark.parametrize("method,path", READ_PREVIEWS)
def test_a_preview_asks_for_read_and_no_more(scoped, client, method, path):
    """Every label with `read` gets past the scope (404: there is no such group), the agent's labels included;
    the worker's `ingest` does not, and neither does a call without a token."""
    answers = {label: client.request(method, _fill(path), headers=_bearer(label)).status_code
               for label in ("spa", "hermes", "agent", "viewer", "worker")}
    assert answers == {"spa": 404, "hermes": 404, "agent": 404, "viewer": 404, "worker": 403}
    assert client.request(method, _fill(path)).status_code == 401


def test_worker_token_cannot_read_ledger(scoped, client):
    response = client.get("/entries", headers={"Authorization": "Bearer worker-token"})
    assert response.status_code == 403


def test_spa_legacy_token_still_writes(scoped, client, seed, db_session):
    account = seed.account("A")
    db_session.commit()
    response = client.post(
        "/entries",
        headers={"Authorization": "Bearer spa-token"},
        json={"account_id": account.id, "kind": "expense", "amount": "10", "entry_date": "2026-09-01"},
    )
    assert response.status_code == 201


def test_feature_off_keeps_restrictions(scoped, monkeypatch, client):
    monkeypatch.setenv(auth.FEATURE_ENV, "false")
    response = client.post("/entries", headers={"Authorization": "Bearer hermes-token"}, json={})
    assert response.status_code == 403
