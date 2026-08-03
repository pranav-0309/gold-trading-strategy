"""Backtest driver - per-candle phased functions + run_* orchestrators.

Per docs/superpowers/specs/2026-08-02-phase-1-backtest-design.md §4.
"""
from __future__ import annotations

import dataclasses
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Literal

import yaml

from mrg.strategy.engine import (
    Candle,
    Event,
    Position,
    Side,
    Signal,
    SignalType,
    Trade,
    compute_position_size,
    evaluate_signal,
    update_position,
)
from mrg.strategy.indicators import OHLCCandle, atr
from mrg.strategy.reports import (
    by_regime_breakdown,
    compute_metrics,
    monthly_returns,
)


@dataclass(frozen=True)
class BacktestConfig:
    mode: Literal["full", "small_account"] = "full"
    start_date: date = field(default_factory=lambda: date(2010, 1, 1))
    end_date: date = field(default_factory=lambda: date(2026, 7, 31))
    initial_capital: float = 100_000.0
    initial_capital_small: float = 1_000.0
    risk_pct: float = 0.01
    max_units_cap: int | None = None
    slippage_dollars: float = 0.50
    commission_dollars: float = 0.0
    train_months: int = 6
    test_months: int = 1
    roll_months: int = 1
    segments: list[tuple[str, date, date]] | None = None
    rolling_oos_enabled: bool = False
    seed: int = 42

    def initial_capital_for_mode(self) -> float:
        return self.initial_capital_small if self.mode == "small_account" else self.initial_capital

    def max_units_cap_for_mode(self) -> int:
        if self.max_units_cap is not None:
            return self.max_units_cap
        return 50 if self.mode == "small_account" else 500

    @classmethod
    def from_yaml(cls, text: str) -> BacktestConfig:
        data = yaml.safe_load(text) or {}
        segs = None
        if "segments" in data and isinstance(data["segments"], list):
            segs = [
                (s["name"], date.fromisoformat(s["start"]), date.fromisoformat(s["end"]))
                for s in data["segments"]
            ]
        walk = data.get("walk_forward", {}) or {}
        return cls(
            mode=data.get("mode", "full"),
            start_date=date.fromisoformat(data["start_date"]),
            end_date=date.fromisoformat(data["end_date"]),
            initial_capital=data.get("initial_capital", 100_000.0),
            initial_capital_small=data.get("initial_capital_small", 1_000.0),
            risk_pct=data.get("risk_pct", 0.01),
            slippage_dollars=data.get("slippage_dollars", 0.50),
            commission_dollars=data.get("commission_dollars", 0.0),
            train_months=walk.get("train_months", 6),
            test_months=walk.get("test_months", 1),
            roll_months=walk.get("roll_months", 1),
            segments=segs,
            rolling_oos_enabled=data.get("rolling_oos_enabled", False),
        )


@dataclass
class PendingFill:
    type: SignalType
    units: int
    fill_price: float
    side: Side
    sequence_in_position: int
    position_n: int


@dataclass
class BacktestResult:
    config: BacktestConfig
    run_id: str
    metrics: dict
    equity_curve: list[tuple[datetime, float]]
    drawdown_curve: list[tuple[datetime, float]]
    trades: list[Trade]
    signals: list[Signal]
    monthly_returns: list[tuple[str, float]]
    regime_coverage: dict[str, int]
    by_regime_metrics: dict[str, dict[str, float]]


