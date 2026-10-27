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
import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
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
    #: Strategy tag (e.g. ``session_transition``); None for adopted/untagged legs.
    method: str | None = None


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

#: Strategy evaluation methods (P2-1). ``detector_only`` is the SHIPPED DEFAULT:
#: deterministic — the detector owns direction/entry/stop, no LLM decides.
#: ``multi_agent`` is the LEGACY LLM decider: non-default, kept selectable only.
#: Its LLM-chosen direction must be validated against the detector bias before
#: it could ever be trusted as a decider; do NOT silently re-enable it.
#: ``forecaster_only``/``fixed_fusion`` are the other selectable methods.
#: Kept as a ``Literal`` so mypy validates call sites and pydantic rejects
#: unknown values at the boundary.
StrategyMethod = Literal["multi_agent", "forecaster_only", "detector_only", "fixed_fusion"]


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


class SessionTransitionConfig(ContractModel):
    """Opt-in session-transition momentum strategy. Off by default; additive.

    The entry is a configurable broker ``HH:MM`` window start (live anchor 08:30
    broker, entry 10 minutes later), not a fixed 06:30 rule.
    """

    enabled: bool = False
    entryTimeBroker: str = "06:30"  # HH:MM, broker server clock (signal window start)
    exitTimeBroker: str = "07:45"  # HH:MM, broker server clock (hard time exit)
    minBodyAtr: float = Field(default=0.4, ge=0.0, le=3.0)
    slAtrMultiple: float = Field(default=0.75, gt=0.1, le=5.0)
    #: Fixed stop distance in pips (1 pip = $0.01); when set it replaces ``slAtrMultiple``.
    slPips: int | None = Field(default=None, gt=0, le=100_000)
    takeProfitR: float | None = Field(default=2.0, gt=0.0, le=10.0)
    #: Fixed take-profit distance in pips; when set it takes precedence over ``takeProfitR``.
    takeProfitPips: int | None = Field(default=None, gt=0, le=100_000)
    #: ``"live"`` = the Jev entry judge decides the side; ``"off"`` = the deterministic
    #: 10-minute-body rule.
    entryJudgeMode: Literal["off", "live"] = "off"
    notifySkips: bool = True

    @field_validator("entryTimeBroker", "exitTimeBroker")
    @classmethod
    def _broker_hhmm_must_be_valid(cls, value: str) -> str:
        if not re.fullmatch(r"^([01]\d|2[0-3]):[0-5]\d$", value):
            raise ValueError(f"must be HH:MM (00:00-23:59), got {value!r}")
        return value

    @model_validator(mode="after")
    def _entry_before_exit(self) -> "SessionTransitionConfig":
        entry = _hhmm_minutes(self.entryTimeBroker)
        exit_ = _hhmm_minutes(self.exitTimeBroker)
        if entry < 60:
            # Checked before the exit-interval gap so an entry inside the
            # 00:00-01:00 broker break reports the break reason even when the
            # exit is also too close.
            raise ValueError("entryTimeBroker must not fall inside the 00:00-01:00 broker break")
        # The entry instant is entryTimeBroker + 10 min (both signal bars closed),
        # so an exit at or before that instant can never close the trade.
        if exit_ <= entry + 10:
            raise ValueError("exitTimeBroker must be at least 10 minutes after entryTimeBroker")
        return self


def _hhmm_minutes(value: str) -> int:
    """``"HH:MM"`` as minutes since midnight (already validated by ``SessionTransitionConfig``)."""
    hour, minute = value.split(":")
    return int(hour) * 60 + int(minute)


