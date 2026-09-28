"""``agent_logs`` persistence + contract-shaped reads (plan §8.5).

One document per run: run id, triggeredAt, setup bundle, per-agent
``{input-hash, output JSON, model, promptVersion, latencyMs, tokens,
estimatedUsd}``, forecast ref (prediction id), calendar/headline provenance
(``asOf`` ages, degraded flags), final outcome + proposal/violation. Reads
reshape exactly to the contract ``AgentRun`` (``steps[]`` as ``AgentStep``,
outcome enum, ``proposedTrade`` when ``trade``).

NOTE (deferred wiring): the existing ``AgentLogDoc`` model covers only the
per-call fields (runId, agent, input, output, latencyMs, model, timestamp).
The run-document fields below are ADDITIVE and stored as plain keys — no
existing schema was edited (see the wave summary for the exact list).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from app.agents.state import SetupBundle, StepRecord
from app.db.client import MongoDatabase
from app.db.collections import AGENT_LOGS

AGENT_ORDER = ("technical", "forecast", "macro", "trader", "risk")


@dataclass(frozen=True, slots=True)
class RunProvenance:
    """Where the run's non-LLM inputs came from (plan §8.5)."""

    forecast_ref: str | None = None
    forecast_degraded: bool = False
    forecast_error: str | None = None
    calendar_stale: bool = False
    calendar_reason: str | None = None
    news_degraded: bool = False
    news_reason: str | None = None
    #: Strategy method that produced the run (P2-1). Additive-with-default so
    #: pre-method transcripts reshape unchanged; ``asdict`` carries it into the
    #: stored ``provenance`` object, and the detail read passes it through.
    method: str = "multi_agent"


@dataclass(frozen=True, slots=True)
class StoredRun:
    """One persisted pipeline transcript."""

    run_id: str
    triggered_at_ms: int
    setup: SetupBundle
    steps: tuple[StepRecord, ...]
    provenance: RunProvenance
    outcome: Literal["trade", "pass", "veto"]
    reason: str | None = None
    proposal: dict[str, Any] | None = None
    violation: dict[str, Any] | None = None
    totals: dict[str, Any] = field(default_factory=dict)


def step_output_text(step: StepRecord) -> str:
    """Render a stored step as the contract ``AgentStep.output`` string."""
    output = step.output
    rationale = output.get("rationale")
    if isinstance(rationale, str) and rationale.strip():
        return rationale
    if isinstance(output.get("error"), str):
        return f"{step.agent} unavailable: {output['error']}"
    if step.agent == "risk":
        outcome = output.get("outcome", "pass")
        if outcome == "trade":
            return f"Risk pass: sized {output.get('lots')} lots (engine)."
        if outcome == "veto":
            gate = (output.get("violation") or {}).get("gate", "unknown")
            return f"Risk veto at gate {gate}."
        return f"Risk abstain ({output.get('reason') or 'no proposal'})."
    if output.get("forecastDegraded") is True:
        detail = output.get("rationale", "forecast degraded; maximum uncertainty.")
        return str(detail)
    return f"{step.agent} step recorded."


def to_contract_step(step: StepRecord) -> dict[str, Any]:
    """Reshape one stored step to the contract ``AgentStep`` (field-for-field).

    NOTE (C1): the gateway cost audit fields (``costUsdActual``/``costSource``/
    ``generationId``) are deliberately NOT exposed here. The contract
    ``AgentStep`` key set is pinned (exact-keys test + frontend contract);
    per-step gateway cost round-trips through ``to_document`` /
    :func:`_step_from_doc` instead, and the cost audit surface reads the
    ``llm_usage`` collection (``LlmUsageRepository``), not run steps.
    """
    return {
        "agent": step.agent,
        "model": step.model,
        "latencyMs": step.latency_ms,
        "output": step_output_text(step),
        "timestamp": step.timestamp_ms,
    }


def to_contract_run(document: dict[str, Any]) -> dict[str, Any]:
    """Reshape a stored run document to the contract ``AgentRun`` (field-for-field)."""
    setup = document.get("setup", {})
    run: dict[str, Any] = {
        "id": document.get("runId"),
        "triggeredAt": document.get("triggeredAt"),
        "setup": {
            "description": setup.get("description", ""),
            "timeframe": setup.get("timeframe", "M15"),
            "bias": setup.get("bias", "neutral"),
        },
        "steps": [to_contract_step(_step_from_doc(raw)) for raw in document.get("steps", [])],
        "outcome": document.get("outcome"),
    }
    proposal = document.get("proposal")
    if document.get("outcome") == "trade" and isinstance(proposal, dict):
        run["proposedTrade"] = {
            "direction": proposal.get("direction"),
            "entry": proposal.get("entry"),
            "sl": proposal.get("sl"),
            "tp": proposal.get("tp"),
            "lots": proposal.get("lots"),
        }
    return run


