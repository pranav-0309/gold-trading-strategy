"""Fail-safe halt matrix for the live loop (Phase 5 plan §9.2).

Reads the heartbeat + error counters each cycle and maps every matrix row to
its action (all logged, all visible on ``GET /api/loop/status``):

| Condition | Action |
|---|---|
| Heartbeat stale (> ``stall_ms``) | Critical log; supervisor restarts (re-runs recovery) |
| ``BrokerUnavailable`` N cycles | Entry-halt; auto-resume on recovery + recovery-lite |
| Persistent bar-parity mismatch | Entry-halt; operator ``POST /api/loop/start`` (opt-in) |
| Persistent equity drift | Warning + ``reconciled``-only mode (never an entry halt) |
| Drawdown/daily-loss gate tripped | Halt per Phase 3; manual review — never auto-resumed |
| Kill-switch / paused | Flatten (via lifecycle) + full halt until manual re-enable |

The watchdog halts *entries* by default and *everything* only on
kill-switch — and even then the lifecycle manager keeps running, so a
halted loop never leaves positions unmanaged. That rule is structural:
:attr:`WatchdogDecision.manage_positions` is always ``True``; the scheduler
must keep running the lifecycle pass under every halt.

Hard rules (plan §4): pure stdlib plus logging — no broker calls, no
``MetaTrader5``/``timesfm``/``torch``/``langgraph`` imports, no changes to
``app/risk``, ``app/strategy``, ``app/agents``, ``app/llm``,
``app/forecast``, or ``app/news``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from app.logging_setup import log_extra

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class WatchdogConfig:
    """Thresholds for the halt matrix (mirror the ``LOOP_*`` settings)."""

    #: Heartbeat older than this (ms) means the loop task stalled.
    stall_ms: int = 30_000
    #: Consecutive ``BrokerUnavailable`` cycles before entries halt.
    broker_halt_cycles: int = 3
    #: Consecutive bar-parity mismatches before entries halt.
    parity_halt_count: int = 3

    def __post_init__(self) -> None:
        if self.stall_ms < 1:
            raise ValueError(f"stall_ms must be >= 1, got {self.stall_ms}")
        if self.broker_halt_cycles < 1:
            raise ValueError(f"broker_halt_cycles must be >= 1, got {self.broker_halt_cycles}")
        if self.parity_halt_count < 1:
            raise ValueError(f"parity_halt_count must be >= 1, got {self.parity_halt_count}")


@dataclass(frozen=True, slots=True)
class WatchdogDecision:
    """One cycle's halt verdict. ``manage_positions`` is always True."""

    entries_halted: bool
    halt_reason: str | None
    restart_task: bool
    reconciled_only: bool
    full_halt: bool
    auto_resumed: bool
    recovery_lite_due: bool
    manage_positions: bool = True


class Watchdog:
    """Cycle-by-cycle halt matrix with latched operator halts (plan §9.2)."""

    def __init__(self, *, config: WatchdogConfig | None = None) -> None:
        self._config = config if config is not None else WatchdogConfig()
        self._broker_streak = 0
        self._broker_halted = False
        self._parity_streak = 0
        self._parity_latched = False
        self._gate_latch: str | None = None
        self._drift_warn = False
        self._resume_lite_pending = False

    @property
    def config(self) -> WatchdogConfig:
        """Return the active watchdog thresholds."""
        return self._config

    @property
    def entries_halted(self) -> bool:
        """True when any halt is currently latched or active."""
        return self._gate_latch is not None or self._parity_latched or self._broker_halted

    @property
    def halt_reason(self) -> str | None:
        """The highest-priority active halt reason, or None when running."""
        if self._gate_latch is not None:
            return self._gate_latch
        if self._parity_latched:
            return "bar-parity-mismatch"
        if self._broker_halted:
            return "broker-unavailable"
        return None

    def resume(self) -> None:
        """Acknowledge an operator start: clear latched halts (plan §10).

        Gates and parity mismatches latch until this call — the watchdog
        never auto-resumes them. The next :meth:`observe` reports
        ``recovery_lite_due`` so the scheduler re-runs recovery-lite first.
        A live kill-switch (``paused=True`` on the next cycle) re-halts
        immediately: re-enable stays on the control route.
        """
        self._gate_latch = None
        self._parity_latched = False
        self._parity_streak = 0
        self._broker_halted = False
        self._broker_streak = 0
        self._resume_lite_pending = True
        logger.info("Watchdog halts acknowledged by operator")

    def observe(
        self,
        *,
        now_ms: int,
        heartbeat_ms: int,
        broker_unavailable: bool = False,
        parity_mismatch: bool = False,
        equity_drift_warn: bool = False,
        gate: str | None = None,
        paused: bool = False,
    ) -> WatchdogDecision:
        """Fold one scheduler cycle into the halt matrix and return the verdict.

        ``broker_unavailable`` must be True only for ``BrokerUnavailable``
        faults (a terminal/IPC outage); other retryable faults back off in
        the scheduler and never feed this streak. ``gate`` is the Phase 3
        gate id that tripped (``daily-loss``/``drawdown``/…), or None.
        """
        config = self._config
        stale = now_ms - heartbeat_ms > config.stall_ms
        if stale:
            logger.critical(
                "Loop heartbeat stale; supervisor must restart the task",
                extra=log_extra(heartbeat_age_ms=now_ms - heartbeat_ms),
            )

        auto_resumed = False
        recovery_lite_due = self._resume_lite_pending
        self._resume_lite_pending = False
        if broker_unavailable:
            self._broker_streak += 1
            if self._broker_streak >= config.broker_halt_cycles and not self._broker_halted:
                self._broker_halted = True
                logger.warning(
                    "Broker unavailable N cycles; entries halted, lifecycle continues",
                    extra=log_extra(streak=self._broker_streak),
                )
        elif self._broker_halted:
            self._broker_halted = False
            self._broker_streak = 0
            auto_resumed = True
            recovery_lite_due = True
            logger.info("Broker recovered; entries auto-resumed with recovery-lite")
        else:
            self._broker_streak = 0

        if parity_mismatch:
            self._parity_streak += 1
            if self._parity_streak >= config.parity_halt_count and not self._parity_latched:
                self._parity_latched = True
                logger.warning(
                    "Persistent bar-parity mismatch; entries halted until operator start",
                    extra=log_extra(streak=self._parity_streak),
                )
        else:
            self._parity_streak = 0

        if equity_drift_warn and not self._drift_warn:
            logger.warning(
                "Equity drift above threshold; reconciled-only mode",
                extra=log_extra(),
            )
        self._drift_warn = equity_drift_warn

        if gate is not None and self._gate_latch is None:
            self._gate_latch = f"gate-{gate}"
            logger.warning(
                "Risk gate tripped; entries halted until manual review",
                extra=log_extra(gate=gate),
            )

        if paused:
            halt_reason: str | None = "kill-switch"
        elif self._gate_latch is not None:
            halt_reason = self._gate_latch
        elif self._parity_latched:
            halt_reason = "bar-parity-mismatch"
        elif self._broker_halted:
            halt_reason = "broker-unavailable"
        elif stale:
            halt_reason = "heartbeat-stale"
        else:
            halt_reason = None

        return WatchdogDecision(
            entries_halted=halt_reason is not None,
            halt_reason=halt_reason,
            restart_task=stale,
            reconciled_only=self._drift_warn,
            full_halt=paused,
            auto_resumed=auto_resumed,
            recovery_lite_due=recovery_lite_due,
            manage_positions=True,
        )


__all__ = ["Watchdog", "WatchdogConfig", "WatchdogDecision"]
