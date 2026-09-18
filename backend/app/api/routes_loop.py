"""Live-loop control routes: status, start, stop (Phase 5 plan §10).

Thin over :class:`~app.live.scheduler.LiveScheduler`: the handlers read
``scheduler.status()`` and drive ``start()`` / ``stop(reason)`` plus an
optional recovery-lite hook — they never touch the broker, the DB, or the
pipeline directly. All three routes require the Phase 2 bearer auth and use
the existing JSON envelope (redundant start → 409, bad stop body → 422).

Extra status fields the scheduler does not own (last-closed-bar times,
open-ticket count, parity counter, equity-drift state, pipeline-busy flag,
equity-snapshot age) live as plain attributes on :class:`LoopController`
with honest idle defaults. The lifespan supervisor updates them each cycle;
later build-order steps may replace them with live readers. ``LOOP_ENABLED``
handling, recovery-before-start, and crash-restart supervision live in
``app.main`` — this module only exposes the ``set_loop_controller`` seam the
lifespan (and tests) use to publish the controller on ``app.state``.
"""

# ruff: noqa: N815 - response fields are camelCase to match the frontend contract

from __future__ import annotations

import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal, Protocol

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, field_validator

from app.api.deps import require_auth
from app.api.errors import ConflictError
from app.live.scheduler import LoopStatus
from app.logging_setup import log_extra

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/loop", tags=["loop"], dependencies=[Depends(require_auth)])

LoopState = Literal["running", "halted", "stopped"]

TIMEFRAMES: tuple[str, ...] = ("M5", "M15", "H1", "H4")

MAX_STOP_REASON_LEN = 280


class SchedulerLike(Protocol):
    """The ``LiveScheduler`` surface the routes need (structural)."""

    def status(self) -> LoopStatus:
        """Return the scheduler status snapshot."""
        ...

    def start(self) -> None:
        """Resume entries after a halt/stop."""
        ...

    def stop(self, reason: str) -> None:
        """Halt new entries; lifecycle management continues."""
        ...


class WatchdogLike(Protocol):
    """The ``Watchdog`` surface the start path needs (structural)."""

    def resume(self) -> None:
        """Acknowledge an operator start and clear latched halts."""
        ...


RecoveryLiteFn = Callable[[], Awaitable[None] | None]


class LoopStatusResponse(BaseModel):
    """Contract-shaped loop status (additive; existing shapes untouched)."""

    state: LoopState
    reason: str | None = None
    heartbeatAgeMs: int = 0
    cycle: int = 0
    lastClosedBar: dict[str, int | None] = Field(default_factory=dict)
    openTickets: int = 0
    parityMismatchCount: int = 0
    skipCounts: dict[str, int] = Field(default_factory=dict)
    totalDecisions: int = 0
    equityDriftWarned: bool = False
    equityDriftPct: float | None = None
    pipelineBusy: bool = False
    equitySnapshotAgeMs: int | None = None
    unavailableStreak: int = 0


class StopRequest(BaseModel):
    """Stop body: ``reason`` is required and audit-logged."""

    reason: str = Field(min_length=1, max_length=MAX_STOP_REASON_LEN)

    @field_validator("reason")
    @classmethod
    def _reason_must_not_be_blank(cls, value: str) -> str:
        """Reject whitespace-only reasons (FastAPI renders the error as 422)."""
        if not value.strip():
            raise ValueError("reason must not be blank")
        return value


class _IdleScheduler:
    """Fallback scheduler when the lifespan never published a controller."""

    def __init__(self) -> None:
        self._state: LoopState = "stopped"
        self._reason: str | None = "loop-disabled"

    def status(self) -> LoopStatus:
        """Report a stopped, never-heartbeated loop."""
        return LoopStatus(
            state=self._state,
            cycle=0,
            skip_counts={},
            total_decisions=0,
            unavailable_streak=0,
            entry_halt=self._state == "halted",
            halt_reason=None,
            last_heartbeat_ms=0,
            equity_folds=0,
        )

    def start(self) -> None:
        """Resume the idle loop (tracks state only)."""
        self._state = "running"
        self._reason = None

    def stop(self, reason: str) -> None:
        """Halt the idle loop (tracks state only)."""
        self._state = "stopped"
        self._reason = reason


