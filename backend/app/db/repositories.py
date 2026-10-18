"""Typed async accessors for every MongoDB collection the application uses.

Repositories are the only layer that speaks BSON: callers hand in and receive
pydantic models or broker domain types, never raw documents. Each repository
takes the database handle it needs and holds no global state, so the lifespan
owns the client and repositories are cheap to construct wherever they are needed.

Conventions enforced here:

* Bars are keyed by ``(symbol, timeframe, time)`` and written with one
  ``bulk_write`` of upserts, so re-seeding and warm-up are idempotent.
* Range and "latest" reads always return bars **oldest first**, matching the
  chart contract; ``get_latest`` sorts newest-first in Mongo and reverses.
* Singleton documents (``config``, ``runtime_state``) are addressed by their
  fixed ``_id`` and upserted, so they can never multiply.
* Stored documents are validated back into their models on read; ``_id`` and any
  other server-side field is ignored by the models' ``extra="ignore"`` config.
"""

import logging
from collections.abc import Sequence
from typing import Any

from pydantic import ValidationError
from pymongo import ASCENDING, DESCENDING, UpdateOne

from app.broker.base import Bar
from app.db.client import MongoDatabase
from app.db.collections import (
    CONFIG,
    CONFIG_ID,
    CONFIG_VERSIONS,
    LLM_USAGE,
    PRIMARY_WEIGHTS,
    PRIMARY_WEIGHTS_ID,
    RUNTIME_STATE,
    RUNTIME_STATE_ID,
    SETUP_DECISIONS,
    TICKS_OHLC,
    TICKS_RAW,
)
from app.db.models import (
    ConfigVersionDoc,
    DecisionDoc,
    LlmUsageDoc,
    OhlcBarDoc,
    PrimaryWeightsDoc,
    RiskConfig,
    RuntimeStateDoc,
    TickDoc,
)
from app.logging_setup import log_extra
from app.timeframes import Timeframe

logger = logging.getLogger(__name__)

#: Maximum number of summary buckets returned by ``LlmUsageRepository.summary``.
MAX_SUMMARY_GROUPS = 500


def _bar_from_doc(doc: dict[str, Any]) -> Bar:
    """Validate a stored bar document and convert it to the broker ``Bar`` type."""
    model = OhlcBarDoc.model_validate(doc)
    return Bar(
        time=model.time,
        open=model.open,
        high=model.high,
        low=model.low,
        close=model.close,
        volume=model.volume,
    )


