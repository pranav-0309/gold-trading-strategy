"""Versioned strategy knobs beyond ``BacktestParams`` (plan §11).

``StrategyParams`` holds the PRD defaults for the setup detector (EMA
lengths, RSI zones, level lookback, wick fraction, ...) plus the SL/TP
construction knobs (``atr_sl_multiplier``, ``risk_reward``). Every backtest
run persists the exact instance used so results are reproducible; the
``version`` field marks the schema for future live use.

Pure module: stdlib only. No MT5/Mongo/FastAPI/Backtrader imports.

P3-3 policy note: the long-book / session-honesty knobs (``allow_longs``,
``blocked_hours_utc``, ``session_rsi_bands``) all default to their
behaviour-preserving values. The P3-3 sweep (`scripts/sweep_sessions.py`)
recommends **accepting and documenting the structural short bias rather than
changing defaults** — see the field-level docstring on ``allow_longs`` for the
numbers and the honest trade-off. Gate longs / block hours explicitly if a
future regime warrants it; the default path stays the parity baseline.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Known session names for :class:`SessionRsiBand` (mirrors
#: :data:`app.risk.session.TradingSession`; duplicated here to keep this module
#: stdlib-only).
SESSION_NAMES: frozenset[str] = frozenset({"asian", "london", "newyork", "rollover"})
#: RSI-zone sides a session override may target.
RSI_SIDES: frozenset[str] = frozenset({"long", "short"})


@dataclass(frozen=True, slots=True)
class SessionRsiBand:
    """One asymmetric session RSI override: replace ``(session, side)``'s zone.

    Applied in :func:`app.strategy.detector.evaluate` only while the trigger
    bar's UTC hour falls inside ``session`` (the same classifier the
    backtest/live session gate uses). A matching band **fully replaces** that
    side's global ``rsi_{side}_min``/``rsi_{side}_max`` bounds for the named
    session; the other side keeps its global zone. This is the typed shape the
    P3-3 sweep uses to test session-specific RSI asymmetry (e.g. only take
    asian shorts with RSI in ``[30, 50]`` instead of the global ``[30, 55]``).
    """

    session: str
    side: str
    min: float
    max: float

    def __post_init__(self) -> None:
        if self.session not in SESSION_NAMES:
            raise ValueError(
                f"session must be one of {sorted(SESSION_NAMES)}, got {self.session!r}"
            )
        if self.side not in RSI_SIDES:
            raise ValueError(f"side must be one of {sorted(RSI_SIDES)}, got {self.side!r}")
        if not 0.0 <= self.min <= 100.0:
            raise ValueError(f"min must be within [0, 100], got {self.min}")
        if not 0.0 <= self.max <= 100.0:
            raise ValueError(f"max must be within [0, 100], got {self.max}")
        if self.min >= self.max:
            raise ValueError(f"min must be < max, got {self.min} >= {self.max}")


@dataclass(frozen=True, slots=True)
class StrategyParams:
    """Extra detector/sizing knobs with PRD defaults (plan §11)."""

    version: str = "1"
    ema_fast: int = 20
    ema_slow: int = 50
    ema_min_separation_atr: float = 0.05
    rsi_period: int = 14
    rsi_long_min: float = 45.0
    rsi_long_max: float = 70.0
    rsi_short_min: float = 30.0
    rsi_short_max: float = 55.0
    level_lookback: int = 60
    round_step: float = 10.0
    level_touch_atr: float = 0.25
    wick_fraction: float = 0.40
    atr_period: int = 14
    atr_sl_multiplier: float = 1.5
    risk_reward: float = 2.0
    #: Exit-shape levers (post-mortem §4.2 / remediation P3-1). All default to
    #: ``None`` = the current behaviour, so the parity invariant holds unless a
    #: sweep explicitly opts in. ``break_even_at_r`` moves the stop to
    #: break-even once the excursion reaches this many R; ``partial_tp_*``
    #: banks a fraction of the position at an R level and lets the remainder
    #: run to the original TP/SL.
    break_even_at_r: float | None = None
    partial_tp_fraction: float | None = None
    partial_tp_at_r: float | None = None
    #: Time stop (roadmap 3.3): close a still-open position after this many M15
    #: bars at the bar close. Shipped default ``16``: the full-history exit sweep
    #: (XAUUSD-VIP 2024-02 → 2026-10) showed ``ts=16`` nearly triples net PnL,
    #: lifts expectancy ~2.2x, lowers max drawdown and improves the OOS P5/DSR
    #: versus no time stop. ``None`` disables it. Live mirrors this through
    #: ``LifecycleConfig.time_stop_bars`` so both sides stay in parity.
    time_stop_bars: int | None = 16
    #: Conditional time stop (P2-1): at the base deadline, hold only if the
    #: current R is at least ``time_stop_hold_min_r``; otherwise close. A held
    #: trade gets one extended deadline at ``time_stop_extended_bars``.
    #: Both ``None`` reproduces the unconditional ts16 behaviour exactly.
    #: Option C result (2026-10-18): 0.5R/32 improved 6-month net but missed the
    #: full-history DD gate by 0.06pp; 0.5R/48 failed net/expectancy. Keep the
    #: validated unconditional ts16 live default; the knobs remain available for
    #: a future stable-neighborhood sweep.
    time_stop_hold_min_r: float | None = None
    time_stop_extended_bars: int | None = None
    #: Exhaustion / reversal filters (post-mortem RC-1, remediation F6 / F8).
    #: Every knob defaults to its "off" value (``None`` / ``False``), so the
    #: detector output is byte-identical to the pre-F6 behaviour unless a sweep
    #: explicitly opts in — the live/backtest parity invariant is preserved.
    #: See :mod:`app.strategy.detector` for the exact rule semantics.
    #:
    #: ``require_new_low_bars`` (M): a short needs a fresh M-bar low, or a
    #: stale one (last new M-bar low older than M bars); mirrors
    #: ``require_new_high_bars`` for longs. ``max_consecutive_higher_lows``
    #: (K): blocks shorts after K consecutively higher M15 lows (the bounce
    #: structure); mirrors ``max_consecutive_lower_highs``. ``min_distance_
    #: from_extreme_atr`` (X): blocks a short whose close sits within X × ATR
    #: of the pre-trigger window low (shorting into the low); mirrors longs
    #: vs the window high. ``reject_near_level_entries``: the level gate must
    #: be a tested swing (≥2 touches), not a bare round number.
    require_new_low_bars: int | None = None
    require_new_high_bars: int | None = None
    max_consecutive_higher_lows: int | None = None
    max_consecutive_lower_highs: int | None = None
    min_distance_from_extreme_atr: float | None = None
    reject_near_level_entries: bool = False
    #: Long-book / session-honesty knobs (post-mortem §4.4, remediation P3-3).
    #: Like the F6/F8 knobs above, every default preserves the current behaviour
    #: exactly (longs allowed, no hour block, no session RSI override), so the
    #: live/backtest parity invariant holds unless a sweep explicitly opts in.
    #:
    #: ``allow_longs``: when ``False`` the detector blocks long-bias *setups*
    #: with reason ``long-disabled`` (short bias untouched). A counter-trend
    #: short taken off a long bias is not a long-bias setup, so it is not
    #: suppressed. ``blocked_hours_utc``: UTC
    #: hours (0–23) in which **new entries** are blocked; enforced in the
    #: backtest entry gate only (see :mod:`app.backtest.bt_strategy`) — live
    #: parity keeps ``StrategyParams()`` defaults, and this knob is not wired
    #: into ``app/live``. ``session_rsi_bands``: per-``(session, side)`` RSI zone
    #: replacements applied by the detector when the trigger bar's UTC hour is
    #: inside the named session (see :class:`SessionRsiBand`).
    #:
    #: **Documented policy after the P3-3 sweep** (``scripts/sweep_sessions.py``,
    #: 2026-04-30..09-24, 108 baseline trades): the *defaults above are what
    #: ships*. The sweep found the strategy strongly short-biased (longs 16% of
    #: trades, pooled net ≈ −$0.6k vs shorts ≈ +$32k) but the long sample is far
    #: too thin (17 trades) to justify gating, and every hour/session restriction
    #: either collapsed the sample (``{2,3,4}``/union → 32 trades) or moved net
    #: P&L within window noise (``{7}`` +$1.3k, ``no_longs`` −$2.4k in the main
    #: window but +$15k in the most recent 60 days). Recommendation: **accept and
    #: document the short bias; do not change defaults.** These knobs exist so a
    #: future regime can opt in explicitly, not as a shipped policy.
    allow_longs: bool = True
    blocked_hours_utc: tuple[int, ...] = ()
    session_rsi_bands: tuple[SessionRsiBand, ...] = ()
    #: Causal regime gate (Phase 2, target-architecture §1.2; roadmap 2.2).
    #: When ``False`` (the default) the detector never classifies a regime, so
    #: its output is byte-identical to the pre-Phase-2 behaviour and the
    #: live/backtest parity baseline is preserved; a CPCV sweep flips it later.
    #: When ``True`` the detector classifies the regime (via
    #: :func:`app.strategy.regime.classify_regime`, reusing ``RegimeParams()``
    #: defaults — no knobs are duplicated here) on the closed-bar window and:
    #:
    #: * a ``range`` regime blocks a trend/breakout entry with reason
    #:   ``regime-range``;
    #: * a ``high_vol_event`` regime blocks *all* new entries with reason
    #:   ``regime-event``.
    #:
    #: The trade-off: the gate suppresses entries the detector would otherwise
    #: take (fewer, possibly higher-quality trades) at the cost of missing real
    #: trend starts that chop-like early bars mislabel. Because the gate lives
    #: in the pure detector and reads only ``(h4, h1, m15, now_s)``, backtest
    #: and live classify identically for the same bars — parity holds by
    #: construction.
    regime_gate_enabled: bool = False
    #: Optional counter-trend / structure-break path (Phase 2, target-architecture
    #: §1.3; roadmap 2.5). When ``False`` (the default) a counter-bias
    #: confirmation still reports ``wrong-bias`` exactly as before, so the output
    #: is byte-identical to the pre-Phase-2 detector and the live/backtest parity
    #: baseline holds. When ``True`` a bar that is counter to the H4 bias may
    #: still fire **if** it also prints a recent M15 structure break against that
    #: bias (a failed-high for a counter-short, a failed-low for a counter-long)
    #: while the level gate is already satisfied; it then emits a setup with
    #: direction opposite to ``bias`` and reason ``counter-trend-structure``.
    #:
    #: Minimal defensible reading of §1.3: the doc's full gate (``regime == range
    #: OR (trend AND exhaustion)`` plus a >=X×ATR distance and a tighter stop)
    #: needs the regime classifier, the exhaustion knobs and an SL override the
    #: pure detector does not own, so only the structure-break + level-touch core
    #: is wired here. Validate under CPCV before shipping (the knob is validated
    #: separately; the defaults stay off).
    counter_trend_enabled: bool = False

    def __post_init__(self) -> None:
        if not self.version:
            raise ValueError("version must not be empty")
        if self.ema_fast < 1:
            raise ValueError(f"ema_fast must be >= 1, got {self.ema_fast}")
        if self.ema_slow <= self.ema_fast:
            raise ValueError(
                f"ema_slow must exceed ema_fast, got {self.ema_slow} <= {self.ema_fast}"
            )
        if self.ema_min_separation_atr < 0.0:
            raise ValueError(
                f"ema_min_separation_atr must be >= 0, got {self.ema_min_separation_atr}"
            )
        if self.rsi_period < 1:
            raise ValueError(f"rsi_period must be >= 1, got {self.rsi_period}")
        for name in ("rsi_long_min", "rsi_long_max", "rsi_short_min", "rsi_short_max"):
            value = getattr(self, name)
            if not 0.0 <= value <= 100.0:
                raise ValueError(f"{name} must be within [0, 100], got {value}")
        if self.rsi_long_min >= self.rsi_long_max:
            raise ValueError(
                f"rsi_long_min must be < rsi_long_max, got {self.rsi_long_min}"
                f" >= {self.rsi_long_max}"
            )
        if self.rsi_short_min >= self.rsi_short_max:
            raise ValueError(
                f"rsi_short_min must be < rsi_short_max, got {self.rsi_short_min}"
                f" >= {self.rsi_short_max}"
            )
        if self.level_lookback < 1:
            raise ValueError(f"level_lookback must be >= 1, got {self.level_lookback}")
        if self.round_step <= 0.0:
            raise ValueError(f"round_step must be > 0, got {self.round_step}")
        if self.level_touch_atr < 0.0:
            raise ValueError(f"level_touch_atr must be >= 0, got {self.level_touch_atr}")
        if not 0.0 < self.wick_fraction <= 1.0:
            raise ValueError(f"wick_fraction must be within (0, 1], got {self.wick_fraction}")
        if self.atr_period < 1:
            raise ValueError(f"atr_period must be >= 1, got {self.atr_period}")
        if self.atr_sl_multiplier <= 0.0:
            raise ValueError(f"atr_sl_multiplier must be > 0, got {self.atr_sl_multiplier}")
        if self.risk_reward <= 0.0:
            raise ValueError(f"risk_reward must be > 0, got {self.risk_reward}")
        if self.break_even_at_r is not None and self.break_even_at_r <= 0.0:
            raise ValueError(f"break_even_at_r must be > 0 when set, got {self.break_even_at_r}")
        if self.partial_tp_fraction is None:
            if self.partial_tp_at_r is not None:
                raise ValueError("partial_tp_at_r requires partial_tp_fraction")
        else:
            if not 0.0 < self.partial_tp_fraction < 1.0:
                raise ValueError(
                    f"partial_tp_fraction must be within (0, 1), got {self.partial_tp_fraction}"
                )
            if self.partial_tp_at_r is None:
                raise ValueError("partial_tp_fraction requires partial_tp_at_r")
            if self.partial_tp_at_r <= 0.0:
                raise ValueError(
                    f"partial_tp_at_r must be > 0 when set, got {self.partial_tp_at_r}"
                )
        if self.time_stop_bars is not None and self.time_stop_bars < 1:
            raise ValueError(f"time_stop_bars must be >= 1 when set, got {self.time_stop_bars}")
        if self.time_stop_hold_min_r is not None and self.time_stop_hold_min_r < 0.0:
            raise ValueError(
                f"time_stop_hold_min_r must be >= 0 when set, got {self.time_stop_hold_min_r}"
            )
        if (self.time_stop_hold_min_r is None) != (self.time_stop_extended_bars is None):
            raise ValueError(
                "time_stop_hold_min_r and time_stop_extended_bars must be set together"
            )
        if (
            self.time_stop_bars is not None
            and self.time_stop_extended_bars is not None
            and self.time_stop_extended_bars <= self.time_stop_bars
        ):
            raise ValueError(
                "time_stop_extended_bars must exceed time_stop_bars, got "
                f"{self.time_stop_extended_bars} <= {self.time_stop_bars}"
            )
        for name in (
            "require_new_low_bars",
            "require_new_high_bars",
            "max_consecutive_higher_lows",
            "max_consecutive_lower_highs",
        ):
            value = getattr(self, name)
            if value is not None and value < 1:
                raise ValueError(f"{name} must be >= 1 when set, got {value}")
        if (
            self.min_distance_from_extreme_atr is not None
            and self.min_distance_from_extreme_atr < 0.0
        ):
            raise ValueError(
                "min_distance_from_extreme_atr must be >= 0 when set, got "
                f"{self.min_distance_from_extreme_atr}"
            )
        for hour in self.blocked_hours_utc:
            if not 0 <= hour <= 23:
                raise ValueError(f"blocked_hours_utc entries must be within 0..23, got {hour}")
        if len(set(self.blocked_hours_utc)) != len(self.blocked_hours_utc):
            raise ValueError(f"blocked_hours_utc must be unique, got {self.blocked_hours_utc}")
        # ``SessionRsiBand`` validates its own bounds; guard against a side being
        # overridden twice for the same session (last-wins would be a silent bug).
        seen_bands: set[tuple[str, str]] = set()
        for band in self.session_rsi_bands:
            if not isinstance(band, SessionRsiBand):
                raise ValueError(f"session_rsi_bands entries must be SessionRsiBand, got {band!r}")
            key = (band.session, band.side)
            if key in seen_bands:
                raise ValueError(f"duplicate session RSI band for {key[0]}/{key[1]}")
            seen_bands.add(key)


__all__ = ["RSI_SIDES", "SESSION_NAMES", "SessionRsiBand", "StrategyParams"]