class LoopController:
    """Thin route-level owner of the scheduler plus status seams (plan §10)."""

    def __init__(
        self,
        scheduler: SchedulerLike,
        *,
        watchdog: WatchdogLike | None = None,
        recovery_lite_fn: RecoveryLiteFn | None = None,
        now_ms_fn: Callable[[], int] | None = None,
    ) -> None:
        self._scheduler = scheduler
        self._watchdog = watchdog
        #: Recovery-lite hook re-run before every operator start (public seam
        #: so the lifespan can attach it after construction).
        self.recovery_lite_fn = recovery_lite_fn
        self._now_ms_fn = now_ms_fn if now_ms_fn is not None else _now_ms
        self._stop_reason: str | None = None
        # Seams for later build-order steps (lifespan updates per cycle).
        self.last_closed_bar: dict[str, int | None] = {tf: None for tf in TIMEFRAMES}
        self.open_tickets: int = 0
        self.parity_mismatch_count: int = 0
        self.equity_drift_warned: bool = False
        self.equity_drift_pct: float | None = None
        self.pipeline_busy: bool = False
        self.equity_snapshot_age_ms: int | None = None

    @property
    def scheduler(self) -> SchedulerLike:
        """Return the wrapped scheduler (lifespan introspection seam)."""
        return self._scheduler

    def snapshot(self) -> LoopStatusResponse:
        """Build the contract-shaped status payload from scheduler + seams."""
        status = self._scheduler.status()
        if status.state == "stopped":
            reason = self._stop_reason if self._stop_reason is not None else status.halt_reason
        elif status.state == "halted":
            reason = status.halt_reason
        else:
            reason = None
        now_ms = self._now_ms_fn()
        heartbeat_age_ms = (
            0 if status.last_heartbeat_ms <= 0 else max(0, now_ms - status.last_heartbeat_ms)
        )
        return LoopStatusResponse(
            state=status.state,
            reason=reason,
            heartbeatAgeMs=heartbeat_age_ms,
            cycle=status.cycle,
            lastClosedBar=dict(self.last_closed_bar),
            openTickets=self.open_tickets,
            parityMismatchCount=self.parity_mismatch_count,
            skipCounts=dict(status.skip_counts),
            totalDecisions=status.total_decisions,
            equityDriftWarned=self.equity_drift_warned,
            equityDriftPct=self.equity_drift_pct,
            pipelineBusy=self.pipeline_busy,
            equitySnapshotAgeMs=self.equity_snapshot_age_ms,
            unavailableStreak=status.unavailable_streak,
        )

    async def start(self) -> LoopStatusResponse:
        """Run recovery-lite, then resume entries. 409 when already running."""
        if self._scheduler.status().state == "running":
            raise ConflictError("Loop is already running")
        if self.recovery_lite_fn is not None:
            outcome = self.recovery_lite_fn()
            if inspect.isawaitable(outcome):
                await outcome
        self._scheduler.start()
        if self._watchdog is not None:
            self._watchdog.resume()
        self._stop_reason = None
        logger.info("Loop started via API")
        return self.snapshot()

    async def stop(self, reason: str) -> LoopStatusResponse:
        """Halt new entries with an audit-logged reason (lifecycle continues)."""
        cleaned = reason.strip()
        self._scheduler.stop(cleaned)
        self._stop_reason = cleaned
        logger.warning("Loop stopped via API", extra=log_extra(reason=cleaned))
        return self.snapshot()


def _now_ms() -> int:
    """Return wall-clock Unix milliseconds."""
    return int(time.time() * 1000)


def build_idle_controller() -> LoopController:
    """Build a fresh idle fallback controller (one per call, never shared).

    Each resolution gets its own ``_IdleScheduler`` so ``start()``/``stop()``
    state never leaks across requests or tests.
    """
    return LoopController(_IdleScheduler())


def build_disabled_controller(reason: str = "loop-disabled") -> LoopController:
    """Build a stopped controller for ``LOOP_ENABLED=false`` boots.

    The API stays fully working (status reports ``stopped`` + ``reason``);
    no task runs, so the scheduler seams keep their idle defaults.
    """
    controller = LoopController(_IdleScheduler())
    controller._stop_reason = reason
    return controller


def set_loop_controller(app: Any, controller: LoopController) -> None:
    """Publish ``controller`` on ``app.state`` for the route dependency."""
    app.state.loop_controller = controller


def get_loop_controller(request: Request) -> LoopController:
    """Return the lifespan-published controller, or a fresh idle fallback.

    The fallback keeps the API fully working when ``LOOP_ENABLED=false``
    (or in tests that only override the auth context): status reports a
    stopped loop instead of failing. A new idle controller is built per
    call so stop-reason state never leaks across requests.
    """
    controller = getattr(request.app.state, "loop_controller", None)
    if isinstance(controller, LoopController):
        return controller
    return build_idle_controller()


@router.get("/status")
async def loop_status(
    controller: LoopController = Depends(get_loop_controller),  # noqa: B008
) -> LoopStatusResponse:
    """Return the scheduler state, heartbeat age, counters, and drift flags."""
    return controller.snapshot()


@router.post("/start")
async def loop_start(
    controller: LoopController = Depends(get_loop_controller),  # noqa: B008
) -> LoopStatusResponse:
    """Resume entries after a halt/stop (recovery-lite runs first).

    409 when already running. Never used for kill-switch pause — that stays
    on the control routes.
    """
    return await controller.start()


@router.post("/stop")
async def loop_stop(
    body: StopRequest,
    controller: LoopController = Depends(get_loop_controller),  # noqa: B008
) -> LoopStatusResponse:
    """Halt new entries; lifecycle management continues (kill-switch untouched)."""
    return await controller.stop(body.reason)


__all__ = [
    "LoopController",
    "LoopState",
    "LoopStatusResponse",
    "StopRequest",
    "build_disabled_controller",
    "build_idle_controller",
    "get_loop_controller",
    "router",
    "set_loop_controller",
]
