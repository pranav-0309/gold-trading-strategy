"""Forecast Agent node: TimesFM interpretation (plan §8.2).

The TimesFM result is injected by the caller — this node never re-invokes
inference (one costly inference per pipeline run, never per retry). The
prompt pins the reading: wide bands mean low conviction, and a confident
forecast alone never overrides a contrary H4 bias without saying so.

Failure path (§8.4): a named TimesFM failure reaches this node as a failed
``ForecastResult``; the node reports maximum uncertainty without spending an
LLM call and the run is flagged ``forecastDegraded``. LLM/parse failures map
to an ``unavailable`` slot like every other analyst.
"""

from __future__ import annotations

import math
import os
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any

from app.agents.state import AnalystResult, LLMClient, StepRecord, now_ms, sha256_hex
from app.forecast.interface import ForecastResult
from app.llm.client import LLMError
from app.llm.config import AgentLLMConfig
from app.llm.parsing import ForecastOutput, MalformedResponse, parse_forecast
from app.llm.prompts import build_forecast_prompt
from app.llm.tools import (
    FORECAST_TOOL_SPECS,
    CalcToolExecutor,
)
from app.llm.tools import (
    compute_expected_move_pct as _tools_expected_move_pct,
)

if TYPE_CHECKING:
    from app.llm.tools import ToolExecutor
    from app.settings import Settings