def _process_pending_fills(
    candle: Candle,
    pending: list[PendingFill],
    position: Position | None,
    cash: float,
    config: "BacktestConfig",
) -> tuple[Position | None, float, list[Trade], list[PendingFill]]:
    """Execute fills scheduled at THIS candle's open (from signals at
    PREVIOUS candle's close).

    ENTRY fill: open new Position, debit cash by entry_price * units.
    TRIM/STOP/TIME_EXIT/REGIME_EXIT fill: reduce remaining_units, realize
    P&L as a Trade row, return (new_position, updated_cash, [trade], []).

    Slippage applied unfavorably:
    - Long entry: fill at candle.open + slippage
    - Long exit:  fill at candle.open - slippage
    """
    remaining_pending = list(pending)
    new_trades: list[Trade] = []
    pos = position
    cur_cash = cash

    for fill in pending:
        if pos is None and fill.type == SignalType.ENTRY:
            entry_price = candle.open + config.slippage_dollars
            pos = Position(
                id=f"pos_{fill.position_n}",
                side=fill.side,
                original_units=fill.units,
                remaining_units=fill.units,
                entry_price=entry_price,
                entry_time=candle.timestamp,
                initial_stop=entry_price,
                current_stop=entry_price,
                trim_count=0,
                unrealized_pnl=0.0,
                atr_at_entry=0.0,
                current_atr=0.0,
                trailing_high=entry_price,
            )
            cur_cash -= entry_price * fill.units
            remaining_pending.remove(fill)
        elif pos is not None and fill.type != SignalType.ENTRY:
            if pos.side == Side.LONG:
                exit_price = candle.open - config.slippage_dollars
            else:
                exit_price = candle.open + config.slippage_dollars
            units = min(fill.units, pos.remaining_units)
            if pos.side == Side.LONG:
                pnl = (exit_price - pos.entry_price) * units - config.commission_dollars
            else:
                pnl = (pos.entry_price - exit_price) * units - config.commission_dollars
            cur_cash += exit_price * units
            trade = Trade(
                id=f"trade_{fill.position_n}_{fill.sequence_in_position}",
                position_id=pos.id,
                opened_at=pos.entry_time,
                closed_at=candle.timestamp,
                side=pos.side,
                units=units,
                entry_price=pos.entry_price,
                exit_price=exit_price,
                pnl=pnl,
                fees=config.commission_dollars,
                r_multiple=0.0,
                regime_at_entry="",
                regime_at_exit="",
                exit_reason=fill.type,
            )
            new_trades.append(trade)
            pos = dataclasses.replace(
                pos, remaining_units=pos.remaining_units - units, unrealized_pnl=0.0
            )
            if pos.remaining_units == 0:
                pos = None
            remaining_pending.remove(fill)

    return pos, cur_cash, new_trades, remaining_pending


def _is_window_boundary(
    candle: Candle, config: BacktestConfig, current_window_start: date
) -> bool:
    """True if `candle` is the first 4H candle of a new roll-month window."""
    d = candle.timestamp.date()
    months_diff = (d.year - current_window_start.year) * 12 + (d.month - current_window_start.month)
    return months_diff >= config.roll_months


