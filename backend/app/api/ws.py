"""The ``/ws/stream`` WebSocket endpoint (plan §11.1).

Auth happens at the handshake through the ``token`` query parameter, because the
browser ``WebSocket`` constructor cannot set an ``Authorization`` header. A
missing or invalid token is rejected *before* ``accept()`` with close code 4401,
so an unauthenticated peer never reaches the application protocol.

Once accepted, the client owns one
:class:`~app.services.broadcaster.BroadcasterSubscription` with a bounded queue.
The send loop forwards each envelope verbatim as
``{"type": envelope.type, **envelope.payload}``: the broadcaster payload is
already contract-shaped, so a tick envelope serialises to exactly the contract's
``TickEvent``. The queue is bounded and the broadcaster drops events for a full
queue, so a slow client can never block the publisher and no extra buffering is
added here.

Heartbeat: this endpoint relies on the receive loop rather than an
application-level ping. A concurrent task awaits ``websocket.receive()``, which
raises :class:`~fastapi.WebSocketDisconnect` as soon as the peer goes away; that
completes the ``asyncio.wait`` and cancels the send loop. A client that sends
nothing is fine — the receive task simply stays parked. No ``{"type": "ping"}``
frame is emitted, so the stream carries only contract events.
"""

import asyncio
import logging
from typing import cast

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.api.auth import verify_token
from app.api.deps import AppContext
from app.logging_setup import log_extra
from app.services.broadcaster import BroadcasterSubscription

logger = logging.getLogger(__name__)

router = APIRouter(tags=["stream"])

# Close codes: 4401 is the application-level "unauthorized" code (the 4xxx range
# is reserved for the application), 1011 is the standard "internal error".
_WS_UNAUTHORIZED = 4401
_WS_INTERNAL_ERROR = 1011


async def _send_events(websocket: WebSocket, subscription: BroadcasterSubscription) -> None:
    """Forward every broadcast envelope to the client in contract shape."""
    while True:
        envelope = await subscription.get()
        await websocket.send_json({"type": envelope.type, **envelope.payload})


async def _receive_until_disconnect(websocket: WebSocket) -> None:
    """Park on the client socket until the peer disconnects.

    ``receive()`` is used rather than ``receive_text()`` so a binary frame is
    ignored instead of raising, and so the disconnect message is observed
    directly.
    """
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return


async def _run_stream(websocket: WebSocket, subscription: BroadcasterSubscription) -> None:
    """Run the send and receive loops until either ends, then cancel the other.

    A client disconnect surfaces as :class:`WebSocketDisconnect` from the receive
    loop and is re-raised so the handler logs it once. Any other task failure is
    logged here and swallowed: a broken stream must never escape the handler.
    """
    send_task = asyncio.create_task(_send_events(websocket, subscription))
    receive_task = asyncio.create_task(_receive_until_disconnect(websocket))
    try:
        done, _pending = await asyncio.wait(
            {send_task, receive_task}, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        send_task.cancel()
        receive_task.cancel()
        await asyncio.gather(send_task, receive_task, return_exceptions=True)
    for task in done:
        if task.cancelled():
            continue
        error = task.exception()
        if isinstance(error, WebSocketDisconnect):
            raise error
        if error is not None:
            logger.warning("WebSocket stream task failed", exc_info=error)


@router.websocket("/ws/stream")
async def ws_stream(websocket: WebSocket) -> None:
    """Stream contract events to one authenticated dashboard client."""
    context = cast(AppContext | None, getattr(websocket.app.state, "ctx", None))
    if context is None:
        logger.error("WebSocket rejected: AppContext is not initialised")
        await websocket.close(code=_WS_INTERNAL_ERROR)
        return

    token = websocket.query_params.get("token")
    if not token:
        logger.info("WebSocket rejected: missing token")
        await websocket.close(code=_WS_UNAUTHORIZED)
        return
    try:
        verify_token(context.settings, token)
    except ValueError as exc:
        logger.info("WebSocket rejected: invalid token", extra=log_extra(reason=str(exc)))
        await websocket.close(code=_WS_UNAUTHORIZED)
        return

    broadcaster = context.broadcaster
    subscription: BroadcasterSubscription | None = None
    try:
        await websocket.accept()
        subscription = broadcaster.subscribe()
        logger.info(
            "WebSocket client connected",
            extra=log_extra(subscriber_count=broadcaster.subscriber_count),
        )
        await _run_stream(websocket, subscription)
    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected")
    finally:
        if subscription is not None:
            broadcaster.unsubscribe(subscription)
            logger.info(
                "WebSocket client unsubscribed",
                extra=log_extra(subscriber_count=broadcaster.subscriber_count),
            )


__all__ = ["router"]
