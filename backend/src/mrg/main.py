"""FastAPI app entry. Wires the API, the scheduler, and lifecycle events."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from mrg.api.auth import router as auth_router
from mrg.api.events import router as events_router
from mrg.api.health import router as health_router
from mrg.api.backtest import router as backtest_router
from mrg.api.equity import router as equity_router
from mrg.api.live import router as live_router
from mrg.api.overview import router as overview_router
from mrg.api.regime import router as regime_router
from mrg.api.settings import router as settings_router
from mrg.api.signals import router as signals_router
from mrg.api.trades import router as trades_router
from mrg.config import get_settings
from mrg import db as db_module
from mrg.db import Base
from mrg.events.bus import EventBus
from mrg.jobs.scheduler import build_scheduler, replay_on_startup
from mrg.utils.logging import configure_logging, get_logger

log = get_logger("mrg.main")

__version__ = "0.1.0"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    configure_logging()
    settings = get_settings()
    log.info(
        "mrg_starting",
        mode=settings.mode,
        database_url=_mask_url(settings.database_url),
    )
    # Ensure schema exists. In production, Alembic is the source of truth; for
    # local dev and tests we create_all() to keep the first run frictionless.
    # (Alembic migrations remain the canonical path; see docs/ARCHITECTURE.md §3.)
    Base.metadata.create_all(db_module.engine)
    scheduler = build_scheduler()
    scheduler.start()
    replay_on_startup()
    try:
        yield
    finally:
        scheduler.shutdown(wait=False)
        log.info("mrg_stopped")


def _mask_url(url: str) -> str:
    if "@" in url:
        head, tail = url.split("@", 1)
        return f"***@{tail}"
    return url


app = FastAPI(
    title="MRG Backend",
    version=__version__,
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url=None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[get_settings().frontend_url] if get_settings().frontend_url else [],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.state.bus = EventBus()

app.include_router(events_router)
app.include_router(auth_router, tags=["auth"])
app.include_router(health_router, prefix="/api", tags=["health"])
app.include_router(overview_router, prefix="/api", tags=["overview"])
app.include_router(backtest_router)
app.include_router(trades_router)
app.include_router(signals_router)
app.include_router(regime_router)
app.include_router(equity_router)
app.include_router(live_router)
app.include_router(settings_router)