class OhlcRepository:
    """Reads and writes aggregated bars in ``ticks_ohlc``."""

    def __init__(self, db: MongoDatabase) -> None:
        self._collection = db[TICKS_OHLC]

    async def upsert_bars(self, symbol: str, timeframe: Timeframe, bars: Sequence[Bar]) -> int:
        """Upsert ``bars`` on the ``(symbol, timeframe, time)`` key.

        Idempotent: re-running identical input leaves the collection unchanged.
        Returns the number of documents inserted or modified by this call.
        """
        if not bars:
            return 0
        requests = [
            UpdateOne(
                {"symbol": symbol, "timeframe": timeframe, "time": bar.time},
                {
                    "$set": {
                        "open": bar.open,
                        "high": bar.high,
                        "low": bar.low,
                        "close": bar.close,
                        "volume": bar.volume,
                    }
                },
                upsert=True,
            )
            for bar in bars
        ]
        result = await self._collection.bulk_write(requests, ordered=False)
        written = result.upserted_count + result.modified_count
        logger.debug(
            "Upserted OHLC bars",
            extra=log_extra(symbol=symbol, timeframe=timeframe, count=written),
        )
        return written

    async def get_range(
        self,
        symbol: str,
        timeframe: Timeframe,
        start_epoch: int,
        end_epoch: int,
        limit: int = 5000,
    ) -> list[Bar]:
        """Return bars whose open time is within ``[start_epoch, end_epoch]``.

        Oldest first. ``limit`` caps the number of bars returned; a non-positive
        limit yields an empty list rather than Mongo's "no limit" semantics.
        """
        if limit <= 0:
            return []
        cursor = (
            self._collection.find(
                {
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "time": {"$gte": start_epoch, "$lte": end_epoch},
                }
            )
            .sort("time", ASCENDING)
            .limit(limit)
        )
        documents = await cursor.to_list(length=limit)
        return [_bar_from_doc(doc) for doc in documents]

    async def get_times(
        self,
        symbol: str,
        timeframe: Timeframe,
        start_epoch: int,
        end_epoch: int,
        limit: int = 500000,
    ) -> list[int]:
        """Return stored bar open-times within ``[start_epoch, end_epoch]``.

        Projection-only (``time`` field) and oldest first. ``limit`` caps the
        number of times returned; a non-positive limit yields an empty list.
        """
        if limit <= 0:
            return []
        cursor = (
            self._collection.find(
                {
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "time": {"$gte": start_epoch, "$lte": end_epoch},
                },
                {"time": 1, "_id": 0},
            )
            .sort("time", ASCENDING)
            .limit(limit)
        )
        documents = await cursor.to_list(length=limit)
        return [int(doc["time"]) for doc in documents]

    async def get_latest(self, symbol: str, timeframe: Timeframe, count: int) -> list[Bar]:
        """Return the newest ``count`` bars, oldest first.

        Mongo sorts newest-first so the index is walked backwards; the result is
        reversed before returning so callers always see chronological order.
        """
        if count <= 0:
            return []
        cursor = (
            self._collection.find({"symbol": symbol, "timeframe": timeframe})
            .sort("time", DESCENDING)
            .limit(count)
        )
        documents = await cursor.to_list(length=count)
        return [_bar_from_doc(doc) for doc in reversed(documents)]

    async def get_latest_before(
        self, symbol: str, timeframe: Timeframe, before: int, count: int
    ) -> list[Bar]:
        """Return the newest ``count`` bars with open time strictly before ``before``.

        Oldest first. Mirrors :meth:`get_latest` (newest-first Mongo sort, then
        reversed), adding a ``time < before`` clause so the existing
        ``(symbol, timeframe, time)`` index serves the read with no migration.
        """
        if count <= 0:
            return []
        cursor = (
            self._collection.find(
                {"symbol": symbol, "timeframe": timeframe, "time": {"$lt": before}}
            )
            .sort("time", DESCENDING)
            .limit(count)
        )
        documents = await cursor.to_list(length=count)
        return [_bar_from_doc(doc) for doc in reversed(documents)]

    async def count(self, symbol: str, timeframe: Timeframe) -> int:
        """Return the number of stored bars for one symbol/timeframe pair."""
        return await self._collection.count_documents({"symbol": symbol, "timeframe": timeframe})

    async def get_oldest(self, symbol: str, timeframe: Timeframe) -> Bar | None:
        """Return the oldest stored bar, or None when no bars exist."""
        cursor = (
            self._collection.find({"symbol": symbol, "timeframe": timeframe})
            .sort("time", ASCENDING)
            .limit(1)
        )
        documents = await cursor.to_list(length=1)
        if not documents:
            return None
        return _bar_from_doc(documents[0])


class TickRepository:
    """Writes raw ticks to ``ticks_raw`` (the TTL-capped replay buffer)."""

    def __init__(self, db: MongoDatabase) -> None:
        self._collection = db[TICKS_RAW]

    async def insert_ticks(self, ticks: Sequence[TickDoc]) -> int:
        """Insert ``ticks`` in one batch and return the number inserted."""
        if not ticks:
            return 0
        documents = [tick.model_dump(by_alias=True) for tick in ticks]
        result = await self._collection.insert_many(documents)
        inserted = len(result.inserted_ids)
        logger.debug("Inserted raw ticks", extra=log_extra(count=inserted))
        return inserted

    async def count(self, symbol: str) -> int:
        """Return the number of stored ticks for ``symbol``."""
        return await self._collection.count_documents({"symbol": symbol})


