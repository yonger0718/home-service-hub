"""Explicit owner confirmation helpers for existing split deletion scenarios (invented fixtures only)."""

import json

from sqlalchemy import text

from app.database import get_engine
from app.services import split_service as ss
from app.services.errors import MEMBERS_UNCONFIRMED, CodedConflictError


def member_delete_token(db, group_id, body):
    try:
        ss._confirm_member_deletion(db, group_id, ss._current_members(db, group_id),
                                    {member["id"] for member in body["members"] if "id" in member}, None)
    except CodedConflictError as exc:
        assert exc.code == MEMBERS_UNCONFIRMED
        return json.loads(str(exc).split(": ", 1)[1])["confirm_token"]
    raise AssertionError("fixture must omit a member")


def all_rows(client):
    """Row count and content hash of every table, read through the engine the test client's app uses."""
    engine = client.app.dependency_overrides[get_engine]()
    with engine.connect() as conn:
        tables = conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1")).scalars()
        return {name: tuple(conn.execute(text(
            f'SELECT count(*), md5(coalesce(string_agg(t::text, \',\' ORDER BY t::text), \'\')) FROM "{name}" t'
        )).one()) for name in list(tables)}


def confirmed_split_put(client, url, body):
    before = all_rows(client)
    refused = client.put(url, json=body)
    assert refused.status_code == 409, refused.text
    assert all_rows(client) == before, "the unconfirmed PUT must write nothing"
    prefix = f"{MEMBERS_UNCONFIRMED}: "
    assert refused.json()["message"].startswith(prefix), refused.text
    token = json.loads(refused.json()["message"][len(prefix):])["confirm_token"]
    return client.put(url, json=body, params={"confirm_token": token})
