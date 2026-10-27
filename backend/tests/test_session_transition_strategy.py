"""Pure tests for the opt-in session-transition rule and its config block.

The ``entry_ts_utc`` convention under test: it is the ENTRY instant, i.e. the
signal-window start (``entryTimeBroker``, 06:30 broker by default) + 10 minutes.
The two M5 signal bars therefore open at ``entry_ts_utc - 10 min`` and
``entry_ts_utc - 5 min`` and are both closed at ``entry_ts_utc``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from typing import Literal

import pytest
from pydantic import ValidationError

from app.broker.base import Bar
from app.db.models import DEFAULT_RISK_CONFIG, RiskConfig, SessionTransitionConfig
from app.session_transition import (
    SIGNAL_MINUTES,
    Signal,
    Skip,
    broker_hhmm_to_utc,
    decide_signal,
    minutes_of_day,
)
from app.session_transition.strategy import PIP_PRICE

BROKER_DAY = date(2026, 10, 26)
OFFSET_HOURS = 3
SIGNAL_START = broker_hhmm_to_utc(BROKER_DAY, "06:30", OFFSET_HOURS)
ENTRY_TS = SIGNAL_START + timedelta(minutes=SIGNAL_MINUTES)
ATR = 2.0
MID = 3300.0


def _bar(open_time: datetime, open_: float, close: float) -> Bar:
    return Bar(
        time=int(open_time.timestamp()),
        open=open_,
        high=max(open_, close),
        low=min(open_, close),
        close=close,
        volume=1,
    )


def _signal_bars(body: float, *, start: float = MID) -> list[Bar]:
    """The two closed M5 bars whose 10-minute body is ``body``."""
    return [
        _bar(SIGNAL_START, start, start + body),
        _bar(SIGNAL_START + timedelta(minutes=5), start + body, start + body),
    ]


def _decide(
    *,
    body: float = 2.0,
    bars: list[Bar] | None = None,
    atr: float = ATR,
    mid: float = MID,
    entry_ts: datetime = ENTRY_TS,
    cfg: SessionTransitionConfig | None = None,
    direction: Literal["long", "short"] | None = None,
) -> Signal | Skip:
    return decide_signal(
        bars_m5=_signal_bars(body) if bars is None else bars,
        atr=atr,
        mid=mid,
        entry_ts_utc=entry_ts,
        cfg=cfg if cfg is not None else SessionTransitionConfig(),
        direction=direction,
    )


def _signal(result: Signal | Skip) -> Signal:
    assert isinstance(result, Signal)
    return result


def _skip_reason(result: Signal | Skip) -> str:
    assert isinstance(result, Skip)
    return result.reason


# ---------------------------------------------------------------------------
# Clock helpers
# ---------------------------------------------------------------------------


class TestClock:
    def test_signal_start_and_entry_instant(self) -> None:
        # The default 06:30 broker window start is 03:30 UTC on a UTC+3 server;
        # the entry instant is 10 minutes later, 03:40 UTC.
        expected_start = datetime(2026, 10, 26, 3, 30, tzinfo=UTC)
        expected_entry = datetime(2026, 10, 26, 3, 40, tzinfo=UTC)
        assert expected_start == SIGNAL_START
        assert expected_entry == ENTRY_TS

    @pytest.mark.parametrize(("offset", "expected"), [(3, (3, 30)), (2, (4, 30))])
    def test_broker_hhmm_to_utc_offsets(self, offset: float, expected: tuple[int, int]) -> None:
        got = broker_hhmm_to_utc(BROKER_DAY, "06:30", offset)
        assert got == datetime(2026, 10, 26, *expected, tzinfo=UTC)
        assert got.tzinfo is UTC

    def test_broker_hhmm_to_utc_rolls_back_a_utc_day(self) -> None:
        assert broker_hhmm_to_utc(BROKER_DAY, "00:30", 3) == datetime(
            2026, 10, 25, 21, 30, tzinfo=UTC
        )

    @pytest.mark.parametrize("bad", ["6:30", "24:00", "06:60", "0630", "06:30:00", "", "06:3"])
    def test_invalid_hhmm_rejected(self, bad: str) -> None:
        with pytest.raises(ValueError, match="HH:MM"):
            minutes_of_day(bad)
        with pytest.raises(ValueError, match="HH:MM"):
            broker_hhmm_to_utc(BROKER_DAY, bad, OFFSET_HOURS)

    def test_minutes_of_day(self) -> None:
        assert minutes_of_day("00:00") == 0
        assert minutes_of_day("06:30") == 390
        assert minutes_of_day("23:59") == 1439

    def test_non_utc_aware_entry_ts_is_normalised(self) -> None:
        plus_two = ENTRY_TS.astimezone(timezone(timedelta(hours=2)))
        assert plus_two.utcoffset() == timedelta(hours=2)
        assert _signal(_decide(entry_ts=plus_two)).body == pytest.approx(2.0)


# ---------------------------------------------------------------------------
# Decision
# ---------------------------------------------------------------------------


class TestDecideSignal:
    def test_positive_body_is_long(self) -> None:
        signal = _signal(_decide(body=2.0))
        assert signal.direction == "long"
        assert signal.entry == MID

    def test_negative_body_is_short(self) -> None:
        signal = _signal(_decide(body=-2.0))
        assert signal.direction == "short"
        assert signal.entry == MID

    def test_zero_body_is_flat_open(self) -> None:
        assert _skip_reason(_decide(body=0.0)) == "flat-open"

    def test_zero_body_is_flat_even_with_zero_filter(self) -> None:
        # minBodyAtr=0 makes the threshold 0, so only the explicit zero check fires.
        cfg = SessionTransitionConfig(minBodyAtr=0.0)
        assert _skip_reason(_decide(body=0.0, cfg=cfg)) == "flat-open"

    def test_long_geometry(self) -> None:
        signal = _signal(_decide(body=2.0))
        assert signal.sl < signal.entry < signal.tp
        assert signal.sl_distance == pytest.approx(0.75 * ATR)
        assert signal.sl == pytest.approx(MID - 1.5)
        assert signal.tp == pytest.approx(MID + 3.0)

    def test_short_geometry(self) -> None:
        signal = _signal(_decide(body=-2.0))
        assert signal.tp < signal.entry < signal.sl
        assert signal.sl_distance == pytest.approx(0.75 * ATR)
        assert signal.sl == pytest.approx(MID + 1.5)
        assert signal.tp == pytest.approx(MID - 3.0)

    def test_non_default_geometry(self) -> None:
        # 1.5 ATR stop and 3R target: sl distance 3.0, tp distance 9.0.
        cfg = SessionTransitionConfig(slAtrMultiple=1.5, takeProfitR=3.0)
        long = _signal(_decide(body=2.0, cfg=cfg))
        assert (long.sl, long.entry, long.tp) == (MID - 3.0, MID, MID + 9.0)
        short = _signal(_decide(body=-2.0, cfg=cfg))
        assert (short.tp, short.entry, short.sl) == (MID - 9.0, MID, MID + 3.0)

    def test_long_and_short_mirror_exactly(self) -> None:
        long = _signal(_decide(body=2.0))
        short = _signal(_decide(body=-2.0))
        assert long.sl_distance == short.sl_distance
        assert long.entry - long.sl == short.sl - short.entry
        assert long.tp - long.entry == short.entry - short.tp
        assert long.atr == short.atr == ATR
        assert long.body == -short.body

    def test_body_uses_second_close_minus_first_open(self) -> None:
        # Every OHLC value differs, so a body taken from first.open/first.close
        # or second.open/second.close would produce a different number.
        bars = [
            _bar(SIGNAL_START, 3300.5, 3301.5),
            _bar(SIGNAL_START + timedelta(minutes=5), 3302.0, 3303.0),
        ]
        signal = _signal(_decide(bars=bars, mid=3400.0))
        assert signal.entry == 3400.0
        assert signal.body == pytest.approx(2.5)  # second.close - first.open
        assert signal.body != bars[0].close - bars[0].open  # 1.0
        assert signal.body != bars[1].close - bars[1].open  # 1.0

    def test_threshold_is_inclusive(self) -> None:
        # threshold = 0.5 * 1.0 = 0.5 exactly; a 0.5 body is a trade.
        cfg = SessionTransitionConfig(minBodyAtr=0.5)
        signal = _signal(_decide(body=0.5, atr=1.0, cfg=cfg))
        assert signal.direction == "long"
        assert signal.body == 0.5

    def test_just_below_threshold_is_flat_open(self) -> None:
        cfg = SessionTransitionConfig(minBodyAtr=0.5)
        result = _decide(body=0.5 - 1e-9, atr=1.0, cfg=cfg)
        assert _skip_reason(result) == "flat-open"
        assert isinstance(result, Skip) and "threshold" in result.detail

    def test_body_filter_scales_with_atr(self) -> None:
        # threshold = 0.5 * 4.0 = 2.0: a 1.5 body is flat, a 2.0 body trades.
        cfg = SessionTransitionConfig(minBodyAtr=0.5)
        assert _skip_reason(_decide(body=1.5, atr=4.0, cfg=cfg)) == "flat-open"
        signal = _signal(_decide(body=2.0, atr=4.0, cfg=cfg))
        assert signal.direction == "long"

    def test_take_profit_none_means_no_broker_tp(self) -> None:
        cfg = SessionTransitionConfig(takeProfitR=None)
        assert _signal(_decide(body=2.0, cfg=cfg)).tp == 0.0
        assert _signal(_decide(body=-2.0, cfg=cfg)).tp == 0.0

    def test_missing_signal_bars_are_no_data(self) -> None:
        first = _bar(SIGNAL_START, MID, MID + 2.0)
        second = _bar(SIGNAL_START + timedelta(minutes=5), MID + 2.0, MID + 2.0)
        assert _skip_reason(_decide(bars=[])) == "no-data"
        assert _skip_reason(_decide(bars=[first])) == "no-data"
        assert _skip_reason(_decide(bars=[second])) == "no-data"

    def test_closed_bars_at_wrong_epochs_are_no_data(self) -> None:
        # Both bars are closed, but neither opens at the expected signal epoch:
        # decide_signal never substitutes a nearby bar.
        bars = [
            _bar(SIGNAL_START - timedelta(minutes=10), MID, MID + 3.0),
            _bar(SIGNAL_START - timedelta(minutes=5), MID + 3.0, MID + 3.0),
        ]
        assert _skip_reason(_decide(bars=bars)) == "no-data"

    def test_unclosed_bar_is_not_used(self) -> None:
        # A bar opening 1 s before the entry instant is still forming at the
        # entry instant, and it is not the expected 06:35 epoch either.
        forming = [
            _bar(SIGNAL_START, MID, MID + 2.0),
            _bar(ENTRY_TS - timedelta(seconds=299), MID + 2.0, MID + 4.0),
        ]
        assert _skip_reason(_decide(bars=forming)) == "no-data"

    def test_future_bar_is_ignored(self) -> None:
        future = _bar(ENTRY_TS + timedelta(minutes=5), MID + 500.0, MID - 500.0)
        signal = _signal(_decide(bars=[*_signal_bars(2.0), future]))
        assert signal.direction == "long"
        assert signal.body == pytest.approx(2.0)

    @pytest.mark.parametrize("bad_atr", [0.0, -1.0, float("nan"), float("inf")])
    def test_bad_atr_is_rejected(self, bad_atr: float) -> None:
        assert _skip_reason(_decide(atr=bad_atr)) == "bad-atr"

    @pytest.mark.parametrize("bad_mid", [0.0, -5.0, float("nan"), float("inf")])
    def test_bad_mid_is_rejected(self, bad_mid: float) -> None:
        assert _skip_reason(_decide(mid=bad_mid)) == "bad-quote"

    def test_negative_computed_sl_is_bad_quote(self) -> None:
        # mid=1.0, atr=2.0 -> sl = 1.0 - 1.5 = -0.5 for a long.
        assert _skip_reason(_decide(body=2.0, mid=1.0)) == "bad-quote"

    def test_non_positive_computed_tp_is_bad_quote(self) -> None:
        # mid=1.0, atr=2.0 -> short tp = 1.0 - 3.0 = -2.0.
        assert _skip_reason(_decide(body=-2.0, mid=1.0)) == "bad-quote"


# ---------------------------------------------------------------------------
# Judge direction override + fixed-pip geometry
# ---------------------------------------------------------------------------


class TestJudgeDirectionAndPips:
    @pytest.mark.parametrize(
        ("direction", "expected"),
        [
            ("long", (3997.00, 4000.00, 4008.72)),
            ("short", (4003.00, 4000.00, 3991.28)),
        ],
    )
    def test_pip_geometry(
        self,
        direction: Literal["long", "short"],
        expected: tuple[float, float, float],
    ) -> None:
        cfg = SessionTransitionConfig(slPips=300, takeProfitPips=872)
        signal = _signal(_decide(mid=4000.0, cfg=cfg, direction=direction))
        assert (signal.sl, signal.entry, signal.tp) == pytest.approx(expected)
        assert signal.sl_distance == pytest.approx(3.0)
        assert signal.sl_distance == pytest.approx(300 * PIP_PRICE)

    def test_take_profit_pips_beats_take_profit_r(self) -> None:
        # 2R on a 3.0 stop would be +6.00; the fixed 872 pips wins.
        cfg = SessionTransitionConfig(slPips=300, takeProfitPips=872, takeProfitR=2.0)
        assert _signal(_decide(mid=4000.0, cfg=cfg)).tp == pytest.approx(4008.72)

    def test_sl_pips_beats_sl_atr_multiple(self) -> None:
        # 2.0 ATR with ATR=2.0 would be a 4.0 stop; the fixed 300 pips wins.
        cfg = SessionTransitionConfig(slPips=300, slAtrMultiple=2.0)
        signal = _signal(_decide(mid=4000.0, cfg=cfg))
        assert signal.sl_distance == pytest.approx(3.0)
        assert signal.sl == pytest.approx(3997.0)

    def test_no_target_when_neither_pip_nor_r_is_set(self) -> None:
        cfg = SessionTransitionConfig(takeProfitPips=None, takeProfitR=None)
        assert _signal(_decide(body=2.0, cfg=cfg)).tp == 0.0
        assert _signal(_decide(body=-2.0, cfg=cfg)).tp == 0.0

    @pytest.mark.parametrize("direction", ["long", "short"])
    def test_judge_direction_skips_the_body_filter(
        self, direction: Literal["long", "short"]
    ) -> None:
        # minBodyAtr=0.4 would skip a zero body; the judge replaces that filter.
        cfg = SessionTransitionConfig(minBodyAtr=0.4)
        signal = _signal(_decide(body=0.0, cfg=cfg, direction=direction))
        assert signal.direction == direction
        assert signal.body == 0.0

    def test_judge_direction_still_rejects_bad_atr(self) -> None:
        result = _decide(atr=0.0, direction="long")
        assert _skip_reason(result) == "bad-atr"


# ---------------------------------------------------------------------------
# Config model
# ---------------------------------------------------------------------------


class TestSessionTransitionConfig:
    def test_defaults(self) -> None:
        cfg = SessionTransitionConfig()
        assert cfg.enabled is False
        assert (cfg.entryTimeBroker, cfg.exitTimeBroker) == ("06:30", "07:45")
        assert (cfg.minBodyAtr, cfg.slAtrMultiple, cfg.takeProfitR) == (0.4, 0.75, 2.0)
        assert (cfg.slPips, cfg.takeProfitPips, cfg.entryJudgeMode) == (None, None, "off")
        assert cfg.notifySkips is True

    @pytest.mark.parametrize("bad", ["6:30", "24:00", "06:60", "0630", ""])
    def test_invalid_entry_or_exit_time_rejected(self, bad: str) -> None:
        with pytest.raises(ValidationError, match="HH:MM"):
            SessionTransitionConfig(entryTimeBroker=bad)
        with pytest.raises(ValidationError, match="HH:MM"):
            SessionTransitionConfig(exitTimeBroker=bad)

    @pytest.mark.parametrize(
        ("entry", "exit_"),
        [
            ("07:45", "07:45"),  # equal
            ("08:00", "07:45"),  # earlier
            ("07:30", "07:35"),  # inside the 10-minute signal window
            ("07:30", "07:40"),  # exactly the entry instant: still unusable
        ],
    )
    def test_exit_must_be_after_the_entry_instant(self, entry: str, exit_: str) -> None:
        with pytest.raises(ValidationError, match="at least 10 minutes after entryTimeBroker"):
            SessionTransitionConfig(entryTimeBroker=entry, exitTimeBroker=exit_)

    @pytest.mark.parametrize(
        ("entry", "exit_"),
        [
            ("07:30", "07:41"),  # first usable minute after the entry instant
            ("06:30", "07:40"),  # 70 minutes, the shortest useful hold
            ("06:30", "07:45"),  # shipped default
        ],
    )
    def test_exit_after_the_entry_instant_is_allowed(self, entry: str, exit_: str) -> None:
        cfg = SessionTransitionConfig(entryTimeBroker=entry, exitTimeBroker=exit_)
        assert (cfg.entryTimeBroker, cfg.exitTimeBroker) == (entry, exit_)

    def test_entry_inside_broker_break_rejected(self) -> None:
        with pytest.raises(ValidationError, match="00:00-01:00 broker break"):
            SessionTransitionConfig(entryTimeBroker="00:30", exitTimeBroker="07:45")

    def test_entry_at_break_boundary_is_allowed(self) -> None:
        cfg = SessionTransitionConfig(entryTimeBroker="01:00", exitTimeBroker="02:00")
        assert cfg.entryTimeBroker == "01:00"

    def test_custom_block_is_valid(self) -> None:
        cfg = SessionTransitionConfig(
            enabled=True,
            entryTimeBroker="05:30",
            exitTimeBroker="06:45",
            minBodyAtr=0.8,
            slAtrMultiple=1.0,
            takeProfitR=None,
        )
        assert cfg.enabled is True
        assert cfg.takeProfitR is None

    @pytest.mark.parametrize(
        "overrides",
        [
            {"minBodyAtr": -0.1},
            {"minBodyAtr": 3.1},
            {"slAtrMultiple": 0.1},
            {"slAtrMultiple": 5.1},
            {"takeProfitR": 0.0},
            {"takeProfitR": 10.1},
        ],
    )
    def test_out_of_range_values_rejected(self, overrides: dict[str, float]) -> None:
        with pytest.raises(ValidationError):
            SessionTransitionConfig(**overrides)


class TestRiskConfigRoundTrip:
    def test_default_risk_config_carries_block_off(self) -> None:
        assert DEFAULT_RISK_CONFIG.sessionTransition == SessionTransitionConfig()
        assert DEFAULT_RISK_CONFIG.sessionTransition.enabled is False

    def test_camel_case_block_round_trips(self) -> None:
        raw = {
            **DEFAULT_RISK_CONFIG.model_dump(by_alias=True),
            "sessionTransition": {
                "enabled": True,
                "entryTimeBroker": "05:30",
                "exitTimeBroker": "06:45",
                "minBodyAtr": 0.6,
                "slAtrMultiple": 1.0,
                "takeProfitR": None,
                "notifySkips": False,
            },
        }
        cfg = RiskConfig.model_validate(raw)
        assert isinstance(cfg.sessionTransition, SessionTransitionConfig)
        assert cfg.sessionTransition.enabled is True
        assert cfg.sessionTransition.entryTimeBroker == "05:30"
        assert cfg.sessionTransition.takeProfitR is None
        assert cfg.sessionTransition.notifySkips is False

        dumped = cfg.model_dump(by_alias=True)["sessionTransition"]
        assert dumped["entryTimeBroker"] == "05:30"
        assert set(dumped) == {
            "enabled",
            "entryTimeBroker",
            "exitTimeBroker",
            "minBodyAtr",
            "slAtrMultiple",
            "slPips",
            "takeProfitR",
            "takeProfitPips",
            "entryJudgeMode",
            "notifySkips",
        }

    def test_legacy_document_without_block_loads_defaults(self) -> None:
        legacy = DEFAULT_RISK_CONFIG.model_dump(by_alias=True)
        legacy.pop("sessionTransition")
        cfg = RiskConfig.model_validate(legacy)
        assert cfg.sessionTransition.enabled is False
        assert cfg.sessionTransition.entryTimeBroker == "06:30"
        assert cfg.sessionTransition.exitTimeBroker == "07:45"
        assert cfg.sessionTransition.minBodyAtr == 0.4
        assert cfg.sessionTransition.slAtrMultiple == 0.75
        assert cfg.sessionTransition.takeProfitR == 2.0
        assert cfg.sessionTransition.notifySkips is True

    def test_defaults_are_not_shared_between_instances(self) -> None:
        legacy = DEFAULT_RISK_CONFIG.model_dump(by_alias=True)
        legacy.pop("sessionTransition")
        first = RiskConfig.model_validate(legacy)
        second = RiskConfig.model_validate(legacy)
        assert first.sessionTransition is not second.sessionTransition
        first.sessionTransition.enabled = True
        assert second.sessionTransition.enabled is False