class ConfigRepository:
    """The ``config`` singleton holding the current :class:`RiskConfig`."""

    def __init__(self, db: MongoDatabase) -> None:
        self._collection = db[CONFIG]

    async def get_current(self) -> RiskConfig | None:
        """Return the stored risk config, or None when it has never been saved."""
        document = await self._collection.find_one({"_id": CONFIG_ID})
        if document is None:
            return None
        return RiskConfig.model_validate(document)

    async def save_current(self, cfg: RiskConfig) -> None:
        """Upsert ``cfg`` as the singleton config document."""
        await self._collection.update_one(
            {"_id": CONFIG_ID},
            {"$set": cfg.model_dump(by_alias=True)},
            upsert=True,
        )
        logger.info("Risk config saved")


class ConfigVersionRepository:
    """Appends to and reads the ``config_versions`` audit trail."""

    def __init__(self, db: MongoDatabase) -> None:
        self._collection = db[CONFIG_VERSIONS]

    async def append(self, version: ConfigVersionDoc) -> None:
        """Append one audited config change."""
        await self._collection.insert_one(version.model_dump(by_alias=True))
        logger.info("Config version appended")

    async def list_recent(self, limit: int = 50) -> list[ConfigVersionDoc]:
        """Return up to ``limit`` versions, newest first."""
        if limit <= 0:
            return []
        cursor = self._collection.find({}).sort("changedAt", DESCENDING).limit(limit)
        documents = await cursor.to_list(length=limit)
        return [ConfigVersionDoc.model_validate(doc) for doc in documents]


class DecisionRepository:
    """One row per M15 scan in ``setup_decisions``, with the close outcome."""

    def __init__(self, db: MongoDatabase) -> None:
        self._collection = db[SETUP_DECISIONS]

    #: Fields written only on insert, so a later duplicate scan cannot wipe a
    #: linked fill/outcome. ``traded``/``tradeId`` are promoted to ``$set`` when
    #: the incoming row is itself a fill.
    _OUTCOME_FIELDS = (
        "traded",
        "tradeId",
        "outcome",
        "rMultiple",
        "mfe",
        "mae",
        "timeStopBars",
        "timeStopR",
        "jevHoldProbability",
        "closeReason",
    )

    async def upsert(self, doc: DecisionDoc) -> bool:
        """Insert or update the row for ``doc.setupId`` without losing outcomes."""
        payload = doc.model_dump(by_alias=True)
        outcome = {key: payload[key] for key in self._OUTCOME_FIELDS}
        decision = {key: value for key, value in payload.items() if key not in outcome}
        set_on_insert = dict(outcome)
        if doc.traded:
            decision["traded"] = True
            if doc.tradeId is not None:
                decision["tradeId"] = doc.tradeId
            set_on_insert.pop("traded", None)
            set_on_insert.pop("tradeId", None)
        result = await self._collection.update_one(
            {"setupId": doc.setupId},
            {"$set": decision, "$setOnInsert": set_on_insert},
            upsert=True,
        )
        return result.upserted_id is not None or result.matched_count == 1

    async def link_outcome(
        self,
        setup_id: str,
        *,
        trade_id: str,
        outcome: str,
        r_multiple: float,
        mfe: float,
        mae: float,
        close_reason: str | None = None,
        time_stop_bars: int | None = None,
        time_stop_r: float | None = None,
        jev_hold_probability: float | None = None,
    ) -> bool:
        """Attach the closed trade's outcome; False when no row matched."""
        update: dict[str, Any] = {
            "traded": True,
            "tradeId": trade_id,
            "outcome": outcome,
            "rMultiple": r_multiple,
            "mfe": mfe,
            "mae": mae,
        }
        if close_reason is not None:
            update["closeReason"] = close_reason
        if time_stop_bars is not None:
            update["timeStopBars"] = time_stop_bars
        if time_stop_r is not None:
            update["timeStopR"] = time_stop_r
        if jev_hold_probability is not None:
            update["jevHoldProbability"] = jev_hold_probability
        result = await self._collection.update_one(
            {"setupId": setup_id}, {"$set": update}
        )
        return result.matched_count == 1

    async def list_recent(self, limit: int = 100) -> list[dict[str, Any]]:
        """Return up to ``limit`` newest decisions, newest first."""
        if limit <= 0:
            return []
        cursor = (
            self._collection.find({})
            .sort("triggeredAt", DESCENDING)
            .limit(limit)
        )
        documents = await cursor.to_list(length=limit)
        records: list[dict[str, Any]] = []
        skipped = 0
        for doc in documents:
            try:
                records.append(DecisionDoc.model_validate(doc).model_dump(by_alias=True))
            except ValidationError:
                skipped += 1
        if skipped:
            logger.warning("Skipped invalid decision rows", extra=log_extra(skipped=skipped))
        return records


