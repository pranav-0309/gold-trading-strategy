"""The frozen data vocabulary: API DTOs and Mongo document models.

Two families live here, both built on :class:`ContractModel`:

* API DTOs (``Candle``, ``Tick``, ``Position``, ``AccountSummary``, ``RiskConfig``,
  ...) whose ``model_dump(by_alias=True)`` output is the JSON the frontend
  contract (``frontend/src/api/contract.ts``) expects: camelCase keys, exact
  names. The camelCase field names round-trip through the ``to_camel`` alias
  generator unchanged, hence the file-level N815 suppression.
* Mongo document models (``OhlcBarDoc``, ``TickDoc``, ...) mirroring the
  collections named in :mod:`app.db.collections`.

``extra="ignore"`` is deliberate: Mongo documents carry ``_id`` (and other
server-side fields) that must not break validation.

Time conventions (see :mod:`app.timeutil`): bar ``time`` is Unix **seconds** at
the bar open; tick/position/config timestamps are Unix **milliseconds**.
"""

# ruff: noqa: N815 - field names are camelCase to match the frontend contract
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_camel

from app.broker.base import Bar, TickData
from app.timeframes import Timeframe
from app.timeutil import epoch_ms_to_utc


class ContractModel(BaseModel):
    """Base for models whose JSON must match the frontend contract (camelCase)."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")


# ---------------------------------------------------------------------------
# API DTOs
# ---------------------------------------------------------------------------


class Candle(ContractModel):
    """One OHLC bar. ``time`` is the bar's OPEN time as Unix seconds."""

    time: int
    open: float
    high: float
    low: float
    close: float
    volume: int


class Tick(ContractModel):
    """One quote snapshot. ``timestamp`` is Unix milliseconds."""

    symbol: str
    bid: float
    ask: float
    timestamp: int


class Position(ContractModel):
    """One open position as exposed to the frontend."""

    id: str
    direction: Literal["long", "short"]
    lots: float
    entry: float
    sl: float
    tp: float
    openedAt: int
    currentPrice: float
    pnl: float
    pnlPct: float


class AccountSummary(ContractModel):
    """Account snapshot with the risk gates the UI renders."""

    balance: float
    equity: float
    openRiskPct: float
    dailyPnl: float
    dailyLossCapPct: float
    drawdownPct: float
    drawdownGatePct: float
    openRiskCapPct: float


SystemState = Literal["running", "paused"]


class ConfigDiff(ContractModel):
    """One parameter change. ``from_`` is aliased to ``from`` (Python keyword)."""

    param: str
    from_: str | int | bool = Field(alias="from")
    to: str | int | bool


class ConfigVersion(ContractModel):
    """One audited config change as exposed to the frontend."""

    id: str
    changedAt: int
    diffs: list[ConfigDiff]
    reason: str


class RiskConfig(ContractModel):
    """The risk parameter set, validated at the boundary.

    The Phase 3 fields (``weekendFlatTimeGMT`` et al.) are additive with
    defaults, so configs stored by Phase 2 validate unchanged and take the
    defaults on load.
    """

    riskPerTradePct: float = Field(ge=0, le=100)
    dailyLossCapPct: float = Field(ge=0, le=100)
    drawdownGatePct: float = Field(ge=0, le=100)
    openRiskCapPct: float = Field(ge=0, le=100)
    maxPositionPct: float = Field(ge=0, le=100)
    kellyFraction: float = Field(ge=0, le=1)
    atrPeriod: int = Field(ge=1)
    coolingOffHours: int = Field(ge=0)
    trailingStopEnabled: bool
    weekendFlatTimeGMT: str = "21:45 Friday"
    fridayEntryCutoffGMT: str = "21:30"
    sundayReopenGMT: str = "22:05"
    atrSlMultiplier: float = Field(default=1.5, gt=0)
    riskReward: float = Field(default=2.0, gt=0)
    atrTrailMultiplier: float = Field(default=2.0, gt=0)
    breakEvenBufferPoints: float = Field(default=10, ge=0)

    @field_validator("weekendFlatTimeGMT", "fridayEntryCutoffGMT", "sundayReopenGMT")
    @classmethod
    def _hhmm_must_be_valid(cls, value: str) -> str:
        """Accept ``"HH:MM"`` with an optional trailing label (e.g. ``"21:45 Friday"``)."""
        token = value.split()[0] if value.split() else ""
        parts = token.split(":")
        try:
            hour, minute = int(parts[0]), int(parts[1])
        except (ValueError, IndexError) as exc:
            raise ValueError(f"must start with HH:MM, got {value!r}") from exc
        if len(parts) != 2 or not 0 <= hour <= 23 or not 0 <= minute <= 59:
            raise ValueError(f"must start with HH:MM, got {value!r}")
        return value