def run_backtest(
    config: BacktestConfig,
    candles: list[Candle],
    daily_indicators: list,
    events: list[Event],
) -> BacktestResult:
    """Run a single backtest over the provided candles (no auto-backfill).

    Auto-backfill is the caller's responsibility; this function operates
    purely on the in-memory inputs. Phase 1 callers load from DB before
    invoking this function.
    """
    cash = config.initial_capital_for_mode()
    pos: Position | None = None
    pending: list[PendingFill] = []
    equity_curve: list[tuple[datetime, float]] = []
    drawdown_curve: list[tuple[datetime, float]] = []
    trades: list[Trade] = []
    signals: list[Signal] = []
    # TODO(Task 15/16): resolve last_regime from daily_indicators via RegimeStateMachine.
    # Until then, all entries are blocked because evaluate_signal returns None when regime is None.
    last_regime = None
    pos_n = 0
    seq = 0
    peak = cash

    candle_history: deque = deque(maxlen=200)

    for candle in candles:
        candle_history.append(candle)

        # ATR from history
        period = 14
        atr_current = 0.0
        if len(candle_history) >= period + 1:
            ohlc = [OHLCCandle(
                timestamp=c.timestamp, open=c.open, high=c.high, low=c.low, close=c.close
            ) for c in candle_history]
            atr_current = atr(ohlc, period) or 0.0

        # 4a. Process pending fills
        if pending:
            pos, cash, new_trades, pending = _process_pending_fills(
                candle, pending, pos, cash, config,
            )
            trades.extend(new_trades)

        # 4b. Freeze ATR on the open position
        if pos is not None and pos.atr_at_entry == 0.0 and atr_current > 0:
            pos = dataclasses.replace(pos, atr_at_entry=atr_current, current_atr=atr_current)
        elif pos is not None:
            pos = dataclasses.replace(pos, current_atr=atr_current)

        # 4c. Equity point + drawdown
        if pos is not None:
            if pos.side == Side.LONG:
                unrealized = (candle.close - pos.entry_price) * pos.remaining_units
            else:
                unrealized = (pos.entry_price - candle.close) * pos.remaining_units
        else:
            unrealized = 0.0
        equity = cash + unrealized
        equity_curve.append((candle.timestamp, equity))
        if equity > peak:
            peak = equity
        drawdown_curve.append((candle.timestamp, (equity - peak) / peak if peak > 0 else 0.0))

        # 4d. Evaluate signal OR update open position
        if pos is None:
            risk_pct = config.risk_pct
            if last_regime is not None and last_regime.state == "MIXED":
                risk_pct *= 0.5
            sig = evaluate_signal(
                candle=candle, candle_history=list(candle_history),
                regime=last_regime, upcoming_events=events, mode=config.mode,
            )
            if sig is not None:
                signals.append(sig)
                units = compute_position_size(
                    account_equity=cash, atr=atr_current,
                    regime=last_regime.state if last_regime else None,
                    mode=config.mode, risk_pct=risk_pct,
                )
                if units == 0:
                    signals.append(Signal(
                        type=SignalType.ENTRY, side=Side.LONG,
                        timestamp=candle.timestamp, price=candle.close,
                        units=0, reason="sizing_rejected_hard_floor",
                        context=sig.context,
                    ))
                else:
                    pos_n += 1
                    pending.append(PendingFill(
                        type=SignalType.ENTRY, units=units,
                        fill_price=candle.close, side=Side.LONG,
                        sequence_in_position=0, position_n=pos_n,
                    ))
        else:
            new_pos, sig = update_position(
                position=pos, candle=candle, regime=last_regime,
                mode=config.mode, atr_current=atr_current,
            )
            if sig is not None:
                signals.append(sig)
                if sig.type in (
                    SignalType.TRIM_1, SignalType.TRIM_2,
                    SignalType.STOP, SignalType.TIME_EXIT, SignalType.REGIME_EXIT,
                ):
                    seq += 1
                    pending.append(PendingFill(
                        type=sig.type, units=sig.units or new_pos.remaining_units,
                        fill_price=sig.price, side=sig.side,
                        sequence_in_position=seq, position_n=pos_n,
                    ))
            pos = new_pos

    # 5. Force-close any open position at the end
    if pos is not None and candles:
        last_candle = candles[-1]
        seq += 1
        end_fill = PendingFill(
            type=SignalType.TIME_EXIT, units=pos.remaining_units,
            fill_price=last_candle.close - config.slippage_dollars,
            side=pos.side, sequence_in_position=seq, position_n=pos_n,
        )
        pos, cash, end_trades, _ = _process_pending_fills(
            last_candle, [end_fill], pos, cash, config,
        )
        trades.extend(end_trades)

    # 6. Compute metrics
    metrics = compute_metrics(trades, equity_curve)
    monthly = monthly_returns(equity_curve)
    by_regime = by_regime_breakdown(trades)
    # TODO(Task 16): compute regime_coverage from daily_indicators (days per regime state).
    coverage = {"BULL": 0, "BEAR": 0, "MIXED": 0}

    return BacktestResult(
        config=config,
        run_id=str(uuid.uuid4()),
        metrics=metrics,
        equity_curve=equity_curve,
        drawdown_curve=drawdown_curve,
        trades=trades,
        signals=signals,
        monthly_returns=monthly,
        regime_coverage=coverage,
        by_regime_metrics=by_regime,
    )


def _add_months(d: date, months: int) -> date:
    """Add `months` to a date, clamping the day to the new month's length."""
    month_index = d.month - 1 + months
    new_year = d.year + month_index // 12
    new_month = month_index % 12 + 1
    # Use 28 as a safe day for all months
    return date(new_year, new_month, min(d.day, 28))


def run_rolling_oos(
    config: BacktestConfig, candles: list[Candle], daily_indicators: list, events: list[Event]
) -> list[BacktestResult]:
    """Rolling out-of-sample: for each `roll_months` window from start_date
    to end_date, run a backtest over [window_start - train_months,
    window_start + test_months].
    """
    results: list[BacktestResult] = []
    start = config.start_date
    end = config.end_date
    cursor = _add_months(start, config.train_months)
    while cursor <= end:
        test_end = _add_months(cursor, config.test_months)
        train_start = _add_months(cursor, -config.train_months)

        window_cfg = dataclasses.replace(
            config, start_date=train_start, end_date=test_end,
        )
        window_candles = _filter_candles_by_date(candles, train_start, test_end)
        results.append(
            run_backtest(window_cfg, window_candles, daily_indicators, events)
        )
        cursor = _add_months(cursor, config.roll_months)
    return results