class RuntimeStateRepository:
    """The ``runtime_state`` singleton holding operational state."""

    def __init__(self, db: MongoDatabase) -> None:
        self._collection = db[RUNTIME_STATE]

    async def get(self) -> RuntimeStateDoc:
        """Return the stored state, or model defaults when the document is absent."""
        document = await self._collection.find_one({"_id": RUNTIME_STATE_ID})
        if document is None:
            return RuntimeStateDoc()
        return RuntimeStateDoc.model_validate(document)

    async def save(self, state: RuntimeStateDoc) -> None:
        """Upsert ``state`` as the singleton runtime-state document."""
        await self._collection.update_one(
            {"_id": RUNTIME_STATE_ID},
            {"$set": state.model_dump(by_alias=True)},
            upsert=True,
        )


class PrimaryWeightsRepository:
    """The ``primary_weights`` singleton holding the Phase-7 bandit state."""

    def __init__(self, db: MongoDatabase) -> None:
        self._collection = db[PRIMARY_WEIGHTS]

    async def get(self) -> PrimaryWeightsDoc:
        """Return the stored state, or model defaults when the document is absent."""
        document = await self._collection.find_one({"_id": PRIMARY_WEIGHTS_ID})
        if document is None:
            return PrimaryWeightsDoc()
        return PrimaryWeightsDoc.model_validate(document)

    async def save(self, doc: PrimaryWeightsDoc) -> None:
        """Upsert ``doc`` as the singleton primary-weights document."""
        await self._collection.update_one(
            {"_id": PRIMARY_WEIGHTS_ID},
            {"$set": doc.model_dump(by_alias=True)},
            upsert=True,
        )


