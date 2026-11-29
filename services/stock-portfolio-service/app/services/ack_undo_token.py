"""Signed undo tokens for the statement acks (復原 on 已處理, #426).

An ack answers a token that names what it acknowledged (``kind``, ``key``, ``status``), the row's full snapshot taken
under the row lock right after the ack, and the ``ack_at`` the ack replaced. The undo route reads it back and clears
that ack only while the row still equals the snapshot. The token is signed so a client cannot point it at another row,
another status or another state; it never carries an ack value the server would write.

The key is 32 random bytes made once per process. The API runs as one process, so an API restart only makes the open
tokens stale (the undo answers 409, the same as a changed row). No secret to store or rotate.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
from datetime import datetime, timezone

_KEY = secrets.token_bytes(32)
MAX_TOKEN = 2048


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def stamp(value: datetime | None) -> str | None:
    """A timestamp as UTC ISO text, so a value read back from the database compares equal to the one just written."""
    if value is None:
        return None
    if value.tzinfo is None:  # SQLite hands timestamps back naive (UTC)
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def unstamp(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text is not None else None


def mint(payload: dict) -> str:
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return f"{_b64(body)}.{_b64(hmac.new(_KEY, body, hashlib.sha256).digest())}"


def read(token: str) -> dict | None:
    """The signed payload, or None for anything that is not a token this process made."""
    if not isinstance(token, str) or len(token) > MAX_TOKEN or token.count(".") != 1:
        return None
    head, sig = token.split(".")
    try:
        body, mac = _unb64(head), _unb64(sig)
    except (binascii.Error, ValueError):
        return None
    if not hmac.compare_digest(mac, hmac.new(_KEY, body, hashlib.sha256).digest()):
        return None
    try:
        payload = json.loads(body)
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None