class RiskConfig(ContractModel):
    """The risk parameter set, validated at the boundary.

    The Phase 3 fields (``weekendFlatTimeGMT`` et al.) are additive with
    defaults, so configs stored by Phase 2 validate unchanged and take the
    defaults on load.

    ``atrPeriod`` is deliberately NOT a field here (Phase 0 0.2): the ATR
    period has exactly one source of truth — ``StrategyParams.atr_period``
    (default 14, ``app/strategy/params.py``). A legacy operator value is still
    stored in Mongo (e.g. ``atrPeriod: 3``); ``extra="ignore"`` drops it on
    load instead of silently ignoring it at runtime. Backtests keep a separate
    per-run ``atrPeriod`` input on ``BacktestParams`` (not risk config), which
    overrides the default explicitly and is persisted in the run's sidecar.
    """

    riskPerTradePct: float = Field(ge=0, le=100)
    dailyLossCapPct: float = Field(ge=0, le=100)
    drawdownGatePct: float = Field(ge=0, le=100)
    openRiskCapPct: float = Field(ge=0, le=100)
    #: Catastrophe notional guard, NOT a sizing lever (roadmap 5.1). The default
    #: is 150 (raised from 10, see ``DEFAULT_RISK_CONFIG``) so ``riskPerTradePct``
    #: is the binding constraint; the field's upper bound is 200 (raised from 100)
    #: because a binding risk-based size can exceed 100% notional on gold while
    #: still being a sane stop-distance risk — the bound only rejects the absurd.
    maxPositionPct: float = Field(ge=0, le=200)
    kellyFraction: float = Field(ge=0, le=1)
    coolingOffHours: int = Field(ge=0)
    #: User-requested tactical rule: after a losing close, refuse a new entry in
    #: the same direction for this many minutes. 0 disables it. Opposite-
    #: direction entries are always allowed. Additive-with-default so stored
    #: configs validate unchanged.
    sameDirectionLossCooldownMinutes: int = Field(default=20, ge=0, le=120)
    #: Detector long-book switch. When false a long-bias setup is blocked with
    #: reason ``long-disabled``. Resolved per setup, so a UI save applies to the
    #: next scan (no restart).
    allowLongs: bool = True
    #: Enables the detector's counter-trend structure-break path (fade a trend
    #: once its extreme stops extending). Resolved per setup, like ``allowLongs``.
    counterTrendEnabled: bool = False
    trailingStopEnabled: bool
    #: Broker's last Friday M15 bar is 20:45 UTC and the market is closed by
    #: 21:00, so the flatten must fire *before* 21:00. 20:30 leaves one closed
    #: bar (20:30) and a 30-minute buffer; the Friday entry cutoff is 20:00.
    weekendFlatTimeGMT: str = "20:30 Friday"
    fridayEntryCutoffGMT: str = "20:00"
    sundayReopenGMT: str = "22:05"
    atrSlMultiplier: float = Field(default=1.5, gt=0)
    riskReward: float = Field(default=2.0, gt=0)
    atrTrailMultiplier: float = Field(default=2.0, gt=0)
    breakEvenBufferPoints: float = Field(default=10, ge=0)
    #: Near-target give-back exit (measured on 19-23 Oct: +$323 over a plain 2R
    #: target). Arms only once price is within ``tpGivebackArmR`` of the take
    #: profit, then market-closes when price retraces ``tpGivebackR`` from the
    #: best print. Both ``None`` = disabled. Resolves at wiring (restart).
    tpGivebackArmR: float | None = Field(default=None, ge=0)
    tpGivebackR: float | None = Field(default=None, gt=0)
    #: Strategy evaluation method (P2-1). Additive-with-default so configs
    #: stored before the method selector existed validate unchanged. Default is
    #: the shipped ``detector_only`` (deterministic, no LLM decider); the legacy
    #: ``multi_agent`` LLM path stays selectable but is NOT the default. Resolves
    #: per setup in live (like the rest of risk config) and per run in backtest.
    strategyMethod: StrategyMethod = "detector_only"
    #: Jev exit judge (P2-2). ``off`` = deterministic time stop; ``shadow`` =
    #: call and log but apply the deterministic rule; ``live`` = apply the
    #: bounded decision. Immediate (read per cycle, no restart).
    exitJudgeMode: Literal["off", "shadow", "live"] = "off"
    #: Pinned TypeSafe snapshot; the live client is built from Settings, this
    #: field records the intended model on the config/audit row.
    exitJudgeModel: str = "typesafe-ai/jev-1.14.0"
    exitJudgeMinBars: int = Field(default=2, ge=1)
    exitJudgeMaxBars: int = Field(default=32, ge=2)
    exitJudgeLossGraceBars: int = Field(default=8, ge=0)
    exitJudgeProfitFloorR: float = 0.25
    exitJudgeLossFloorR: float = -0.5
    exitJudgeHoldThreshold: float = Field(default=0.65, ge=0, le=1)
    exitJudgeCloseThreshold: float = Field(default=0.65, ge=0, le=1)
    #: Record-only; the live client timeout is Settings.exit_judge_timeout_s
    #: (read at wiring, restart to change).
    exitJudgeTimeoutS: float = Field(default=2.0, gt=0)
    #: Phase 4 meta-filter sizing mode (roadmap 4.5). Additive-with-default so
    #: pre-Phase-4 configs validate unchanged and behave byte-identically.
    #: ``off`` (default) never calls the meta-model; ``hard``/``linear``/``kelly``
    #: scale the engine's lots by :func:`app.meta.model.size_from_pwin` when the
    #: caller supplies a ``P(win)`` (see ``app.risk.engine.evaluate``'s optional
    #: ``p_win`` argument). The filter can only shrink size or reject — it never
    #: sets direction/entry/exit. **Inert until a trained artifact exists** and a
    #: caller supplies a probability; with no artifact ``p_win`` is ``None`` and
    #: an active mode fails closed (size 0). Read defensively by the engine.
    metaFilterMode: Literal["off", "hard", "linear", "kelly"] = "off"
    #: Phase 5 (roadmap 5.2-5.4) knobs. Every one defaults to its "off"/"unset"
    #: value (``None`` / ``False``), so the engine's output is byte-identical to
    #: the pre-Phase-5 behaviour unless an operator opts in — the live/backtest
    #: parity invariant holds by construction. Read defensively by the engine.
    #:
    #: ``volatilityTargetDailyPct``: desired realized daily portfolio vol as a
    #: % of equity. Single-symbol system, so "portfolio" == the one symbol's
    #: realized vol. ``None`` = off. When set, the risk budget is scaled by
    #: :func:`app.risk.engine.volatility_target_scale` using the caller's
    #: ``realized_daily_vol_pct``. The min/max scale bound the scaling factor.
    volatilityTargetDailyPct: float | None = Field(default=None, gt=0)
    volTargetMinScale: float = Field(default=0.25, gt=0, le=1)
    volTargetMaxScale: float = Field(default=2.0, ge=1)
    #: ``kellyFromPwin``: when ``True`` and a caller supplies ``p_win`` (with no
    #: explicit ``kelly_pct``), derive the Kelly risk-pct from that probability
    #: via :func:`app.risk.kelly.kelly_fraction_from_pwin`, using ``riskReward``
    #: as the payoff ratio. Default ``False`` = never consulted.
    kellyFromPwin: bool = False
    #: ``portfolioHeatPct``: total open risk incl. the candidate, as a % of
    #: equity; ``None`` = fall back to the existing ``openRiskCapPct`` gate.
    portfolioHeatPct: float | None = Field(default=None, ge=0, le=100)
    #: ``perDirectionOpenRiskCapPct``: open risk in one direction (long/short)
    #: incl. the candidate, as a % of equity. ``None`` = no per-direction cap.
    perDirectionOpenRiskCapPct: float | None = Field(default=None, ge=0, le=100)
    #: ``maxPositionsPerSymbol``: number of concurrently open tickets allowed on
    #: a symbol. ``None`` = unlimited (the pre-Phase-5 behaviour).
    maxPositionsPerSymbol: int | None = Field(default=None, ge=1)
    #: Phase 7 (roadmap Phase 7): primary-weighting mode for the bandit over the
    #: trend / range-fade / event-fade primaries. Additive-with-default so
    #: pre-Phase-7 configs validate unchanged and behave byte-identically.
    #: ``off`` (default) never consults the bandit; ``size`` scales the engine's
    #: lots by a per-primary multiplier the caller supplies (see
    #: ``app.bandit.service`` and ``app.risk.engine``'s optional
    #: ``primary_multiplier``). The bandit only reallocates weight among whole
    #: primaries -- it never tunes parameters, direction, entry, or exit.
    primaryWeightMode: Literal["off", "size"] = "off"
    #: Opt-in 06:30-broker session-transition strategy (own position slot, own
    #: SL/TP block, default off). Additive-with-default so stored configs load
    #: with the block disabled. Resolves like the rest of risk config.
    sessionTransition: SessionTransitionConfig = Field(default_factory=SessionTransitionConfig)

    @field_validator("weekendFlatTimeGMT", "fridayEntryCutoffGMT", "sundayReopenGMT")
    @classmethod
    def _hhmm_must_be_valid(cls, value: str) -> str:
        """Accept ``"HH:MM"`` with an optional trailing label (e.g. ``"20:30 Friday"``)."""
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
    # Option A: 0.5% keeps the MC P95 drawdown near 31% once the 150% notional
    # ceiling is released. Stored configs are migrated separately.
    riskPerTradePct=0.5,
    dailyLossCapPct=4,
    drawdownGatePct=5,
    coolingOffHours=24,
    openRiskCapPct=3,
    kellyFraction=0.25,
    trailingStopEnabled=False,
    # Roadmap 5.1: raised 10 -> 150 so ``riskPerTradePct`` binds. 150% notional
    # is a catastrophe guard only — far above any risk-based size at sane stops
    # — replacing the old 10% ceiling that vetoed or capped ordinary trades once
    # gold passed $3k. The old value conflated "max position" with "max risk".
    maxPositionPct=150,
    strategyMethod="detector_only",
    allowLongs=True,
    counterTrendEnabled=False,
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