class LlmUsageRepository:
    """Appends to and reads the ``llm_usage`` AI cost audit log."""

    def __init__(self, db: MongoDatabase) -> None:
        self._collection = db[LLM_USAGE]

    async def insert_many(self, docs: list[LlmUsageDoc]) -> int:
        """Insert ``docs`` in one batch and return the number inserted."""
        if not docs:
            return 0
        documents = [doc.model_dump(by_alias=True) for doc in docs]
        result = await self._collection.insert_many(documents)
        inserted = len(result.inserted_ids)
        logger.debug("Inserted LLM usage records", extra=log_extra(count=inserted))
        return inserted

    def _time_filter(
        self, from_ms: int | None, to_ms: int | None
    ) -> dict[str, Any]:
        """Build the ``timestamp`` range clause shared by reads."""
        timestamp: dict[str, Any] = {}
        if from_ms is not None:
            timestamp["$gte"] = from_ms
        if to_ms is not None:
            timestamp["$lte"] = to_ms
        return {"timestamp": timestamp} if timestamp else {}

    async def list_usages(  # noqa: N803 - runId matches the document field name
        self,
        runId: str | None = None,  # noqa: N803 - runId matches the document field name
        agent: str | None = None,
        model: str | None = None,
        from_ms: int | None = None,
        to_ms: int | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Return audit records matching the filters.

        Run-scoped reads return oldest first (chronological); global,
        agent-scoped, and model-scoped reads return newest first. A
        secondary ``_id`` sort in the same direction keeps pagination
        stable when several docs share a timestamp. Corrupt documents
        are skipped (counted in a warning) instead of failing the list.
        """
        if limit <= 0:
            return []
        query: dict[str, Any] = {}
        if runId is not None:
            query["runId"] = runId
        if agent is not None:
            query["agent"] = agent
        if model is not None:
            query["model"] = model
        query.update(self._time_filter(from_ms, to_ms))
        direction = ASCENDING if runId is not None else DESCENDING
        cursor = (
            self._collection.find(query)
            .sort([("timestamp", direction), ("_id", direction)])
            .limit(limit)
        )
        documents = await cursor.to_list(length=limit)
        records: list[dict[str, Any]] = []
        skipped = 0
        for doc in documents:
            try:
                records.append(LlmUsageDoc.model_validate(doc).model_dump(by_alias=True))
            except ValidationError:
                skipped += 1
        if skipped:
            logger.warning(
                "Skipped invalid LLM usage records", extra=log_extra(skipped=skipped)
            )
        return records

    async def summary(
        self,
        from_ms: int | None = None,
        to_ms: int | None = None,
        group_by: str = "day",
    ) -> dict[str, Any]:
        """Aggregate token/cost totals plus one bucket per group key.

        ``costUsd`` sums ignore ``None`` (treated as 0). ``group_by`` selects
        the bucket key: ``"day"`` (``YYYY-MM-DD`` in UTC), ``"agent"``, or
        ``"model"``; any other value returns a single ``"all"`` bucket.
        """
        match: dict[str, Any] = self._time_filter(from_ms, to_ms)
        if group_by == "day":
            group_id: Any = {
                "$dateToString": {"format": "%Y-%m-%d", "date": {"$toDate": "$timestamp"}}
            }
        elif group_by == "agent":
            group_id = "$agent"
        elif group_by == "model":
            group_id = "$model"
        else:
            group_id = "all"

        # Bound the response: at most MAX_SUMMARY_GROUPS buckets are
        # returned (sliced in Python after the sorted aggregation).
        pipeline = [
            {"$match": match},
            {
                "$group": {
                    "_id": group_id,
                    "calls": {"$sum": 1},
                    "promptTokens": {"$sum": "$promptTokens"},
                    "completionTokens": {"$sum": "$completionTokens"},
                    "totalTokens": {"$sum": "$totalTokens"},
                    "costUsd": {"$sum": {"$ifNull": ["$costUsd", 0]}},
                }
            },
            {"$sort": {"_id": 1}},
        ]
        buckets: list[dict[str, Any]] = []
        cursor = await self._collection.aggregate(pipeline)
        async for doc in cursor:
            buckets.append(
                {
                    "key": doc["_id"],
                    "calls": int(doc.get("calls", 0)),
                    "promptTokens": int(doc.get("promptTokens", 0)),
                    "completionTokens": int(doc.get("completionTokens", 0)),
                    "totalTokens": int(doc.get("totalTokens", 0)),
                    "costUsd": float(doc.get("costUsd", 0) or 0),
                }
            )
        totals = {
            "calls": sum(b["calls"] for b in buckets),
            "promptTokens": sum(b["promptTokens"] for b in buckets),
            "completionTokens": sum(b["completionTokens"] for b in buckets),
            "totalTokens": sum(b["totalTokens"] for b in buckets),
            "costUsd": sum(b["costUsd"] for b in buckets),
        }
        return {
            **totals,
            "count": totals["calls"],
            "groups": buckets[:MAX_SUMMARY_GROUPS],
            "group_by": group_by,
        }


__all__ = [
    "MAX_SUMMARY_GROUPS",
    "ConfigRepository",
    "ConfigVersionRepository",
    "DecisionRepository",
    "LlmUsageRepository",
    "OhlcRepository",
    "PrimaryWeightsRepository",
    "RuntimeStateRepository",
    "TickRepository",
]
