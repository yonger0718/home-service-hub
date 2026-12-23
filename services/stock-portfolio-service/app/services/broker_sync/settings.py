"""Runtime configuration for broker sync (read at call time, never at import time)."""

from __future__ import annotations

import os
from collections.abc import Mapping

from shared_lib.plaid_link.cipher import TokenCipher
from shared_lib.plaid_link.client import PlaidClient, Transport

ALLOWED_ENVIRONMENTS = frozenset({"sandbox", "production"})


class BrokerSyncConfigError(Exception):
    """Raised when required broker sync configuration is missing or invalid."""


def _env_map(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if environ is None else environ


def _require_env(name: str, environ: Mapping[str, str] | None = None) -> str:
    value = (_env_map(environ).get(name) or "").strip()
    if not value:
        raise BrokerSyncConfigError(f"missing required environment variable: {name}")
    return value


def get_plaid_env(environ: Mapping[str, str] | None = None) -> str:
    raw = (_env_map(environ).get("PLAID_ENV") or "sandbox").strip().lower()
    if raw not in ALLOWED_ENVIRONMENTS:
        raise BrokerSyncConfigError(
            "invalid PLAID_ENV: must be 'sandbox' or 'production'"
        )
    return raw


def is_broker_sync_enabled(environ: Mapping[str, str] | None = None) -> bool:
    raw = (_env_map(environ).get("BROKER_SYNC_ENABLED") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def file_upload_allowed_brokers(environ: Mapping[str, str] | None = None) -> frozenset[str]:
    """Brokers whose file uploads stay open although broker sync feeds them (``upload_guard``).

    ``BROKER_FILE_UPLOAD_ALLOWED`` is a comma-separated list of ledger broker names; empty or unset means none.
    """
    raw = _env_map(environ).get("BROKER_FILE_UPLOAD_ALLOWED") or ""
    return frozenset(name.strip().upper() for name in raw.split(",") if name.strip())


def get_key_file_path(environ: Mapping[str, str] | None = None) -> str:
    return _require_env("BROKER_TOKEN_KEY_FILE", environ)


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
    secret_var = "PLAID_SANDBOX_SECRET" if env == "sandbox" else "PLAID_SECRET"
    secret = _require_env(secret_var, environ)
    return PlaidClient(
        env=env,
        client_id=client_id,
        secret=secret,
        transport=transport,
        timeout=timeout,
    )
