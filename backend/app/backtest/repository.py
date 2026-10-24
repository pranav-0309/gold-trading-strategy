"""Backtest run/result persistence in MongoDB (plan §9).

Storage owner for the ``backtest_runs`` collection; the lifecycle in
:mod:`app.backtest.runner` calls these typed accessors, never raw documents.
Run ``id`` values are hex UUID strings (matching the contract string ``id``)
stored as the Mongo ``_id`` so ids are unique by construction. Newest-first
listing is served by the ``startedAt`` index from
:mod:`app.db.collections`.

States: ``queued → running → complete | failed | cancelled``. Terminal states
carry ``finishedAt``; ``failed`` carries ``error`` (``{code, message}``);
``cancelled`` keeps the partial ``progress`` plus whatever partial curves and
trades were recorded before the abort.
"""

# ruff: noqa: N815 - field names are camelCase to match the frontend contract
from __future__ import annotations

from typing import Any, Literal

from pydantic import field_validator
from pymongo import DESCENDING

from app.db.client import MongoDatabase
from app.db.collections import BACKTEST_RUNS
from app.db.models import ContractModel

BacktestStatus = Literal["queued", "running", "complete", "failed", "cancelled"]

QUEUED: BacktestStatus = "queued"
RUNNING: BacktestStatus = "running"
COMPLETE: BacktestStatus = "complete"
FAILED: BacktestStatus = "failed"
CANCELLED: BacktestStatus = "cancelled"

ACTIVE_STATUSES: tuple[str, str] = (QUEUED, RUNNING)
TERMINAL_STATUSES: frozenset[str] = frozenset({COMPLETE, FAILED, CANCELLED})


class BacktestRunDoc(ContractModel):
    """One persisted backtest run: inputs verbatim + outputs in contract shape.

    ``params`` is the full ``BacktestParams`` as received; ``strategyParams``
    the resolved sidecar; ``costs`` the per-run :class:`CostConfig`;
    ``blockedWindows`` the explicit no-trade list; ``provenance`` the bar
    counts, per-timeframe max bar times, and history date range the run read.
    Outputs (``stats``, ``equityCurve``, ``drawdownCurve``, ``trades``) use
    the frontend contract shapes (camelCase keys) so ``GET`` serves them
    verbatim. ``trades`` entries carry an extra ``riskInputs`` object and
    never ``agentRunId`` (no agents in Phase 3).
    """

    id: str
    params: dict[str, Any]
    strategyParams: dict[str, Any]
    costs: dict[str, Any]
    blockedWindows: list[dict[str, Any]]
    provenance: dict[str, Any]
    status: BacktestStatus
    progress: float
    startedAt: int
    finishedAt: int | None = None
    stats: dict[str, Any] | None = None
    equityCurve: list[dict[str, Any]] | None = None
    drawdownCurve: list[dict[str, Any]] | None = None
    trades: list[dict[str, Any]] | None = None
    #: ``{code, message}`` for a failed run. A legacy free-form string (written
    #: by ad-hoc scripts that cancelled runs) is coerced to that shape on load —
    #: one malformed row used to 500 the whole history list.
    error: dict[str, str] | None = None

    @field_validator("error", mode="before")
    @classmethod
    def _coerce_legacy_error_string(cls, value: Any) -> Any:
        """Accept a legacy free-form ``error`` string as ``{code, message}``.

        ``"cancelled: <reason>"`` becomes ``{"code": "CANCELLED", "message":
        "<reason>"}``; any other string becomes ``{"code": "ERROR", ...}``.
        """
        if not isinstance(value, str):
            return value
        code, separator, message = value.partition(": ")
        if not separator:
            return {"code": "ERROR", "message": value}
        return {
            "code": code.strip().upper() or "ERROR",
            "message": message.strip() or value,
        }


