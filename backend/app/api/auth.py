"""Signed, time-limited bearer tokens for the single-operator dashboard.

Stdlib only: no third-party JWT library. A token is::

    base64url(payload_json) + "." + base64url(HMAC-SHA256(secret, payload_json))

with ``payload_json`` the UTF-8 encoding of ``{"sub", "iat", "exp"}`` and both
base64url segments unpadded. The signature covers the exact payload bytes, so a
tampered payload fails verification.

Error contract: :func:`verify_token` raises plain :class:`ValueError` for every
failure (malformed token, bad signature, expired, malformed payload). The API
layer translates that into :class:`~app.api.errors.AuthError`; this module never
raises an HTTP-aware error and never returns a payload that failed verification.

The signing secret comes from ``DASHBOARD_TOKEN_SECRET``. When that is unset the
secret is derived deterministically from ``DASHBOARD_PASSWORD`` so local
development works without extra configuration; that fallback is logged once at
WARNING because it ties token forgery to password knowledge.
"""

import base64
import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from app.logging_setup import log_extra
from app.settings import Settings

logger = logging.getLogger(__name__)

_DERIVED_SECRET_PREFIX = b"dashboard-token:"
_derived_secret_warned = False


@dataclass(frozen=True, slots=True)
class TokenResponse:
    """An issued token and its expiry as Unix milliseconds."""

    token: str
    expires_at: int


def _b64url_encode(raw: bytes) -> str:
    """Encode ``raw`` as unpadded base64url text."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    """Decode unpadded base64url text, restoring the stripped padding."""
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def resolve_secret(settings: Settings) -> bytes:
    """Return the HMAC signing secret as bytes.

    Uses ``dashboard_token_secret`` when it is set and non-blank; otherwise
    derives a stable secret from ``dashboard_password`` and logs a one-time
    WARNING so the weaker local-dev fallback is never silent.
    """
    configured = settings.dashboard_token_secret
    if configured is not None and configured.strip():
        return configured.encode("utf-8")
    global _derived_secret_warned
    if not _derived_secret_warned:
        _derived_secret_warned = True
        logger.warning(
            "DASHBOARD_TOKEN_SECRET is unset; deriving the token secret from the password",
            extra=log_extra(fallback="derived_from_password"),
        )
    material = _DERIVED_SECRET_PREFIX + settings.dashboard_password.encode("utf-8")
    return hashlib.sha256(material).digest()


def _sign(secret: bytes, payload_json: bytes) -> str:
    """Return the unpadded base64url HMAC-SHA256 of ``payload_json``."""
    return _b64url_encode(hmac.new(secret, payload_json, hashlib.sha256).digest())


def issue_token(settings: Settings, subject: str) -> TokenResponse:
    """Issue a signed token for ``subject`` with the configured TTL.

    ``expires_at`` is the ``exp`` claim expressed in Unix milliseconds, matching
    the frontend contract's ``LoginResponse.expiresAt``.
    """
    issued_at = int(time.time())
    expires_at = issued_at + settings.dashboard_token_ttl_hours * 3600
    payload: dict[str, Any] = {"sub": subject, "iat": issued_at, "exp": expires_at}
    payload_json = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    token = f"{_b64url_encode(payload_json)}.{_sign(resolve_secret(settings), payload_json)}"
    return TokenResponse(token=token, expires_at=expires_at * 1000)


def _parse_payload(payload_json: bytes) -> dict[str, Any]:
    """Decode and validate the payload, raising ``ValueError`` when malformed."""
    try:
        decoded = json.loads(payload_json)
    except (ValueError, UnicodeDecodeError) as exc:
        msg = "Token payload is not valid JSON"
        raise ValueError(msg) from exc
    if not isinstance(decoded, dict):
        msg = "Token payload is not a JSON object"
        raise ValueError(msg)
    payload: dict[str, Any] = decoded
    subject = payload.get("sub")
    issued_at = payload.get("iat")
    expires_at = payload.get("exp")
    if not isinstance(subject, str) or not subject:
        msg = "Token payload is missing a valid 'sub' claim"
        raise ValueError(msg)
    if not isinstance(issued_at, int) or isinstance(issued_at, bool):
        msg = "Token payload is missing a valid 'iat' claim"
        raise ValueError(msg)
    if not isinstance(expires_at, int) or isinstance(expires_at, bool):
        msg = "Token payload is missing a valid 'exp' claim"
        raise ValueError(msg)
    return payload


def verify_token(settings: Settings, token: str) -> dict[str, Any]:
    """Verify ``token`` and return its payload, or raise :class:`ValueError`.

    Checks, in order: exactly two dot-separated segments, a constant-time
    signature match, a well-formed payload, and a non-expired ``exp``. Nothing is
    returned unless every check passes.
    """
    parts = token.split(".")
    if len(parts) != 2:
        msg = "Token must have exactly two segments"
        raise ValueError(msg)
    payload_segment, signature_segment = parts
    try:
        payload_json = _b64url_decode(payload_segment)
    except (ValueError, TypeError) as exc:
        msg = "Token payload is not valid base64url"
        raise ValueError(msg) from exc
    expected_signature = _sign(resolve_secret(settings), payload_json)
    if not hmac.compare_digest(expected_signature, signature_segment):
        msg = "Token signature does not match"
        raise ValueError(msg)
    payload = _parse_payload(payload_json)
    if int(payload["exp"]) <= int(time.time()):
        msg = "Token has expired"
        raise ValueError(msg)
    return payload


def credentials_match(settings: Settings, username: str, password: str) -> bool:
    """Return True when both credentials match the configured ones.

    Both fields are compared with :func:`hmac.compare_digest` and the two results
    are combined without short-circuiting, so a wrong username and a wrong
    password take the same path. Empty input returns False rather than raising.
    """
    if not username or not password:
        return False
    username_ok = hmac.compare_digest(
        username.encode("utf-8"), settings.dashboard_username.encode("utf-8")
    )
    password_ok = hmac.compare_digest(
        password.encode("utf-8"), settings.dashboard_password.encode("utf-8")
    )
    return username_ok and password_ok


__all__ = [
    "TokenResponse",
    "credentials_match",
    "issue_token",
    "resolve_secret",
    "verify_token",
]
