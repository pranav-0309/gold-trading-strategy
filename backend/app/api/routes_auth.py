"""Dashboard login.

``POST /auth/login`` is deliberately mounted at the root, not under ``/api``: the
contract and plan §11/§12 fix that path, and it is the one data route that must
work before a token exists. It is therefore public.

The request/response models live here rather than in ``app.db.models`` because
they are the only shapes in the contract with no Mongo counterpart; they extend
``ContractModel`` so their JSON stays camelCase like every other DTO.
"""

from fastapi import APIRouter

from app.api.auth import credentials_match, issue_token
from app.api.deps import ContextDep
from app.api.errors import AuthError
from app.db.models import ContractModel

router = APIRouter(tags=["auth"])


class LoginRequest(ContractModel):
    """Credentials posted by the dashboard login screen."""

    username: str
    password: str


class LoginResponse(ContractModel):
    """A freshly issued bearer token and its expiry as Unix milliseconds."""

    token: str
    expires_at: int


@router.post("/auth/login", response_model=LoginResponse)
async def login(payload: LoginRequest, ctx: ContextDep) -> LoginResponse:
    """Validate credentials and issue a signed token, or 401 on mismatch."""
    if not credentials_match(ctx.settings, payload.username, payload.password):
        msg = "invalid credentials"
        raise AuthError(msg)
    issued = issue_token(ctx.settings, payload.username)
    return LoginResponse(token=issued.token, expires_at=issued.expires_at)


__all__ = ["LoginRequest", "LoginResponse", "router"]
