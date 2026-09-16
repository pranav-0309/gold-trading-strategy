"""In-process publish/subscribe fan-out for the WebSocket stream.

The ingestion task and the control routes publish :class:`StreamEventEnvelope`
values; every connected WebSocket client owns a :class:`BroadcasterSubscription`
with its own bounded queue. The broadcaster is deliberately dependency-free
(stdlib plus :mod:`app.logging_setup`) so the lifespan can construct it before
any IO is available.

Slow-client policy: :meth:`Broadcaster.publish` is synchronous and never awaits.
When a subscriber's queue is full the event is dropped *for that subscriber only*
and the global drop counter is incremented; the publisher is never blocked and
every other subscriber still receives the event. Drops are logged at WARNING,
rate-limited to the first drop and then every hundredth, so one persistently slow
client cannot flood the log.
"""

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from app.logging_setup import log_extra

logger = logging.getLogger(__name__)

_DROP_LOG_INTERVAL = 100


@dataclass(frozen=True, slots=True)
class StreamEventEnvelope:
    """A payload ready to be JSON-encoded and sent to a client."""

    type: str
    payload: dict[str, Any]


class BroadcasterSubscription:
    """One client's bounded view of the event stream.

    The queue is bounded so a client that stops reading cannot grow memory
    without limit; the broadcaster drops events instead of blocking.
    """

    def __init__(self, queue_size: int) -> None:
        self._queue: asyncio.Queue[StreamEventEnvelope] = asyncio.Queue(maxsize=queue_size)

    async def get(self) -> StreamEventEnvelope:
        """Await the next event for this subscriber."""
        return await self._queue.get()

    def get_nowait(self) -> StreamEventEnvelope | None:
        """Return the next queued event without waiting, or None when empty."""
        try:
            return self._queue.get_nowait()
        except asyncio.QueueEmpty:
            return None

    @property
    def qsize(self) -> int:
        """Number of events currently queued for this subscriber."""
        return self._queue.qsize()

    def _offer(self, event: StreamEventEnvelope) -> bool:
        """Enqueue ``event`` without blocking; False when the queue is full."""
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            return False
        return True


class Broadcaster:
    """Fan out stream events to every subscribed client without blocking."""

    def __init__(self, *, queue_size: int = 100) -> None:
        self._queue_size = queue_size
        self._subscribers: set[BroadcasterSubscription] = set()
        self._dropped_events = 0

    def subscribe(self) -> BroadcasterSubscription:
        """Create and register a new subscription with its own bounded queue."""
        sub = BroadcasterSubscription(self._queue_size)
        self._subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: BroadcasterSubscription) -> None:
        """Remove ``sub``; idempotent for an already-removed subscription."""
        self._subscribers.discard(sub)

    def publish(self, event: StreamEventEnvelope) -> None:
        """Deliver ``event`` to every subscriber, dropping it for full queues.

        Non-blocking and total: it never awaits, never raises for a slow client,
        and is a no-op when there are no subscribers. Iteration runs over a
        snapshot of the subscriber set so a concurrent subscribe/unsubscribe
        cannot mutate it mid-loop.
        """
        for sub in tuple(self._subscribers):
            if sub._offer(event):
                continue
            self._dropped_events += 1
            if self._dropped_events == 1 or self._dropped_events % _DROP_LOG_INTERVAL == 0:
                logger.warning(
                    "Dropped stream event for slow subscriber",
                    extra=log_extra(
                        dropped_events=self._dropped_events,
                        event_type=event.type,
                    ),
                )

    @property
    def subscriber_count(self) -> int:
        """Number of currently registered subscriptions."""
        return len(self._subscribers)

    def dropped_events(self) -> int:
        """Monotonic count of events dropped because a subscriber queue was full."""
        return self._dropped_events


__all__ = ["Broadcaster", "BroadcasterSubscription", "StreamEventEnvelope"]
