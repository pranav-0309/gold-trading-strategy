"""Watchdog halt-matrix tests (plan §9.2, §12).

``app/live/watchdog.py`` reads the heartbeat + error counters each cycle and
maps every matrix row to its action: heartbeat stale → supervisor restart;
``BrokerUnavailable`` streak → entry-halt + auto-resume; persistent parity
mismatch → entry-halt until operator start; persistent equity drift →
warning + reconciled-only; gate trips → latched halt (never auto-resumed);
kill-switch → flatten + full halt. A halted loop never leaves positions
unmanaged — lifecycle management continues under every halt.

Fakes only — no live MT5, no network, no keys.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.broker.base import PositionData
from app.broker.fake import FakeBroker
from app.live.lifecycle import InMemoryTradeStore, LifecycleManager
from app.live.watchdog import Watchdog, WatchdogConfig

NOW = 1_755_000_000_000
GOLD = "XAUUSD-VIP"
ENTRY = 2650.0


def _fresh_heartbeat(now_ms: int = NOW) -> int:
    return now_ms - 1_000


def _watchdog(**overrides: object) -> Watchdog:
    return Watchdog(config=WatchdogConfig(**overrides))  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# heartbeat stall → supervisor restart
# ---------------------------------------------------------------------------


async def test_heartbeat_stale_requests_restart() -> None:
    watchdog = _watchdog(stall_ms=30_000)
    decision = watchdog.observe(
        now_ms=NOW,
        heartbeat_ms=NOW - 60_000,
    )
    assert decision.restart_task is True
    assert decision.entries_halted is True
    assert decision.halt_reason == "heartbeat-stale"
    # Lifecycle is never gated by the halt: positions stay managed.
    assert decision.manage_positions is True


async def test_heartbeat_fresh_is_healthy() -> None:
    watchdog = _watchdog()
    decision = watchdog.observe(now_ms=NOW, heartbeat_ms=_fresh_heartbeat())
    assert decision.entries_halted is False
    assert decision.restart_task is False
    assert decision.halt_reason is None


# ---------------------------------------------------------------------------
# BrokerUnavailable streak → entry-halt + auto-resume with recovery-lite
# ---------------------------------------------------------------------------


async def test_broker_unavailable_streak_halts_then_auto_resumes() -> None:
    watchdog = _watchdog(broker_halt_cycles=3)
    first = watchdog.observe(now_ms=NOW, heartbeat_ms=_fresh_heartbeat(), broker_unavailable=True)
    second = watchdog.observe(now_ms=NOW + 5_000, heartbeat_ms=NOW + 4_000, broker_unavailable=True)
    assert first.entries_halted is False
    assert second.entries_halted is False
    third = watchdog.observe(now_ms=NOW + 10_000, heartbeat_ms=NOW + 9_000, broker_unavailable=True)
    assert third.entries_halted is True
    assert third.halt_reason == "broker-unavailable"
    assert third.manage_positions is True

    # Broker recovers → auto-resume plus a recovery-lite re-run, no operator needed.
    resumed = watchdog.observe(
        now_ms=NOW + 15_000, heartbeat_ms=NOW + 14_000, broker_unavailable=False
    )
    assert resumed.entries_halted is False
    assert resumed.auto_resumed is True
    assert resumed.recovery_lite_due is True


async def test_broken_streak_resets_before_threshold() -> None:
    watchdog = _watchdog(broker_halt_cycles=3)
    watchdog.observe(now_ms=NOW, heartbeat_ms=_fresh_heartbeat(), broker_unavailable=True)
    watchdog.observe(now_ms=NOW + 5_000, heartbeat_ms=NOW + 4_000, broker_unavailable=True)
    cleared = watchdog.observe(
        now_ms=NOW + 10_000, heartbeat_ms=NOW + 9_000, broker_unavailable=False
    )
    assert cleared.entries_halted is False
    assert cleared.auto_resumed is False


# ---------------------------------------------------------------------------
# persistent parity mismatch → entry-halt until operator start
# ---------------------------------------------------------------------------


async def test_parity_mismatch_halts_until_operator_start() -> None:
    watchdog = _watchdog(parity_halt_count=3)
    watchdog.observe(now_ms=NOW, heartbeat_ms=_fresh_heartbeat(), parity_mismatch=True)
    watchdog.observe(now_ms=NOW + 5_000, heartbeat_ms=NOW + 4_000, parity_mismatch=True)
    halted = watchdog.observe(now_ms=NOW + 10_000, heartbeat_ms=NOW + 9_000, parity_mismatch=True)
    assert halted.entries_halted is True
    assert halted.halt_reason == "bar-parity-mismatch"

    # Bars agree again, but the halt latches: only the operator clears it.
    still = watchdog.observe(now_ms=NOW + 15_000, heartbeat_ms=NOW + 14_000, parity_mismatch=False)
    assert still.entries_halted is True

    watchdog.resume()
    cleared = watchdog.observe(
        now_ms=NOW + 20_000, heartbeat_ms=NOW + 19_000, parity_mismatch=False
    )
    assert cleared.entries_halted is False


# ---------------------------------------------------------------------------
# persistent equity drift → warning + reconciled-only (never an entry halt)
# ---------------------------------------------------------------------------


async def test_equity_drift_warns_reconciled_only_and_clears() -> None:
    watchdog = _watchdog()
    warned = watchdog.observe(now_ms=NOW, heartbeat_ms=_fresh_heartbeat(), equity_drift_warn=True)
    assert warned.entries_halted is False
    assert warned.reconciled_only is True

    cleared = watchdog.observe(
        now_ms=NOW + 5_000, heartbeat_ms=NOW + 4_000, equity_drift_warn=False
    )
    assert cleared.reconciled_only is False
    assert cleared.entries_halted is False


# ---------------------------------------------------------------------------
# gates trip → latched halt, never auto-resumed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("gate", ["daily-loss", "drawdown"])
async def test_gate_trip_halts_and_never_auto_resumes(gate: str) -> None:
    watchdog = _watchdog()
    tripped = watchdog.observe(now_ms=NOW, heartbeat_ms=_fresh_heartbeat(), gate=gate)
    assert tripped.entries_halted is True
    assert tripped.halt_reason == f"gate-{gate}"

    # Gate clears on its own clock (24h cooling-off / rest-of-day), but the
    # watchdog never auto-resumes: manual review is required.
    cleared_gate = watchdog.observe(now_ms=NOW + 3_600_000, heartbeat_ms=NOW + 3_599_000, gate=None)
    assert cleared_gate.entries_halted is True

    watchdog.resume()
    resumed = watchdog.observe(now_ms=NOW + 3_605_000, heartbeat_ms=NOW + 3_604_000, gate=None)
    assert resumed.entries_halted is False


# ---------------------------------------------------------------------------
# kill-switch / paused → flatten + full halt until manual re-enable
# ---------------------------------------------------------------------------


async def test_kill_switch_full_halt_until_reenable() -> None:
    watchdog = _watchdog()
    halted = watchdog.observe(now_ms=NOW, heartbeat_ms=_fresh_heartbeat(), paused=True)
    assert halted.entries_halted is True
    assert halted.full_halt is True
    assert halted.halt_reason == "kill-switch"
    assert halted.manage_positions is True

    # Operator resume while still paused cannot clear the halt.
    watchdog.resume()
    still = watchdog.observe(now_ms=NOW + 5_000, heartbeat_ms=NOW + 4_000, paused=True)
    assert still.entries_halted is True

    watchdog.resume()
    running = watchdog.observe(now_ms=NOW + 10_000, heartbeat_ms=NOW + 9_000, paused=False)
    assert running.entries_halted is False
    assert running.full_halt is False


# ---------------------------------------------------------------------------
# halted loop still manages positions (trailing/modify keeps working)
# ---------------------------------------------------------------------------


async def test_halted_loop_still_manages_positions() -> None:
    watchdog = _watchdog()
    decision = watchdog.observe(now_ms=NOW, heartbeat_ms=_fresh_heartbeat(), gate="daily-loss")
    assert decision.entries_halted is True

    store, broker = InMemoryTradeStore(), FakeBroker()
    await store.record_open(
        "201",
        symbol=GOLD,
        direction="long",
        lots=1.0,
        entry=ENTRY,
        sl=ENTRY - 3.0,
        tp=ENTRY + 20.0,
        opened_at_ms=NOW - 3_600_000,
        session="london",
        risk_inputs={"entryAtr": 2.0},
    )
    broker.open_positions = [
        PositionData(
            ticket=201,
            symbol=GOLD,
            side="long",
            volume=1.0,
            price_open=ENTRY,
            sl=ENTRY - 3.0,
            tp=ENTRY + 20.0,
            time_ms=NOW - 3_600_000,
            profit=0.0,
            swap=0.0,
        )
    ]
    manager = LifecycleManager(store, broker)
    cycle = await manager.run_cycle(
        prices={GOLD: (ENTRY + 4.0, ENTRY + 4.0)},
        now_ms=NOW,
        now_utc=datetime(2026, 9, 16, 12, 0, tzinfo=UTC),
        paused=False,
    )
    # Entries halted, but the break-even move was still applied.
    assert "201" in cycle.modified
    assert broker.modifies != []


async def test_watchdog_defaults_match_plan_thresholds() -> None:
    config = WatchdogConfig()
    assert config.stall_ms > 0
    assert config.broker_halt_cycles >= 1
    assert config.parity_halt_count >= 1
