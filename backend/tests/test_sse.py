"""Tests for the SSE endpoint.

Uses a real uvicorn server (in a thread) for the streaming path because
httpx.ASGITransport + sync TestClient both block in `send()` until the
response completes — which never happens for a long-lived SSE stream.
The auth check works without uvicorn (no streaming involved on 401/200
non-stream response paths); the streaming test needs the real server.
"""
from __future__ import annotations

import asyncio
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from mrg.api.auth import router as auth_router
from mrg.api.events import router as events_router
from mrg.config import get_settings

settings = get_settings()
from mrg.events.bus import EventBus
from mrg.models import UserSession


@pytest.fixture
def sse_app():
    bus = EventBus()
    app = FastAPI()
    app.include_router(auth_router)
    app.include_router(events_router)
    app.state.bus = bus
    yield app, bus


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
async def sse_server(sse_app):
    """Run the SSE app in a real uvicorn server on a free port."""
    app, _ = sse_app
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    await task


async def test_sse_requires_auth(sse_server) -> None:
    """No cookie, no auth header → 401. Doesn't hit streaming path."""
    async with httpx.AsyncClient(base_url=sse_server) as client:
        r = await client.get("/api/events/stream")
        assert r.status_code == 401


async def test_sse_with_cookie_returns_200(sse_server, db_session) -> None:
    db_session.add(
        UserSession(
            id="sse_session",
            username=settings.dashboard_username,
            expires_at="2099-01-01T00:00:00Z",
            created_at="2026-01-01T00:00:00Z",
            last_seen_at="2026-01-01T00:00:00Z",
        )
    )
    db_session.commit()

    async with httpx.AsyncClient(base_url=sse_server) as client:
        async with asyncio.timeout(3.0):
            async with client.stream(
                "GET", "/api/events/stream", cookies={"mrg_session": "sse_session"}
            ) as r:
                assert r.status_code == 200
                assert r.headers["content-type"].startswith("text/event-stream")
                async for chunk in r.aiter_text():
                    assert chunk.startswith("event: snapshot")
                    break