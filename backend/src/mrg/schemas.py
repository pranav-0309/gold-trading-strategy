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
    last_reconcile_at: Optional[str] = None
    last_order_at: Optional[str] = None
    kill_switch_state: str = "OFF"
    live_poll_at: Optional[str] = None
    # NEW Phase 4
    telegram_configured: bool = False
    telegram_chat_id_configured: bool = False
    alerts_enabled: bool = True
    last_alert_at: Optional[str] = None
    last_alert_status: Optional[str] = None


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
    kill_switch_state: str = "OFF"
    last_reconcile_at: Optional[str] = None
    last_reconcile_status: Optional[str] = None
    shadow_mode: bool = False
    live_position_count: int = 0
    # NEW Phase 4
    alerts_health: dict = {}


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


class LiveAccountResponse(BaseModel):
    account_id: str
    balance: float
    currency: str
    margin_used: float
    margin_available: float
    unrealized_pnl: float
    tradeable: bool
    last_updated_at: Optional[str]


class LivePositionItem(BaseModel):
    id: str
    instrument: str
    side: str
    units: int
    avg_price: float
    unrealized_pnl: float
    current_stop: Optional[float]
    opened_at: str


class LivePositionsResponse(BaseModel):
    positions: list[LivePositionItem]


class LiveOrderItem(BaseModel):
    id: str
    pending_fill_id: Optional[str]
    instrument: str
    side: str
    type: str
    units: int
    expected_fill_price: Optional[float]
    actual_fill_price: Optional[float]
    oanda_order_id: Optional[str]
    oanda_trade_id: Optional[str]
    status: str
    placed_at: Optional[str]
    fill_ts: Optional[str]
    error_message: Optional[str]
    created_at: str


class RecentOrdersResponse(BaseModel):
    orders: list[LiveOrderItem]


class KillSwitchInitResponse(BaseModel):
    token: str
    expires_at: str


class KillSwitchConfirm(BaseModel):
    token: str
    typed: str


class KillSwitchConfirmResponse(BaseModel):
    closed_positions: int
    kill_switch_state: Literal["ON"]


class ClosePositionConfirm(BaseModel):
    token: str


class ClosePositionResponse(BaseModel):
    close_result: dict
    position_id: str


class ReconcileMismatch(BaseModel):
    type: str
    instrument: str


class ReconcileResponse(BaseModel):
    status: Literal["OK", "WARN", "CRITICAL"]
    mismatches: list[ReconcileMismatch]
    checked_at: str


class ShadowCapStatus(BaseModel):
    enabled: bool
    total_pnl: float
    cap: float


class DailyPnlResponse(BaseModel):
    today: float
    week: float
    month: float
    trailing_30d_dd: float
    shadow_cap_status: ShadowCapStatus


class SettingsResponse(BaseModel):
    mode: Literal["paper", "live"]
    kill_switch_state: str
    shadow_mode: bool
    shadow_daily_loss_cap_usd: float
    max_units_cap: int
    last_reconcile_at: Optional[str]
    last_reconcile_status: Optional[str]
    # NEW Phase 4
    telegram_chat_id: str = ""
    alerts_enabled: bool = True


class SettingsUpdate(BaseModel):
    kill_switch_state: Optional[str] = None
    shadow_mode: Optional[bool] = None
    shadow_daily_loss_cap_usd: Optional[float] = None
    max_units_cap: Optional[int] = None


class RunNowRequest(BaseModel):
    forced_candle: Optional[str] = None


class AlertsStatusResponse(BaseModel):
    enabled: bool
    bot_token_configured: bool
    chat_id: str = ""
    chat_id_discovered_at: Optional[str] = None
    last_alert_at: Optional[str] = None
    last_alert_event_type: Optional[str] = None
    last_alert_status: Optional[str] = None


class AlertsTestResponse(BaseModel):
    status: str  # OK | CHAT_NOT_FOUND | AUTH_ERROR | NO_CHAT_ID | SERVER_ERROR | INTERNAL_ERROR
    message_id: Optional[int] = None
    error: Optional[str] = None


class AlertsDiscoverResponse(BaseModel):
    chat_id: str
    sent_test: bool
    error: Optional[str] = None


class AuditEntry(BaseModel):
    ts: str
    component: str
    level: str
    message: str
    context: Optional[dict] = None


class AuditResponse(BaseModel):
    rows: list[AuditEntry]
    total: int


class AlertsHealthCard(BaseModel):
    enabled: bool
    configured: bool
    last_alert_at: Optional[str] = None
    last_alert_event_type: Optional[str] = None
    last_alert_status: Optional[str] = None
