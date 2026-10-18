"""Same-direction post-loss cooldown (user-requested 20-minute default).

A losing close stamps the direction; the next entry in that direction is
refused while ``now - loss < minutes``. Opposite-direction entries are always
allowed, and ``minutes=0`` disables the rule. Pure and in-memory: a restart
forgets the stamp, which is acceptable for a 20-minute tactical rule.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class LossCooldown:
    """Last losing-close timestamp per direction (Unix ms)."""

    _last_loss_ms: dict[str, int] = field(default_factory=dict)

    def record_close(self, direction: str, closed_at_ms: int, pnl: float) -> None:
        """Stamp ``direction`` when a close is a loss (pnl < 0)."""
        if pnl < 0:
            self._last_loss_ms[direction] = closed_at_ms

    def blocked(self, direction: str, now_ms: int, minutes: int) -> bool:
        """True while a same-direction entry is inside the cooldown window."""
        if minutes <= 0:
            return False
        last = self._last_loss_ms.get(direction)
        if last is None:
            return False
        elapsed = now_ms - last
        return 0 <= elapsed < minutes * 60_000

    def last_loss_ms(self, direction: str) -> int | None:
        """Return the last losing-close time for ``direction``, if any."""
        return self._last_loss_ms.get(direction)


__all__ = ["LossCooldown"]
