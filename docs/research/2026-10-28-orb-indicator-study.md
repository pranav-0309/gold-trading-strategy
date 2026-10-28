# ORB as an indicator for the core strategy — post-hoc study (2026-10-28)

**Question.** Does a New York opening-range day-type filter improve the core
strategy's results, and is skipping narrow-range days better than trading them?

**Live impact:** none. This is a post-hoc filter on completed backtest trades.
No app code, config, or live strategy was changed.

## Method

- **Baseline runs:** `325d1f8103a0475692fb741ee5f4fa7b` (1,408 trades,
  2024-02-20..2026-10-08, risk 0.5 %, 16-bar time stop, PF 1.13) and
  `52b99ed7995444649eb2314a30d10c0f` (1,477 trades, same period, PF 1.11).
  Recent-period check: `1fd2ae66fd69407ea2a3813bf8dec831` (551 trades,
  2025-12-29..2026-10-23, PF 1.17).
- **ORB definition:** high/low of the 09:30 and 09:45 `America/New_York` M15
  bars (the 09:30–10:00 range). Width = high − low. ATR = mean true range of
  the last 14 M15 bars ending 09:45 ET.
- **No lookahead:** the filter is applied only to trades opened at or after
  10:00 ET. Trades before 10:00 ET are kept in every scenario because the
  range does not exist yet.
- **Day types:** (a) bottom 20/30/40 % of the prior 20 ORB widths, and
  (b) ORB width ≤ 1.0–2.0 × ATR14.
- **Policies:** skip the affected post-10:00 trades, or halve their risk.
- **Control:** 2,000 random day-skips of the same size, so "fewer trades" is
  not mistaken for skill. `p` = share of random draws at least as good as the
  real rule (lower is better).
- **Metric:** R is risk-normalised and is the primary edge metric. Dollars are
  shown too, but position size varies by trade, so R and $ can disagree.

## Results — full history (run 325d, 1,408 trades)

| Policy | Trades | Net R | PF | Max DD | Net PnL | vs baseline |
|---|---:|---:|---:|---:|---:|---|
| No filter | 1,408 | 100.1 | 1.13 | −51.1 R | $29,922 | — |
| Skip bottom 30 % width | 1,183 | 92.8 | 1.15 | −43.2 R | $24,719 | −7.3 R / −$5,203 |
| Half risk, bottom 30 % width | 1,408 | 96.4 | 1.14 | −47.2 R | $27,320 | −3.7 R / −$2,602 |
| Skip width ≤ 1.5 × ATR | 1,198 | 129.9 | 1.20 | −38.5 R | $32,255 | **+29.8 R / +$2,333** |
| Half risk, width ≤ 1.5 × ATR | 1,408 | 115.0 | 1.17 | −44.8 R | $31,088 | +14.9 R / +$1,166 |

Random-day control: the percentile rule is **not** better than random skips
(p = 0.24–0.42). The ATR ≤ 1.5× rule **is** (p = 0.002).

## Why the percentile rule fails

The trades it removes are not bad trades. On run 325d, post-10:00 ET trades:

| Bucket | n | Mean R/trade | PF |
|---|---:|---:|---:|
| Bottom 30 % width | 225 | **+0.033** | 1.06 |
| Everything else | 550 | +0.072 | 1.15 |

Skipping a roughly break-even bucket only reduces sample and profit.

The ATR rule removes a genuinely bad bucket:

| Bucket | n | Mean R/trade | PF |
|---|---:|---:|---:|
| Width ≤ 1.5 × ATR | 210 | **−0.142** | 0.75 |
| Everything else | 565 | +0.136 | 1.30 |

Difference +0.278 R/trade, bootstrap 95 % CI **+0.096 .. +0.457**.

## Robustness

- **Second baseline (52b):** skip width ≤ 1.5× ATR → +27.0 R, PF 1.11 → 1.17,
  DD −60.9 → −48.6 R, PnL +$1,998, random p = 0.007.
- **Threshold grid:** the gain is a plateau from 1.2× to 1.8× ATR (+16 to
  +30 R), not a single lucky spike; it disappears at 2.0×.
- **Walk-forward:** picked 1.5× on 2024-02..2025-05 and improved the
  2025-06..2026-10 test period by +18.5 R (325d); picked 1.8× on the other
  baseline and improved its test period by +11.2 R.
- **Yearly (325d):** 2024 +12.9 R, 2025 +10.7 R, 2026 +6.1 R. Positive every
  year, but shrinking.
- **Recent period is the weak point:** last 6 months −2.0 R, last 12 months
  +13.7 R. The recent standalone run `1fd2ae66` (2025-12..2026-10) shows
  **−0.5 R / −$1,429**, random p = 0.275. In that run narrow-day post-10
  trades average +0.006 R vs +0.125 R for the rest (difference CI −0.157 ..
  +0.396, not significant).

## Interpretation

1. **"Narrow day = skip" as usually described does not increase profit.**
   The prior-20-day percentile version is worse than random day-skipping.
2. **The ATR version is real over 2024–2025 but is fading.** It identifies
   low-volatility days on which the core's post-10:00 ET trades lose
   (−0.142 R/trade vs +0.136 R). Skipping them improved full-history R, PF
   and drawdown in both baselines. But in the last 6–10 months those trades
   are roughly break-even, so skipping them no longer adds profit.
3. **Half risk is the no-skip compromise.** It keeps every day, captures about
   half the full-history R gain (+14.9 R) and about half the drawdown
   reduction (−6.3 R), but recent-period profit is flat.
4. **The filter cannot skip the whole day.** The range is only known at
   10:00 ET, so 633 of 1,408 trades (45 %) — Asian and London — are untouched.
   A true whole-day filter needs an earlier signal (e.g. the Asian range
   width at the London open), which is a different study.

## Recommendation

Do **not** wire this into the live strategy yet. It is a drawdown tool at
best, not a profit booster, and its recent-period edge is unproven.

If you want to keep testing it without skipping days, the least intrusive
version is: **halve risk on days where the 09:30–10:00 ET range is
≤ 1.5 × ATR14**, applied only to trades opened after 10:00 ET. Re-test in
3–6 months and require the recent window to show the same sign as the
full-history result before enabling it.

## Limits

- Post-hoc filtering, not a full re-run: skipping a trade does not re-size
  later trades, so dollar figures are an approximation. R is the cleaner
  metric.
- 2.6 years, one broker, one regime, 433 eligible days.
- The 1.5× threshold was inspected after the fact; the walk-forward and the
  second baseline help, but the recent-period failure is the honest caveat.
- The live config differs from the backtest (exit judge, cooldowns), so this
  measures the relative effect, not a live P&L forecast.

## Reproduce

```powershell
cd backend
$env:PYTHONPATH="."
uv run python scripts/orb_indicator_study.py 325d1f8103a0475692fb741ee5f4fa7b
uv run python scripts/orb_indicator_study.py 52b99ed7995444649eb2314a30d10c0f
uv run python scripts/orb_indicator_study.py 1fd2ae66fd69407ea2a3813bf8dec831
```