class TradeLifecycleEvent(ContractModel):
    """One entry in a live trade's ``lifecycle`` array (Phase 5 plan §7.2).

    Every transition (open → modify → close, plus adopt/reconcile notes)
    appends one event with the actor that caused it; ``sl``/``tp`` carry the
    applied stop levels on ``modify`` events so intended-vs-applied review is
    possible without a second lookup.
    """

    timestamp: int
    kind: Literal["open", "modify", "close", "adopt", "reconcile", "note"]
    actor: Literal["loop", "broker", "operator", "weekend", "kill-switch"]
    price: float | None = None
    reason: str | None = None
    sl: float | None = None
    tp: float | None = None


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
    #: Entry-time stop price, frozen at ``record_open`` and never touched by a
    #: trailing/break-even ``modify``. ``sl`` is the live working stop; this is
    #: the original risk basis so ``rMultiple`` = ``pnl / (lots·|entry −
    #: initialSl|·contract_size)`` stays honest after the stop has moved
    #: (live↔backtest parity with ``runner.py``'s ``sl_dist``). Additive-with-
    #: default so pre-existing rows validate unchanged.
    initialSl: float | None = None
    # --- Phase 5 live extensions (plan §11): all optional, so documents
    # stored by earlier phases validate unchanged (``extra="ignore"`` drops
    # nothing here; missing keys take the defaults below). Open legs are
    # stored without the close-side fields above and therefore validate only
    # as raw documents until ``record_close`` resolves them; closed live legs
    # carry every legacy field plus these extras, so they validate as
    # ``TradeDoc`` exactly like pre-Phase-5 rows.
    ticket: str | None = None
    symbol: str | None = None
    setupId: str | None = None
    status: Literal["open", "closed"] | None = None
    lifecycle: list[TradeLifecycleEvent] = Field(default_factory=list)
    closeReason: str | None = None
    externallyOpened: bool = False
    #: The strategy method that produced this trade (P2-1). Optional so
    #: adopted/externally-opened legs and pre-method rows validate unchanged.
    method: str | None = None


