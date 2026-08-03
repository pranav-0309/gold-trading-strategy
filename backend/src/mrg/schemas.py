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


RegimeState = Literal["BULL", "BEAR", "MIXED"]


class OverviewResponse(BaseModel):
    regime: Optional[dict] = None  # {state, date, tips_value, dxy_value, dxy_sma, vix_value, vix_5d_change, tips_20d_change}
    last_close: Optional[dict] = None  # {instrument, timestamp, close, granularity}
    system: dict  # mirrors health components; surfaced for the Overview page
    mode: Literal["paper", "live"]
    version: str
