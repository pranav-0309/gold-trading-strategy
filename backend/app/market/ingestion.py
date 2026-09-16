"""The market-data ingestion loop: drain ticks, aggregate, persist, broadcast.

One :class:`IngestionPipeline` owns a single background task that repeatedly
drains the broker's tick queue, folds each tick into the :class:`BarAggregator`,
persists the drained ticks and any completed bars in batched round-trips, and
fans the ticks out to the WebSocket :class:`Broadcaster`. It also emits account
snapshots on a fixed cadence through an injected provider.

The loop is fault-isolated: a broker or Mongo failure is logged and counted, and
the task keeps running rather than dying. Persistence is always batched — one
``insert_ticks`` call per drained batch and one ``upsert_bars`` call per
``(symbol, timeframe)`` group — so the loop never issues a round-trip per tick.
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.broker.base import Bar, TickData
from app.broker.mt5_client import Mt5Client
from app.db.models import Candle, TickDoc
from app.db.repositories import OhlcRepository, TickRepository
from app.logging_setup import log_extra
from app.market.aggregator import BarAggregator, CompletedBar
from app.services.broadcaster import Broadcaster, StreamEventEnvelope
from app.settings import Settings
from app.timeframes import Timeframe

logger = logging.getLogger(__name__)

SnapshotProvider = Callable[[], Awaitable[dict[str, Any]]]

_GOLD_M5: Timeframe = "M5"
_MIN_SLEEP_SECONDS = 0.01
_COUNTER_LOG_INTERVAL = 100


@dataclass(frozen=True, slots=True)
class IngestionStats:
    """A point-in-time snapshot of the ingestion loop's counters."""

    ticks_ingested: int
    bars_written: int
    last_tick_epoch_ms: int | None
    queue_depth: int
    dropped_batches: int


def _to_candle(bar: Bar | None) -> Candle | None:
    """Convert an aggregator :class:`~app.broker.base.Bar` to the API ``Candle``."""
    if bar is None:
        return None
    return Candle(
        time=bar.time,
        open=bar.open,
        high=bar.high,
        low=bar.low,
        close=bar.close,
        volume=bar.volume,
    )