def _step_from_doc(raw: Any) -> StepRecord:
    doc = raw if isinstance(raw, dict) else {}
    cost_source = doc.get("costSource", "missing")
    if cost_source != "gateway":
        cost_source = "missing"
    raw_actual = doc.get("costUsdActual", None)
    cost_usd_actual: float | None = None
    if raw_actual is not None and not isinstance(raw_actual, bool):
        try:
            cost_usd_actual = float(raw_actual)
        except (TypeError, ValueError):
            cost_usd_actual = None
    generation_id = doc.get("generationId")
    if not isinstance(generation_id, str) or not generation_id:
        generation_id = None
    return StepRecord(
        agent=str(doc.get("agent", "unknown")),
        input_hash=str(doc.get("inputHash", "")),
        output=dict(doc.get("output", {})) if isinstance(doc.get("output"), dict) else {},
        model=str(doc.get("model", "")),
        prompt_version=str(doc.get("promptVersion", "")),
        latency_ms=float(doc.get("latencyMs", 0.0)),
        prompt_tokens=int(doc.get("promptTokens", 0)),
        completion_tokens=int(doc.get("completionTokens", 0)),
        cost_usd=float(doc.get("costUsd", 0.0)),
        error_code=doc.get("errorCode"),
        timestamp_ms=int(doc.get("timestamp", 0)),
        cost_usd_actual=cost_usd_actual,
        cost_source=cost_source,
        generation_id=generation_id,
    )


class AgentRunsRepository:
    """Writes run transcripts to ``agent_logs``; reads reshape to ``AgentRun``."""

    def __init__(self, db: MongoDatabase) -> None:
        self._collection = db[AGENT_LOGS]

    def to_document(self, run: StoredRun) -> dict[str, Any]:
        """Build the Mongo run document for ``run`` (pure; no IO)."""
        setup = run.setup
        return {
            "runId": run.run_id,
            "triggeredAt": run.triggered_at_ms,
            "setup": {
                "description": setup.description,
                "timeframe": setup.timeframe,
                "bias": setup.bias,
                "direction": setup.direction,
                "triggerPrice": setup.trigger_price,
                "atr": setup.atr,
                "triggerTimeMs": setup.trigger_time_ms,
                "reasonCodes": list(setup.reason_codes),
            },
            "steps": [
                {
                    "agent": step.agent,
                    "inputHash": step.input_hash,
                    "output": step.output,
                    "model": step.model,
                    "promptVersion": step.prompt_version,
                    "latencyMs": step.latency_ms,
                    "promptTokens": step.prompt_tokens,
                    "completionTokens": step.completion_tokens,
                    "costUsd": step.cost_usd,
                    "costUsdActual": step.cost_usd_actual,
                    "costSource": step.cost_source,
                    "generationId": step.generation_id,
                    "errorCode": step.error_code,
                    "timestamp": step.timestamp_ms,
                }
                for step in run.steps
            ],
            "forecastRef": run.provenance.forecast_ref,
            "provenance": asdict(run.provenance),
            "outcome": run.outcome,
            "reason": run.reason,
            "proposal": run.proposal,
            "violation": run.violation,
            "totals": dict(run.totals),
        }

    async def save_run(self, run: StoredRun) -> str:
        """Persist one run transcript and return the inserted id."""
        outcome = await self._collection.insert_one(self.to_document(run))
        return str(outcome.inserted_id)

    async def get_run(self, run_id: str) -> dict[str, Any] | None:
        """Return one run reshaped to the contract ``AgentRun``, or None."""
        document = await self.get_document(run_id)
        if document is None:
            return None
        return to_contract_run(document)

    async def get_document(self, run_id: str) -> dict[str, Any] | None:
        """Return the raw stored run document (no ``_id``), or None.

        Routes serve the detail view from this: contract fields plus the full
        setup bundle, forecast ref, provenance flags, and cost totals.
        """
        document = await self._collection.find_one({"runId": run_id})
        if document is None:
            return None
        return {key: value for key, value in document.items() if key != "_id"}

    async def list_runs(
        self,
        *,
        outcome: str | None = None,
        from_ms: int | None = None,
        to_ms: int | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return newest-first runs reshaped to contract ``AgentRun`` summaries."""
        query: dict[str, Any] = {}
        if outcome is not None:
            query["outcome"] = outcome
        window: dict[str, Any] = {}
        if from_ms is not None:
            window["$gte"] = from_ms
        if to_ms is not None:
            window["$lte"] = to_ms
        if window:
            query["triggeredAt"] = window
        if limit <= 0:
            return []
        cursor = self._collection.find(query).sort("triggeredAt", -1).limit(limit)
        documents = await cursor.to_list(length=limit)
        return [to_contract_run(doc) for doc in documents]


__all__ = [
    "AGENT_ORDER",
    "AgentRunsRepository",
    "RunProvenance",
    "StoredRun",
    "step_output_text",
    "to_contract_run",
    "to_contract_step",
]
