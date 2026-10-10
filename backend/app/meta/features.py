"""AI/TimesFM features at signal time (Phase 6, roadmap 6.1 — accessor only).

Phase 6 demotes the AI layer to *features*: the LLM and TimesFM seats may
raise or lower ``P(win)`` through the Phase-4 meta-filter, but never set
direction, size, entry, or exits. This module is the clean, pure seam the
Phase-4 dataset builder (``scripts/build_meta_dataset.py`` — owned elsewhere)
imports so the meta-model's features and the live/decision path read the
**same** definitions instead of re-deriving them.

Design constraints (per the Phase 6 spec):

- Pure and dependency-light: no MT5, no Mongo, no FastAPI, no torch. Only the
  value types already shared with the decision path.
- Deterministic total functions of their arguments; every "unavailable" state
  is an explicit ``None``/flag, never a raised error, so a degraded run still
  yields a feature row.
- No decision-making lives here: nothing in this module may be fed to an order
  path. It is read-only feature extraction.

Feature set (doc 03 §3.2 AI rows):

- forecast direction: terminal point-path direction vs the fixed threshold
  (reuses :func:`app.agents.fusion.forecaster_direction` — the same rule the
  decider uses, so feature and decision can never drift apart);
- terminal band-width percentile: reuses
  :func:`app.agents.forecast_node.band_width_percentile` so the meta feature
  is the *same* computed uncertainty the P1-2 path stamps on the transcript;
- agent directions: per-seat votes (technical/macro/forecast/trader);
- forecast-vs-technical disagreement flag: forecast opposes, or is flat/
  unavailable while the technical seat has a direction — the "forecast-vs-
  technical disagreement was the real signal" feature of doc 03 §3.2.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from app.agents.fusion import (
    DEFAULT_FORECASTER_ONLY_THRESHOLD_PCT,
    forecaster_direction,
    forecaster_move_pct,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.agents.state import AnalystResult
    from app.forecast.interface import ForecastResult

#: Feature vocabulary for the direction flags. ``missing`` covers both the
#: unavailable-seat and the abstain (``neutral``/``none``) states so the
#: meta-model sees one explicit null class.
FeatureDirection = Literal["long", "short", "flat", "missing"]

#: Threshold the timesfm-direction feature uses. Pinned to the fusion rule's
#: constant (one source of truth): the feature is the same mapping the
#: ``forecaster_only`` decider applies, recomputed here as a feature.
TIMESFM_FEATURE_THRESHOLD_PCT = DEFAULT_FORECASTER_ONLY_THRESHOLD_PCT


def _vote_to_feature(value: str | None) -> FeatureDirection:
    """Map a raw directional candidate to the feature vocabulary (pure)."""
    if value in ("long", "bullish", "up"):
        return "long"
    if value in ("short", "bearish", "down"):
        return "short"
    if value in ("neutral", "none", "flat"):
        return "flat"
    return "missing"


def agent_direction(result: AnalystResult | None) -> FeatureDirection:
    """One analyst seat's direction as a meta feature (pure).

    Accepts an :class:`~app.agents.state.AnalystResult` from any seat
    (technical/macro/forecast/trader) or ``None`` for a missing seat. The
    technical seat's ``long``/``short``/``neutral``, the macro seat's
    ``bullish``/``bearish``/``neutral``, the forecast seat's ``up``/``down``/
    ``flat``, and the trader seat's ``long``/``short``/``none`` all normalize
    onto the shared ``long``/``short``/``flat``/``missing`` vocabulary; an
    unavailable slot (``output=None`` or unmapped text) is ``missing``.
    """
    if result is None:
        return "missing"
    output = result.output
    if output is None:
        return "missing"
    value = getattr(output, "direction", None)
    if not isinstance(value, str):
        # MacroOutput exposes the vote as ``sentiment``.
        value = getattr(output, "sentiment", None)
    if not isinstance(value, str):
        return "missing"
    return _vote_to_feature(value)


def timesfm_direction(
    result: ForecastResult | None,
    *,
    threshold_pct: float = TIMESFM_FEATURE_THRESHOLD_PCT,
) -> FeatureDirection:
    """Forecast-TimesFM direction feature from the terminal point path (pure).

    Same mapping as the ``forecaster_only`` decider
    (:func:`app.agents.fusion.forecaster_direction` over
    :func:`app.agents.fusion.forecaster_move_pct`): terminal move
    ``>= +threshold -> long``, ``<= -threshold -> short``, else ``flat``;
    a failed/unusable result is ``missing`` (fail-closed feature value, never
    an invented direction).
    """
    if result is None or not result.success:
        return "missing"
    direction = forecaster_direction(forecaster_move_pct(result), threshold_pct=threshold_pct)
    return _vote_to_feature(direction)


def timesfm_band_width_percentile(
    result: ForecastResult | None,
    history: Sequence[float] | None,
) -> float | None:
    """Terminal band-width percentile feature (pure).

    The P1-2 computed uncertainty, as a feature: percentile (0..1) of the
    current terminal band width within ``history`` (the model's own recent
    terminal widths, oldest→newest). ``None`` when the forecast is unusable or
    history is unavailable — the meta-model must treat that as a missing value,
    never an invented number.
    """
    if result is None or not result.success:
        return None
    from app.agents.forecast_node import band_width_percentile, terminal_band_width

    return band_width_percentile(terminal_band_width(result), tuple(history or ()))


def forecast_vs_technical_disagreement(
    technical_direction: FeatureDirection,
    forecast_direction_feature: FeatureDirection,
) -> bool:
    """Forecast-vs-technical disagreement flag (pure).

    True when the two seats oppose each other (``long`` vs ``short``), or when
    the technical seat has a direction while the forecast is flat/missing —
    the doc 03 §3.2 "forecast-vs-technical disagreement was the real signal"
    feature. Two missing seats never disagree.
    """
    if technical_direction == "missing" and forecast_direction_feature == "missing":
        return False
    if technical_direction in ("long", "short") and forecast_direction_feature in (
        "long",
        "short",
    ):
        return technical_direction != forecast_direction_feature
    return technical_direction in ("long", "short")
