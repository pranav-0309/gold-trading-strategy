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

Ticks and completed bars are persisted independently. A completed bar is the
irreplaceable artifact — its bucket's ticks may age out of the raw-tick TTL and
the broker does not replay them — so a bar-write failure is retried once and,
only if that retry also fails, counted on ``dropped_bars`` and logged with the
affected bar open times. A failure writing either group never discards the other.

The aggregator never synthesises a bar for a bucket with no accepted ticks, so a
bucket that carried real ticks can still be absent from storage if *every* tick
of that bucket was lost before aggregation:

* the bounded tick queue in ``Mt5Worker`` drops ticks under backpressure (a
  ``Tick queue full`` warning per drop; no counter is exposed at this layer), and
* ticks strictly older than the running M1 bucket are discarded by
  :class:`BarAggregator` (``discarded_ticks``, surfaced in :class:`IngestionStats`).

Neither path fabricates a bar; both are observable so a gap stays detectable.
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
_BAR_WRITE_ATTEMPTS = 2
"""Total ``upsert_bars`` attempts for a completed-bar group: the write plus one retry."""


@dataclass(frozen=True, slots=True)
class IngestionStats:
    """A point-in-time snapshot of the ingestion loop's counters."""

    ticks_ingested: int
    bars_written: int
    last_tick_epoch_ms: int | None
    queue_depth: int
    dropped_batches: int
    dropped_bars: int
    discarded_ticks: int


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
        self._dropped_bars = 0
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
                dropped_bars=self._dropped_bars,
                discarded_ticks=self._aggregator.discarded_ticks,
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
            dropped_bars=self._dropped_bars,
            discarded_ticks=self._aggregator.discarded_ticks,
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
                        dropped_bars=self._dropped_bars,
                        discarded_ticks=self._aggregator.discarded_ticks,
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
        """Write the drained ticks and the completed bars in independent batches.

        The two groups fail independently: a tick-write failure never discards
        the bars and vice versa. A bar group that fails is retried up to
        ``_BAR_WRITE_ATTEMPTS`` times (the write plus one immediate retry); only
        an exhausted retry raises a distinct ``dropped_bars`` signal carrying the
        affected bar open times, so a gap in ``ticks_ohlc`` is detectable.
        """
        groups: dict[tuple[str, Timeframe], list[Bar]] = {}
        for item in completed:
            groups.setdefault((item.symbol, item.timeframe), []).append(item.bar)

        ticks_stored = await self._store_ticks(ticks)
        if ticks_stored:
            self._ticks_ingested += len(ticks)
            self._last_tick_epoch_ms = ticks[-1].epoch_ms

        self._bars_written += await self._store_bars(groups)

    async def _store_ticks(self, ticks: list[TickData]) -> bool:
        """Persist the drained ticks; return True on success, counting a drop otherwise."""
        try:
            await self._tick_repo.insert_ticks([TickDoc.from_tick(tick) for tick in ticks])
        except Exception:
            self._dropped_batches += 1
            logger.exception(
                "Tick batch failed; ticks dropped",
                extra=log_extra(count=len(ticks), dropped_batches=self._dropped_batches),
            )
            return False
        return True

    async def _store_bars(self, groups: dict[tuple[str, Timeframe], list[Bar]]) -> int:
        """Persist every completed-bar group, retrying once; count and log any loss.

        Returns the number of bars successfully written so the caller credits
        exactly those to ``bars_written``. A group that fails both attempts is
        left unwritten, added to ``dropped_bars``, and logged with its affected
        open times.
        """
        written = 0
        for (symbol, timeframe), bars in groups.items():
            for attempt in range(1, _BAR_WRITE_ATTEMPTS + 1):
                try:
                    await self._ohlc_repo.upsert_bars(symbol, timeframe, bars)
                except Exception:
                    if attempt < _BAR_WRITE_ATTEMPTS:
                        logger.warning(
                            "Completed-bar write failed; retrying",
                            extra=log_extra(
                                symbol=symbol,
                                timeframe=timeframe,
                                count=len(bars),
                                attempt=attempt,
                            ),
                        )
                        continue
                    self._dropped_bars += len(bars)
                    logger.error(
                        "Completed-bar write failed after retries; bars dropped",
                        extra=log_extra(
                            symbol=symbol,
                            timeframe=timeframe,
                            count=len(bars),
                            dropped_bars=self._dropped_bars,
                            bar_times=[bar.time for bar in bars],
                        ),
                    )
                else:
                    written += len(bars)
                    break
        return written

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
