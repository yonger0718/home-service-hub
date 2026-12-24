"""Runtime configuration of the card feed (read at call time, never at import time).

The Plaid credentials use the names the broker sync uses (``PLAID_ENV``, ``PLAID_CLIENT_ID``, ``PLAID_SECRET``,
``PLAID_SANDBOX_SECRET``). The token key file is this service's own: ``CARD_FEED_TOKEN_KEY_FILE``.
"""
from __future__ import annotations

import os
from collections.abc import Mapping

from shared_lib.plaid_link.cipher import TokenCipher
from shared_lib.plaid_link.client import PlaidClient, Transport

PURPOSE = "credit_card"
ALLOWED_ENVIRONMENTS = frozenset({"sandbox", "production"})

SYNC_ENDPOINT = "/transactions/sync"
# Everything this purpose may call: the link and item endpoints, the account list and the transaction feed.
# No identity, auth, asset, income or investment endpoint, and no way to remove an Item.
ALLOWED_PATHS = frozenset(
    {
        "/link/token/create",
        "/link/token/get",
        "/item/public_token/exchange",
        "/item/get",
        "/accounts/get",
        SYNC_ENDPOINT,
    }
)


class CardFeedConfigError(Exception):
    """Raised when required card feed configuration is missing or invalid."""


def _env_map(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if environ is None else environ


def _require_env(name: str, environ: Mapping[str, str] | None = None) -> str:
    value = (_env_map(environ).get(name) or "").strip()
    if not value:
        raise CardFeedConfigError(f"missing required environment variable: {name}")
    return value


def get_plaid_env(environ: Mapping[str, str] | None = None) -> str:
    raw = (_env_map(environ).get("PLAID_ENV") or "sandbox").strip().lower()
    if raw not in ALLOWED_ENVIRONMENTS:
        raise CardFeedConfigError("invalid PLAID_ENV: must be 'sandbox' or 'production'")
    return raw


def is_sync_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Whether the scheduled job may fetch. Off unless ``CARD_FEED_SYNC_ENABLED`` says so."""
    raw = (_env_map(environ).get("CARD_FEED_SYNC_ENABLED") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def get_key_file_path(environ: Mapping[str, str] | None = None) -> str:
    return _require_env("CARD_FEED_TOKEN_KEY_FILE", environ)


def build_cipher(environ: Mapping[str, str] | None = None) -> TokenCipher:
    return TokenCipher.from_key_file(get_key_file_path(environ))


def build_client(
    *,
    environ: Mapping[str, str] | None = None,
    transport: Transport | None = None,
    timeout: float = 90,
) -> PlaidClient:
    env = get_plaid_env(environ)
    client_id = _require_env("PLAID_CLIENT_ID", environ)
    secret = _require_env("PLAID_SANDBOX_SECRET" if env == "sandbox" else "PLAID_SECRET", environ)
    return PlaidClient(
        env=env, client_id=client_id, secret=secret, transport=transport, timeout=timeout, allowed_paths=ALLOWED_PATHS
    )
