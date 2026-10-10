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
from datetime import datetime

from app.db.models import DEFAULT_RISK_CONFIG, RuntimeStateDoc, SystemState
from app.db.repositories import RuntimeStateRepository
from app.logging_setup import log_extra
from app.risk.engine import drawdown_cooldown_until, resolve_drawdown_state
from app.services.config_service import ConfigService
from app.timeutil import epoch_ms_to_utc, now_utc, utc_day_key, utc_to_epoch_ms

logger = logging.getLogger(__name__)


class RuntimeStateService:
    """In-memory operational state mirrored to the ``runtime_state`` singleton."""

    def __init__(
        self,
        repo: RuntimeStateRepository,
        config: ConfigService | None = None,
    ) -> None:
        self._repo = repo
        #: Risk-config source for the cooldown length (coolingOffHours). Optional:
        #: when unwired, :meth:`arm_drawdown_cooldown` falls back to
        #: ``DEFAULT_RISK_CONFIG`` so no hours value is ever hardcoded here.
        self._config = config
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

    @property
    def drawdown_cooldown_until(self) -> datetime | None:
        """The active drawdown-cooldown expiry (UTC), or None when unset.

        Persisted as Unix ms (``drawdownCooldownUntil``); this reads it back as an
        aware-UTC datetime for the pure engine's ``drawdown_cooldown_until`` input.
        """
        ms = self._state.drawdownCooldownUntil
        return None if ms is None else epoch_ms_to_utc(ms)

    async def observe_equity(self, equity: float) -> None:
        """Fold a fresh equity sample into the peak and the daily baseline.

        First expire a passed drawdown cooldown: the frozen peak is reset to
        ``equity`` and the latch cleared (via the pure engine helper) so trading
        can resume on a fresh 5% fall rather than re-tripping forever. Then fold
        ``peakEquity`` as the running maximum and reset the day baseline when the
        UTC day key changes (including the first ever sample, where it is None).
        The result is persisted so both gates survive a restart.
        """
        peak, cooldown = resolve_drawdown_state(
            now_utc(),
            float(equity),
            self._state.peakEquity,
            self.drawdown_cooldown_until,
        )
        self._state.peakEquity = peak
        self._state.drawdownCooldownUntil = (
            None if cooldown is None else utc_to_epoch_ms(cooldown)
        )
        self._state.peakEquity = max(self._state.peakEquity, equity)
        today = utc_day_key(now_utc())
        if self._state.dayKey != today:
            self._state.dayBaseline = equity
            self._state.dayKey = today
        await self._repo.save(self._state)

    async def arm_drawdown_cooldown(self, now: datetime) -> None:
        """Arm (or refresh) the drawdown-cooldown latch for a FRESH trip.

        The expiry is ``now + coolingOffHours`` read from the wired risk config
        (never hardcoded); with no config source the default risk config is used.
        Persisted through the same singleton — the runtime-state field is the one
        source of truth for the live cooldown.
        """
        config = None
        if self._config is not None:
            try:
                config = await self._config.get()
            except Exception:  # pragma: no cover - defensive
                logger.warning("Config read failed arming cooldown; using defaults", exc_info=True)
        if config is None:
            config = DEFAULT_RISK_CONFIG
        until = drawdown_cooldown_until(now, config)
        self._state.drawdownCooldownUntil = utc_to_epoch_ms(until)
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