def run_segmented(
    config: BacktestConfig, candles: list[Candle], daily_indicators: list, events: list[Event]
) -> dict[str, BacktestResult]:
    """Run one segment (full / pre-2022 / post-2022) end-to-end."""
    if config.segments is None:
        segments = [
            ("full", date(2010, 1, 1), date(2026, 7, 31)),
            ("pre_2022", date(2010, 1, 1), date(2021, 12, 31)),
            ("post_2022", date(2022, 1, 1), date(2026, 7, 31)),
        ]
    else:
        segments = config.segments

    out: dict[str, BacktestResult] = {}
    for name, seg_start, seg_end in segments:
        seg_cfg = dataclasses.replace(
            config, start_date=seg_start, end_date=seg_end,
        )
        seg_candles = _filter_candles_by_date(candles, seg_start, seg_end)
        out[name] = run_backtest(seg_cfg, seg_candles, daily_indicators, events)
    return out


def _filter_candles_by_date(
    candles: list[Candle], start: date, end: date
) -> list[Candle]:
    start_ts = datetime(start.year, start.month, start.day, tzinfo=timezone.utc)
    end_ts = datetime(end.year, end.month, end.day, 23, 59, 59, tzinfo=timezone.utc)
    return [c for c in candles if start_ts <= c.timestamp <= end_ts]


def persist_run(run_id: str, result: BacktestResult, db) -> None:
    """Insert/upsert backtest_runs row + positions + trades.

    Idempotent: existing run_id is overwritten. Used by both CLI and API.
    """
    import json as _json

    from mrg.models import BacktestRun, Position as DBPosition, Trade as DBTrade

    existing = db.query(BacktestRun).filter_by(id=run_id).one_or_none()
    if existing is None:
        db.add(BacktestRun(
            id=run_id,
            started_at=datetime.now(tz=timezone.utc).isoformat(),
            completed_at=datetime.now(tz=timezone.utc).isoformat(),
            status="COMPLETED",
            config_json=_json.dumps({
                "start_date": str(result.config.start_date),
                "end_date": str(result.config.end_date),
                "mode": result.config.mode,
            }),
            metrics_json=_json.dumps(result.metrics),
            error_message=None,
        ))
    else:
        existing.status = "COMPLETED"
        existing.completed_at = datetime.now(tz=timezone.utc).isoformat()
        existing.metrics_json = _json.dumps(result.metrics)
    db.commit()

    # Idempotent re-run: clear prior rows for this run_id
    db.query(DBTrade).filter_by(run_id=run_id).delete()
    db.query(DBPosition).filter_by(run_id=run_id).delete()
    db.commit()

    for trade in result.trades:
        if db.query(DBPosition).filter_by(id=trade.position_id).one_or_none() is None:
            db.add(DBPosition(
                id=trade.position_id,
                opened_at=trade.opened_at.isoformat(),
                closed_at=trade.closed_at.isoformat(),
                side=trade.side.value,
                original_units=trade.units,
                remaining_units=0,
                entry_price=trade.entry_price,
                exit_price=trade.exit_price,
                initial_stop=trade.entry_price * 0.95,
                current_stop=trade.entry_price * 0.95,
                trim_count=0,
                realized_pnl=trade.pnl,
                regime_at_entry=trade.regime_at_entry,
                regime_at_exit=trade.regime_at_exit,
                run_id=run_id,
            ))
        db.add(DBTrade(
            id=trade.id,
            position_id=trade.position_id,
            opened_at=trade.opened_at.isoformat(),
            closed_at=trade.closed_at.isoformat(),
            side=trade.side.value,
            units=trade.units,
            entry_price=trade.entry_price,
            exit_price=trade.exit_price,
            pnl=trade.pnl,
            fees=trade.fees,
            r_multiple=trade.r_multiple,
            regime_at_entry=trade.regime_at_entry,
            regime_at_exit=trade.regime_at_exit,
            exit_reason=trade.exit_reason.value,
            run_id=run_id,
        ))
    db.commit()
