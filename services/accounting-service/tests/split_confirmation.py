"""Explicit owner confirmation helpers for existing split deletion scenarios (invented fixtures only)."""

import json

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


def confirmed_split_put(client, url, body):
    refused = client.put(url, json=body)
    assert refused.status_code == 409, refused.text
    prefix = f"{MEMBERS_UNCONFIRMED}: "
    assert refused.json()["message"].startswith(prefix), refused.text
    token = json.loads(refused.json()["message"][len(prefix):])["confirm_token"]
    return client.put(url, json=body, params={"confirm_token": token})
