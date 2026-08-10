"""Per-candle paper-trading runner.

The runner is invoked by the APScheduler `eval_signal` job. It:
  1. Hydrates state from DB
  2. Processes pending fills at this candle's open
  3. Evaluates the strategy engine (entry signal or position update)
  4. Persists results in a single transaction
  5. Publishes events on the bus

The function is idempotent given the same DB state and candle.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Optional, cast

from sqlalchemy.orm import Session

from mrg.models import (
    Candle,
    DailyIndicator,
    PaperState,
    PendingFill,
    Position,
    RegimeState,
    Trade,
)
from mrg.strategy import engine
from mrg.strategy.indicators import OHLCCandle, atr
from mrg.strategy.regime import RegimeEvaluation


@dataclass
class HydratedState:
    position: Position | None
    pending_fills: list[PendingFill]
    cash_balance: float
    last_regime: RegimeState | None
    candle_history: list[Candle]
    indicator_history: list[DailyIndicator]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _hydrate_state(db: Session) -> HydratedState:
    """Read the current state from the DB. Creates paper_state if missing."""
    open_position = db.query(Position).filter(Position.closed_at.is_(None)).first()
    pending_fills = db.query(PendingFill).filter(PendingFill.fired_at.is_(None)).all()

    state = db.query(PaperState).filter_by(id=1).first()
    if state is None:
        from mrg.config import get_settings

        settings = get_settings()
        now = _now_iso()
        state = PaperState(
            id=1, cash_balance=settings.paper_initial_capital,
            initial_capital=settings.paper_initial_capital,
            start_date=datetime.now(UTC).date().isoformat(),
            last_eval_at=now, last_updated_at=now,
        )
        db.add(state)
        db.commit()

    candle_history = (
        db.query(Candle)
        .filter(Candle.instrument == "XAU_USD", Candle.granularity == "H4")
        .order_by(Candle.timestamp.desc())
        .limit(200)
        .all()
    )
    candle_history.reverse()

    indicator_history = (
        db.query(DailyIndicator).order_by(DailyIndicator.date.desc()).limit(60).all()
    )
    indicator_history.reverse()

    last_regime = (
        db.query(RegimeState).order_by(RegimeState.date.desc()).first()
    )

    return HydratedState(
        position=open_position,
        pending_fills=pending_fills,
        cash_balance=state.cash_balance,
        last_regime=last_regime,
        candle_history=candle_history,
        indicator_history=indicator_history,
    )


def _process_pending_fills(
    db: Session,
    state: HydratedState,
    candle: Candle,
    slippage_dollars: float = 0.50,
    run_mode: str = "paper",
) -> tuple[Position | None, list, HydratedState]:
    """Apply pending fills scheduled at this candle's open.

    In paper mode: debit/credit cash, write positions/trades directly.
    In live mode: route each fill through LiveExecutor.place_pending_fill.
    """
    state.pending_fills = [
        f for f in state.pending_fills if f.schedule_ts == candle.timestamp
    ]
    if not state.pending_fills:
        return state.position, [], state

    if run_mode == "live":
        return _process_pending_fills_live(db, state, candle)

    now = _now_iso()
    new_trades: list[Trade] = []

    for fill in state.pending_fills:
        if fill.type == "ENTRY":
            entry_price = candle.open + slippage_dollars
            assert state.position is None, "ENTRY fill but position already open"
            new_pos = Position(
                id=str(uuid.uuid4()),
                opened_at=candle.timestamp,
                closed_at=None,
                side=fill.side,
                original_units=fill.units,
                remaining_units=fill.units,
                entry_price=entry_price,
                exit_price=None,
                initial_stop=entry_price - 50.0,
                current_stop=entry_price - 50.0,
                trim_count=0,
                realized_pnl=None,
                regime_at_entry=state.last_regime.state if state.last_regime else "UNKNOWN",
                regime_at_exit=None,
                run_id=None,
            )
            db.add(new_pos)
            state.position = new_pos
            state.cash_balance -= entry_price * fill.units
        elif fill.type in ("TRIM_1", "TRIM_2", "STOP", "TIME_EXIT", "REGIME_EXIT"):
            exit_price = candle.open - slippage_dollars
            assert state.position is not None
            units_to_close = min(fill.units, state.position.remaining_units)
            pnl = (exit_price - state.position.entry_price) * units_to_close
            state.cash_balance += exit_price * units_to_close
            trade = Trade(
                id=str(uuid.uuid4()),
                position_id=state.position.id,
                opened_at=state.position.opened_at,
                closed_at=candle.timestamp,
                side=state.position.side,
                units=units_to_close,
                entry_price=state.position.entry_price,
                exit_price=exit_price,
                pnl=pnl,
                fees=0.0,
                r_multiple=pnl / max(1.0, (state.position.entry_price - state.position.initial_stop) * units_to_close),
                regime_at_entry=state.position.regime_at_entry,
                regime_at_exit=state.last_regime.state if state.last_regime else "UNKNOWN",
                exit_reason=fill.type,
                run_id=None,
            )
            db.add(trade)
            new_trades.append(trade)
            state.position.remaining_units -= units_to_close
            if fill.type in ("STOP", "TIME_EXIT", "REGIME_EXIT") or state.position.remaining_units == 0:
                state.position.closed_at = candle.timestamp
                state.position.exit_price = exit_price
                state.position.regime_at_exit = state.last_regime.state if state.last_regime else "UNKNOWN"
                state.position = None
        fill.fired_at = now

    db.commit()
    return state.position, new_trades, state


def _next_candle_timestamp(candle: Candle) -> str:
    dt = datetime.fromisoformat(candle.timestamp.replace("Z", "+00:00"))
    return (dt + timedelta(hours=4)).isoformat().replace("+00:00", "Z")


def _evaluate_entry(
    db: Session,
    state: HydratedState,
    candle: Candle,
    mode: engine.Mode = "full",
    risk_pct: float = 0.01,
) -> tuple[dict | None, PendingFill | None]:
    if state.position is not None:
        return None, None

    regime_state = state.last_regime.state if state.last_regime else "MIXED"
    if regime_state == "BEAR":
        return None, None

    effective_risk_pct = risk_pct * (0.5 if regime_state == "MIXED" else 1.0)
    atr_value = atr(cast(list[OHLCCandle], state.candle_history)) if state.candle_history else 40.0
    if atr_value is None:
        atr_value = 40.0

    engine_regime = cast(RegimeEvaluation | None, state.last_regime)
    sizing_regime = cast(str | None, state.last_regime)
    engine_candle = engine.Candle(
        timestamp=datetime.fromisoformat(candle.timestamp.replace("Z", "+00:00")),
        open=candle.open,
        high=candle.high,
        low=candle.low,
        close=candle.close,
        volume=candle.volume,
    )
    engine_history = [
        engine.Candle(
            timestamp=datetime.fromisoformat(item.timestamp.replace("Z", "+00:00")),
            open=item.open,
            high=item.high,
            low=item.low,
            close=item.close,
            volume=item.volume,
        )
        for item in state.candle_history
    ]
    if not engine_history or engine_history[-1].timestamp != engine_candle.timestamp:
        engine_history.append(engine_candle)

    signal = engine.evaluate_signal(
        candle=engine_candle,
        candle_history=engine_history,
        regime=engine_regime,
        upcoming_events=[],
        mode=mode,
    )
    if signal is None:
        return None, None

    units = engine.compute_position_size(
        account_equity=state.cash_balance,
        atr=atr_value,
        regime=sizing_regime,
        mode=mode,
        risk_pct=effective_risk_pct,
    )
    if units == 0:
        return {
            "type": "ENTRY",
            "side": "LONG",
            "timestamp": candle.timestamp,
            "price": candle.close,
            "units": 0,
            "fired": False,
            "reason": "sizing_rejected_hard_floor",
        }, None

    next_ts = _next_candle_timestamp(candle)
    fill = PendingFill(
        id=str(uuid.uuid4()),
        schedule_ts=next_ts,
        candle_id=next_ts,
        side="LONG",
        type="ENTRY",
        units=units,
        expected_fill_price=None,
        parent_position_id=None,
        parent_signal_id=None,
        created_at=_now_iso(),
        fired_at=None,
    )
    db.add(fill)
    db.commit()

    return {
        "type": "ENTRY",
        "side": "LONG",
        "timestamp": candle.timestamp,
        "price": candle.close,
        "units": units,
        "fired": True,
        "reason": "donchian_breakout",
    }, fill


def _update_position(
    db: Session,
    state: HydratedState,
    candle: Candle,
    mode: engine.Mode = "full",
) -> tuple[Position | None, dict | None, PendingFill | None]:
    if state.position is None:
        return None, None, None

    atr_value = atr(cast(list[OHLCCandle], state.candle_history)) if state.candle_history else 40.0
    if atr_value is None:
        atr_value = 40.0

    engine_regime = cast(RegimeEvaluation | None, state.last_regime)
    engine_candle = engine.Candle(
        timestamp=datetime.fromisoformat(candle.timestamp.replace("Z", "+00:00")),
        open=candle.open,
        high=candle.high,
        low=candle.low,
        close=candle.close,
        volume=candle.volume,
    )
    engine_pos = engine.Position(
        id=state.position.id,
        side=engine.Side(state.position.side),
        original_units=state.position.original_units,
        remaining_units=state.position.remaining_units,
        entry_price=state.position.entry_price,
        entry_time=datetime.fromisoformat(state.position.opened_at.replace("Z", "+00:00")),
        initial_stop=state.position.initial_stop,
        current_stop=state.position.current_stop,
        trim_count=state.position.trim_count,
        unrealized_pnl=0.0,
        atr_at_entry=state.position.entry_price - state.position.initial_stop,
        current_atr=atr_value,
        trailing_high=max(state.position.entry_price, candle.high),
    )

    _, engine_signal = engine.update_position(
        engine_pos,
        engine_candle,
        engine_regime,
        mode=mode,
        atr_current=atr_value,
    )
    if engine_signal is None:
        return state.position, None, None

    fill_units = engine_signal.units or engine_pos.remaining_units
    next_ts = _next_candle_timestamp(candle)
    fill = PendingFill(
        id=str(uuid.uuid4()),
        schedule_ts=next_ts,
        candle_id=next_ts,
        side=engine_signal.side.value,
        type=engine_signal.type.value,
        units=fill_units,
        expected_fill_price=None,
        parent_position_id=state.position.id,
        parent_signal_id=None,
        created_at=_now_iso(),
        fired_at=None,
    )
    db.add(fill)
    db.commit()

    return state.position, {
        "type": engine_signal.type.value,
        "side": engine_signal.side.value,
        "timestamp": candle.timestamp,
        "price": candle.close,
        "units": fill_units,
        "fired": True,
    }, fill


@dataclass
class EvalResult:
    signals: list
    trades: list
    position_after: Position | None
    pending_fills_after: list
    candle_evaluated: Candle
    events_published: list[str]
    latest_equity: float
    live_orders: list = field(default_factory=list)


def _latest_candle(db: Session) -> Candle:
    return (
        db.query(Candle)
        .filter(Candle.instrument == "XAU_USD", Candle.granularity == "H4")
        .order_by(Candle.timestamp.desc())
        .first()
    )


def _serialize_trade_dict(t) -> dict:
    return {
        "id": t.id, "position_id": t.position_id, "closed_at": t.closed_at,
        "side": t.side, "units": t.units, "entry_price": t.entry_price,
        "exit_price": t.exit_price, "pnl": t.pnl, "r_multiple": t.r_multiple,
    }


def _serialize_position_dict(p: Position) -> dict:
    return {
        "id": p.id, "side": p.side,
        "remaining_units": p.remaining_units, "current_stop": p.current_stop,
        "entry_price": p.entry_price,
    }


def evaluate_latest_candle(
    db: Session,
    *,
    bus: Optional["EventBus"] = None,
    forced_candle: Optional[Candle] = None,
    slippage_dollars: float = 0.50,
    mode: str = "full",
    risk_pct: float = 0.01,
    run_mode: str = "paper",
) -> EvalResult:
    """Process the latest 4H candle through the full pipeline."""
    from mrg.models import Signal
    from mrg.events.bus import EventBus

    state = _hydrate_state(db)
    candle = forced_candle or _latest_candle(db)

    state.position, new_trades, state = _process_pending_fills(
        db, state, candle, slippage_dollars, run_mode=run_mode,
    )

    live_orders: list = []
    signals_produced: list = []
    pending_fills_produced: list = []
    if state.position is None:
        signal, fill = _evaluate_entry(db, state, candle, mode=mode, risk_pct=risk_pct)
        if signal is not None:
            signals_produced.append(signal)
        if fill is not None:
            pending_fills_produced.append(fill)
    else:
        state.position, signal, fill = _update_position(db, state, candle, mode=mode)
        if signal is not None:
            signals_produced.append(signal)
        if fill is not None:
            pending_fills_produced.append(fill)

    state_row = db.query(PaperState).filter_by(id=1).first()
    state_row.cash_balance = state.cash_balance
    state_row.last_eval_at = _now_iso()
    state_row.last_updated_at = _now_iso()

    fired_signal_ids: list[tuple[str, dict]] = []
    for sig in signals_produced:
        sig_id = str(uuid.uuid4())
        db.add(Signal(
            id=sig_id,
            timestamp=sig["timestamp"],
            type=sig["type"],
            side=sig["side"],
            fired=1 if sig["fired"] else 0,
            reason=sig["reason"],
            context_json=json.dumps(sig),
            position_id=state.position.id if state.position else None,
        ))
        if sig["fired"]:
            fired_signal_ids.append((sig_id, sig))
    db.commit()

    # Phase 4: alert on each fired signal
    regime_label = state.last_regime.state if state.last_regime else "?"
    for sig_id, sig in fired_signal_ids:
        try:
            import asyncio
            from mrg.alerts import dispatcher
            asyncio.run(dispatcher.send("signal_fired", {
                "signal_id": sig_id,
                "type": sig["type"],
                "side": sig["side"],
                "units": sig.get("units", "?"),
                "price": sig.get("price", "?"),
                "regime": regime_label,
            }))
        except Exception:
            pass  # never let alert dispatch crash the eval

    if state.position is not None:
        unrealized = (candle.close - state.position.entry_price) * state.position.remaining_units
        latest_equity = state.cash_balance + unrealized
    else:
        latest_equity = state.cash_balance

    events_published: list[str] = []
    if bus is not None:
        bus.publish("trades", {"trades": [_serialize_trade_dict(t) for t in new_trades]})
    events_published.append("trades")
    if bus is not None:
        bus.publish("signals", {"signals": signals_produced})
    events_published.append("signals")
    if bus is not None:
        if state.position is not None:
            bus.publish("position", {"position": _serialize_position_dict(state.position)})
        else:
            bus.publish("position", {"position": None})
    events_published.append("position")
    if bus is not None:
        bus.publish("overview", {
            "pnl_today": 0.0, "pnl_week": 0.0, "pnl_month": 0.0,
            "open_positions": 1 if state.position else 0,
            "candle_ts": candle.timestamp,
        })
    events_published.append("overview")

    return EvalResult(
        signals=signals_produced,
        trades=new_trades,
        position_after=state.position,
        pending_fills_after=pending_fills_produced,
        candle_evaluated=candle,
        events_published=events_published,
        latest_equity=latest_equity,
        live_orders=live_orders,
    )


def _process_pending_fills_live(
    db: Session, state: HydratedState, candle: Candle,
) -> tuple[Position | None, list, HydratedState]:
    """Route each pending fill through LiveExecutor."""
    import asyncio
    from mrg.config import get_settings
    from mrg.data.oanda_client import OandaClient
    from mrg.live.executor import LiveExecutor

    settings = get_settings()
    oanda = OandaClient(
        api_key=settings.oanda_api_key,
        account_id=settings.oanda_account_id,
        base_url=settings.oanda_base_url,
    )
    executor = LiveExecutor(db=db, oanda=oanda, settings=settings)

    for fill in state.pending_fills:
        asyncio.run(executor.place_pending_fill(fill))

    state.position = (
        db.query(Position).filter(
            Position.closed_at.is_(None), Position.mode == "live",
        ).first()
    )
    new_trades = (
        db.query(Trade)
        .filter(Trade.mode == "live")
        .order_by(Trade.closed_at.desc())
        .limit(20)
        .all()
    )
    return state.position, list(new_trades), state
