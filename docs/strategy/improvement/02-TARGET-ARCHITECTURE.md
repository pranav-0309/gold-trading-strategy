# 02 — Target Architecture

**Created:** 2026-10-08 · How to change the strategy so it can actually make money.

This doc describes the redesigned **primary** (detector), **exits**, **risk**, and how the existing four strategy methods map onto it. It assumes the self-improving filter layer in [`03-SELF-IMPROVING-SYSTEM.md`](./03-SELF-IMPROVING-SYSTEM.md) sits on top.

---

## 0. Design principles

1. **One deterministic primary.** Direction must come from code, never an LLM. (Backtest already does this; live `multi_agent` does not.)
2. **Filter, don't predict.** The primary maximizes recall (finds plausible setups); a secondary model maximizes precision (decides whether to take them). This is de Prado's meta-labeling and it is exactly this system's missing piece.
3. **The LLM/TimesFM layer becomes features, not deciders.** They may raise or lower `P(win)`; they never set direction or size.
4. **Risk must bind.** Size so that the per-trade risk is the binding constraint, with a catastrophe notional guard far above it.
5. **No single-window tuning.** Every change is validated by walk-forward + CPCV + PBO/DSR (doc 05).
6. **Regime-aware, causally.** Use only *causal* (forward-filtered) regime estimates at inference. No smoothed/Viterbi states.

---

## 1. The primary — detector v2

The current detector (`app/strategy/detector.py`) is one lane: **H4 EMA bias → H1 level touch → M15 rejection confirmation**, with counter-trend entries forbidden (`wrong-bias`) and all exhaustion gates inert by default. Its failure modes on live data are proven: H4 bias is intraday-immutable; the rejection candle *is* the V-bottom shape; the level gate is near-vacuous (any $10 round number, ±$2 tolerance).

### 1.1 Keep (they are fine and tested)

- **The SL/TP spine**: `sl = entry ∓ ATR×1.5`, `tp = entry ± SL×RR` (`engine.py:48-55`). Reuse everywhere.
- **The exhaustion/reversal gates already built but defaulted off** (`detector.py:197-254`): `min_distance_from_extreme_atr`, `require_new_low_bars`/`require_new_high_bars`, `max_consecutive_higher_lows`/`lower_highs`. These *directly encode the Sep-24 failure mode*. They were tested in the P3-2 sweep and found worse **on the 75-day incident window only** — that is exactly the window-biased methodology we are abandoning. Re-test them under CPCV.
- **The level module** (`levels.py`) — but raise `round_step` to 25/50 and set `reject_near_level_entries=True` (tested swings only).
- **Forming-bar veto** (`detector.py:267-268`) — keep; it prevents repaint.

### 1.2 Add a regime gate (this is the #1 architectural fix)

The detector must know **what kind of market it is in** before it trusts a trend bias. Add a causal volatility/trend regime classifier evaluated at each candidate:

| regime | definition (causal, on closed bars only) | behavior |
|---|---|---|
| **Trend** | ADX(14) ≥ 25 on H4 **and** \|H4 EMA20−EMA50\| ≥ 0.5×ATR_H4, sustained ≥ 3 H4 closes | allow trend-following entries (current behavior), require the exhaustion gates |
| **Range/chop** | ADX < 20 **or** price inside a tight 20-bar range ≤ 1.0×ATR_H4 | disable breakout/trend entries; allow mean-reversion fade at tested level extremes (optional, backtest first) |
| **High-vol event** | within ±60 min of a USD-high calendar event, or ATR percentile > 90th | **no new entries**; flatten or halve size |

Implementation: a new pure function `app/strategy/regime.py` returning an enum, called from `detector.evaluate` *before* the bias branch. It must be a pure function of `(h4, h1, m15, now)` so backtest and live share it. This is what would have blocked Sep-24 (ADX had rolled over and price had made no new low in the last N bars).

### 1.3 Add a counter-trend / structure-break path (optional, test first)

Currently `wrong-bias` blocks any counter-bias confirmation (`detector.py:304-309`). Add one narrow counter-trend path, gated so it cannot fire in a strong trend:

```
IF regime == range OR (trend AND exhaustion confirmed)
AND m15 prints a failed-low (for longs) / failed-high (for shorts)
AND price is >= X*ATR from the session extreme
THEN allow a counter-trend entry with a tighter stop (0.75–1.0×ATR)
```

The building blocks exist (`_too_close_to_extreme`, `_made_new_extreme`). Wire them into an explicit `counter_trend_enabled` knob defaulting off; validate with CPCV before shipping.

### 1.4 Fix the RSI asymmetry only if it survives CPCV

The default short zone `[30,55]` and long `[45,70]` are near-mirror and both admit mid-range. Test asymmetric session bands (the `session_rsi_bands` knob exists, `params.py:141`) under CPCV — not on one window.

### 1.5 Direction source: `detector_only` as the baseline

**Ship `detector_only` as the live default** (it already is in the live config). It is deterministic, costs $0, and has parity with the backtest. The LLM pipeline (`multi_agent`) should not be re-enabled until it has a written, code-owned decision rule — and even then, only as a filter signal (doc 03).

---

## 2. Exits — the highest-leverage, provable change

The data (§3 of doc 01) says the entry is not the problem; the 2R/3×ATR target is. Ship a **CPCV-validated exit sweep** over these variants:

| variant | rule | rationale |
|---|---|---|
| **A. Break-even at 0.5R** | once MFE ≥ 0.5R, move SL to entry + buffer | median loser reaches 0.47R; converts many to scratches |
| **B. Partial TP** | bank 40–60% at +1.0R, remainder runs to 2R or trails | captures the 16.8% that reach ≥1R |
| **C. Fixed 1.0R target** | replace 2R with 1R | 23.3% of losers would have won at 1:1 |
| **D. ATR trailing** | activate `trailingStopEnabled` with ATR×2.0 from +1R | currently disabled and never tested on a fair window |
| **E. Time stop** | close if neither SL nor TP within N M15 bars (e.g. 16) | frees capital; many losers linger |

All five knobs already exist (`params.py:91-93`, `risk/trailing.py`), so this is a **sweep**, not new code. Report the full equity-curve distribution across CPCV paths, not a single number.

**Warning:** break-even and partials cap winners. The P3-1 sweep on the 150-day window found BE-at-0.5R destructive (−239/trade) — but that window was a trend run-up where letting winners run paid. Under CPCV across regimes, the answer will differ. Do not trust either single-window result.

---

## 3. Risk — make it bind, cap direction

### 3.1 Sizing

Change `engine.evaluate` so risk is the binding constraint:

- Size by **risk-to-stop**: `lots = (equity × riskPct) / (SL_dist × contract)` — as now — but **raise `maxPositionPct` well above the binding level** (e.g. 100–200%) so it acts only as a catastrophe guard. Then `riskPct` actually controls size.
- Replace the flat 1% with **volatility targeting**: scale so expected daily portfolio vol ≈ target (0.5–1.0% of equity/day). Robust because it needs only variance.
- Use **fractional Kelly** (0.10–0.25 for <50 trades; 0.25–0.50 for 50–200) on the *filter's* `P(win)`, not the raw win rate. Cap at 0.5–1%.

### 3.2 Caps (the live-stacking fix)

- **Max 1 open position per symbol** (wire `max_open_positions=1` explicitly at `main.py`).
- **Never net same-direction exposure silently**: either refuse a new entry while any same-direction position is open, or require the prior trade to have closed. Add a **per-direction open-risk cap** to `engine.evaluate`.
- **Portfolio heat ≤ 4–6%** total open risk.
- **Max daily loss 2–4%**, weekly 6–8%, monthly 10–12% → full stop + review (the gates exist but never fire; make them live by fixing sizing first).
- Keep the persisted `lastTradedSetupId` dedup (already added).

### 3.3 Monte-Carlo the size

Bootstrap your trade R-multiples at the proposed size; if the **95th-percentile max drawdown** exceeds what you can sit through, cut size regardless of Kelly. Ruin sanity: risking >5%/trade gives unacceptable ruin probability; target ruin <1%, P95 maxDD <30%.

---

## 4. How the four methods map to the target

| method | today | target |
|---|---|---|
| `detector_only` | ships; detector is the trade | **baseline to build on** — add regime gate + exits |
| `fixed_fusion` | deterministic but backtest proxy uses `min_agreement=1` vs live 2 | keep as an *optional* consensus layer; fix the backtest to use the real rule; not the default |
| `multi_agent` | broken per post-mortem; LLM invents policy | **demote** — the technical/macro/forecast/trader outputs become *features* to the filter; the LLM never decides |
| `forecaster_only` | "NOT supported" (48.8% direction) | **demote** — TimesFM band width becomes a feature; never a trigger |

The target system is **method-agnostic at the decision layer**: one primary (detector v2) + one filter + one sizer. The methods become "feature providers."

---

## 5. Concrete config deltas (what to change today)

| knob | current | proposed | why |
|---|---|---|---|
| `maxPositionPct` | 10 | 100–200 | let risk bind instead of notional |
| `riskPerTradePct` | 1.0 | 0.5 (start) then vol-target | real risk control |
| `roundStep` | 10 | 25 or 50 | de-vacuum the level gate |
| `reject_near_level_entries` | false | **true** | tested swings only |
| `break_even_at_r` | null | **0.5** (sweep 0.5/1.0) | convert give-back losers |
| `partial_tp_fraction/at_r` | null | 0.5 @ 1.0R (sweep) | bank the 17% that reach 1R |
| `risk_reward` | 2.0 | sweep {1.0, 1.5, 2.0} | test, don't assume |
| exhaustion gates | all off | set under CPCV | encode the Sep-24 failure |
| `max_open_positions` | default | **1** explicit | stop stacking |
| `atrPeriod` | 3 in Mongo / 14 in code | **14, one source of truth** | config honesty |

Every one of these is already a typed knob; this is a configuration + sweep exercise plus the new `regime.py` and the filter.

---

## 6. What *not* to do

- Do not re-enable `multi_agent` as the decider.
- Do not use TimesFM point path as a trigger.
- Do not re-optimize parameters after every losing trade (curve-fitting).
- Do not chase raw Asian-range breakouts or post-news first-candle continuation (no edge; see doc 04).
- Do not trust any result from a single date window.

Continue to [`03-SELF-IMPROVING-SYSTEM.md`](./03-SELF-IMPROVING-SYSTEM.md).
