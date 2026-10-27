"""Async task for the opt-in session-transition strategy (configurable entry window).

The runner owns everything time-dependent: it wakes every ``poll_s``, converts
the UTC clock to the broker clock, reads the two closed M5 signal bars plus M15
for ATR (and a longer M5 history for the optional entry judge), and hands a sized
proposal to the shared ``trade_fn`` (fresh gates, sizing, ``place_order``,
open-leg write). It never writes a trade row itself: ``LifecycleManager`` resolves
every close, including the configured time-exit market close this task requests.

Timing convention (plan §4.4): ``entryTimeBroker`` is the signal-window START.
The entry fires at ``entryTimeBroker + SIGNAL_MINUTES`` (10 min), i.e. once both
M5 bars of the window are closed. Missing that window is a skip, never a
catch-up trade: after ``entry + ENTRY_TOLERANCE_S`` the day is done and the only
recorded outcome is one ``st-skip`` / ``no-data`` row.

No MT5, Mongo or FastAPI imports here: the broker, the open-leg store, the
notifier, the decision log and the clock are all injected, so tests drive the
whole state machine with ``FakeBroker`` and a stub store.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import date, datetime, timedelta
from typing import Any, Literal, Protocol

from app.broker.base import BrokerClient, BrokerError
from app.db.models import SessionTransitionConfig
from app.live.decisions import DecisionLog
from app.live.orders import OrderOutcome, OrderProposal
from app.logging_setup import log_extra
from app.risk.session import session_for_timestamp
from app.session_transition.judge import EntryJudge, build_entry_state
from app.session_transition.strategy import (
    ENTRY_TOLERANCE_S,
    SIGNAL_MINUTES,
    ST_METHOD,
    Skip,
    broker_hhmm_to_utc,
    decide_signal,
)
from app.strategy.indicators import atr
from app.timeutil import as_utc, now_utc, utc_to_epoch_ms, utc_to_epoch_seconds

logger = logging.getLogger(__name__)

_M5_SECONDS = 300
_M15_SECONDS = 900
#: Minimum closed M15 bars before ATR(14) is meaningful (period + 1).
_MIN_M15_BARS = 15
#: How long after the exit time a close failure is retried before one alert.
_EXIT_RETRY_S = 120


class OpenLegStore(Protocol):
    """The read-only slice of ``TradeLifecycleRepository`` the runner needs."""

    async def list_open(self, limit: int = 500) -> list[dict[str, Any]]:
        """Return open legs, oldest first."""
        ...


class SessionTransitionRunner:
    """One trade per broker day at ``entryTimeBroker + 10 min``, close at the exit time."""

    def __init__(
        self,
        *,
        broker: BrokerClient,
        symbol: str,
        trade_fn: Callable[[OrderProposal, float], Awaitable[OrderOutcome]],
        tick_fn: Callable[[], tuple[float, float] | None],
        store: OpenLegStore,
        config_fn: Callable[[], Any],
        notifier: Any | None,
        decision_log: DecisionLog | None,
        paused_fn: Callable[[], bool],
        loop_ok_fn: Callable[[], bool],
        offset_hours: float,
        judge: EntryJudge | None = None,
        clock: Callable[[], datetime] = now_utc,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        poll_s: float = 5.0,
    ) -> None:
        self._broker = broker
        self._symbol = symbol
        self._trade_fn = trade_fn
        self._tick_fn = tick_fn
        self._store = store
        self._config_fn = config_fn
        self._notifier = notifier
        self._decision_log = decision_log
        self._paused_fn = paused_fn
        self._loop_ok_fn = loop_ok_fn
        self._offset_hours = offset_hours
        self._judge = judge
        self._clock = clock
        self._sleep = sleep
        self._poll_s = poll_s
        #: Broker day whose entry has already been decided (trade, skip or error).
        self._handled_date: date | None = None
        #: Broker day whose "armed" line was already logged.
        self._armed_date: date | None = None
        #: Tickets already alerted after the close-retry window elapsed.
        self._exit_alerted: set[int] = set()
        #: Tickets whose time exit already ran (True or "already gone" False).
        self._exit_done: set[int] = set()
        #: Broker day already logged as "entry blocked: core loop not running".
        self._halted_date: date | None = None

    async def run_forever(self) -> None:
        """Poll forever; a failing step is logged and never stops the task."""
        while True:
            try:
                await self._step(self._clock())
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Session-transition step failed; continuing")
            await self._sleep(self._poll_s)

    async def _step(self, now_utc: datetime) -> None:
        """One poll: arm, enter inside the window, or time-exit; otherwise idle."""
        cfg = self._config_fn()
        if cfg is None:
            return
        st = getattr(cfg, "sessionTransition", None)
        if st is None or not st.enabled:
            return
        if self._paused_fn():
            return

        now = as_utc(now_utc)
        broker_now = now + timedelta(hours=self._offset_hours)
        day = broker_now.date()
        is_weekday = day.weekday() < 5
        entry = broker_hhmm_to_utc(day, st.entryTimeBroker, self._offset_hours) + timedelta(
            minutes=SIGNAL_MINUTES
        )
        exit_ = broker_hhmm_to_utc(day, st.exitTimeBroker, self._offset_hours)

        if entry - timedelta(seconds=60) <= now < entry and self._armed_date != day:
            entry_broker = entry + timedelta(hours=self._offset_hours)
            logger.info(
                "Session-transition armed for %s; entry %s broker",
                day,
                entry_broker.strftime("%H:%M"),
            )
            self._armed_date = day

        if is_weekday and entry <= now < entry + timedelta(seconds=ENTRY_TOLERANCE_S):
            await self._maybe_enter(now, entry, day, st, exit_at=exit_)
        elif (
            is_weekday
            and entry + timedelta(seconds=ENTRY_TOLERANCE_S) <= now < exit_
            and self._handled_date != day
        ):
            # One catch-up row (never a trade) so a missed window stays visible.
            if self._halted_date == day:
                await self._finish_skip(
                    day,
                    entry,
                    "loop-halted",
                    "entry window elapsed while the core loop was halted",
                    st,
                    now=now,
                )
            else:
                await self._finish_skip(
                    day, entry, "no-data", "entry window elapsed without a decision", st, now=now
                )
        elif exit_ <= now < exit_ + timedelta(minutes=5):
            await self._maybe_exit(now, exit_, day, st)

    async def _maybe_enter(
        self,
        now: datetime,
        entry: datetime,
        day: date,
        cfg: SessionTransitionConfig,
        *,
        exit_at: datetime,
    ) -> None:
        """Enter once per day when the window data, the entry gate and the quote all agree."""
        # A halted core loop blocks new entries; the time exit below still runs.
        if not self._loop_ok_fn():
            if self._halted_date != day:
                logger.info("Session-transition entry blocked for %s: core loop not running", day)
                self._halted_date = day
            return
        if self._handled_date == day:
            return
        try:
            legs = await self._store.list_open()
        except Exception:
            logger.warning("Session-transition open-leg read failed; retrying", exc_info=True)
            return
        if any(leg.get("method") == ST_METHOD for leg in legs):
            self._handled_date = day
            logger.info("Session-transition skipped for %s: an open ST leg exists", day)
            return
        if now > entry + timedelta(seconds=ENTRY_TOLERANCE_S):  # _step normally bounds this
            self._handled_date = day
            return

        try:
            # 140 bars is free and gives the judge state ~48 closed M5 bars (4 h return).
            m5 = await self._broker.rates_from_pos("M5", 140)
            m15 = await self._broker.rates_from_pos("M15", 50)
        except BrokerError as exc:
            logger.warning(
                "Session-transition rates read failed; retrying",
                extra=log_extra(symbol=self._symbol, error=str(exc)),
            )
            return

        now_epoch = utc_to_epoch_seconds(now)
        m5_closed = [bar for bar in m5 if bar.time + _M5_SECONDS <= now_epoch]
        # ATR must predate the signal window (plan §3.1): the M15 bar covering
        # 06:30-06:40 is still forming (or just closed) and would leak the move.
        signal_start_epoch = utc_to_epoch_seconds(entry) - SIGNAL_MINUTES * 60
        m15_closed = [bar for bar in m15 if bar.time + _M15_SECONDS <= signal_start_epoch]
        if len(m15_closed) < _MIN_M15_BARS:
            return
        atr_value = atr(m15_closed, 14)[-1]

        tick = self._tick_fn()
        if tick is None:
            return
        mid = (tick[0] + tick[1]) / 2

        judge_ctx: dict[str, Any] | None = None
        direction: Literal["long", "short"] | None = None
        if cfg.entryJudgeMode == "live":
            if self._judge is None:
                await self._finish_skip(
                    day,
                    entry,
                    "judge-unavailable",
                    "entry judge not configured",
                    cfg,
                    now=now,
                    judge={"mode": "live"},
                )
                return
            state = build_entry_state(
                symbol=self._symbol,
                bars_m5=m5_closed,
                atr=atr_value,
                mid=mid,
                entry_ts_utc=entry,
                exit_ts_utc=exit_at,
            )
            try:
                answer = await self._judge.decide(state)
            except Exception:
                # Never trade a default side on a failed judge call.
                logger.warning(
                    "Session-transition entry judge failed; skipping %s", day, exc_info=True
                )
                answer = None
            if answer is None:
                await self._finish_skip(
                    day,
                    entry,
                    "judge-unavailable",
                    "entry judge returned no decision",
                    cfg,
                    now=now,
                    judge={"mode": "live"},
                )
                return
            judge_ctx = {
                "mode": "live",
                "direction": answer.action,
                "confidence": answer.confidence,
                "reason": answer.reason,
                "model": answer.model,
                "promptHash": answer.prompt_hash,
            }
            if answer.action == "no_trade":
                await self._finish_skip(
                    day,
                    entry,
                    "judge-no-trade",
                    f"confidence={answer.confidence:.2f} {answer.reason}".strip(),
                    cfg,
                    now=now,
                    judge=judge_ctx,
                )
                return
            if answer.action == "long":
                direction = "long"
            elif answer.action == "short":
                direction = "short"
            else:
                await self._finish_skip(
                    day,
                    entry,
                    "judge-unavailable",
                    f"unexpected judge action {answer.action}",
                    cfg,
                    now=now,
                    judge=judge_ctx,
                )
                return
            # The judge may take seconds; price now is the entry, not the pre-call sample.
            fresh = self._tick_fn()
            if fresh is not None:
                mid = (fresh[0] + fresh[1]) / 2

        decision = decide_signal(
            bars_m5=m5_closed,
            atr=atr_value,
            mid=mid,
            entry_ts_utc=entry,
            cfg=cfg,
            direction=direction,
        )
        if isinstance(decision, Skip):
            await self._finish_skip(
                day, entry, decision.reason, decision.detail, cfg, now=now, judge=judge_ctx
            )
            return

        proposal = OrderProposal(
            symbol=self._symbol,
            direction=decision.direction,
            entry=decision.entry,
            sl=decision.sl,
            tp=decision.tp,
            lots=100.0,
            setup_id=f"ST@{day.isoformat()}",
            run_id=f"st-{day.isoformat()}",
            session=session_for_timestamp(utc_to_epoch_ms(entry)),
            method=ST_METHOD,
            atr=decision.atr,
            sl_distance=decision.sl_distance,
        )
        try:
            outcome = await self._trade_fn(proposal, mid)
        except Exception:
            # Never risk a duplicate send: an unexpected failure ends the day.
            logger.exception("Session-transition trade call failed; marking %s handled", day)
            self._handled_date = day
            await self._record_decision(
                ts=entry,
                day=day,
                reason="st-skip",
                gate="error",
                detail="trade call raised",
                direction=decision.direction,
                mid=mid,
                atr=decision.atr,
                traded=False,
                judge=judge_ctx,
            )
            if cfg.notifySkips:
                self._notify(f"{cfg.entryTimeBroker} ST skip — error (trade call raised)")
            return

        self._handled_date = day
        filled = outcome.status == "filled"
        await self._record_decision(
            ts=entry,
            day=day,
            reason="st-filled" if filled else "st-skip",
            gate=outcome.gate,
            detail=outcome.reason or outcome.status,
            direction=decision.direction,
            mid=mid,
            atr=decision.atr,
            traded=filled,
            judge=judge_ctx,
        )
        if not filled and cfg.notifySkips:
            self._notify(
                f"{cfg.entryTimeBroker} ST skip — {outcome.gate or outcome.status} "
                f"({outcome.reason or outcome.status})"
            )

    async def _finish_skip(
        self,
        day: date,
        entry: datetime,
        reason: str,
        detail: str,
        cfg: SessionTransitionConfig,
        *,
        now: datetime,
        judge: Mapping[str, Any] | None = None,
    ) -> None:
        """Mark the day handled, record one ``st-skip`` row and notify once."""
        self._handled_date = day
        logger.info("Session-transition skip for %s at %s: %s", day, now.isoformat(), reason)
        await self._record_decision(
            ts=entry,
            day=day,
            reason="st-skip",
            gate=reason,
            detail=detail,
            traded=False,
            judge=judge,
        )
        if cfg.notifySkips:
            self._notify(f"{cfg.entryTimeBroker} ST skip — {reason} ({detail})")

    async def _maybe_exit(
        self, now: datetime, exit_at: datetime, day: date, cfg: SessionTransitionConfig
    ) -> None:
        """Market-close open ST legs at the time exit; never write the close bookkeeping."""
        try:
            legs = await self._store.list_open()
        except Exception:
            logger.warning(
                "Session-transition open-leg read failed before the time exit; retrying",
                exc_info=True,
            )
            return
        st_legs = [leg for leg in legs if leg.get("method") == ST_METHOD]
        if not st_legs:
            return

        for leg in st_legs:
            try:
                ticket = int(leg["ticket"])
            except (KeyError, TypeError, ValueError):
                continue
            if ticket in self._exit_done:
                continue
            if now > exit_at + timedelta(seconds=_EXIT_RETRY_S):
                if ticket not in self._exit_alerted:
                    self._notify(
                        f"{cfg.entryTimeBroker} ST close failed for ticket {ticket}; "
                        "global time stop will act"
                    )
                    self._exit_alerted.add(ticket)
                continue
            try:
                closed = await self._broker.close_position(ticket)
            except BrokerError as exc:
                logger.warning(
                    "Session-transition close failed for ticket %s; retrying next poll",
                    ticket,
                    extra=log_extra(symbol=self._symbol, ticket=ticket, error=str(exc)),
                )
                continue
            if closed:
                logger.info("Session-transition time exit closed ticket %s on %s", ticket, day)
            else:
                logger.info(
                    "Session-transition time exit: ticket %s already closed by broker/manual",
                    ticket,
                )
            # True = closed now, False = already gone; either way never re-send.
            self._exit_done.add(ticket)

    async def _record_decision(
        self,
        *,
        ts: datetime,
        day: date,
        reason: str,
        gate: str | None,
        detail: str | None,
        direction: str | None = None,
        mid: float | None = None,
        atr: float | None = None,
        traded: bool = False,
        judge: Mapping[str, Any] | None = None,
    ) -> None:
        """Write one decision row; a missing or failing log never breaks the runner."""
        if self._decision_log is None:
            return
        context: dict[str, Any] = {
            "symbol": self._symbol,
            "timeframe": "M5",
            "direction": direction,
            "trigger_price": mid,
            "atr": atr,
            "session": session_for_timestamp(utc_to_epoch_ms(ts)),
            "traded": traded,
        }
        try:
            await self._decision_log.record(
                cycle=0,
                timestamp_ms=utc_to_epoch_ms(ts),
                setup_id=f"ST@{day.isoformat()}",
                reason=reason,
                gate=gate,
                detail=detail,
                context=context,
                judge=judge,
            )
        except Exception:
            logger.warning("Session-transition decision write failed; continuing", exc_info=True)

    def _notify(self, text: str) -> None:
        """Fire-and-forget a Telegram text through the injected notifier."""
        if self._notifier is not None:
            self._notifier.notify_text(text)


__all__ = ["SessionTransitionRunner"]
