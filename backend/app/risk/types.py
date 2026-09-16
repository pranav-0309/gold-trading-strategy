"""Risk engine value types: inputs, outputs, and gate violations.

Pure module: stdlib + :mod:`app.broker.base` value types only. No MT5, MongoDB,
FastAPI, or Backtrader imports so Wave 2 (detector/engine) and unit tests can
use these without IO.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.broker.base import Bar

#: Any ordered bar sequence (H4/H1/M15 windows are plain ``list[Bar]``).
BarSeries = Sequence[Bar]

#: What the engine does when a gate trips.
GateAction = Literal["veto", "halt", "cooldown", "block"]


@dataclass(frozen=True, slots=True)
class Violation:
    """One tripped risk gate — structured, never a bare boolean.

    ``observed``/``threshold`` are numeric for threshold gates (daily loss,
    drawdown, open risk, notional) and strings for state gates (paused), so
    both are ``float | str``. ``manual_review`` marks gates requiring human
    sign-off before resuming (drawdown gate + its cooldown, plan §5.3).
    """

    gate: str
    observed: float | str
    threshold: float | str
    action: GateAction
    manual_review: bool = False


@dataclass(frozen=True, slots=True)
class SizingResult:
    """Position-sizing outcome for one trade idea.

    ``veto`` is ``None`` when sizing succeeded; otherwise the sizing is
    rejected (``lots`` 0.0) and ``veto`` explains which gate killed it.
    """

    lots: float
    risk_usd: float
    sl_distance: float
    veto: Violation | None


__all__ = ["BarSeries", "GateAction", "SizingResult", "Violation"]