class DecisionDoc(ContractModel):
    """One detector-only scan decision in ``setup_decisions``.

    ``setupId`` is the detector setup id, or ``scan@<timestamp>`` for a scan
    that produced no setup. ``ts`` is an aware-UTC copy of ``triggeredAt`` and
    is the TTL field (180 days). Outcome fields are filled when the trade
    closes; all are nullable so an in-flight decision is a valid document.
    """

    setupId: str
    triggeredAt: int
    ts: datetime
    symbol: str = ""
    timeframe: str = "M15"
    cycle: int = 0
    reason: str
    gate: str | None = None
    detail: str | None = None
    bias: str | None = None
    direction: str | None = None
    triggerPrice: float | None = None
    atr: float | None = None
    session: str | None = None
    regime: str | None = None
    distanceFromExtremeAtr: float | None = None
    rsi: float | None = None
    #: H1 level the trigger close touched (the setup's why); additive-with-
    #: default so pre-existing rows validate unchanged.
    touchedLevel: float | None = None
    traded: bool = False
    tradeId: str | None = None
    outcome: str | None = None
    rMultiple: float | None = None
    mfe: float | None = None
    mae: float | None = None
    timeStopBars: int | None = None
    timeStopR: float | None = None
    jevHoldProbability: float | None = None
    #: The session-transition entry judge's answer, so each trade is re-derivable.
    entryJudgeMode: str | None = None
    entryJudgeDirection: str | None = None
    entryJudgeConfidence: float | None = None
    entryJudgeReason: str | None = None
    entryJudgeModel: str | None = None
    entryJudgePromptHash: str | None = None
    closeReason: str | None = None


