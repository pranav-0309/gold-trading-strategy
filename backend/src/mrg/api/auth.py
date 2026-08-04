"""Cookie session auth endpoints: /api/auth/login, /logout, /me."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from mrg.config import get_settings
from mrg.db import get_db
from mrg.models import UserSession

settings = get_settings()

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", status_code=204)
async def login(
    form: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
) -> Response:
    if not (
        form.username == settings.dashboard_username
        and form.password == settings.dashboard_password
    ):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    session_id = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=7)
    db.add(
        UserSession(
            id=session_id,
            username=form.username,
            expires_at=expires_at.isoformat(),
            created_at=now.isoformat(),
            last_seen_at=now.isoformat(),
        )
    )
    db.commit()
    response = Response(status_code=204)
    response.set_cookie(
        key="mrg_session",
        value=session_id,
        httponly=True,
        secure=True,
        samesite="none",
        expires=expires_at,
    )
    return response


@router.post("/logout", status_code=204)
async def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> Response:
    session_id = request.cookies.get("mrg_session")
    if session_id:
        db.query(UserSession).filter_by(id=session_id).delete()
        db.commit()
    response.delete_cookie("mrg_session")
    return Response(status_code=204)


@router.get("/me")
async def me(
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    session_id = request.cookies.get("mrg_session")
    if not session_id:
        raise HTTPException(status_code=401, detail="Authentication required")
    sess = db.query(UserSession).filter_by(id=session_id).first()
    if not sess or sess.expires_at < datetime.now(timezone.utc).isoformat():
        raise HTTPException(status_code=401, detail="Authentication required")
    return {"username": sess.username, "mode": settings.mode}
