"""Same-direction post-loss cooldown: pure tracker + live/backtest integration."""

from __future__ import annotations

from datetime import UTC, datetime

from app.live.cooldown import LossCooldown

NOW_MS = int(datetime(2026, 9, 16, 12, 0, tzinfo=UTC).timestamp() * 1000)


def test_losing_close_blocks_only_the_same_direction() -> None:
    cooldown = LossCooldown()
    cooldown.record_close("long", NOW_MS, -1.0)

    assert cooldown.blocked("long", NOW_MS + 1, 20) is True
    assert cooldown.blocked("short", NOW_MS + 1, 20) is False


def test_cooldown_expires_at_the_boundary() -> None:
    cooldown = LossCooldown()
    cooldown.record_close("long", NOW_MS, -1.0)

    assert cooldown.blocked("long", NOW_MS + 20 * 60_000 - 1, 20) is True
    assert cooldown.blocked("long", NOW_MS + 20 * 60_000, 20) is False


def test_zero_minutes_disables_and_wins_do_not_stamp() -> None:
    cooldown = LossCooldown()
    cooldown.record_close("long", NOW_MS, 2.0)
    cooldown.record_close("short", NOW_MS, 0.0)
    assert cooldown.last_loss_ms("long") is None
    assert cooldown.last_loss_ms("short") is None
    assert cooldown.blocked("long", NOW_MS, 20) is False

    cooldown.record_close("long", NOW_MS, -1.0)
    assert cooldown.blocked("long", NOW_MS + 1, 0) is False
