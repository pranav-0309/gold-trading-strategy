"""POST /api/auth/login — validates username/password against env vars.

Returns 200 OK on success, 401 on failure. The frontend stores the
credentials in localStorage on 200 and uses Basic Auth on subsequent calls.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from mrg.auth import _creds_match
from mrg.schemas import LoginRequest, LoginResponse

router = APIRouter()


@router.post("/login", response_model=LoginResponse)
async def login(body: LoginRequest) -> LoginResponse:
    if not _creds_match(body.username, body.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )
    return LoginResponse(username=body.username)
