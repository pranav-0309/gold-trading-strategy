"""The application context and the FastAPI dependencies that expose it.

The lifespan (owned by ``app/main.py``) builds exactly one :class:`AppContext`,
wires every long-lived collaborator into it, and stores it on ``app.state.ctx``.
Routes never construct services themselves: they depend on :func:`get_context`,
which reads that attribute and fails loudly when it is missing, so a
misconfigured app surfaces immediately instead of serving half-initialised
requests. Tests build their own context and override the dependency.

:func:`require_auth` is the bearer-token gate for every protected route. It lives
here because it is a dependency; the token logic itself is in
:mod:`app.api.auth`.
"""

import time
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, Request

from app.api.auth import verify_token
from app.api.errors import AuthError
from app.backtest.runner import BacktestRunner
from app.broker.base import BrokerClient
from app.broker.symbols import SymbolRegistry
from app.db.client import MongoDatabase
from app.db.repositories import OhlcRepository, TickRepository
from app.live.repository import TradeLifecycleRepository
from app.market.aggregator import BarAggregator
from app.market.ingestion import IngestionPipeline
from app.services.account import AccountService
from app.services.broadcaster import Broadcaster
from app.services.config_service import ConfigService
from app.services.runtime_state import RuntimeStateService
from app.settings import Settings

_BEARER_PREFIX = "Bearer "


@dataclass
class AppContext:
    """Every long-lived collaborator the API layer needs, built once at startup."""

    settings: Settings
    db: MongoDatabase
    broker: BrokerClient
    aggregator: BarAggregator
    ingestion: IngestionPipeline
    broadcaster: Broadcaster
    runtime: RuntimeStateService
    config: ConfigService
    account: AccountService
    ohlc: OhlcRepository
    tick_repo: TickRepository
    symbol_registry: SymbolRegistry
    backtest: BacktestRunner
    #: Read-only trades repository (no notifier): routes join leg metadata only.
    trades: TradeLifecycleRepository
    started_at: float


def get_context(request: Request) -> AppContext:
    """Return the :class:`AppContext` stored on ``app.state``.

    Raises :class:`RuntimeError` when the lifespan never ran, which means the app
    was assembled without its startup wiring.
    """
    context = getattr(request.app.state, "ctx", None)
    if context is None:
        msg = "AppContext is not initialised; the application lifespan did not run"
        raise RuntimeError(msg)
    return context  # type: ignore[no-any-return]


ContextDep = Annotated[AppContext, Depends(get_context)]


def require_auth(
    context: AppContext = Depends(get_context),  # noqa: B008 - FastAPI dependency default
    authorization: str | None = Header(default=None),
) -> str:
    """Validate ``Authorization: Bearer <token>`` and return the token subject.

    A missing header, a non-``Bearer`` scheme, or any verification failure raises
    :class:`~app.api.errors.AuthError`, which the error handlers render as 401.
    """
    if authorization is None or not authorization.startswith(_BEARER_PREFIX):
        msg = "Missing or malformed Authorization header"
        raise AuthError(msg)
    token = authorization[len(_BEARER_PREFIX) :].strip()
    if not token:
        msg = "Missing bearer token"
        raise AuthError(msg)
    try:
        payload = verify_token(context.settings, token)
    except ValueError as exc:
        raise AuthError(str(exc)) from exc
    subject = payload.get("sub")
    if not isinstance(subject, str) or not subject:
        msg = "Token payload is missing a valid subject"
        raise AuthError(msg)
    return subject


AuthDep = Annotated[str, Depends(require_auth)]


def uptime_seconds(context: AppContext) -> float:
    """Return seconds elapsed since the context was built."""
    return time.monotonic() - context.started_at


__all__ = [
    "AppContext",
    "AuthDep",
    "ContextDep",
    "get_context",
    "require_auth",
    "uptime_seconds",
]
