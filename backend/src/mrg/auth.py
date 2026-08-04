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
from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from mrg.config import get_settings
from mrg.models import UserSession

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


# --- Phase 2 cookie auth additions (appended; existing helpers preserved) ---


def validate_session_cookie(session_id: str, db) -> str | None:
    """Return username if session_id is valid and not expired, else None."""
    sess = db.query(UserSession).filter_by(id=session_id).first()
    if not sess:
        return None
    if sess.expires_at < datetime.now(timezone.utc).isoformat():
        return None
    return sess.username


async def require_auth(request: Request) -> str:
    """Returns username. Raises 401 if no valid auth.

    Order: cookie first, Basic second. Cookie wins if both are present.
    """
    from mrg.db import SessionLocal

    db = SessionLocal()
    try:
        session_id = request.cookies.get("mrg_session")
        if session_id:
            username = validate_session_cookie(session_id, db)
            if username:
                return username

        auth = request.headers.get("Authorization", "")
        if auth.startswith("Basic "):
            try:
                creds = base64.b64decode(auth[6:]).decode("utf-8", "ignore")
                if ":" in creds:
                    u, p = creds.split(":", 1)
                    if _creds_match(u, p):
                        return u
            except Exception:
                pass

        raise HTTPException(
            status_code=401,
            detail="Authentication required",
            headers={"WWW-Authenticate": 'Basic realm="MRG"'},
        )
    finally:
        db.close()
