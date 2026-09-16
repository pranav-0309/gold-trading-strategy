"""Tests for dashboard token issue/verify, secret resolution, and credentials.

Every test builds its own ``Settings`` (with ``_env_file=None`` so the developer's
``backend/.env`` cannot leak in) instead of mutating the cached global.
"""

import base64
import json

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError

from app.api.auth import (
    credentials_match,
    issue_token,
    resolve_secret,
    verify_token,
)
from app.api.errors import ApiError, register_error_handlers
from app.broker.base import BrokerError
from app.settings import Settings


def make_settings(**overrides: object) -> Settings:
    """Build an isolated ``Settings`` with the dashboard defaults used here."""
    values: dict[str, object] = {
        "dashboard_username": "operator",
        "dashboard_password": "s3cret",
        "dashboard_token_secret": "unit-test-secret",
        "dashboard_token_ttl_hours": 12,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def b64url_encode(raw: bytes) -> str:
    """Encode ``raw`` as unpadded base64url text, mirroring the implementation."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    """Decode unpadded base64url text."""
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def test_issue_and_verify_round_trip() -> None:
    settings = make_settings()
    response = issue_token(settings, "operator")
    payload = verify_token(settings, response.token)
    assert payload["sub"] == "operator"
    assert isinstance(payload["iat"], int)
    assert isinstance(payload["exp"], int)
    assert payload["exp"] > payload["iat"]


def test_expires_at_is_ms_and_matches_exp() -> None:
    settings = make_settings()
    response = issue_token(settings, "operator")
    payload = verify_token(settings, response.token)
    assert response.expires_at == payload["exp"] * 1000


def test_token_has_three_char_set_base64url_no_padding() -> None:
    token = issue_token(make_settings(), "operator").token
    parts = token.split(".")
    assert len(parts) == 2
    for part in parts:
        assert "=" not in part
        assert "+" not in part
        assert "/" not in part


def test_tampered_signature_rejected() -> None:
    settings = make_settings()
    token = issue_token(settings, "operator").token
    payload_segment, signature_segment = token.split(".")
    replacement = "B" if signature_segment[-1] == "A" else "A"
    tampered = f"{payload_segment}.{signature_segment[:-1]}{replacement}"
    with pytest.raises(ValueError):
        verify_token(settings, tampered)


def test_tampered_payload_rejected() -> None:
    settings = make_settings()
    token = issue_token(settings, "operator").token
    payload_segment, signature_segment = token.split(".")
    payload = json.loads(b64url_decode(payload_segment))
    payload["sub"] = "intruder"
    forged_payload = b64url_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    with pytest.raises(ValueError):
        verify_token(settings, f"{forged_payload}.{signature_segment}")


def test_expired_token_rejected() -> None:
    settings = make_settings(dashboard_token_ttl_hours=0)
    token = issue_token(settings, "operator").token
    with pytest.raises(ValueError):
        verify_token(settings, token)


@pytest.mark.parametrize("token", ["not-a-token", "a.b.c", ""])
def test_malformed_token_rejected(token: str) -> None:
    with pytest.raises(ValueError):
        verify_token(make_settings(), token)


def test_wrong_secret_rejected() -> None:
    issuer = make_settings(dashboard_token_secret="secret-a")
    verifier = make_settings(dashboard_token_secret="secret-b")
    token = issue_token(issuer, "operator").token
    with pytest.raises(ValueError):
        verify_token(verifier, token)


def test_uses_explicit_secret_when_set() -> None:
    settings = make_settings(dashboard_token_secret="abc")
    assert resolve_secret(settings) == b"abc"
    assert resolve_secret(settings) == resolve_secret(make_settings(dashboard_token_secret="abc"))
    other_password = make_settings(dashboard_token_secret="abc", dashboard_password="different")
    assert resolve_secret(other_password) == b"abc"


def test_derives_deterministically_when_secret_blank() -> None:
    for blank in (None, ""):
        settings = make_settings(dashboard_token_secret=blank)
        first = resolve_secret(settings)
        assert first == resolve_secret(settings)
        assert first != b""
        same = make_settings(dashboard_token_secret=blank)
        assert resolve_secret(same) == first
        different = make_settings(dashboard_token_secret=blank, dashboard_password="other")
        assert resolve_secret(different) != first


def test_derived_secret_still_round_trips() -> None:
    settings = make_settings(dashboard_token_secret=None)
    response = issue_token(settings, "operator")
    payload = verify_token(settings, response.token)
    assert payload["sub"] == "operator"


def test_credentials_match_correct() -> None:
    assert credentials_match(make_settings(), "operator", "s3cret") is True


def test_credentials_reject_wrong_password_and_username() -> None:
    settings = make_settings()
    assert credentials_match(settings, "operator", "wrong") is False
    assert credentials_match(settings, "intruder", "s3cret") is False
    assert credentials_match(settings, "intruder", "wrong") is False


@pytest.mark.parametrize(
    ("username", "password"),
    [("", ""), ("operator", ""), ("", "s3cret")],
)
def test_credentials_empty_inputs_return_false(username: str, password: str) -> None:
    assert credentials_match(make_settings(), username, password) is False


def test_register_error_handlers_installs_handlers() -> None:
    app = FastAPI()
    register_error_handlers(app)
    for exception_type in (
        ApiError,
        BrokerError,
        RequestValidationError,
        HTTPException,
        Exception,
    ):
        assert exception_type in app.exception_handlers
