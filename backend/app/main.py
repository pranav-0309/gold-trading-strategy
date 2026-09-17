"""Application factory and lifespan: the one place every module is wired together.

:func:`create_app` builds the FastAPI instance — error handlers, CORS, the
request-id middleware, and every router — and installs a lifespan that owns each
long-lived collaborator: the Mongo client, the repositories and services, the MT5
broker client, the bar aggregator, and the ingestion pipeline. Exactly one
:class:`~app.api.deps.AppContext` is built and stored on ``app.state.ctx``, which
is what the route dependencies read.

Startup order follows plan §8: DB connect and indexes, repositories and services,
broker connect, best-effort bar warm-up, ingestion start, then the context is
published. Shutdown reverses it. A missing gold symbol stops boot; any other
broker failure degrades, so the API still serves DB-backed data and reports the
degraded state on ``/health/ready``.
"""

import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from app.api import (
    routes_account,
    routes_agents,
    routes_auth,
    routes_backtest,
    routes_config,
    routes_control,
    routes_health,
    routes_history,
    routes_positions,
    ws,
)
from app.api.deps import AppContext
from app.api.errors import register_error_handlers
from app.backtest.runner import BacktestRunner
from app.broker.base import BrokerError, SymbolMissing, SymbolSpec
from app.broker.mt5_client import Mt5Client
from app.broker.symbols import SymbolMap, SymbolRegistry
from app.db.client import close_db, connect_db, get_database
from app.db.collections import ensure_indexes
from app.db.repositories import (
    ConfigRepository,
    ConfigVersionRepository,
    OhlcRepository,
    RuntimeStateRepository,
    TickRepository,
)
from app.logging_setup import configure_logging, log_extra, set_request_id
from app.market.aggregator import BarAggregator
from app.market.bar_warmup import warm_up
from app.market.ingestion import IngestionPipeline
from app.services.account import AccountService
from app.services.broadcaster import Broadcaster
from app.services.config_service import ConfigService
from app.services.runtime_state import RuntimeStateService
from app.settings import Settings, get_settings

logger = logging.getLogger(__name__)

TITLE = "Gold Trading Strategy API"
VERSION = "0.1.0"
REQUEST_ID_HEADER = "X-Request-ID"


def _fallback_snapshot() -> dict[str, Any]:
    """Return the empty ``account_snapshot`` shape used when a broker read fails."""
    return {"account": None, "formingCandle": None, "lastCompletedCandle": None}


