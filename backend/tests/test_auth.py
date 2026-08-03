"""Tests for the auth module: env-var basic auth + login round-trip."""

from __future__ import annotations

import base64

import pytest
from fastapi import HTTPException


def test_basic_auth_accepts_correct_creds() -> None:
    from mrg.auth import require_basic_auth

    creds = type("C", (), {"username": "tester", "password": "secret123"})()
    assert require_basic_auth(creds) == "tester"


def test_basic_auth_rejects_wrong_creds() -> None:
    from mrg.auth import require_basic_auth

    creds = type("C", (), {"username": "tester", "password": "WRONG"})()
    with pytest.raises(HTTPException) as ei:
        require_basic_auth(creds)
    assert ei.value.status_code == 401


def test_basic_auth_rejects_missing_header() -> None:
    from mrg.auth import require_basic_auth

    with pytest.raises(HTTPException) as ei:
        require_basic_auth(None)
    assert ei.value.status_code == 401


def test_encode_basic_format() -> None:
    from mrg.auth import encode_basic

    header = encode_basic("u", "p")
    expected = base64.b64encode(b"u:p").decode()
    assert header == f"Basic {expected}"