class IngestionPipeline:
    """Own the background task that moves ticks from the broker to storage and clients.

    Construct with the broker client, the shared aggregator, the two
    repositories, the broadcaster, and settings. ``snapshot_provider`` is
    optional: when it is ``None`` no account snapshots are ever published.
    """

    def __init__(
        self,
        *,
        client: Mt5Client,
        aggregator: BarAggregator,
        ohlc_repo: OhlcRepository,
        tick_repo: TickRepository,
        broadcaster: Broadcaster,
        settings: Settings,
        snapshot_provider: SnapshotProvider | None = None,
        gold_symbol: str | None = None,
    ) -> None:
        self._client = client
        self._aggregator = aggregator
        self._ohlc_repo = ohlc_repo
        self._tick_repo = tick_repo
        self._broadcaster = broadcaster
        self._settings = settings
        self._snapshot_provider = snapshot_provider
        self._gold_symbol = gold_symbol if gold_symbol is not None else settings.mt5_symbol_gold
        self._task: asyncio.Task[None] | None = None
        self._ticks_ingested = 0
        self._bars_written = 0
        self._last_tick_epoch_ms: int | None = None
        self._queue_depth = 0
        self._dropped_batches = 0
        self._last_snapshot_at = 0.0
        self._iterations = 0

    async def start(self) -> None:
        """Start the ingestion task. Calling it twice is a no-op."""
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._run(), name="market-ingestion")
        logger.info(
            "Ingestion pipeline started",
            extra=log_extra(symbol=self._gold_symbol, tick_poll_ms=self._settings.tick_poll_ms),
        )

    async def stop(self) -> None:
        """Cancel the ingestion task and wait for it. Idempotent and never hangs."""
        task = self._task
        if task is None:
            return
        self._task = None
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        logger.info(
            "Ingestion pipeline stopped",
            extra=log_extra(
                ticks_ingested=self._ticks_ingested,
                bars_written=self._bars_written,
                dropped_batches=self._dropped_batches,
            ),
        )

    def stats(self) -> IngestionStats:
        """Return the current counters without touching the broker or the database."""
        return IngestionStats(
            ticks_ingested=self._ticks_ingested,
            bars_written=self._bars_written,
            last_tick_epoch_ms=self._last_tick_epoch_ms,
            queue_depth=self._queue_depth,
            dropped_batches=self._dropped_batches,
        )

    def gold_m5_candles(self) -> tuple[Candle | None, Candle | None]:
        """Return the gold symbol's ``(forming, last_completed)`` M5 candles.

        Both entries are ``None`` when the aggregator holds no state for the pair.
        """
        forming = self._aggregator.forming(self._gold_symbol, _GOLD_M5)
        last_completed = self._aggregator.last_completed(self._gold_symbol, _GOLD_M5)
        return (_to_candle(forming), _to_candle(last_completed))

    async def _run(self) -> None:
        """Drain, aggregate, persist and broadcast until cancelled."""
        interval = max(self._settings.tick_poll_ms / 1000.0, _MIN_SLEEP_SECONDS)
        while True:
            try:
                await self._iterate()
            except Exception:
                logger.exception("Ingestion iteration failed; continuing")
            self._iterations += 1
            if self._iterations % _COUNTER_LOG_INTERVAL == 0:
                logger.info(
                    "Ingestion counters",
                    extra=log_extra(
                        ticks_ingested=self._ticks_ingested,
                        bars_written=self._bars_written,
                        queue_depth=self._queue_depth,
                        dropped_batches=self._dropped_batches,
                    ),
                )
            await asyncio.sleep(interval)

    async def _iterate(self) -> None:
        """Run one drain/persist/broadcast/snapshot cycle."""
        ticks = self._client.drain_ticks()
        self._queue_depth = len(ticks)
        completed: list[CompletedBar] = []
        for tick in ticks:
            completed.extend(self._aggregator.add_tick(tick))

        if ticks:
            await self._persist(ticks, completed)

        for tick in ticks:
            self._broadcaster.publish(
                StreamEventEnvelope(
                    type="tick",
                    payload={
                        "tick": {
                            "symbol": tick.symbol,
                            "bid": tick.bid,
                            "ask": tick.ask,
                            "timestamp": tick.epoch_ms,
                        }
                    },
                )
            )

        await self._maybe_publish_snapshot()

    async def _persist(self, ticks: list[TickData], completed: list[CompletedBar]) -> None:
        """Write the drained ticks and completed bars in batched round-trips."""
        try:
            await self._tick_repo.insert_ticks([TickDoc.from_tick(tick) for tick in ticks])
            groups: dict[tuple[str, Timeframe], list[Bar]] = {}
            for item in completed:
                groups.setdefault((item.symbol, item.timeframe), []).append(item.bar)
            for (symbol, timeframe), bars in groups.items():
                await self._ohlc_repo.upsert_bars(symbol, timeframe, bars)
        except Exception:
            self._dropped_batches += 1
            logger.exception(
                "Persistence batch failed; ticks dropped",
                extra=log_extra(count=len(ticks), dropped_batches=self._dropped_batches),
            )
            return
        self._ticks_ingested += len(ticks)
        self._bars_written += len(completed)
        self._last_tick_epoch_ms = ticks[-1].epoch_ms

    async def _maybe_publish_snapshot(self) -> None:
        """Publish an account snapshot when a provider exists and the cadence elapsed."""
        provider = self._snapshot_provider
        if provider is None:
            return
        now = time.monotonic()
        if (now - self._last_snapshot_at) * 1000.0 < self._settings.account_snapshot_ms:
            return
        self._last_snapshot_at = now
        payload = await provider()
        self._broadcaster.publish(StreamEventEnvelope(type="account_snapshot", payload=payload))


__all__ = ["IngestionPipeline", "IngestionStats", "SnapshotProvider"]
