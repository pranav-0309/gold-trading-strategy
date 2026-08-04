"""Pydantic request/response schemas for the API."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    ok: Literal[True] = True
    username: str


class HealthComponentStatus(BaseModel):
    database: Literal["ok", "error"] = "ok"
    oanda_api: Literal["ok", "error", "unknown"] = "unknown"
    last_candle_age_seconds: Optional[int] = None
    last_regime_eval_at: Optional[str] = None
    last_signal_eval_at: Optional[str] = None
    open_positions: int = 0


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded", "error"]
    components: HealthComponentStatus
    version: str
    mode: Literal["paper", "live"]
    last_eval_at: Optional[str] = None
    last_signal_at: Optional[str] = None
    last_trade_at: Optional[str] = None


RegimeState = Literal["BULL", "BEAR", "MIXED"]


class OverviewResponse(BaseModel):
    regime: Optional[dict] = None  # {state, date, tips_value, dxy_value, dxy_sma, vix_value, vix_5d_change, tips_20d_change}
    last_close: Optional[dict] = None  # {instrument, timestamp, close, granularity}
    system: dict  # mirrors health components; surfaced for the Overview page
    mode: Literal["paper", "live"]
    version: str
    pnl_today: float = 0.0
    pnl_week: float = 0.0
    pnl_month: float = 0.0
    open_positions: list[dict] = []
    recent_signals: list[dict] = []
    system_health: dict = {}


class BacktestRunSummary(BaseModel):
    id: str
    started_at: str
    completed_at: Optional[str] = None
    status: str
    mode: Optional[str] = None
    segment: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    profit_factor: Optional[float] = None
    win_rate: Optional[float] = None
    max_drawdown_pct: Optional[float] = None
    num_trades: Optional[int] = None


class BacktestRunRequest(BaseModel):
    mode: Literal["full", "small_account"] = "full"
    start_date: str
    end_date: str
    initial_capital: float = 100_000.0
    initial_capital_small: float = 1_000.0
    risk_pct: float = 0.01
    slippage_dollars: float = 0.50
    commission_dollars: float = 0.0
    rolling_oos_enabled: bool = False
    segments: list[dict] | None = None


class BacktestRunCreated(BaseModel):
    id: str
    status: Literal["RUNNING"]


class BacktestRunDetail(BaseModel):
    id: str
    started_at: str
    completed_at: Optional[str] = None
    status: str
    config: dict
    metrics: dict
    equity_curve: list[list]
    drawdown_curve: list[list]
    trades: list[dict]
    signals: list[dict]
    monthly_returns: list[list]
    regime_coverage: dict
    by_regime_metrics: dict
    error_message: Optional[str] = None
