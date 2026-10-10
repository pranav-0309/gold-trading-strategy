"""Phase 4 meta-service tests: degradation without an artifact, byte-identical
inert hook, and size-shrink / rejection with a supplied ``p_win``. No network,
no Mongo; the engine seam is exercised with plain dicts/specs.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from app.broker.base import SymbolSpec
from app.meta.model import FEATURE_COLUMNS
from app.meta.service import MetaService, log_rejection, reset_cache
from app.risk.engine import TradeIdea, evaluate

WED_15H = datetime(2026, 9, 16, 15, 0, tzinfo=UTC)


def _spec() -> SymbolSpec:
    return SymbolSpec(
        symbol="XAUUSD-VIP",
        digits=2,
        point=0.01,
        contract_size=100.0,
        tick_value=1.0,
        volume_min=0.01,
        volume_step=0.01,
        visible=True,
    )


def _cfg(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "riskPerTradePct": 1.0,
        "dailyLossCapPct": 4.0,
        "drawdownGatePct": 5.0,
        "openRiskCapPct": 3.0,
        "maxPositionPct": 1000.0,
        "kellyFraction": 0.25,
    }
    base.update(over)
    return base


def _idea() -> TradeIdea:
    return TradeIdea(sl_distance=3.0, price=2650.0, direction="long")


def _row(value: float = 0.5) -> dict[str, float]:
    row = {name: 0.0 for name in FEATURE_COLUMNS}
    row[FEATURE_COLUMNS[0]] = value
    return row


# --- degradation without an artifact ---------------------------------------


def test_p_win_is_none_without_artifact(tmp_path: Path) -> None:
    reset_cache()
    service = MetaService.load(tmp_path / "does-not-exist.pkl")
    assert service.loaded is False
    assert service.p_win(_row()) is None
    # Off mode passes straight through; an active ramp fails closed.
    assert service.size_multiplier(_row()) == 1.0
    active = MetaService.load(tmp_path / "missing.pkl", mode="linear")
    assert active.size_multiplier(_row()) == 0.0
    assert active.rejection_reason(_row()) is None  # no model -> no reason


# --- byte-identical when the knob is off -----------------------------------


def test_hook_byte_identical_when_knob_off() -> None:
    base = evaluate(_idea(), equity=100_000.0, config=_cfg(), spec=_spec(), now=WED_15H)
    with_pwin = evaluate(
        _idea(),
        equity=100_000.0,
        config=_cfg(metaFilterMode="off"),
        spec=_spec(),
        now=WED_15H,
        p_win=0.10,  # deliberately low: must be ignored while off
    )
    assert base == with_pwin


def test_hook_ignored_without_pwin_even_when_active() -> None:
    base = evaluate(_idea(), equity=100_000.0, config=_cfg(), spec=_spec(), now=WED_15H)
    active_no_pwin = evaluate(
        _idea(),
        equity=100_000.0,
        config=_cfg(metaFilterMode="linear"),
        spec=_spec(),
        now=WED_15H,
        p_win=None,
    )
    assert base == active_no_pwin


# --- active sizing / rejection ---------------------------------------------


def test_linear_mode_shrinks_size() -> None:
    base = evaluate(_idea(), equity=100_000.0, config=_cfg(), spec=_spec(), now=WED_15H)
    shrunk = evaluate(
        _idea(),
        equity=100_000.0,
        config=_cfg(metaFilterMode="linear"),
        spec=_spec(),
        now=WED_15H,
        p_win=0.55,  # linear ramp -> 0.5x
    )
    assert shrunk.veto is None
    assert 0.0 < shrunk.lots < base.lots
    assert shrunk.lots == pytest.approx(base.lots * 0.5, abs=0.01)


class _FixedProba:
    """A stand-in model whose ``predict_proba`` returns a fixed ``P(win)``."""

    def __init__(self, value: float) -> None:
        self._value = value

    def predict_proba(self, x: object) -> np.ndarray:  # noqa: N803
        return np.array([self._value])


def test_hard_mode_rejects_low_pwin_with_reason(caplog: pytest.LogCaptureFixture) -> None:
    service = MetaService(_FixedProba(0.4), mode="hard")  # type: ignore[arg-type]
    row = _row()
    reason = service.rejection_reason(row)
    assert reason == "meta-pwin-below-hard"
    with caplog.at_level(logging.INFO):
        log_rejection(
            logging.getLogger("test.meta"),
            reason=reason,
            p_win_value=service.p_win(row),
            counterfactual="would have won",
        )
    assert any("meta-filter reject" in record.message for record in caplog.records)

    rejected = evaluate(
        _idea(),
        equity=100_000.0,
        config=_cfg(metaFilterMode="hard"),
        spec=_spec(),
        now=WED_15H,
        p_win=0.4,
    )
    assert rejected.lots == 0.0
    assert rejected.veto is not None and rejected.veto.gate == "meta"
