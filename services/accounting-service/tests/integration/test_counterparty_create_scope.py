"""Creating a counterparty (對象) needs only `write`, so the assistant can book a receivable for a new person without
the owner creating the person first (owner, 2026-12-04). It is reversible: an unused counterparty can be deleted and a
used one refuses deletion. Renaming and deleting stay `admin`, like every other settings write. Fixtures are fictional."""

import pytest

from app import auth

ADMIN = {"Authorization": "Bearer adm-token"}
ADMIN_ONLY = {"Authorization": "Bearer boss-token"}
WRITE = {"Authorization": "Bearer wr-token"}
READ = {"Authorization": "Bearer rd-token"}
SPA = {"Authorization": "Bearer spa-token"}


@pytest.fixture
def scoped(monkeypatch):
    monkeypatch.setenv(auth.TOKENS_ENV, "adm:adm-token,boss:boss-token,wr:wr-token,rd:rd-token,spa:spa-token")
    monkeypatch.setenv(auth.SCOPES_ENV, "adm=read,write,admin; boss=admin; wr=read,write; rd=read; spa=legacy")


def test_write_scope_creates_a_counterparty_and_books_a_receivable_on_it(client, seed, db_session, scoped):
    account = seed.account("錢包")
    db_session.commit()

    created = client.post("/counterparties", headers=WRITE, json={"name": "範例同事"})
    assert created.status_code == 201, created.text
    counterparty = created.json()
    assert counterparty["name"] == "範例同事" and counterparty["open_count"] == 0

    entry = client.post(
        "/entries",
        headers=WRITE,
        json={
            "account_id": account.id, "kind": "receivable", "amount": "500", "entry_date": "2026-09-01",
            "counterparty_id": counterparty["id"],
        },
    )
    assert entry.status_code == 201, entry.text
    listed = {row["name"]: row for row in client.get("/counterparties", headers=WRITE).json()}
    assert listed["範例同事"]["open_count"] == 1


def test_write_scope_gets_the_duplicate_name_refusal(client, seed, db_session, scoped):
    seed.counterparty("範例同事")
    db_session.commit()

    response = client.post("/counterparties", headers=WRITE, json={"name": "範例同事"})

    assert response.status_code == 422, response.text
    assert [error["loc"] for error in response.json()["detail"]] == [["name"]]
    assert len(client.get("/counterparties", headers=WRITE).json()) == 1


def test_read_scope_cannot_create_a_counterparty(client, scoped):
    response = client.post("/counterparties", headers=READ, json={"name": "範例同事"})

    assert response.status_code == 403 and response.json()["message"] == "scope"


@pytest.mark.parametrize("headers", [ADMIN, ADMIN_ONLY, SPA])
def test_admin_and_legacy_still_create_a_counterparty(client, scoped, headers):
    # ADMIN_ONLY holds `admin` without `write`: it could create before this change and still can.
    response = client.post("/counterparties", headers=headers, json={"name": "範例同事"})

    assert response.status_code == 201, response.text


def test_write_scope_cannot_rename_or_delete_a_counterparty(client, seed, db_session, scoped):
    counterparty = seed.counterparty("範例同事")
    db_session.commit()

    renamed = client.put(f"/counterparties/{counterparty.id}", headers=WRITE, json={"name": "別的名字"})
    deleted = client.delete(f"/counterparties/{counterparty.id}", headers=WRITE)

    assert (renamed.status_code, deleted.status_code) == (403, 403)
    assert [row["name"] for row in client.get("/counterparties", headers=WRITE).json()] == ["範例同事"]
    assert client.put(f"/counterparties/{counterparty.id}", headers=ADMIN, json={"name": "別的名字"}).status_code == 200
    assert client.delete(f"/counterparties/{counterparty.id}", headers=ADMIN).status_code == 204


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/categories"), ("PUT", "/categories/order"), ("PUT", "/categories/1"), ("DELETE", "/categories/1"),
        ("POST", "/projects"), ("PUT", "/projects/1"), ("DELETE", "/projects/1"),
        ("POST", "/account-groups"), ("PUT", "/account-groups/order"), ("PUT", "/account-groups/1"),
        ("DELETE", "/account-groups/1"), ("PUT", "/preference"),
    ],
)
def test_the_other_settings_writes_still_need_admin(client, scoped, method, path):
    response = client.request(method, path, headers=WRITE, json={})

    assert response.status_code == 403, (method, path, response.text)
    assert response.json()["message"] == "scope"


@pytest.mark.parametrize(
    "scopes,expected",
    [("write", 201), ("admin", 201), ("read", 403), ("propose", 403), ("ingest", 403), ("enqueue", 403)],
)
def test_single_scope_tokens_on_counterparty_create(client, monkeypatch, scopes, expected):
    monkeypatch.setenv(auth.TOKENS_ENV, "solo:solo-token")
    monkeypatch.setenv(auth.SCOPES_ENV, f"solo={scopes}")

    response = client.post("/counterparties", headers={"Authorization": "Bearer solo-token"}, json={"name": "範例同事"})

    assert response.status_code == expected, (scopes, response.text)
    if expected == 403:
        assert response.json()["message"] == "scope"


def test_unconfigured_scopes_still_create_a_counterparty(client, monkeypatch):
    # Compatibility mode: no scope table, so no scope check (unchanged).
    monkeypatch.delenv(auth.SCOPES_ENV, raising=False)
    monkeypatch.delenv(auth.TOKENS_ENV, raising=False)

    response = client.post("/counterparties", json={"name": "範例同事"})

    assert response.status_code == 201, response.text
