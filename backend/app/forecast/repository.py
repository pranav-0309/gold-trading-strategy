"""``predictions`` persistence (plan §5.4).

One document per inference — success or named failure — so silent forecast gaps
are impossible to miss in review. ``setup_id``/``run_id`` link pipeline-run
forecasts; both stay ``None`` for ad-hoc/script forecasts.

Works against the existing ``predictions`` collection without schema edits: the
current :class:`~app.db.models.PredictionDoc` keeps only ``timestamp``,
``symbol``, ``forecast``, ``quantiles`` (+ ``agentRefs``/``finalSignal``), so
this writer stores those compatible keys plus additive provenance keys the
Phase 4 model extension will formalise (see deferred-wiring notes):
``timeframe``, ``contextBars``, ``horizonBars``, ``quantileLevels``,
``maxBarTime``, ``lastCloses``, ``checkpointId``, ``latencyMs``, ``success``,
``errorCode``, ``setupId``, ``runId``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from app.db.client import MongoDatabase
from app.db.collections import PREDICTIONS
from app.forecast.interface import ForecastResult


def band_width_from_document(doc: Mapping[str, Any]) -> float | None:
    """Terminal q_lo↔q_hi spread from a stored ``predictions`` doc (pure).

    Mirrors :func:`app.agents.forecast_node.terminal_band_width` but reads the
    persisted shape (``quantiles`` as ``{str(level): [xau_path, dxy_path]}``),
    so the P1-2 history can be derived from repository reads without rebuilding
    a full :class:`ForecastResult`. Returns ``None`` when the doc has fewer than
    two quantile levels, unusable paths, or a non-finite spread.
    """
    quantiles = doc.get("quantiles")
    if not isinstance(quantiles, Mapping) or len(quantiles) < 2:
        return None
    try:
        levels = sorted(float(level) for level in quantiles)
    except (TypeError, ValueError):
        return None
    try:
        lo_path = quantiles[str(levels[0])]
        hi_path = quantiles[str(levels[-1])]
        width = abs(float(hi_path[0][-1]) - float(lo_path[0][-1]))
    except (TypeError, ValueError, IndexError, KeyError):
        return None
    return width if math.isfinite(width) else None


class ForecastRepository:
    """Writes forecast outcomes to ``predictions`` (every inference, never silent)."""

    def __init__(self, db: MongoDatabase) -> None:
        self._collection = db[PREDICTIONS]

    def to_document(
        self,
        result: ForecastResult,
        *,
        setup_id: str | None = None,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        """Build the Mongo document for ``result`` (pure; no IO)."""
        point = [list(result.point[0]), list(result.point[1])] if result.point is not None else None
        quantiles = None
        if result.quantiles:
            quantiles = {
                str(level): [list(bands[0]), list(bands[1])]
                for level, bands in result.quantiles.items()
            }
        return {
            "timestamp": result.max_bar_time,
            "symbol": result.symbol_gold,
            "forecast": point,
            "quantiles": quantiles,
            "timeframe": result.timeframe,
            "symbolDxy": result.symbol_dxy,
            "contextBars": result.context_bars,
            "horizonBars": result.horizon_bars,
            "quantileLevels": list(result.quantile_levels),
            "maxBarTime": result.max_bar_time,
            "lastCloses": list(result.last_closes),
            "checkpointId": result.model_id,
            "latencyMs": result.latency_ms,
            "success": result.success,
            "errorCode": result.error_code,
            "setupId": setup_id,
            "runId": run_id,
        }

    async def save_result(
        self,
        result: ForecastResult,
        *,
        setup_id: str | None = None,
        run_id: str | None = None,
    ) -> str:
        """Persist ``result`` (success or named failure) and return the inserted id."""
        document = self.to_document(result, setup_id=setup_id, run_id=run_id)
        outcome = await self._collection.insert_one(document)
        return str(outcome.inserted_id)

    async def get_latest(self, limit: int = 1) -> list[dict[str, Any]]:
        """Return up to ``limit`` prediction documents, newest first by timestamp.

        NOTE: ``timestamp`` is bar-time **seconds** (``max_bar_time``), unlike
        ``agent_logs.triggeredAt`` (Unix **ms**); ties on the same bar order
        arbitrarily. Phase 6 consumers must convert units before joining.
        """
        if limit <= 0:
            return []
        cursor = self._collection.find({}).sort("timestamp", -1).limit(limit)
        return list(await cursor.to_list(length=limit))

    async def list_recent_success(self, limit: int = 200) -> list[dict[str, Any]]:
        """Return up to ``limit`` successful prediction docs, newest first.

        Read-only helper for the P1-2 computed-uncertainty path: the caller
        derives each doc's terminal band width via :func:`band_width_from_document`.
        ``limit <= 0`` returns ``[]`` (never a full-collection scan).
        """
        if limit <= 0:
            return []
        cursor = self._collection.find({"success": True}).sort("timestamp", -1).limit(limit)
        return list(await cursor.to_list(length=limit))

    async def recent_band_width_history(self, limit: int = 200) -> tuple[float, ...]:
        """Terminal band widths of the last ``limit`` successful forecasts (oldest→newest).

        Docs with no measurable band are skipped. The result is newest-last so
        the percentile reads naturally ("of your last N forecasts"); callers
        that need a specific order can sort. Never raises on a malformed doc.
        """
        docs = await self.list_recent_success(limit)
        widths = [w for doc in docs if (w := band_width_from_document(doc)) is not None]
        widths.reverse()
        return tuple(widths)


__all__ = ["ForecastRepository", "band_width_from_document"]
