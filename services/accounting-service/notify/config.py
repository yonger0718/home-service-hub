"""Notifier configuration, read from a TOML file (not env vars)."""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from datetime import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from notify.terms_config import TermsConfig

DEFAULT_STATE_FILE = "~/.local/state/homehub-notify/state.json"
_REQUIRED = ("api_base", "token_file", "hub_base_url", "discord_target")


class ConfigError(Exception):
    """Missing or invalid configuration; the message names the key, never a secret value."""


@dataclass(frozen=True)
class NotifyConfig:
    api_base: str
    token_file: Path
    hub_base_url: str
    discord_target: str
    lead_business_days: int = 2
    lead_overrides: dict[int, int] = field(default_factory=dict)
    weekly_open_case_limit: int = 10
    expected_statement_grace_days: int = 7
    min_buffer: Decimal = Decimal("0")
    weekly_finance: bool = True
    weekly_anomaly_min: Decimal = Decimal("500")
    weekly_budget_lead: float = 0.10
    state_file: Path = Path(DEFAULT_STATE_FILE).expanduser()
    portfolio_base: str | None = None
    portfolio_token_file: Path | None = None  # issue #117: bearer token for the portfolio API; absent = no header
    cathay_run_time: time = time(6, 40)
    cathay_run_grace_minutes: int = 15
    sinopac_futures_run_time: time = time(6, 45)
    sinopac_futures_run_grace_minutes: int = 15
    terms: TermsConfig | None = None


def _int(raw: dict, key: str, default: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(key)
    return value


def _grace(raw: dict, key: str, default: int) -> int:
    value = _int(raw, key, default)
    if not 0 <= value <= 1439:
        raise ConfigError(key)
    return value


def _bool(raw: dict, key: str, default: bool) -> bool:
    value = raw.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(key)
    return value


def _non_negative_decimal(raw: dict, key: str, default: str) -> Decimal:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ConfigError(key)
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise ConfigError(key) from None
    if not amount.is_finite() or amount < 0:
        raise ConfigError(key)
    return amount


def _unit_fraction(raw: dict, key: str, default: float) -> float:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        raise ConfigError(key)
    return float(value)


def _hhmm(raw: dict, key: str, default: time) -> time:
    value = raw.get(key)
    if value is None:
        return default
    if (not isinstance(value, str) or len(value) != 5 or value[2] != ":"
            or not (value[:2].isascii() and value[:2].isdigit() and value[3:].isascii() and value[3:].isdigit())):
        raise ConfigError(key)
    try:
        return time(int(value[:2]), int(value[3:]))
    except ValueError:
        raise ConfigError(key) from None


# Printable-URL rule: RFC 3986 characters minus @ ' * and everything Discord can turn into a link or mention.
# Every URL a message prints in full passes it (the terms source rule, and hub_base_url below).
PRINTABLE_URL = re.compile(r"[A-Za-z0-9\-._~:/?#!$&+,;=%()]+")
_HUB_LABEL = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?"
_HUB_HOST = re.compile(rf"{_HUB_LABEL}(\.{_HUB_LABEL})*")  # a name or an IPv4 address; no IPv6 literal


def _hub_url(value: str) -> str:
    """``hub_base_url`` is printed in every message as part of a settings link: an http(s) URL with a host name
    (or IPv4 address), the printable characters only, no userinfo, query or fragment."""
    url = value.strip().rstrip("/")
    try:
        parts = urlsplit(url)
        host, _ = parts.hostname, parts.port  # .port raises on a non-numeric port
    except ValueError:
        raise ConfigError("hub_base_url") from None
    if (parts.scheme not in ("http", "https") or not host or not _HUB_HOST.fullmatch(host)
            or "@" in parts.netloc or parts.netloc.endswith(":") or "?" in url or "#" in url
            or not PRINTABLE_URL.fullmatch(url)):
        raise ConfigError("hub_base_url")
    return url


def _optional_path(raw: dict, key: str) -> Path | None:
    if key not in raw:
        return None
    value = raw[key]
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(key)
    return Path(value.strip()).expanduser()


def _optional_str(raw: dict, key: str) -> str | None:
    if key not in raw:
        return None
    value = raw[key]
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(key)
    return value.strip().rstrip("/")


def load_config(path: Path, *, with_terms: bool = False) -> NotifyConfig:
    """``[terms]`` is parsed only for the terms command, so a bad block cannot break daily/weekly."""
    from notify.terms_config import load_terms  # lazy: terms_config imports ConfigError from here

    try:
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"config file {path}: {type(exc).__name__}") from None
    for key in _REQUIRED:
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            raise ConfigError(key)
    overrides_raw = raw.get("lead_overrides", {})
    if not isinstance(overrides_raw, dict):
        raise ConfigError("lead_overrides")
    try:
        overrides = {int(k): int(v) for k, v in overrides_raw.items()}
    except (TypeError, ValueError):
        raise ConfigError("lead_overrides") from None
    try:
        min_buffer = Decimal(str(raw.get("min_buffer", "0")))
    except InvalidOperation:
        raise ConfigError("min_buffer") from None
    return NotifyConfig(
        api_base=raw["api_base"].strip().rstrip("/"),
        token_file=Path(raw["token_file"]).expanduser(),
        hub_base_url=_hub_url(raw["hub_base_url"]),
        discord_target=raw["discord_target"].strip(),
        lead_business_days=_int(raw, "lead_business_days", 2),
        lead_overrides=overrides,
        weekly_open_case_limit=_int(raw, "weekly_open_case_limit", 10),
        expected_statement_grace_days=_int(raw, "expected_statement_grace_days", 7),
        min_buffer=min_buffer,
        weekly_finance=_bool(raw, "weekly_finance", True),
        weekly_anomaly_min=_non_negative_decimal(raw, "weekly_anomaly_min", "500"),
        weekly_budget_lead=_unit_fraction(raw, "weekly_budget_lead", 0.10),
        state_file=Path(raw.get("state_file", DEFAULT_STATE_FILE)).expanduser(),
        portfolio_base=_optional_str(raw, "portfolio_base"),
        portfolio_token_file=_optional_path(raw, "portfolio_token_file"),
        cathay_run_time=_hhmm(raw, "cathay_run_time", time(6, 40)),
        cathay_run_grace_minutes=_grace(raw, "cathay_run_grace_minutes", 15),
        sinopac_futures_run_time=_hhmm(raw, "sinopac_futures_run_time", time(6, 45)),
        sinopac_futures_run_grace_minutes=_grace(raw, "sinopac_futures_run_grace_minutes", 15),
        terms=load_terms(raw) if with_terms else None,
    )


def read_token(path: Path) -> str:
    try:
        token = Path(path).read_text().strip()
    except (OSError, UnicodeDecodeError):
        raise ConfigError("token") from None
    if not token:
        raise ConfigError("token")
    return token
