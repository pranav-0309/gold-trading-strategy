"""LiveExecutor: pre-flight checks + order placement + fill polling + apply."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from mrg.config import Settings
from mrg.data.oanda_client import OandaClient
from mrg.models import AuditLog, LiveOrder, Position
from mrg.settings import get_setting, set_setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class PreFlightResult:
    ok: bool
    reason: Optional[str] = None
    extra: Optional[dict] = None


class LiveExecutor:
    def __init__(self, db: Session, oanda: OandaClient, settings: Settings) -> None:
        self.db = db
        self.oanda = oanda
        self.settings = settings

    async def pre_flight_checks(self, *, instrument: str, units: int) -> PreFlightResult:
        # 1. Kill switch — silent (no audit log per spec §3.3 step 1)
        if get_setting(self.db, "kill_switch_state", default="OFF") != "OFF":
            return PreFlightResult(ok=False, reason="kill_switch_on")

        # 4-7. Daily/weekly/monthly loss + trailing DD circuit breakers.
        from mrg.live.daily_pnl import (
            compute_daily_pnl,
            compute_month_pnl,
            compute_trailing_30d_dd,
            compute_week_pnl,
        )

        starting_equity = self._starting_equity()
        today = datetime.now(UTC).date()
        daily = compute_daily_pnl(self.db, today=today)
        if daily <= -0.02 * starting_equity:
            return PreFlightResult(ok=False, reason="daily_loss_cap")
        weekly = compute_week_pnl(self.db, today=today)
        if weekly <= -0.05 * starting_equity:
            return PreFlightResult(ok=False, reason="weekly_loss_cap")
        monthly = compute_month_pnl(self.db, today=today)
        if monthly <= -0.08 * starting_equity:
            return PreFlightResult(ok=False, reason="monthly_loss_cap")
        dd = compute_trailing_30d_dd(self.db, today=today)
        if dd >= 0.10 * starting_equity:
            return PreFlightResult(ok=False, reason="trailing_30d_dd")

        # 8. Shadow mode cap
        from mrg.live.daily_pnl import check_shadow_cap

        shadow = check_shadow_cap(self.db, today=today)
        if not shadow.ok:
            import asyncio as _aio
            _aio.create_task(self._auto_flatten_shadow())
            return PreFlightResult(
                ok=False, reason="shadow_cap_hit",
                extra={"total": shadow.total, "cap": shadow.cap},
            )

        # 9. Max units cap
        cap = int(get_setting(self.db, "max_units_cap", default="100"))
        open_units = sum(
            p.remaining_units for p in self.db.query(Position).filter(
                Position.closed_at.is_(None), Position.mode == "live",
            ).all()
        )
        if open_units + units > cap:
            return PreFlightResult(ok=False, reason="max_units_cap")

        # 10. Duplicate order — any SUBMITTED/PENDING live_orders in last 60s
        cutoff_iso = (datetime.now(UTC) - timedelta(seconds=60)).isoformat()
        recent = self.db.query(LiveOrder).filter(
            LiveOrder.instrument == instrument,
            LiveOrder.status.in_(["PENDING", "SUBMITTED"]),
            LiveOrder.created_at >= cutoff_iso,
        ).first()
        if recent is not None:
            return PreFlightResult(ok=False, reason="duplicate_order")

        return PreFlightResult(ok=True)

    def _starting_equity(self) -> float:
        return float(self.settings.paper_initial_capital)

    def _log_warning(self, event: str, ctx: dict) -> None:
        self.db.add(AuditLog(
            timestamp=_now_iso(), component="LIVE", level="WARNING",
            message=event, context_json=json.dumps(ctx),
        ))
        self.db.commit()

    async def _auto_flatten_shadow(self) -> None:
        from mrg.live.killswitch import pull_kill_switch
        await pull_kill_switch(self.db, self.oanda, reason="SHADOW_CAP_HIT")

    # place_pending_fill, poll_fill, apply_fill implemented in Tasks 10-11.
    async def place_pending_fill(self, pending_fill):  # type: ignore[no-untyped-def]
        raise NotImplementedError

    async def poll_fill(self, live_order: LiveOrder, timeout_s: float = 30.0) -> LiveOrder:
        raise NotImplementedError

    def apply_fill(self, live_order: LiveOrder) -> None:
        raise NotImplementedError


def _serialize_live_order(lo: LiveOrder) -> dict:
    return {
        "id": lo.id, "pending_fill_id": lo.pending_fill_id,
        "instrument": lo.instrument, "side": lo.side, "type": lo.type,
        "units": lo.units,
        "expected_fill_price": lo.expected_fill_price,
        "actual_fill_price": lo.actual_fill_price,
        "oanda_order_id": lo.oanda_order_id,
        "oanda_trade_id": lo.oanda_trade_id,
        "status": lo.status, "placed_at": lo.placed_at, "fill_ts": lo.fill_ts,
        "error_message": lo.error_message, "created_at": lo.created_at,
    }
