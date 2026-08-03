"""HTTP basic auth backed by DASHBOARD_USERNAME / DASHBOARD_PASSWORD env vars.

The /api/auth/login endpoint accepts {username, password} in JSON and validates
against the same env vars. Successful login returns 200; failure returns 401.
All other /api/* endpoints require a valid `Authorization: Basic` header.

/api/health is intentionally exempt (per docs/OPERATIONS.md §4.1 — used by
healthchecks and uptime monitors).
"""

from __future__ import annotations

import base64
import secrets
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from mrg.config import get_settings

_security = HTTPBasic(auto_error=False)


def _creds_match(username: str, password: str) -> bool:
    settings = get_settings()
    expected_user = settings.dashboard_username
    expected_pass = settings.dashboard_password
    user_ok = secrets.compare_digest(username.encode(), expected_user.encode())
    pass_ok = secrets.compare_digest(password.encode(), expected_pass.encode())
    return user_ok and pass_ok


def require_basic_auth(
    credentials: Annotated[HTTPBasicCredentials | None, Depends(_security)],
) -> str:
    """FastAPI dependency: enforce env-var basic auth. Returns the username."""
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Basic"},
        )
    if not _creds_match(credentials.username, credentials.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


def encode_basic(username: str, password: str) -> str:
    """Helper for the frontend to build the Authorization header value."""
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return f"Basic {token}"
