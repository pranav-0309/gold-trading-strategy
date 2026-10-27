"""08:30 entry judge for the session-transition strategy.

The judge decides the SIDE only — never size, stop or target — from the causal
pre-entry state of :func:`build_entry_state`. Any failure returns ``None`` so the
caller skips the day instead of trading a default side. Pinned model and hashed
prompt keep every answer re-derivable (plan §6.2).
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

import httpx

from app.broker.base import Bar
from app.live.exit_judge import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    DEFAULT_TIMEOUT_S,
    INPUT_PRICE_PER_M,
    post_systemone,
)
from app.timeutil import as_utc

logger = logging.getLogger(__name__)

EntryAction = Literal["long", "short", "no_trade"]

ENTRY_QUESTIONS: dict[str, Any] = {
    "direction": {
        "type": "choice",
        "instructions": (
            "A session-transition entry is being considered for XAUUSD: a fixed-pip "
            "take-profit, a fixed-pip stop-loss and a fixed time exit, whichever comes "
            "first. From this pre-entry state alone, which side should be opened now?"
        ),
        "criteria": {
            "long": "The take-profit is more likely to be reached before the stop-loss.",
            "short": "The stop-loss on the short side is more likely, i.e. price falls.",
            "no_trade": "Neither side has an edge; skip the day.",
        },
    }
}


def entry_prompt_hash(model: str) -> str:
    """Hash the pinned prompt plus the model so the answer is re-derivable."""
    payload = json.dumps({"questions": ENTRY_QUESTIONS, "model": model}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


_M5_SECONDS = 300
_RECENT_BARS = 12


@dataclass(frozen=True, slots=True)
class EntryDecision:
    """One typed Jev entry answer (side only)."""

    action: EntryAction
    confidence: float
    reason: str
    model: str
    prompt_hash: str
    latency_ms: float
    cost_usd: float
    input_tokens: int = 0


class EntryJudge(Protocol):
    """One async judge call returning a typed side or None."""

    async def decide(self, state: Mapping[str, Any]) -> EntryDecision | None:
        """Evaluate ``state`` and return its typed entry decision."""
        ...


class JevEntryJudge:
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

    async def decide(self, state: Mapping[str, Any]) -> EntryDecision | None:
        """Call ``/v1/systemone``; any failure returns None (skip the day)."""
        if not self._api_key:
            return None
        payload = {
            "state": dict(state),
            "model": self._model,
            "questions": ENTRY_QUESTIONS,
        }
        started = time.perf_counter()
        body = await post_systemone(
            api_key=self._api_key,
            base_url=self._base_url,
            model=self._model,
            timeout_s=self._timeout_s,
            payload=payload,
            transport=self._transport,
            log_label="Jev entry judge",
        )
        if body is None:
            return None
        try:
            answers = body.get("answers") or {}
            direction = answers.get("direction") or {}
            choice = direction.get("choice")
            if choice not in ("long", "short", "no_trade"):
                return None
            reason = direction.get("reason", direction.get("rationale", ""))
            usage = body.get("usage") or {}
            input_tokens = float(usage.get("input_tokens", 0) or 0)
            return EntryDecision(
                action=choice,
                confidence=float(direction.get("confidence", 0.0)),
                reason=reason if isinstance(reason, str) else "",
                model=str(body.get("model", self._model)),
                prompt_hash=entry_prompt_hash(self._model),
                latency_ms=(time.perf_counter() - started) * 1000.0,
                cost_usd=input_tokens * INPUT_PRICE_PER_M / 1_000_000.0,
                input_tokens=int(input_tokens),
            )
        except Exception:
            logger.warning("Jev entry judge response malformed", exc_info=True)
            return None


def build_entry_judge(settings: Any) -> JevEntryJudge | None:
    """Build the 08:30 entry judge when the existing gateway key is present."""
    key = getattr(settings, "ai_gateway_api_key", None) or getattr(
        settings, "openrouter_api_key", None
    )
    if not key:
        logger.warning("Jev entry judge disabled: no AI_GATEWAY_API_KEY")
        return None
    return JevEntryJudge(
        api_key=str(key),
        base_url=str(getattr(settings, "exit_judge_base_url", DEFAULT_BASE_URL)),
        model=str(getattr(settings, "exit_judge_model", DEFAULT_MODEL)),
        timeout_s=float(getattr(settings, "exit_judge_timeout_s", DEFAULT_TIMEOUT_S)),
    )


def _return_over(closes: list[float], back: int) -> float | None:
    if len(closes) <= back:
        return None
    return closes[-1] - closes[-1 - back]


def build_entry_state(
    *,
    symbol: str,
    bars_m5: Sequence[Bar],
    atr: float,
    mid: float,
    entry_ts_utc: datetime,
    exit_ts_utc: datetime,
) -> dict[str, Any]:
    """Causal pre-entry state for the 08:30 judge (pure, no IO).

    Only bars fully closed at ``entry_ts_utc`` are used: never a forming or
    future bar, because the state must be knowable at the entry instant.
    """
    entry = as_utc(entry_ts_utc)
    exit_at = as_utc(exit_ts_utc)
    entry_epoch = int(entry.timestamp())
    closed = [bar for bar in bars_m5 if bar.time + _M5_SECONDS <= entry_epoch]
    closes = [bar.close for bar in closed]
    range_high = max((bar.high for bar in closed), default=None)
    range_low = min((bar.low for bar in closed), default=None)
    range_position: float | None = None
    if range_high is not None and range_low is not None and range_high > range_low:
        range_position = (closes[-1] - range_low) / (range_high - range_low)
    return {
        "symbol": symbol,
        "current_price": mid,
        "atr": atr,
        "atr_pct_of_price": atr / mid if mid > 0 else None,
        "minutes_to_exit": int((exit_at - entry).total_seconds() // 60),
        "entry_time_utc": entry.isoformat(),
        "exit_time_utc": exit_at.isoformat(),
        "day_of_week": entry.strftime("%A"),
        "net_change": closes[-1] - closes[0] if closes else None,
        "range_high": range_high,
        "range_low": range_low,
        "range_position": range_position,
        "ret_1h": _return_over(closes, _RECENT_BARS),
        "ret_4h": _return_over(closes, 48),
        "recent_bars": [
            {"t": bar.time, "o": bar.open, "h": bar.high, "l": bar.low, "c": bar.close}
            for bar in closed[-_RECENT_BARS:]
        ],
    }


__all__ = [
    "ENTRY_QUESTIONS",
    "EntryAction",
    "EntryDecision",
    "EntryJudge",
    "JevEntryJudge",
    "build_entry_judge",
    "build_entry_state",
    "entry_prompt_hash",
]
