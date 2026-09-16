"""Kill switch and resume (plan §11).

Both routes are thin: they drive :class:`~app.services.runtime_state.RuntimeStateService`
and the broker, then mirror the resulting state onto the WebSocket stream as a
``system_state`` event so every connected dashboard updates without polling.

Kill-switch ordering is deliberate and load-bearing:

1. Pause first, so nothing new can be opened while positions are being flattened.
2. Flatten every open position, continuing past individual failures.
3. Publish ``system_state: paused``.
4. Only then raise :class:`~app.api.errors.BrokerApiError` (503) when any close
   failed.

The pause therefore always takes effect and is always announced, even when the
flatten is only partially successful; the operator sees the 503 and the stream
event together rather than a silent half-flatten.
"""

import logging

from fastapi import APIRouter, Depends

from app.api.deps import AppContext, get_context, require_auth
from app.api.errors import BrokerApiError
from app.broker.base import BrokerError
from app.db.models import SystemState
from app.logging_setup import log_extra
from app.services.broadcaster import StreamEventEnvelope

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["control"], dependencies=[Depends(require_auth)])


async def _publish_state(context: AppContext, state: SystemState) -> None:
    """Broadcast a ``system_state`` event carrying ``state``."""
    context.broadcaster.publish(StreamEventEnvelope(type="system_state", payload={"state": state}))


@router.post("/kill-switch", status_code=200)
async def kill_switch(context: AppContext = Depends(get_context)) -> None:  # noqa: B008
    """Pause trading, flatten every open position, and announce the pause.

    A single ``close_position`` failure never aborts the remaining closes: the
    errors are collected and reported together after the pause has been persisted
    and published. A ``False`` return means the ticket was no longer open and is
    counted as a failure, since the position was not confirmed closed.
    """
    await context.runtime.pause("kill switch")

    positions = await context.broker.positions()
    closed = 0
    failures: list[str] = []
    for position in positions:
        try:
            was_closed = await context.broker.close_position(position.ticket)
        except BrokerError as exc:
            failures.append(f"ticket={position.ticket}: {exc}")
            continue
        if was_closed:
            closed += 1
        else:
            failures.append(f"ticket={position.ticket}: not open")

    logger.warning(
        "Kill switch flatten complete",
        extra=log_extra(
            positions=len(positions),
            closed=closed,
            failed=len(failures),
        ),
    )

    await _publish_state(context, "paused")

    if failures:
        raise BrokerApiError(
            f"Kill switch paused trading but {len(failures)} position(s) failed to close",
            detail=failures,
        )


@router.post("/resume", status_code=200)
async def resume(context: AppContext = Depends(get_context)) -> None:  # noqa: B008
    """Clear the pause and announce that trading is running again."""
    await context.runtime.resume()
    await _publish_state(context, "running")


__all__ = ["router"]
