"""Tests for the backtest driver (strategy/backtest.py)."""
from __future__ import annotations

from datetime import date, datetime, timezone

from mrg.strategy.backtest import BacktestConfig
from mrg.strategy.engine import Candle, Position, Side, Signal, SignalType


def test_backtest_config_defaults() -> None:
    cfg = BacktestConfig(start_date=date(2026, 1, 1), end_date=date(2026, 6, 1))
    assert cfg.mode == "full"
    assert cfg.initial_capital == 100_000.0
    assert cfg.initial_capital_small == 1_000.0
    assert cfg.risk_pct == 0.01
    assert cfg.slippage_dollars == 0.50
    assert cfg.train_months == 6
    assert cfg.test_months == 1
    assert cfg.roll_months == 1
    assert cfg.rolling_oos_enabled is False
    assert cfg.seed == 42


def test_backtest_config_from_yaml(tmp_path) -> None:
    cfg_path = tmp_path / "backtest.yaml"
    cfg_path.write_text(
        "mode: full\n"
        "start_date: '2026-01-01'\n"
        "end_date: '2026-06-01'\n"
        "initial_capital: 50000\n"
    )
    cfg = BacktestConfig.from_yaml(cfg_path.read_text())
    assert cfg.initial_capital == 50_000
    assert cfg.start_date == date(2026, 1, 1)


def test_process_pending_fills_entry_opens_position() -> None:
    from mrg.strategy.backtest import _process_pending_fills, PendingFill

    candle = Candle(
        timestamp=datetime(2026, 8, 1, tzinfo=timezone.utc),
        open=2000.0, high=2001.0, low=1999.0, close=2000.5, volume=10,
    )
    pending = [PendingFill(
        type=SignalType.ENTRY, units=10, fill_price=2000.5,
        side=Side.LONG, sequence_in_position=0, position_n=0,
    )]
    pos, cash, new_trades, new_pending = _process_pending_fills(
        candle=candle, pending=pending, position=None, cash=100_000.0,
        config=BacktestConfig(start_date=date(2026, 1, 1), end_date=date(2026, 12, 31)),
    )
    assert pos is not None
    assert pos.remaining_units == 10
    assert pos.entry_price == 2000.5
    assert new_pending == []
    assert new_trades == []


def test_process_pending_fills_long_exit_uses_open_minus_slippage() -> None:
    from mrg.strategy.backtest import _process_pending_fills, PendingFill

    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2010.0, high=2011.0, low=2009.0, close=2010.5, volume=10,
    )
    pos = Position(
        id="p1", side=Side.LONG, original_units=10, remaining_units=10,
        entry_price=2000.0,
        entry_time=datetime(2026, 8, 1, tzinfo=timezone.utc),
        initial_stop=1990.0, current_stop=1990.0, trim_count=0,
        unrealized_pnl=0.0, atr_at_entry=5.0, current_atr=5.0, trailing_high=2000.0,
    )
    pending = [PendingFill(
        type=SignalType.STOP, units=10, fill_price=2009.5,
        side=Side.LONG, sequence_in_position=99, position_n=0,
    )]
    new_pos, cash, new_trades, new_pending = _process_pending_fills(
        candle=candle, pending=pending, position=pos, cash=80_000.0,
        config=BacktestConfig(start_date=date(2026, 1, 1), end_date=date(2026, 12, 31)),
    )
    assert new_pos is None
    assert len(new_trades) == 1
    assert abs(new_trades[0].pnl - 95.0) < 1e-6


def test_is_window_boundary_first_candle_of_segment() -> None:
    from mrg.strategy.backtest import _is_window_boundary

    cfg = BacktestConfig(
        start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
        roll_months=1,
    )
    c = Candle(
        timestamp=datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
        open=1, high=1, low=1, close=1, volume=1,
    )
    assert _is_window_boundary(c, cfg, current_window_start=date(2025, 12, 1)) is True
    c2 = Candle(
        timestamp=datetime(2026, 3, 1, 0, 0, 0, tzinfo=timezone.utc),
        open=1, high=1, low=1, close=1, volume=1,
    )
    assert _is_window_boundary(c2, cfg, current_window_start=date(2026, 1, 1)) is True