def _env_int(name: str, default: int) -> int:
    """Strict int parsing: ``"12.9"`` is rejected (no silent truncation)."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True, slots=True)
class ForecastNodeConfig:
    """Forecast-node knobs; env overrides per the Wave A pattern.

    v1 carries a single knob: how many horizon steps are quoted into the
    prompt summary. Interpretation behaviour itself is prompt-pinned.
    Wave 5 adds the agentic calculator-tool loop budget (plan §5 C2).
    """

    summary_steps: int = 12
    max_tool_iters: int = 2

    @classmethod
    def from_env(cls) -> ForecastNodeConfig:
        """Build from ``FORECAST_NODE_*``/``FORECAST_*`` env vars, falling back to defaults."""
        return cls(
            summary_steps=_env_int("FORECAST_NODE_SUMMARY_STEPS", 12),
            max_tool_iters=_env_int("FORECAST_MAX_TOOL_ITERS", 2),
        )

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> ForecastNodeConfig:
        """Build from ``Settings`` (Wave 2 wiring); missing attrs fall back, never raises."""
        try:
            max_tool_iters = int(getattr(settings, "forecast_max_tool_iters", 2))
        except (TypeError, ValueError):
            max_tool_iters = 2
        return cls(max_tool_iters=max_tool_iters)


def compute_expected_move_pct(last_close: float, point_last: float) -> float:
    """Deterministic pct validator (plan §5 C2).

    Exact math lives in :mod:`app.llm.tools` (reused, not duplicated);
    this wrapper only guards the non-positive-``last_close`` edge the
    executor rejects, pinning it to ``0.0`` so the validator never raises.
    """
    if last_close <= 0:
        return 0.0
    return _tools_expected_move_pct(last_close, point_last)


def terminal_band_width(result: ForecastResult) -> float | None:
    """Terminal (last horizon-bar) q_lo↔q_hi spread in price points (pure).

    Measures the outermost quantile pair at the final bar only — never a sum
    over the horizon. Returns ``None`` when fewer than two quantile levels are
    present or the path is empty (no band to measure). Exported for reuse by
    the computed-uncertainty path (P1-2).
    """
    ordered = sorted(result.quantiles)
    if len(ordered) < 2:
        return None
    lo_path = result.quantiles[ordered[0]][0]
    hi_path = result.quantiles[ordered[-1]][0]
    if not lo_path or not hi_path:
        return None
    return abs(hi_path[-1] - lo_path[-1])


def band_width_percentile(current_width: float | None, history: Sequence[float]) -> float | None:
    """Percentile (0..1) of ``current_width`` within ``history`` (pure).

    Definition: the fraction of history values **less than or equal to**
    ``current_width`` — ``count(h <= current) / len(history)``. Ties therefore
    count toward the current width (deterministic: equal widths never score 0,
    and the smallest possible width scores ``1/len``, not 0). Higher percentile
    = a wider band relative to this model's own recent forecasts = *more*
    uncertainty, matching P1-2's ``"terminal 80 % band is at the 62nd
    percentile of your last 200 forecasts"`` semantics.

    Returns ``None`` when either input is unusable (``current_width`` is
    ``None``, or ``history`` is empty/contains a non-finite value), so callers
    fall back to the LLM's self-reported value rather than inventing a number.
    """
    if current_width is None:
        return None
    usable = [value for value in history if math.isfinite(value)]
    if not usable:
        return None
    at_or_below = sum(1 for value in usable if value <= current_width)
    return at_or_below / len(usable)


def build_forecast_summary(result: ForecastResult, max_steps: int = 12) -> str:
    """Render the forecast payload the LLM interprets (pure).

    On a failed result the summary names the error code so the transcript is
    explicit — the caller maps this node to max uncertainty without an LLM
    call (see :func:`run_forecast`).
    """
    if not result.success:
        return (
            f"TimesFM inference failed (error={result.error_code or 'forecast-error'}). "
            "No point forecast, no quantile bands. Report maximum uncertainty."
        )
    last_gold, last_dxy = result.last_closes
    steps = min(max_steps, result.horizon_bars)
    lines = [
        f"model={result.model_id} horizon={result.horizon_bars} M15 bars (showing first {steps}).",
        f"last closes: XAU={last_gold:.2f} DXY={last_dxy:.2f}.",
    ]
    if result.point is not None:
        gold_path = ", ".join(f"{v:.2f}" for v in result.point[0][:steps])
        dxy_path = ", ".join(f"{v:.2f}" for v in result.point[1][:steps])
        lines.append(f"XAU point path: {gold_path}.")
        lines.append(f"DXY point path: {dxy_path}.")
    ordered = sorted(result.quantiles)
    if ordered:
        lo_lvl, hi_lvl = ordered[0], ordered[-1]
        lo_full = result.quantiles[lo_lvl][0]
        hi_full = result.quantiles[hi_lvl][0]
        lo_path = lo_full[:steps]
        hi_path = hi_full[:steps]
        lo_str = ", ".join(f"{v:.2f}" for v in lo_path)
        hi_str = ", ".join(f"{v:.2f}" for v in hi_path)
        lines.append(f"XAU quantile-{lo_lvl:g} path: {lo_str}.")
        lines.append(f"XAU quantile-{hi_lvl:g} path: {hi_str}.")
        terminal = terminal_band_width(result)
        spreads = [abs(hi - lo) for hi, lo in zip(hi_full, lo_full, strict=True)]
        band_bits: list[str] = []
        if terminal is not None:
            band_bits.append(f"terminal 80% band = {terminal:.2f} pts at bar {result.horizon_bars}")
        if spreads:
            mean_spread = sum(spreads) / len(spreads)
            band_bits.append(f"mean per-bar spread = {mean_spread:.2f} pts")
        if band_bits:
            lines.append(
                f"XAU band (computed, not summed): {'; '.join(band_bits)}. "
                "Judge conviction from these spreads; wider = lower conviction."
            )
    return "\n".join(lines)


def _unavailable(
    user: str, model: str, prompt_version: str, error_code: str, detail: str
) -> AnalystResult:
    return AnalystResult(
        output=None,
        error_code=error_code,
        step=StepRecord(
            agent="forecast",
            input_hash=sha256_hex(user),
            output={"error": detail},
            model=model,
            prompt_version=prompt_version,
            latency_ms=0.0,
            prompt_tokens=0,
            completion_tokens=0,
            cost_usd=0.0,
            error_code=error_code,
            timestamp_ms=now_ms(),
        ),
    )


async def run_forecast(
    result: ForecastResult,
    llm: LLMClient,
    llm_config: AgentLLMConfig,
    config: ForecastNodeConfig | None = None,
    *,
    tools: ToolExecutor | None = None,
    bias: str | None = None,
) -> AnalystResult:
    """Run the Forecast node over an injected ``ForecastResult``.

    ``bias`` is the detector's H4 bias (setup vocabulary: ``bullish``/``bearish``/
    ``neutral``; the agent also accepts ``long``/``short`` aliases). When given,
    it is threaded into the prompt so the "never override a contrary H4 bias"
    instruction is actionable instead of dead reference.

    Wave 5 (plan §5 C2): the model must call ``calculate_expected_move_pct``
    via :meth:`chat_with_tools`; ``tools`` defaults to a local
    :class:`CalcToolExecutor` so the tool works with no network. Legacy LLM
    clients without ``chat_with_tools`` fall back to single-shot ``chat_json``.
    After parsing, ``expected_move_pct`` is validated against the deterministic
    recompute and overridden (flagged ``move_pct_corrected``) on drift.

    P1-2: ``uncertainty`` is likewise made *computed, not LLM-invented*. When
    ``result.band_width_history`` carries the model's own recent terminal band
    widths, the LLM value is replaced by the percentile of the current terminal
    band within that history (see :func:`band_width_percentile`) and the step
    output records ``uncertainty_source="computed-band-percentile"`` plus the
    raw ``llm_uncertainty`` and ``band_width_percentile``. With no usable
    history (empty tuple, or no measurable band) the LLM value stands with
    ``uncertainty_source="llm"`` — a missing DB read must never crash a run.
    """
    resolved = config if config is not None else ForecastNodeConfig()
    summary = build_forecast_summary(result, resolved.summary_steps)
    system, user = build_forecast_prompt(summary, bias=bias)
    if not result.success:
        error_code = result.error_code or "forecast-error"
        degraded = ForecastOutput(
            direction="flat",
            expected_move_pct=0.0,
            uncertainty=1.0,
            rationale=f"TimesFM {error_code}; no forecast available, maximum uncertainty.",
        )
        payload: dict[str, Any] = asdict(degraded)
        return AnalystResult(
            output=degraded,
            error_code=None,
            step=StepRecord(
                agent="forecast",
                input_hash=sha256_hex(user),
                output={**payload, "forecastDegraded": True},
                model=result.model_id,
                prompt_version=llm_config.prompt_version,
                latency_ms=result.latency_ms,
                prompt_tokens=0,
                completion_tokens=0,
                cost_usd=0.0,
                error_code=error_code,
                timestamp_ms=now_ms(),
            ),
        )
    model = llm_config.model_for("forecast")
    executor: ToolExecutor = tools if tools is not None else CalcToolExecutor()
    try:
        chat_with_tools = getattr(llm, "chat_with_tools", None)
        if callable(chat_with_tools):
            chat = await chat_with_tools(
                "forecast",
                system,
                user,
                tools=FORECAST_TOOL_SPECS,
                execute=executor.execute,
                max_iters=resolved.max_tool_iters,
            )
        else:
            chat = await llm.chat_json("forecast", system, user)
    except LLMError as exc:
        return _unavailable(user, model, llm_config.prompt_version, exc.code, str(exc))
    except MalformedResponse as exc:
        return _unavailable(user, model, llm_config.prompt_version, "malformed", str(exc))
    except Exception as exc:  # noqa: BLE001 -- transport surprises degrade, never leak
        return _unavailable(user, model, llm_config.prompt_version, "transport-error", str(exc))
    try:
        output, _dropped = parse_forecast(chat.raw)
    except MalformedResponse as exc:
        return _unavailable(user, chat.model, llm_config.prompt_version, "malformed", str(exc))
    llm_pct = output.expected_move_pct
    try:
        last_close = result.last_closes[0]
        point_last = result.point[0][-1] if result.point is not None else last_close
        truth = compute_expected_move_pct(last_close, point_last)
    except (IndexError, TypeError):
        truth = llm_pct
    corrected = abs(llm_pct - truth) > 1e-6
    if corrected:
        output = replace(output, expected_move_pct=truth)
    llm_uncertainty = output.uncertainty
    band_pct = band_width_percentile(terminal_band_width(result), result.band_width_history)
    if band_pct is not None:
        output = replace(output, uncertainty=band_pct)
    records = list(getattr(chat, "tool_calls", ()) or ())
    tool_calls = [
        {
            "name": record.name,
            "args": record.args,
            "preview": record.result_preview,
            "latency": record.latency_ms,
        }
        for record in records
    ]
    parsed: dict[str, Any] = asdict(output)
    parsed.update(
        {
            "move_pct_source": "deterministic-fallback" if corrected else "tool",
            "llm_move_pct": llm_pct,
            "move_pct_corrected": corrected,
            "uncertainty_source": "computed-band-percentile" if band_pct is not None else "llm",
            "llm_uncertainty": llm_uncertainty,
            "band_width_percentile": band_pct,
            "tool_calls": tool_calls,
        }
    )
    return AnalystResult(
        output=output,
        error_code=None,
        step=StepRecord(
            agent="forecast",
            input_hash=sha256_hex(user),
            output=parsed,
            model=chat.model,
            prompt_version=llm_config.prompt_version,
            latency_ms=chat.latency_ms,
            prompt_tokens=chat.prompt_tokens,
            completion_tokens=chat.completion_tokens,
            cost_usd=llm_config.cost_usd(chat.model, chat.prompt_tokens, chat.completion_tokens),
            error_code=None,
            timestamp_ms=now_ms(),
            cost_usd_actual=getattr(chat, "cost_usd_actual", None),
            cost_source=getattr(chat, "cost_source", "missing"),
            generation_id=getattr(chat, "generation_id", None),
        ),
    )


__all__ = [
    "ForecastNodeConfig",
    "band_width_percentile",
    "build_forecast_summary",
    "compute_expected_move_pct",
    "run_forecast",
    "terminal_band_width",
]