class EquityPointDoc(ContractModel):
    """One equity-curve sample in ``equity_curve``.

    ``provenance`` is additive (Phase 5 §8/§11): ``"live"`` for throttled
    tick-fold writes, ``"reconciled"`` for periodic broker-truth writes.
    ``None`` means a pre-Phase-5 document; readers must treat it as unknown.
    """

    timestamp: int
    balance: float
    equity: float
    openExposure: float
    drawdownPct: float
    provenance: Literal["live", "reconciled"] | None = None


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
    # Drawdown-cooldown latch (Unix ms, plan §5.3): the one source of truth for
    # a live fresh drawdown trip's expiry. While it is set (and unexpired) the
    # engine reports a cooldown verdict, never a fresh trip, so the latch cannot
    # re-arm forever. On expiry the peak baseline is reset to current equity.
    # Additive-with-default so documents stored before this field verify
    # unchanged (None = no active cooldown).
    drawdownCooldownUntil: int | None = None
    # Phase 4 pipeline single-flight marker (plan §9): run id holding the
    # guard plus its claim time (Unix ms). A stale marker (see
    # RuntimeStateService.claim_pipeline_run) is reclaimed so a restart
    # cannot orphan the guard; None means no active run.
    pipelineRunId: str | None = None
    pipelineClaimedAt: int | None = None


class PrimaryWeightsDoc(ContractModel):
    """Persisted Phase-7 bandit state: per-primary outcome history + weights."""

    mode: Literal["off", "size"] = "off"
    refreshedAt: datetime | None = None
    updatedAt: datetime | None = None
    #: primary value -> normalised allocation weight in [0, 1]
    weights: dict[str, float] = Field(default_factory=dict)
    #: primary value -> bounded recent outcome history (1 = win, 0 = loss)
    outcomes: dict[str, list[int]] = Field(default_factory=dict)
    #: BanditParams snapshot the weights were produced with. Bounded to the same
    #: ranges as ``app.bandit.thompson.BanditParams`` so a hand-written doc can
    #: never carry params the pure core would reject.
    window: int = Field(default=200, ge=1)
    decay: float = Field(default=1.0, gt=0, le=1)
    minObservations: int = Field(default=20, ge=1)
    minMultiplier: float = Field(default=0.5, gt=0, le=1)
    maxMultiplier: float = Field(default=1.5, ge=1)


class LlmUsageDoc(ContractModel):
    """One LLM call record in ``llm_usage`` (AI cost audit log).

    ``generationId`` is the step's LAST tool-loop round id (``None`` for
    single-shot calls without an id and for the local risk gate): one
    audit row aggregates N gateway rounds, so only the final round's id
    is kept for correlation. ``toolCallCount`` counts the tool calls that
    produced the row (0 for single-shot steps).
    """

    runId: str
    agent: str
    model: str
    promptVersion: str
    promptTokens: int
    completionTokens: int
    totalTokens: int
    costUsd: float | None
    costSource: Literal["gateway", "missing"]
    generationId: str | None
    latencyMs: float
    timestamp: int
    outcome: str | None = None
    errorCode: str | None = None
    toolCallCount: int = 0
    #: Agent-specific context for this call (exit judge: r/R, bars held,
    #: probabilities, and the exact input state, so a decision can be replayed).
    detail: dict[str, Any] | None = None


class LoopStateDoc(ContractModel):
    """The singleton loop-state marker in ``loop_state`` (Phase 5 plan §11).

    Written every scheduler cycle (heartbeat stamp + cycle counter, the
    watchdog's stall signal in plan §9) plus the active-ticket list, the
    in-flight setup/pipeline-run ids for crash recovery (plan §9.1), and the
    skip/parity counters surfaced on ``GET /api/loop/status`` (plan §10), and
    the last-traded-setup marker (dedup across restarts). Addressed by its
    fixed ``_id`` and upserted, so it can never multiply.
    """

    heartbeatMs: int = 0
    cycle: int = 0
    activeTickets: list[str] = Field(default_factory=list)
    inFlightSetupId: str | None = None
    inFlightRunId: str | None = None
    skipCount: int = 0
    parityMismatchCount: int = 0
    #: Newest successfully traded setup (id + wall-clock ms). Persisted so the
    #: restart-rescan of the newest closed bar (``BarTracker`` cold start) can
    #: be deduped instead of firing the same setup's pipeline/order again.
    lastTradedSetupId: str | None = None
    lastTradedAtMs: int = 0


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
    "DecisionDoc",
    "EquityPointDoc",
    "LlmUsageDoc",
    "LoopStateDoc",
    "OhlcBarDoc",
    "Position",
    "PredictionDoc",
    "PrimaryWeightsDoc",
    "RiskConfig",
    "RuntimeStateDoc",
    "SessionTransitionConfig",
    "StrategyMethod",
    "SystemState",
    "Tick",
    "TickDoc",
    "TradeDoc",
    "TradeLifecycleEvent",
]