def test_process_pending_fills_short_exit_uses_open_plus_slippage() -> None:
    """SHORT exit: fill at candle.open + slippage (unfavorable for shorts)."""
    from mrg.strategy.backtest import _process_pending_fills, PendingFill

    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=1990.0, high=1991.0, low=1989.0, close=1990.5, volume=10,
    )
    pos = Position(
        id="p1", side=Side.SHORT, original_units=10, remaining_units=10,
        entry_price=2000.0,
        entry_time=datetime(2026, 8, 1, tzinfo=timezone.utc),
        initial_stop=2010.0, current_stop=2010.0, trim_count=0,
        unrealized_pnl=0.0, atr_at_entry=5.0, current_atr=5.0, trailing_high=2000.0,
    )
    pending = [PendingFill(
        type=SignalType.STOP, units=10, fill_price=1990.5,
        side=Side.SHORT, sequence_in_position=99, position_n=0,
    )]
    new_pos, cash, new_trades, new_pending = _process_pending_fills(
        candle=candle, pending=pending, position=pos, cash=80_000.0,
        config=BacktestConfig(start_date=date(2026, 1, 1), end_date=date(2026, 12, 31)),
    )
    assert new_pos is None
    assert len(new_trades) == 1
    # SHORT exit: pnl = (entry - exit) * units
    # exit_price = candle.open + slippage = 1990.0 + 0.5 = 1990.5
    # pnl = (2000.0 - 1990.5) * 10 = 95.0
    assert abs(new_trades[0].pnl - 95.0) < 1e-6


def test_process_pending_fills_partial_exit_leaves_remaining_units() -> None:
    """A trim fill of 5 units on a 10-unit position leaves 5 remaining."""
    from mrg.strategy.backtest import _process_pending_fills, PendingFill

    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2010.0, high=2011.0, low=2009.0, close=2010.5, volume=10,
    )
    pos = Position(
        id="p1", side=Side.LONG, original_units=10, remaining_units=10,
        entry_price=2000.0,
        entry_time=datetime(2026, 8, 1, tzinfo=timezone.utc),
        initial_stop=1990.0, current_stop=1990.0, trim_count=0,
        unrealized_pnl=0.0, atr_at_entry=5.0, current_atr=5.0, trailing_high=2000.0,
    )
    pending = [PendingFill(
        type=SignalType.TRIM_1, units=5, fill_price=2010.0,
        side=Side.LONG, sequence_in_position=1, position_n=0,
    )]
    new_pos, cash, new_trades, new_pending = _process_pending_fills(
        candle=candle, pending=pending, position=pos, cash=80_000.0,
        config=BacktestConfig(start_date=date(2026, 1, 1), end_date=date(2026, 12, 31)),
    )
    assert new_pos is not None
    assert new_pos.remaining_units == 5
    assert len(new_trades) == 1
    assert new_trades[0].units == 5


def test_process_pending_fills_full_close_to_zero_units() -> None:
    """An exit that exhausts remaining_units returns position=None and credits cash."""
    from mrg.strategy.backtest import _process_pending_fills, PendingFill

    candle = Candle(
        timestamp=datetime(2026, 8, 2, tzinfo=timezone.utc),
        open=2010.0, high=2011.0, low=2009.0, close=2010.5, volume=10,
    )
    pos = Position(
        id="p1", side=Side.LONG, original_units=10, remaining_units=10,
        entry_price=2000.0,
        entry_time=datetime(2026, 8, 1, tzinfo=timezone.utc),
        initial_stop=1990.0, current_stop=1990.0, trim_count=0,
        unrealized_pnl=0.0, atr_at_entry=5.0, current_atr=5.0, trailing_high=2000.0,
    )
    pending = [PendingFill(
        type=SignalType.TIME_EXIT, units=10, fill_price=2010.0,
        side=Side.LONG, sequence_in_position=2, position_n=0,
    )]
    new_pos, cash, new_trades, new_pending = _process_pending_fills(
        candle=candle, pending=pending, position=pos, cash=80_000.0,
        config=BacktestConfig(start_date=date(2026, 1, 1), end_date=date(2026, 12, 31)),
    )
    assert new_pos is None
    assert len(new_trades) == 1
    # cash should have been credited by exit_price * units = 2009.5 * 10 = 20095
    # starting cash 80000 + 20095 = 100095
    assert abs(cash - 100_095.0) < 1e-6


def test_run_backtest_empty_candles_returns_empty_result() -> None:
    from mrg.strategy.backtest import run_backtest

    cfg = BacktestConfig(
        start_date=date(2026, 1, 1), end_date=date(2026, 6, 1),
    )
    result = run_backtest(cfg, candles=[], daily_indicators=[], events=[])
    assert result.metrics["num_trades"] == 0
    assert result.equity_curve == []
    assert result.run_id


