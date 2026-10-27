"""Persist every detector-only setup decision and link its trade outcome.

The scheduler records one decision row per M15 scan (setup, skip, gate veto,
fill). ``detector_only`` writes no ``agent_logs``, so this is the per-setup
audit trail and the future ML feature feed. Writes are fail-open: a Mongo
failure is logged and never breaks the live loop.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from app.db.models import DecisionDoc
from app.logging_setup import log_extra
from app.timeutil import epoch_ms_to_utc

logger = logging.getLogger(__name__)


class DecisionLog:
    """Fail-open writer over a :class:`DecisionRepository`-shaped sink."""

    def __init__(self, repository: Any) -> None:
        self._repository = repository

    async def record(
        self,
        *,
        cycle: int,
        timestamp_ms: int,
        setup_id: str | None,
        reason: str,
        gate: str | None = None,
        detail: str | None = None,
        context: Mapping[str, Any] | None = None,
        judge: Mapping[str, Any] | None = None,
    ) -> None:
        """Upsert one scan decision; a write failure never reaches the caller."""
        ctx = context or {}
        entry_judge = judge or {}
        # A duplicate scan must not overwrite the original setup's fill/outcome
        # row; keep it as a separate audit event with a synthetic id.
        if reason == "setup-duplicate" and setup_id is not None:
            setup_id = f"{setup_id}@dup@{timestamp_ms}"
        trigger_token = ctx.get("trigger_ms")
        synthetic = (
            f"scan@{int(trigger_token)}"
            if isinstance(trigger_token, (int, float)) and not isinstance(trigger_token, bool)
            else f"scan@{timestamp_ms}"
        )
        try:
            doc = DecisionDoc(
                setupId=setup_id or synthetic,
                triggeredAt=timestamp_ms,
                ts=epoch_ms_to_utc(timestamp_ms),
                symbol=str(ctx.get("symbol", "")),
                timeframe=str(ctx.get("timeframe", "M15")),
                cycle=cycle,
                reason=reason,
                gate=gate,
                detail=detail,
                bias=ctx.get("bias"),
                direction=ctx.get("direction"),
                triggerPrice=ctx.get("trigger_price"),
                atr=ctx.get("atr"),
                session=ctx.get("session"),
                regime=ctx.get("regime"),
                distanceFromExtremeAtr=ctx.get("distance_from_extreme_atr"),
                rsi=ctx.get("rsi"),
                touchedLevel=ctx.get("touchedLevel"),
                traded=bool(ctx.get("traded", False)),
                tradeId=ctx.get("trade_id"),
                entryJudgeMode=entry_judge.get("mode"),
                entryJudgeDirection=entry_judge.get("direction"),
                entryJudgeConfidence=entry_judge.get("confidence"),
                entryJudgeReason=entry_judge.get("reason"),
                entryJudgeModel=entry_judge.get("model"),
                entryJudgePromptHash=entry_judge.get("promptHash"),
            )
            await self._repository.upsert(doc)
        except Exception:
            logger.warning(
                "Decision log write failed; continuing",
                extra=log_extra(cycle=cycle, setup_id=setup_id, reason=reason),
                exc_info=True,
            )

    async def link_outcome(
        self,
        setup_id: str,
        *,
        trade_id: str,
        outcome: str,
        r_multiple: float,
        mfe: float,
        mae: float,
        close_reason: str | None = None,
        time_stop_bars: int | None = None,
        time_stop_r: float | None = None,
        jev_hold_probability: float | None = None,
    ) -> None:
        """Attach the closed trade's outcome to its decision row; fail-open."""
        try:
            await self._repository.link_outcome(
                setup_id,
                trade_id=trade_id,
                outcome=outcome,
                r_multiple=r_multiple,
                mfe=mfe,
                mae=mae,
                close_reason=close_reason,
                time_stop_bars=time_stop_bars,
                time_stop_r=time_stop_r,
                jev_hold_probability=jev_hold_probability,
            )
        except Exception:
            logger.warning(
                "Decision outcome link failed; continuing",
                extra=log_extra(ticket=trade_id, setup_id=setup_id),
                exc_info=True,
            )


__all__ = ["DecisionLog"]
