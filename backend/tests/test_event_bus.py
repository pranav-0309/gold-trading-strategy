"""Tests for the in-process EventBus used by SSE."""
from __future__ import annotations

import asyncio

import pytest

from mrg.events.bus import EventBus


@pytest.mark.asyncio
async def test_publish_delivers_to_all_subscribers() -> None:
    bus = EventBus()
    q1 = bus.subscribe()
    q2 = bus.subscribe()
    bus.publish("trades", {"trades": ["a"]})
    bus.publish("signals", {"signals": ["b"]})
    msg1 = await asyncio.wait_for(q1.get(), timeout=1.0)
    msg2 = await asyncio.wait_for(q2.get(), timeout=1.0)
    # Both subscribers should see the FIRST event only (trades)
    assert msg1 == ("trades", {"trades": ["a"]})
    assert msg2 == ("trades", {"trades": ["a"]})


@pytest.mark.asyncio
async def test_unsubscribe_removes_subscriber() -> None:
    bus = EventBus()
    q = bus.subscribe()
    bus.unsubscribe(q)
    bus.publish("trades", {"trades": ["a"]})
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(q.get(), timeout=0.1)


@pytest.mark.asyncio
async def test_overflow_drops_oldest_and_emits_dropped() -> None:
    bus = EventBus(max_queue_size=2)
    q = bus.subscribe()
    bus.publish("trades", {"n": 1})
    bus.publish("trades", {"n": 2})
    assert q.qsize() == 2
    # Next publish should drop oldest and emit dropped marker
    bus.publish("trades", {"n": 3})
    assert q.qsize() == 2
    first = await asyncio.wait_for(q.get(), timeout=1.0)
    second = await asyncio.wait_for(q.get(), timeout=1.0)
    assert first == ("dropped", {})
    assert second == ("trades", {"n": 3})
