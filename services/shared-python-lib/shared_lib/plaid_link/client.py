"""Allow-listed Plaid HTTP client with exact Decimal JSON parsing."""

from __future__ import annotations

import json
import re
import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable

import requests

logger = logging.getLogger(__name__)

ALLOWED_PATHS = frozenset(
    {
        "/link/token/create",
        "/link/token/get",
        "/item/public_token/exchange",
        "/item/get",
        "/accounts/get",
        "/investments/holdings/get",
        "/investments/transactions/get",
        "/institutions/get_by_id",
    }
)

HOSTS = {
    "sandbox": "https://sandbox.plaid.com",
    "production": "https://production.plaid.com",
}

Transport = Callable[[str, dict[str, str], bytes, float], tuple[int, str]]


class PlaidError(Exception):
    """Base exception for Plaid client failures."""


class EndpointNotAllowed(PlaidError):
    """Raised when a caller attempts to invoke a path outside the client's allow-list."""


class PlaidApiError(PlaidError):
    """Structured non-200 error returned by Plaid."""

    def __init__(
        self,
        status: int,
        error_type: str,
        error_code: str,
        request_id: str | None = None,
        *,
        path: str = "",
    ) -> None:
        self.status = status
        self.error_type = error_type
        self.error_code = error_code
        self.request_id = request_id
        self.path = path
        req = request_id or "unknown"
        prefix = f"{path}: " if path else ""
        super().__init__(
            f"{prefix}HTTP {status} {error_type} {error_code} (request_id {req})"
        )

    @property
    def is_transient(self) -> bool:
        return (
            self.status == 429
            or self.status >= 500
            or self.error_type in {"RATE_LIMIT_EXCEEDED", "API_ERROR"}
        )


class PlaidTransportError(PlaidError):
    """Network, timeout, server, or unparseable-response failure."""

    is_transient: bool = True

    def __init__(self, path: str, kind: str) -> None:
        self.path = path
        self.kind = kind
        super().__init__(f"{path}: transport error ({kind})")


@dataclass(frozen=True)
class PlaidResponse:
    status: int
    data: dict[str, Any]
    text: str
    request_id: str | None


def _default_transport(
    url: str,
    headers: dict[str, str],
    body_bytes: bytes,
    timeout: float,
) -> tuple[int, str]:
    # Never follow a redirect: the credential headers would be sent on to the redirect target.
    resp = requests.post(url, data=body_bytes, headers=headers, timeout=timeout, allow_redirects=False)
    return resp.status_code, resp.text


def _reject_constant(name: str) -> None:
    """NaN / Infinity are not JSON and would arrive as float; treat the body as unreadable."""
    raise ValueError(f"non-finite JSON constant: {name}")


_SAFE_TOKEN = re.compile(r"[A-Za-z0-9_.-]{1,64}")
# An endpoint path as the API documents them: lower-case words joined by slashes, nothing a URL could be bent with.
_SAFE_PATH = re.compile(r"(/[a-z_]+){1,6}")
# Error types and codes are documented as upper-case words joined by underscores.
_SAFE_CODE = re.compile(r"[A-Z][A-Z0-9_]{1,63}")
# The shape of the secrets this API hands out (access-sandbox-..., public-production-..., ...).
_TOKEN_SHAPED = re.compile(r"(access|public|link|processor|item)-[A-Za-z]+-", re.IGNORECASE)
# The public part of such a token; what follows it is the secret part.
_TOKEN_PREFIX = re.compile(r"^(access|public|link|processor)-[a-z]+-")
# Body fields whose values are secrets, whatever they look like.
_SECRET_KEYS = frozenset(
    {"access_token", "public_token", "link_token", "processor_token", "secret", "client_id"}
)
_MIN_ECHO_LENGTH = 6

Sent = tuple[frozenset[str], frozenset[str]]
_NOTHING_SENT: Sent = (frozenset(), frozenset())


def _sent_values(body: object, credentials: tuple[str, ...]) -> Sent:
    """What went out in a request, lower-cased: (secrets, every other string of the body).

    Secrets are the credentials and the values of the token fields. Walks the body without
    recursion, so an odd body cannot exhaust the stack.
    """
    secrets = {c.lower() for c in credentials if c}
    others: set[str] = set()
    stack: list[tuple[object, object]] = [(None, body)]
    while stack:
        key, value = stack.pop()
        if isinstance(value, str):
            if len(value) >= _MIN_ECHO_LENGTH:
                (secrets if key in _SECRET_KEYS else others).add(value.lower())
        elif isinstance(value, dict):
            stack.extend((k, v) for k, v in value.items())
        elif isinstance(value, (list, tuple)):
            stack.extend((key, v) for v in value)
    return frozenset(secrets), frozenset(others)


def _shares_a_piece(value: str, secret: str) -> bool:
    """Whether `value` holds any run of 6 characters of the secret part of `secret`."""
    core = _TOKEN_PREFIX.sub("", secret)
    if len(core) < _MIN_ECHO_LENGTH:
        core = secret
    return any(
        value[i : i + _MIN_ECHO_LENGTH] in core for i in range(len(value) - _MIN_ECHO_LENGTH + 1)
    )