class RequestIdMiddleware(BaseHTTPMiddleware):
    """Correlate every log line of a request and echo the id back to the caller."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        """Bind a fresh request id, time the call, and log its outcome."""
        request_id = uuid4().hex
        set_request_id(request_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception(
                "Request failed",
                extra=log_extra(
                    method=request.method,
                    path=request.url.path,
                    status=500,
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                ),
            )
            raise
        response.headers[REQUEST_ID_HEADER] = request_id
        logger.info(
            "Request completed",
            extra=log_extra(
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            ),
        )
        return response


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Own every long-lived collaborator for the lifetime of the process."""
    settings: Settings = app.state.settings

    client = await connect_db(settings.mongodb_uri)
    db = get_database(client, settings.mongodb_db)
    await ensure_indexes(db, settings.raw_tick_ttl_days)

    ohlc_repo = OhlcRepository(db)
    tick_repo = TickRepository(db)
    # Single-run cap is intentional (plan §9, §16); the runner enforces it
    # via has_active → 409, so there is no concurrency knob to wire here.
    backtest = BacktestRunner(db, max_points=settings.backtest_max_points)
    runtime = RuntimeStateService(RuntimeStateRepository(db))
    await runtime.load()
    config = ConfigService(ConfigRepository(db), ConfigVersionRepository(db))
    account = AccountService(runtime, config)
    broadcaster = Broadcaster()
    aggregator = BarAggregator()

    broker = Mt5Client(settings, [settings.mt5_symbol_gold, settings.mt5_symbol_dxy])
    broker_connected = False
    try:
        await broker.connect()
    except SymbolMissing:
        logger.error(
            "Gold symbol is missing; refusing to start",
            extra=log_extra(symbol=settings.mt5_symbol_gold),
        )
        await close_db(client)
        raise
    except BrokerError as exc:
        logger.warning(
            "Broker unavailable; starting in degraded mode",
            extra=log_extra(error=str(exc)),
        )
    except Exception:
        logger.warning("Broker connect failed; starting in degraded mode", exc_info=True)
    else:
        broker_connected = True

    if broker_connected:
        try:
            await warm_up(aggregator, broker, settings.mt5_symbol_gold)
        except Exception:
            logger.warning("Bar warm-up failed; continuing without seeded history", exc_info=True)

    symbol_registry = SymbolRegistry(SymbolMap.from_settings(settings))
    for symbol in (settings.mt5_symbol_gold, settings.mt5_symbol_dxy):
        spec = broker.spec_for(symbol)
        if spec is not None:
            symbol_registry.set_spec(spec)

    pipeline_holder: dict[str, IngestionPipeline] = {}
    last_snapshot: dict[str, Any] = _fallback_snapshot()

    async def snapshot_provider() -> dict[str, Any]:
        """Build the ``account_snapshot`` payload without ever raising into ingestion."""
        pipeline = pipeline_holder.get("pipeline")
        try:
            account_data = await broker.account_info()
            positions = await broker.positions()
            specs: dict[str, SymbolSpec] = {}
            for position in positions:
                if symbol_registry.has(position.symbol):
                    specs[position.symbol] = symbol_registry.get_spec(position.symbol)
            summary = await account.summarize(account_data, positions, specs)
            await runtime.observe_equity(account_data.equity)
            forming, last_completed = (
                (None, None) if pipeline is None else pipeline.gold_m5_candles()
            )
            payload = {
                "account": summary.model_dump(by_alias=True),
                "formingCandle": None if forming is None else forming.model_dump(by_alias=True),
                "lastCompletedCandle": (
                    None if last_completed is None else last_completed.model_dump(by_alias=True)
                ),
            }
        except Exception:
            logger.warning(
                "Account snapshot failed; publishing the last known payload", exc_info=True
            )
            return last_snapshot
        last_snapshot.clear()
        last_snapshot.update(payload)
        return payload

    pipeline = IngestionPipeline(
        client=broker,
        aggregator=aggregator,
        ohlc_repo=ohlc_repo,
        tick_repo=tick_repo,
        broadcaster=broadcaster,
        settings=settings,
        snapshot_provider=snapshot_provider,
        gold_symbol=settings.mt5_symbol_gold,
    )
    pipeline_holder["pipeline"] = pipeline
    await pipeline.start()

    app.state.ctx = AppContext(
        settings=settings,
        db=db,
        broker=broker,
        aggregator=aggregator,
        ingestion=pipeline,
        broadcaster=broadcaster,
        runtime=runtime,
        config=config,
        account=account,
        ohlc=ohlc_repo,
        tick_repo=tick_repo,
        symbol_registry=symbol_registry,
        backtest=backtest,
        started_at=time.monotonic(),
    )
    logger.info("Application startup complete", extra=log_extra(broker_connected=broker_connected))

    try:
        yield
    finally:
        await pipeline.stop()
        try:
            await broker.shutdown()
        except Exception:
            logger.warning("Broker shutdown failed", exc_info=True)
        await close_db(client)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the application: logging, error handlers, middleware, routers, lifespan."""
    resolved = settings if settings is not None else get_settings()
    configure_logging(resolved.log_level)

    app = FastAPI(title=TITLE, version=VERSION, lifespan=lifespan)
    app.state.settings = resolved
    register_error_handlers(app)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestIdMiddleware)

    app.include_router(routes_health.router)
    app.include_router(routes_auth.router)
    app.include_router(routes_account.router)
    app.include_router(routes_positions.router)
    app.include_router(routes_history.router)
    app.include_router(routes_config.router)
    app.include_router(routes_control.router)
    app.include_router(routes_backtest.router)
    app.include_router(routes_agents.router)
    app.include_router(ws.router)
    return app


app = create_app()

__all__ = ["REQUEST_ID_HEADER", "RequestIdMiddleware", "app", "create_app", "lifespan"]
