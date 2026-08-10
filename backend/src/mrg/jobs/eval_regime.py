"""Background job: daily regime evaluation.

Runs 1x/day at 01:15 UAE (15 minutes after `ingest_daily` completes per
docs/STRATEGY.md §4 and docs/ARCHITECTURE.md §7). Reads the most recent
daily indicators, computes BULL/BEAR/MIXED, and stores the result in
`regime_state`. Hysteresis (2-day) is applied across evaluations.
"""
from __future__ import annotations

from datetime import date

from mrg.audit import write as audit
from mrg import db as db_module
from mrg.models import DailyIndicator, RegimeState
from mrg.strategy.regime import DailyIndicators, RegimeStateMachine
from mrg.utils import uae_today
from mrg.utils.logging import get_logger

log = get_logger("mrg.jobs.eval_regime")

HISTORY_DAYS = 60  # 50-day SMA + 20-day change + 5-day change + buffer
TIPS_HISTORY = 25  # 20-day change + buffer
VIX_HISTORY = 10   # 5-day change + buffer


def _series(db, indicator: str, days: int) -> list[tuple[date, float]]:
    rows = (
        db.query(DailyIndicator)
        .filter(DailyIndicator.indicator == indicator)
        .order_by(DailyIndicator.date.desc())
        .limit(days)
        .all()
    )
    return [(date.fromisoformat(r.date), r.value) for r in reversed(rows)]


def _store(db, target: date, ev, *, tips_value: float, dxy_value: float, vix_value: float) -> None:
    existing = db.query(RegimeState).filter_by(date=target.isoformat()).one_or_none()
    payload = dict(
        state=ev.state,
        tips_bullish=int(ev.tips_bullish),
        dxy_bullish=int(ev.dxy_bullish),
        vix_bullish=int(ev.vix_bullish),
        persistent_days=ev.persistent_days,
        tips_value=tips_value,
        dxy_value=dxy_value,
        dxy_sma=ev.dxy_50sma,
        vix_value=vix_value,
        vix_5d_change=ev.vix_5d_change,
        tips_20d_change=ev.tips_20d_change,
    )
    if existing is None:
        db.add(RegimeState(date=target.isoformat(), **payload))
    else:
        for k, v in payload.items():
            setattr(existing, k, v)
    db.commit()


_machine = RegimeStateMachine()


def reset_machine() -> None:
    """Test helper: clear the in-process hysteresis machine."""
    global _machine
    _machine = RegimeStateMachine()


def run(target_date: date | None = None, forced_state: str | None = None) -> None:
    """Compute the regime for `target_date` (defaults to today, UAE).

    `forced_state` is a test seam: when provided, skip the missing-data
    early-return and override the computed state for storage + the alert.
    """
    db = db_module.SessionLocal()
    target = target_date or uae_today()
    try:
        dxy_series = _series(db, "DXY", HISTORY_DAYS)
        tips_series = _series(db, "TIPS10Y", TIPS_HISTORY)
        vix_series = _series(db, "VIX", VIX_HISTORY)

        if forced_state is None and (not dxy_series or not vix_series):
            log.warning("eval_regime_skip_missing_data", has_dxy=bool(dxy_series), has_vix=bool(vix_series))
            audit(
                db,
                component="STRATEGY",
                level="WARNING",
                message="eval_regime_skip_missing_data",
                context={"has_dxy": bool(dxy_series), "has_vix": bool(vix_series)},
            )
            return

        # TIPS tolerated as missing (1-day FRED lag); pad with 0.0 to keep
        # the indicator neutral in that case.
        tips_value = tips_series[-1][1] if tips_series else 0.0
        tips_history = [v for _, v in tips_series] if tips_series else [0.0] * TIPS_HISTORY
        dxy_value = dxy_series[-1][1] if dxy_series else 0.0
        vix_value = vix_series[-1][1] if vix_series else 0.0

        indicators = DailyIndicators(
            date=target,
            tips_value=tips_value,
            tips_history=tips_history,
            dxy_value=dxy_value,
            dxy_history=[v for _, v in dxy_series] if dxy_series else [0.0] * HISTORY_DAYS,
            vix_value=vix_value,
            vix_history=[v for _, v in vix_series] if vix_series else [0.0] * VIX_HISTORY,
        )

        ev = _machine.step(indicators)
        if forced_state is not None:
            from dataclasses import replace
            ev = replace(ev, state=forced_state)
        _store(
            db,
            target,
            ev,
            tips_value=tips_value,
            dxy_value=dxy_value,
            vix_value=vix_value,
        )
        audit(
            db,
            component="STRATEGY",
            level="INFO",
            message="eval_regime_done",
            context={
                "state": ev.state,
                "date": target.isoformat(),
                "persistent_days": ev.persistent_days,
            },
        )
        log.info("eval_regime_done", state=ev.state, date=target.isoformat())

        # Phase 4: alert on regime change
        prev = (
            db.query(RegimeState)
            .filter(RegimeState.date < target.isoformat())
            .order_by(RegimeState.date.desc())
            .first()
        )
        prev_state = prev.state if prev else None
        new_state = ev.state

        if prev_state and prev_state != new_state:
            import asyncio
            from mrg.alerts import dispatcher
            asyncio.run(dispatcher.send("regime_change", {
                "from_state": prev_state,
                "to_state": new_state,
                "date": target.isoformat(),
                "tips_value": tips_value,
                "dxy_value": dxy_value,
                "vix_value": vix_value,
                "persistent_days": ev.persistent_days,
            }))
    except Exception as exc:
        log.error("eval_regime_failed", error=str(exc))
        audit(
            db,
            component="STRATEGY",
            level="ERROR",
            message="eval_regime_failed",
            context={"error": str(exc)},
        )
    finally:
        db.close()