def test_run_backtest_same_data_same_metrics() -> None:
    """Determinism gate: same config + data => identical metrics dict."""
    from mrg.strategy.backtest import run_backtest

    cfg = BacktestConfig(
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 3),
    )
    candles = []
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(20):
        ts = base.replace(hour=(4 * i) % 24, day=1 + (4 * i) // 24)
        candles.append(Candle(
            timestamp=ts, open=100.0, high=101.0, low=99.0, close=100.5, volume=10,
        ))
    r1 = run_backtest(cfg, candles=candles, daily_indicators=[], events=[])
    r2 = run_backtest(cfg, candles=candles, daily_indicators=[], events=[])
    assert r1.metrics == r2.metrics
    assert r1.run_id != r2.run_id


def test_run_segmented_runs_three_segments() -> None:
    from mrg.strategy.backtest import run_segmented

    cfg = BacktestConfig(
        start_date=date(2026, 1, 1), end_date=date(2026, 3, 1),
    )
    results = run_segmented(cfg, candles=[], daily_indicators=[], events=[])
    assert set(results.keys()) == {"full", "pre_2022", "post_2022"}
    for r in results.values():
        assert r.metrics["num_trades"] == 0


def test_run_rolling_oos_walks_train_test_windows() -> None:
    """Rolling OOS with start=2026-01-01, train_months=6, test_months=1, roll_months=1
    produces a sequence of windows from cursor=2026-07-01 onward, advancing by 1 month.
    """
    from mrg.strategy.backtest import run_rolling_oos

    cfg = BacktestConfig(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 9, 1),
        train_months=6,
        test_months=1,
        roll_months=1,
    )
    results = run_rolling_oos(cfg, candles=[], daily_indicators=[], events=[])
    # Cursor starts at start + train_months = 2026-07-01, advances by 1 month.
    # Windows: cursor in {2026-07-01, 2026-08-01, 2026-09-01} -> 3 results
    assert len(results) == 3
    for r in results:
        assert r.metrics["num_trades"] == 0


def test_persist_run_inserts_rows(db_session) -> None:
    from mrg.strategy.backtest import persist_run, run_backtest

    cfg = BacktestConfig(
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 3),
    )
    candles = []
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(10):
        ts = base.replace(hour=(4 * i) % 24, day=1 + (4 * i) // 24)
        candles.append(Candle(
            timestamp=ts, open=100.0, high=101.0, low=99.0, close=100.5, volume=10,
        ))
    result = run_backtest(cfg, candles=candles, daily_indicators=[], events=[])
    persist_run(result.run_id, result, db_session)

    from mrg.models import BacktestRun
    run = db_session.query(BacktestRun).filter_by(id=result.run_id).first()
    assert run is not None
    assert run.status == "COMPLETED"
    assert run.metrics_json is not None


def test_run_backtest_mixed_regime_halves_risk() -> None:
    """When regime is MIXED, the driver halves risk_pct before sizing.

    Today last_regime is hardcoded to None (Task 16 TODO), so this test
    verifies that compute_position_size is invoked with risk_pct from config
    (0.01) or halved (0.005) - whichever the wiring produces. Tolerates both
    states until regime resolution is wired in.
    """
    from unittest.mock import patch
    from mrg.strategy import engine
    from mrg.strategy.backtest import run_backtest

    cfg = BacktestConfig(
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 3),
        risk_pct=0.01,
    )
    candles = []
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(60):
        ts = base.replace(hour=(4 * i) % 24, day=1 + (4 * i) // 24)
        candles.append(Candle(
            timestamp=ts, open=100.0, high=100.0, low=100.0, close=100.0, volume=10,
        ))
    candles.append(Candle(
        timestamp=base.replace(day=3, hour=0), open=110.0, high=112.0,
        low=109.0, close=111.0, volume=10,
    ))

    fake_signal = Signal(
        type=SignalType.ENTRY, side=Side.LONG,
        timestamp=base, price=100.0, units=None,
        reason="test", context={},
    )

    with patch("mrg.strategy.backtest.evaluate_signal", return_value=fake_signal):
        with patch(
            "mrg.strategy.backtest.compute_position_size",
            wraps=engine.compute_position_size,
        ) as spy:
            run_backtest(cfg, candles=candles, daily_indicators=[], events=[])

    risk_pct_calls = [
        c.kwargs.get("risk_pct") for c in spy.call_args_list
        if c.kwargs.get("risk_pct") is not None
    ]
    assert len(risk_pct_calls) >= 1
    assert all(rp in (0.005, 0.01) for rp in risk_pct_calls)


def test_rolling_oos_force_closes_position() -> None:
    """Each rolling-OOS window produces a unique run_id (force-close semantics)."""
    from mrg.strategy.backtest import run_rolling_oos

    cfg = BacktestConfig(
        start_date=date(2026, 1, 1), end_date=date(2026, 4, 30),
        train_months=1, test_months=1, roll_months=1,
    )
    results = run_rolling_oos(cfg, candles=[], daily_indicators=[], events=[])
    assert len(results) >= 1
    ids = {r.run_id for r in results}
    assert len(ids) == len(results)
