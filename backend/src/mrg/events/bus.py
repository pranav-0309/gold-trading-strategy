"""In-process pub/sub used by the SSE endpoint."""
from __future__ import annotations

import asyncio


class EventBus:
    """Per-subscriber bounded asyncio.Queue.

    If a subscriber falls behind, the oldest queued event is dropped and a
    ('dropped', {}) marker is enqueued so the client can refetch.
    """

    def __init__(self, max_queue_size: int = 100) -> None:
        self._subscribers: list[asyncio.Queue] = []
        self._max_queue_size = max_queue_size

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        try:
            self._subscribers.remove(q)
        except ValueError:
            pass

    def publish(self, event_type: str, data: dict) -> None:
        for q in self._subscribers:
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                try:
                    q.put_nowait(("dropped", {}))
                except asyncio.QueueFull:
                    pass
            try:
                q.put_nowait((event_type, data))
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                try:
                    q.put_nowait((event_type, data))
                except asyncio.QueueFull:
                    pass


# Singleton exposed via `from mrg.events.bus import bus`.
bus = EventBus()
