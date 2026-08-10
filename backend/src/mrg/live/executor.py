"""LiveExecutor: pre-flight checks + order placement + fill polling + apply."""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from mrg.config import Settings
from mrg.data.oanda_client import OandaClient, OandaOrderResult
from mrg.events.bus import bus
from mrg.models import AuditLog, LiveOrder, PendingFill, Position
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
    async def place_pending_fill(self, pending_fill: PendingFill) -> LiveOrder:
        """Insert live_orders row, call OandaClient, update on response."""
        # 1. Pre-flight
        pf = await self.pre_flight_checks(
            instrument="XAU_USD", units=pending_fill.units,
        )
        if not pf.ok:
            lo = LiveOrder(
                id=str(uuid.uuid4()), pending_fill_id=pending_fill.id,
                instrument="XAU_USD", side=pending_fill.side,
                type=pending_fill.type, units=pending_fill.units,
                expected_fill_price=pending_fill.expected_fill_price,
                status="REJECTED", error_message=f"preflight:{pf.reason}",
                created_at=_now_iso(),
            )
            self.db.add(lo)
            pending_fill.fired_at = _now_iso()
            self.db.commit()
            # Phase 4: alert on order rejected
            try:
                from mrg.alerts import dispatcher
                await dispatcher.send("order_rejected", {
                    "live_order_id": lo.id,
                    "type": lo.type,
                    "side": lo.side,
                    "units": lo.units,
                    "instrument": lo.instrument,
                    "error_message": lo.error_message,
                    "preflight_reason": pf.reason,
                })
            except Exception:
                pass
            bus.publish("orders", {"order": _serialize_live_order(lo)})
            return lo

        # 2. Insert live_orders row (idempotency key)
        lo = LiveOrder(
            id=str(uuid.uuid4()), pending_fill_id=pending_fill.id,
            instrument="XAU_USD", side=pending_fill.side,
            type=pending_fill.type, units=pending_fill.units,
            expected_fill_price=pending_fill.expected_fill_price,
            status="PENDING", created_at=_now_iso(),
        )
        self.db.add(lo)
        self.db.commit()

        # 3. OANDA call
        try:
            result: OandaOrderResult = await self.oanda.place_order(
                instrument="XAU_USD", units=pending_fill.units,
                side=pending_fill.side, idempotency_key=lo.id,
                stop_loss_price=None,
            )
        except Exception as exc:
            from mrg.data.errors import OandaOrderError
            is_retryable = not isinstance(exc, OandaOrderError)
            lo.status = "PENDING" if is_retryable else "REJECTED"
            lo.error_message = str(exc)[:500]
            pending_fill.fired_at = _now_iso() if lo.status == "REJECTED" else None
            self.db.commit()
            # Phase 4: alert on order rejected (non-retryable only)
            if lo.status == "REJECTED":
                try:
                    from mrg.alerts import dispatcher
                    await dispatcher.send("order_rejected", {
                        "live_order_id": lo.id,
                        "type": lo.type,
                        "side": lo.side,
                        "units": lo.units,
                        "instrument": lo.instrument,
                        "error_message": lo.error_message,
                        "oanda_order_id": lo.oanda_order_id,
                    })
                except Exception:
                    pass
            bus.publish("orders", {"order": _serialize_live_order(lo)})
            return lo

        # 4. Update live_orders from OANDA response
        lo.status = result.status
        lo.oanda_order_id = result.order_id
        lo.oanda_trade_id = result.trade_id
        lo.actual_fill_price = result.fill_price
        lo.fill_ts = _now_iso() if result.status == "FILLED" else None
        lo.placed_at = _now_iso()
        pending_fill.fired_at = _now_iso() if result.status == "FILLED" else None
        self.db.commit()

        # 5. Apply fill if FILLED
        if lo.status == "FILLED":
            self.apply_fill(lo)
            self.db.commit()

        bus.publish("orders", {"order": _serialize_live_order(lo)})
        return lo

    async def poll_fill(self, live_order: LiveOrder, timeout_s: float = 30.0) -> LiveOrder:
        raise NotImplementedError

    def apply_fill(self, live_order: LiveOrder) -> None:
        from mrg.live.fill_apply import apply_filled_order
        apply_filled_order(self.db, live_order)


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