DEFAULT_RISK_CONFIG = RiskConfig(
    riskPerTradePct=1,
    dailyLossCapPct=4,
    drawdownGatePct=5,
    coolingOffHours=24,
    openRiskCapPct=3,
    kellyFraction=0.25,
    trailingStopEnabled=False,
    atrPeriod=14,
    maxPositionPct=3,
)


# ---------------------------------------------------------------------------
# Mongo documents
# ---------------------------------------------------------------------------


class OhlcBarDoc(ContractModel):
    """One aggregated bar in ``ticks_ohlc``. ``time`` is Unix seconds (bar open)."""

    symbol: str
    timeframe: Timeframe
    time: int
    open: float
    high: float
    low: float
    close: float
    volume: int

    def to_candle(self) -> Candle:
        """Convert to the API ``Candle`` DTO."""
        return Candle(
            time=self.time,
            open=self.open,
            high=self.high,
            low=self.low,
            close=self.close,
            volume=self.volume,
        )


class TickDoc(ContractModel):
    """One raw tick in ``ticks_raw``. ``ts`` is the aware-UTC TTL field."""

    symbol: str
    ts: datetime
    epochMs: int
    bid: float
    ask: float

    @classmethod
    def from_tick(cls, tick: TickData) -> "TickDoc":
        """Build a document from a broker tick, deriving ``ts`` from ``epochMs``."""
        return cls(
            symbol=tick.symbol,
            ts=epoch_ms_to_utc(tick.epoch_ms),
            epochMs=tick.epoch_ms,
            bid=tick.bid,
            ask=tick.ask,
        )


class PredictionDoc(ContractModel):
    """One forecast record in ``predictions``. Loose on purpose: Phase 4 fixes
    the shape of the optional payload fields."""

    timestamp: int
    symbol: str
    forecast: Any | None = None
    quantiles: Any | None = None
    agentRefs: Any | None = None
    finalSignal: Any | None = None


class TradeDoc(ContractModel):
    """One closed trade in ``trades``. Timestamps are Unix milliseconds."""

    entry: float
    exit: float
    sl: float
    tp: float
    lots: float
    direction: Literal["long", "short"]
    openedAt: int
    closedAt: int
    pnl: float
    rMultiple: float
    outcome: Literal["win", "loss", "breakeven"]
    session: str
    mfe: float
    mae: float
    riskInputs: dict[str, Any] | None = None
    agentRunId: str | None = None


class EquityPointDoc(ContractModel):
    """One equity-curve sample in ``equity_curve``."""

    timestamp: int
    balance: float
    equity: float
    openExposure: float
    drawdownPct: float


class AgentLogDoc(ContractModel):
    """One agent call record in ``agent_logs``."""

    runId: str
    agent: str
    input: Any
    output: Any
    latencyMs: int
    model: str
    timestamp: int


class ConfigVersionDoc(ContractModel):
    """One audited config change in ``config_versions``."""

    changedAt: int
    diffs: list[ConfigDiff]
    reason: str


class RuntimeStateDoc(ContractModel):
    """The singleton runtime-state document in ``runtime_state``."""

    systemState: SystemState = "running"
    pausedAt: int | None = None
    pausedReason: str | None = None
    peakEquity: float = 0.0
    dayBaseline: float | None = None
    dayKey: str | None = None
    # Phase 4 pipeline single-flight marker (plan §9): run id holding the
    # guard plus its claim time (Unix ms). A stale marker (see
    # RuntimeStateService.claim_pipeline_run) is reclaimed so a restart
    # cannot orphan the guard; None means no active run.
    pipelineRunId: str | None = None
    pipelineClaimedAt: int | None = None


__all__ = [
    "DEFAULT_RISK_CONFIG",
    "AccountSummary",
    "AgentLogDoc",
    "Bar",
    "Candle",
    "ConfigDiff",
    "ConfigVersion",
    "ConfigVersionDoc",
    "ContractModel",
    "EquityPointDoc",
    "OhlcBarDoc",
    "Position",
    "PredictionDoc",
    "RiskConfig",
    "RuntimeStateDoc",
    "SystemState",
    "Tick",
    "TickDoc",
    "TradeDoc",
]