def _echoes_something_sent(value: str, sent: Sent) -> bool:
    """Compared without regard to case, in both directions.

    A secret is matched by any 6 characters of it, so a piece of it, a piece inside something
    longer, and a re-cased copy are all caught. Other strings of the request (account ids and
    the like) are matched whole: the value holds one, or is a part of one.
    """
    low = value.lower()
    secrets, others = sent
    for secret in secrets:
        if secret in low or low in secret or _shares_a_piece(low, secret):
            return True
    for other in others:
        if other in low or (len(low) >= _MIN_ECHO_LENGTH and low in other):
            return True
    return False


def _safe_token(value: object, sent: Sent = _NOTHING_SENT, *, code: bool = False) -> str | None:
    """A request id (or, with `code`, an error type / code) as the API documents them, or None.

    These values go into log lines and exception text, so an answer must not be able to carry a
    secret there. Dropped, not logged: anything that is not a short identifier of the documented
    form; anything shaped like one of the API's tokens; and anything that echoes something that
    was sent in the request (see `_echoes_something_sent`).

    What this cannot rule out is a run of fewer than 6 characters of a secret: too short to be
    told from chance, and too short to be of use.
    """
    if not isinstance(value, str):
        return None
    if not (_SAFE_CODE if code else _SAFE_TOKEN).fullmatch(value):
        return None
    if _TOKEN_SHAPED.match(value) or _echoes_something_sent(value, sent):
        return None
    return value


class PlaidClient:
    """Thin Plaid POST client enforcing an endpoint allow-list."""

    def __init__(
        self,
        *,
        env: str,
        client_id: str,
        secret: str,
        transport: Transport | None = None,
        timeout: float = 90,
        allowed_paths: frozenset[str] | None = None,
    ) -> None:
        """``allowed_paths`` replaces ALLOWED_PATHS for this client: a service with another purpose passes its
        own fixed list, and then nothing outside that list can be called, the paths of ALLOWED_PATHS included."""
        if env not in HOSTS:
            raise ValueError(f"unsupported Plaid environment: {env!r}")
        if allowed_paths is None:
            allowed_paths = ALLOWED_PATHS
        elif not isinstance(allowed_paths, frozenset) or not allowed_paths or not all(
            isinstance(path, str) and _SAFE_PATH.fullmatch(path) for path in allowed_paths
        ):
            raise ValueError("allowed_paths must be a non-empty frozenset of endpoint paths")
        self._allowed_paths = allowed_paths
        self._env = env
        self._base_url = HOSTS[env]
        self._client_id = client_id
        self._secret = secret
        self._transport = transport or _default_transport
        self._timeout = timeout

    @property
    def env(self) -> str:
        return self._env

    def __repr__(self) -> str:
        return f"PlaidClient(env={self._env!r})"

    def post(self, path: str, body: dict[str, Any]) -> PlaidResponse:
        if path not in self._allowed_paths:
            raise EndpointNotAllowed(f"endpoint not allowed: {path}")

        url = f"{self._base_url}{path}"
        headers = {
            "Content-Type": "application/json",
            "PLAID-CLIENT-ID": self._client_id,
            "PLAID-SECRET": self._secret,
        }
        body_bytes = json.dumps(body).encode("utf-8")

        try:
            status, text = self._transport(url, headers, body_bytes, self._timeout)
        except PlaidTransportError:
            raise
        except (requests.Timeout, TimeoutError):
            self._log_call(path, None, None, "timeout")
            raise PlaidTransportError(path, "timeout") from None
        except (requests.RequestException, ConnectionError, OSError):
            self._log_call(path, None, None, "connection")
            raise PlaidTransportError(path, "connection") from None

        try:
            parsed = json.loads(text, parse_float=Decimal, parse_constant=_reject_constant)
        except (ValueError, TypeError):
            kind = "server" if (status == 429 or status >= 500) else "bad_response"
            self._log_call(path, status, None, kind)
            raise PlaidTransportError(path, kind) from None

        if not isinstance(parsed, dict):
            kind = "server" if (status == 429 or status >= 500) else "bad_response"
            self._log_call(path, status, None, kind)
            raise PlaidTransportError(path, kind)

        sent = _sent_values(body, (self._client_id, self._secret))
        request_id = _safe_token(parsed.get("request_id"), sent)

        if status == 200:
            self._log_call(path, status, request_id, None)
            return PlaidResponse(
                status=status,
                data=parsed,
                text=text,
                request_id=request_id,
            )

        error_type = parsed.get("error_type")
        error_code = parsed.get("error_code")
        if (
            isinstance(error_type, str)
            and isinstance(error_code, str)
            and _safe_token(error_type, sent, code=True) is not None
            and _safe_token(error_code, sent, code=True) is not None
        ):
            self._log_call(path, status, request_id, error_code)
            raise PlaidApiError(
                status,
                error_type,
                error_code,
                request_id,
                path=path,
            )

        kind = "server" if (status == 429 or status >= 500) else "bad_response"
        self._log_call(path, status, request_id, kind)
        raise PlaidTransportError(path, kind)

    @staticmethod
    def _log_call(
        path: str,
        status: int | None,
        request_id: str | None,
        error_code: str | None,
    ) -> None:
        logger.info(
            "plaid.request path=%s status=%s request_id=%s error_code=%s",
            path,
            status,
            request_id,
            error_code,
            extra={
                "path": path,
                "status": status,
                "request_id": request_id,
                "error_code": error_code,
            },
        )