class BacktestRunRepository:
    """Typed async accessors for the ``backtest_runs`` collection."""

    def __init__(self, db: MongoDatabase) -> None:
        self._collection = db[BACKTEST_RUNS]

    async def insert_queued(self, doc: BacktestRunDoc) -> None:
        """Insert a ``queued`` run; ``_id`` is the run id (unique by index)."""
        payload = doc.model_dump(by_alias=True)
        payload["_id"] = doc.id
        await self._collection.insert_one(payload)

    async def get(self, run_id: str) -> BacktestRunDoc | None:
        """Return one run by id, or None when unknown."""
        document = await self._collection.find_one({"_id": run_id})
        if document is None:
            return None
        return BacktestRunDoc.model_validate(document)

    async def list_recent(self, limit: int = 50) -> list[BacktestRunDoc]:
        """Return up to ``limit`` runs, newest first (``startedAt`` desc)."""
        if limit <= 0:
            return []
        cursor = self._collection.find({}).sort("startedAt", DESCENDING).limit(limit)
        documents = await cursor.to_list(length=limit)
        return [BacktestRunDoc.model_validate(doc) for doc in documents]

    async def has_active(self) -> bool:
        """True when a ``queued`` or ``running`` run exists (concurrency cap)."""
        count = await self._collection.count_documents({"status": {"$in": list(ACTIVE_STATUSES)}})
        return count > 0

    async def mark_running(self, run_id: str) -> bool:
        """CAS a ``queued`` run to ``running``; False when already settled.

        Guards the queued→cancelled race: a run cancelled before its worker
        started is never resurrected.
        """
        result = await self._collection.update_one(
            {"_id": run_id, "status": QUEUED},
            {"$set": {"status": RUNNING}},
        )
        return result.modified_count == 1

    async def set_provenance(self, run_id: str, provenance: dict[str, Any]) -> None:
        """Record what history the run read (bar counts, max times, range)."""
        await self._collection.update_one(
            {"_id": run_id}, {"$set": {"provenance": provenance}}
        )

    async def update_progress(self, run_id: str, progress: float) -> None:
        """Persist ``progress`` (0..1, clamped) for a running run."""
        clamped = min(1.0, max(0.0, progress))
        await self._collection.update_one(
            {"_id": run_id}, {"$set": {"progress": clamped}}
        )

    async def set_complete(
        self,
        run_id: str,
        *,
        finished_at_ms: int,
        stats: dict[str, Any],
        equity_curve: list[dict[str, Any]],
        drawdown_curve: list[dict[str, Any]],
        trades: list[dict[str, Any]],
    ) -> None:
        """Persist a finished run: full outputs, progress pinned to 1."""
        await self._collection.update_one(
            {"_id": run_id},
            {
                "$set": {
                    "status": COMPLETE,
                    "progress": 1.0,
                    "finishedAt": finished_at_ms,
                    "stats": stats,
                    "equityCurve": equity_curve,
                    "drawdownCurve": drawdown_curve,
                    "trades": trades,
                }
            },
        )

    async def set_failed(
        self, run_id: str, *, finished_at_ms: int, code: str, message: str
    ) -> None:
        """Persist a failed run: error code + message, outputs left absent."""
        await self._collection.update_one(
            {"_id": run_id},
            {
                "$set": {
                    "status": FAILED,
                    "finishedAt": finished_at_ms,
                    "error": {"code": code, "message": message},
                }
            },
        )

    async def set_cancelled(
        self,
        run_id: str,
        *,
        finished_at_ms: int,
        progress: float,
        equity_curve: list[dict[str, Any]],
        drawdown_curve: list[dict[str, Any]],
        trades: list[dict[str, Any]],
    ) -> None:
        """Persist a cancelled run, keeping partial progress and partial outputs."""
        await self._collection.update_one(
            {"_id": run_id},
            {
                "$set": {
                    "status": CANCELLED,
                    "finishedAt": finished_at_ms,
                    "progress": min(1.0, max(0.0, progress)),
                    "equityCurve": equity_curve,
                    "drawdownCurve": drawdown_curve,
                    "trades": trades,
                }
            },
        )


__all__ = [
    "ACTIVE_STATUSES",
    "CANCELLED",
    "COMPLETE",
    "FAILED",
    "QUEUED",
    "RUNNING",
    "TERMINAL_STATUSES",
    "BacktestRunDoc",
    "BacktestRunRepository",
    "BacktestStatus",
]
