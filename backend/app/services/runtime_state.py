"""The single owner of mutable operational state.

Everything that changes while the system runs and must survive a restart lives
here: the running/paused flag, the peak equity used for the drawdown gate, and
the UTC-day equity baseline used for the daily loss cap. The state is persisted
to the ``runtime_state`` singleton through :class:`RuntimeStateRepository`, so a
restart resumes with the same peak and baseline rather than resetting the gates.

Only this service mutates that document; callers read it through the properties
and :meth:`RuntimeStateService.snapshot`.
"""

import logging

from app.db.models import RuntimeStateDoc, SystemState
from app.db.repositories import RuntimeStateRepository
from app.logging_setup import log_extra
from app.timeutil import now_utc, utc_day_key, utc_to_epoch_ms

logger = logging.getLogger(__name__)


class RuntimeStateService:
    """In-memory operational state mirrored to the ``runtime_state`` singleton."""

    def __init__(self, repo: RuntimeStateRepository) -> None:
        self._repo = repo
        self._state = RuntimeStateDoc()

    async def load(self) -> None:
        """Read the persisted state into memory.

        The repository returns model defaults when the document is absent, so a
        first boot starts running with no peak and no day baseline.
        """
        self._state = await self._repo.get()
        logger.info(
            "Runtime state loaded",
            extra=log_extra(
                system_state=self._state.systemState,
                peak_equity=self._state.peakEquity,
                day_key=self._state.dayKey,
            ),
        )

    @property
    def system_state(self) -> SystemState:
        """Current system state: ``running`` or ``paused``."""
        return self._state.systemState

    @property
    def peak_equity(self) -> float:
        """Running maximum equity observed since the state was last reset."""
        return self._state.peakEquity

    @property
    def day_baseline(self) -> float | None:
        """Equity at the start of the current UTC day, or None before the first sample."""
        return self._state.dayBaseline

    async def observe_equity(self, equity: float) -> None:
        """Fold a fresh equity sample into the peak and the daily baseline.

        ``peakEquity`` is a running maximum. When the UTC day key differs from the
        stored one (including the first ever sample, where it is None) the day
        baseline is reset to ``equity`` and the new key stored. The result is
        persisted so both gates survive a restart.
        """
        self._state.peakEquity = max(self._state.peakEquity, equity)
        today = utc_day_key(now_utc())
        if self._state.dayKey != today:
            self._state.dayBaseline = equity
            self._state.dayKey = today
        await self._repo.save(self._state)

    async def pause(self, reason: str) -> None:
        """Pause trading, recording when and why."""
        self._state.systemState = "paused"
        self._state.pausedAt = utc_to_epoch_ms(now_utc())
        self._state.pausedReason = reason
        await self._repo.save(self._state)
        logger.warning("Trading paused", extra=log_extra(reason=reason))

    async def resume(self) -> None:
        """Resume trading and clear the pause metadata."""
        self._state.systemState = "running"
        self._state.pausedAt = None
        self._state.pausedReason = None
        await self._repo.save(self._state)
        logger.info("Trading resumed")

    async def snapshot(self) -> RuntimeStateDoc:
        """Return a copy of the current state for callers that only read it."""
        return self._state.model_copy()

    async def claim_pipeline_run(
        self, run_id: str, *, now_ms: int, stale_after_ms: int = 900_000
    ) -> bool:
        """Claim the Phase 4 pipeline single-flight marker for ``run_id``.

        Returns True when the claim was taken (no active run, or the previous
        marker is older than ``stale_after_ms`` and is reclaimed with a
        warning so a restarted process cannot orphan the guard). Returns
        False when another run holds a fresh marker — the caller must treat
        the trigger as busy (409/skip), never queue behind it.
        """
        state = await self._repo.get()
        if state.pipelineRunId is not None:
            claimed_at = state.pipelineClaimedAt or 0
            if now_ms - claimed_at < stale_after_ms:
                return False
            logger.warning(
                "Reclaiming stale pipeline marker",
                extra=log_extra(previous_run=state.pipelineRunId, age_ms=now_ms - claimed_at),
            )
        state.pipelineRunId = run_id
        state.pipelineClaimedAt = now_ms
        await self._repo.save(state)
        return True

    async def release_pipeline_run(self, run_id: str) -> None:
        """Release the marker previously claimed by ``run_id`` (no-op otherwise)."""
        state = await self._repo.get()
        if state.pipelineRunId != run_id:
            return
        state.pipelineRunId = None
        state.pipelineClaimedAt = None
        await self._repo.save(state)

    def drawdown_pct(self, equity: float) -> float:
        """Return the drawdown from peak equity as a percentage, floored at 0.

        Zero when no positive peak has been observed yet, so a fresh account
        cannot report a spurious drawdown.
        """
        if self._state.peakEquity <= 0:
            return 0.0
        return max(0.0, (self._state.peakEquity - equity) / self._state.peakEquity * 100)


__all__ = ["RuntimeStateService"]
