"""Bounded Jev exit judge (TypeSafe System One, pinned model).

The judge may close early, hold, or extend, but never changes lots/SL/TP and is
bounded by ``ExitBounds``. Every call returns a typed decision or ``None``
(fallback); no prose is parsed. The API is the TypeSafe-compatible endpoint on
the Vercel AI Gateway (``POST /v1/systemone``).
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import httpx

from app.broker.base import Bar
from app.logging_setup import log_extra
from app.risk.session import session_for_timestamp
from app.strategy.indicators import atr, rsi

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://ai-gateway.vercel.sh/typesafe"
DEFAULT_MODEL = "typesafe-ai/jev-1.14.0"
DEFAULT_TIMEOUT_S = 2.0
#: TypeSafe input price (USD per 1M input tokens); output is free.
INPUT_PRICE_PER_M = 0.042

ExitAction = Literal["close_now", "hold_to_tp", "extend"]
JudgeResult = Literal["close", "hold", "fallback"]


@dataclass(frozen=True, slots=True)
class ExitDecision:
    """One typed Jev answer set."""

    action: ExitAction
    confidence: float
    hold_probability: float
    close_probability: float
    extend_probability: float
    model: str
    latency_ms: float
    cost_usd: float
    input_tokens: int = 0


@dataclass(frozen=True, slots=True)
class ExitBounds:
    """Hard live bounds from the plan (§8.4)."""

    base_bars: int = 16
    min_bars: int = 2
    max_bars: int = 32
    loss_grace_bars: int = 8
    profit_floor_r: float = 0.25
    loss_floor_r: float = -0.5
    hold_threshold: float = 0.65
    close_threshold: float = 0.65


class ExitJudge(Protocol):
    """One async judge call returning a typed decision or None."""

    async def decide(self, state: Mapping[str, Any]) -> ExitDecision | None:
        """Evaluate ``state`` and return its typed exit decision."""
        ...


async def post_systemone(
    *,
    api_key: str | None,
    base_url: str,
    model: str,
    timeout_s: float,
    payload: Mapping[str, Any],
    transport: httpx.AsyncBaseTransport | None = None,
    log_label: str = "Jev exit judge",
) -> dict[str, Any] | None:
    """POST one fully built payload to ``/v1/systemone``; any failure returns None."""
    if not api_key:
        return None
    try:
        async with httpx.AsyncClient(timeout=timeout_s, transport=transport) as client:
            response = await client.post(
                f"{base_url.rstrip('/')}/v1/systemone",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
    except Exception as exc:
        logger.warning(
            f"{log_label} call failed",
            extra=log_extra(error=type(exc).__name__, model=model),
            exc_info=True,
        )
        return None
    if response.status_code != 200:
        logger.warning(
            f"{log_label} HTTP error",
            extra=log_extra(status=response.status_code, model=model),
        )
        return None
    try:
        body = response.json()
    except Exception:
        logger.warning(f"{log_label} response malformed", exc_info=True)
        return None
    return body if isinstance(body, dict) else None


class JevExitJudge:
    """HTTP client for TypeSafe System One through the Vercel AI Gateway."""

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str = DEFAULT_BASE_URL,
        model: str = DEFAULT_MODEL,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout_s = timeout_s
        self._transport = transport

    async def decide(self, state: Mapping[str, Any]) -> ExitDecision | None:
        """Call ``/v1/systemone``; any failure returns None (deterministic fallback)."""
        if not self._api_key:
            return None
        payload = {
            "state": dict(state),
            "model": self._model,
            "questions": {
                "hold": {
                    "type": "noul",
                    "instructions": (
                        "Will this position reach its take-profit before its "
                        "stop-loss over the next 16 M15 bars?"
                    ),
                    "criteria": {
                        "true": "The take-profit is more likely than the stop-loss.",
                        "false": "The stop-loss is more likely than the take-profit.",
                    },
                },
                "action": {
                    "type": "choice",
                    "instructions": "What should the exit manager do with this position now?",
                    "criteria": {
                        "close_now": "Close the position at the current market price.",
                        "hold_to_tp": "Keep the current stop-loss and take-profit and hold.",
                        "extend": "Hold beyond the base time stop, within the hard cap.",
                    },
                },
            },
        }
        started = time.perf_counter()
        body = await post_systemone(
            api_key=self._api_key,
            base_url=self._base_url,
            model=self._model,
            timeout_s=self._timeout_s,
            payload=payload,
            transport=self._transport,
        )
        if body is None:
            return None
        try:
            answers = body.get("answers") or {}
            hold = answers.get("hold") or {}
            action = answers.get("action") or {}
            choice = action.get("choice")
            if choice not in ("close_now", "hold_to_tp", "extend"):
                return None
            probabilities = action.get("probabilities") or {}
            usage = body.get("usage") or {}
            input_tokens = float(usage.get("input_tokens", 0) or 0)
            return ExitDecision(
                action=choice,
                confidence=float(action.get("confidence", 0.0)),
                hold_probability=float(hold.get("noul", 0.0)),
                close_probability=float(probabilities.get("close_now", 0.0)),
                extend_probability=float(probabilities.get("extend", 0.0)),
                model=str(body.get("model", self._model)),
                latency_ms=(time.perf_counter() - started) * 1000.0,
                cost_usd=input_tokens * INPUT_PRICE_PER_M / 1_000_000.0,
                input_tokens=int(input_tokens),
            )
        except Exception:
            logger.warning("Jev exit judge response malformed", exc_info=True)
            return None


def build_exit_judge(settings: Any) -> JevExitJudge | None:
    """Build the live judge when the existing gateway key is present."""
    key = getattr(settings, "ai_gateway_api_key", None) or getattr(
        settings, "openrouter_api_key", None
    )
    if not key:
        logger.warning("Jev exit judge disabled: no AI_GATEWAY_API_KEY")
        return None
    return JevExitJudge(
        api_key=str(key),
        base_url=str(getattr(settings, "exit_judge_base_url", DEFAULT_BASE_URL)),
        model=str(getattr(settings, "exit_judge_model", DEFAULT_MODEL)),
        timeout_s=float(getattr(settings, "exit_judge_timeout_s", DEFAULT_TIMEOUT_S)),
    )


def _entry_sl(leg: Mapping[str, Any]) -> float | None:
    direct = leg.get("initialSl", leg.get("initial_sl"))
    if isinstance(direct, (int, float)) and not isinstance(direct, bool):
        return float(direct)
    events = leg.get("lifecycle")
    if isinstance(events, list):
        for event in events:
            if isinstance(event, Mapping) and event.get("kind") in ("open", "adopt"):
                sl = event.get("sl")
                if isinstance(sl, (int, float)) and not isinstance(sl, bool):
                    return float(sl)
    fallback = leg.get("sl")
    if isinstance(fallback, (int, float)) and not isinstance(fallback, bool):
        return float(fallback)
    return None


def _num(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def build_state(
    *,
    leg: Mapping[str, Any],
    current_price: float,
    bars: Sequence[Bar],
    bars_held: int,
    time_stop_bars: int | None,
    now_ms: int,
    spread: float = 0.0,
) -> dict[str, Any]:
    """Compact causal state: price, R, indicators, session, recent bars."""
    direction = "short" if leg.get("direction") == "short" else "long"
    entry = _num(leg.get("entry")) or 0.0
    sl = _entry_sl(leg)
    risk = abs(entry - sl) if sl is not None and entry > 0 else 0.0
    r_now = None
    if risk > 0:
        r_now = (
            (current_price - entry) / risk
            if direction == "long"
            else (entry - current_price) / risk
        )
    excursion = _num(leg.get("excursion")) or entry
    mfe_r = None
    if risk > 0:
        mfe_r = (excursion - entry) / risk if direction == "long" else (entry - excursion) / risk
    mae_r = None
    if bars and risk > 0:
        if direction == "long":
            mae_r = (entry - min(bar.low for bar in bars)) / risk
        else:
            mae_r = (max(bar.high for bar in bars) - entry) / risk
    tp = _num(leg.get("tp"))
    tp_r = None
    if tp is not None and risk > 0:
        tp_r = (tp - entry) / risk if direction == "long" else (entry - tp) / risk
    closes = [bar.close for bar in bars]
    atr_value = None
    rsi_value = None
    if len(bars) >= 15:
        atr_value = atr(bars, 14)[-1]
        rsi_value = rsi(closes, 14)[-1]
    session = session_for_timestamp(now_ms)
    moment_minutes = (now_ms // 60_000) % (24 * 60)
    session_ends = {"asian": 8 * 60, "london": 13 * 60, "newyork": 21 * 60, "rollover": 22 * 60}
    end_minutes = session_ends.get(session, 24 * 60)
    minutes_to_close = (end_minutes - moment_minutes) % (24 * 60)
    recent = [
        {
            "t": bar.time,
            "o": bar.open,
            "h": bar.high,
            "l": bar.low,
            "c": bar.close,
        }
        for bar in bars[-4:]
    ]
    entry_atr = _num(leg.get("entryAtr"))
    risk_inputs = leg.get("riskInputs")
    if entry_atr is None and isinstance(risk_inputs, Mapping):
        entry_atr = _num(risk_inputs.get("atr"))
    return {
        "symbol": str(leg.get("symbol", "")),
        "direction": direction,
        "entry": entry,
        "current_price": current_price,
        "r_now": r_now,
        "mfe_r": mfe_r,
        "mae_r": mae_r,
        "bars_held": bars_held,
        "time_stop_bars": time_stop_bars,
        "tp_r": tp_r,
        "sl_r": -1.0,
        "atr": atr_value if atr_value is not None else entry_atr,
        "atr_percentile": None,
        "rsi14": rsi_value,
        "h4_bias": None,
        "h1_trend": None,
        "regime": None,
        "session": session,
        "minutes_to_session_close": minutes_to_close,
        "calendar_window": None,
        "spread": spread,
        "recent_bars": recent,
    }


def apply_decision(
    decision: ExitDecision | None,
    *,
    bars_held: int,
    r_now: float | None,
    bounds: ExitBounds,
) -> JudgeResult:
    """Apply the hard bounds to one Jev answer (pure, no IO)."""
    # The hard loss floor is a model-independent risk stop, applied from bar 1 even without a judge.
    if r_now is not None and r_now < bounds.loss_floor_r:
        return "close"
    if decision is None:
        return "fallback"
    if bars_held >= bounds.max_bars:
        return "close"
    if bars_held < bounds.min_bars:
        return "hold"
    if (
        r_now is not None
        and r_now < bounds.profit_floor_r
        and bars_held >= bounds.base_bars + bounds.loss_grace_bars
    ):
        return "close"
    if (
        decision.action == "close_now"
        and decision.close_probability >= bounds.close_threshold
        and decision.confidence >= bounds.close_threshold
    ):
        return "close"
    if (
        decision.action in ("hold_to_tp", "extend")
        and decision.hold_probability >= bounds.hold_threshold
        and decision.confidence >= bounds.hold_threshold
    ):
        return "hold"
    return "fallback"


def deterministic_action(
    *,
    bars_held: int,
    r_now: float | None,
    base_bars: int,
    extended_bars: int | None,
    hold_min_r: float | None,
    already_extended: bool,
) -> tuple[JudgeResult, bool]:
    """The conditional time stop used when Jev is off/shadow/unavailable."""
    if bars_held < base_bars:
        return ("hold", already_extended)
    if already_extended:
        if extended_bars is not None and bars_held >= extended_bars:
            return ("close", True)
        return ("hold", True)
    if (
        hold_min_r is not None
        and extended_bars is not None
        and r_now is not None
        and r_now >= hold_min_r
    ):
        return ("hold", True)
    return ("close", False)


__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_MODEL",
    "DEFAULT_TIMEOUT_S",
    "ExitAction",
    "ExitBounds",
    "ExitDecision",
    "ExitJudge",
    "JevExitJudge",
    "JudgeResult",
    "apply_decision",
    "build_exit_judge",
    "build_state",
    "deterministic_action",
    "post_systemone",
]
