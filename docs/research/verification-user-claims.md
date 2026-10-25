# Verification of user claims — XAUUSD-VIP, 19–24 Oct 2026

Source: `gold_trading.ticks_ohlc` (`symbol=XAUUSD-VIP`), M15 + M5 + M1, all UTC. Trade timing/levels from `gold_trading.trades` (`openedAt`/`closedAt`, `entry`/`sl`/`tp`).
Data gaps that matter: **no bars 21:00–22:00 UTC** (daily break) on 19/20/21/22 Oct; M5 gap 10:10–10:15 and M1 gap 10:12–10:20 on 20 Oct (the enclosing M15 bars are intact).
 
---

## C1 — Trade 2 (short 4,119.87 @ 06:15, 20 Oct) "was placed too late; trend was up and 4,132 would have captured the drop"

**VERDICT: WRONG** (the only true part: 4,132 was a tradable price ~45 min earlier).

M15, 04:00–06:30 (open / high / low / close):

| time | open | high | low | close |
|---|---|---|---|---|
| 04:00 | 4145.87 | 4146.42 | 4142.44 | 4143.89 |
| 04:15 | 4143.96 | 4147.01 | 4143.11 | 4144.41 |
| 04:30 | 4144.39 | 4144.90 | 4141.76 | 4142.45 |
| 04:45 | 4142.45 | 4145.45 | 4142.05 | 4143.81 |
| 05:00 | 4143.89 | 4144.07 | 4136.91 | 4137.68 |
| 05:15 | 4137.68 | 4137.87 | 4132.32 | 4133.00 |
| 05:30 | 4132.98 | **4134.47** | 4129.11 | 4131.14 |
| 05:45 | 4131.08 | 4132.00 | **4119.56** | 4119.63 |
| 06:00 | 4119.76 | 4124.63 | 4118.93 | 4119.99 |
| 06:15 | 4120.27 | **4134.12** | **4118.44** | 4130.56 |
| 06:30 | 4130.52 | 4132.70 | 4127.08 | 4131.61 |

M5 closes 05:30→06:15: 4132.24, 4131.37, 4131.14, 4126.81, 4122.39, 4119.63, 4120.01, 4123.62, 4119.99, **4127.72**.
M5 06:20 high 4131.92, 06:25 high **4134.12**.

- The trend over 05:00→05:55 was **down**, not up: 11 consecutive lower M5 closes, 4143.97 → 4119.63 (−24.34). The M15 high of the whole stretch is 4147.01 (04:15); price never made a higher high after 04:20.
- 4,132 *was* on the tape at **05:30 (high 4134.47, close 4132.24)** and 05:25 (4135.85) — so "sell ~4,132" was possible ~45 min earlier.
- But it would not have helped: from 4132 the next move was down only to 4119.56 (05:45) and then **up to 4134.12 by 06:25** — a 4132 short is stopped by any stop above 4134.5. The entry at 4119.87 was 12 pts *better* than 4132 for a short; the loss came from the 06:15–06:25 reversal, not from the timing.
- The only genuinely "upward" candles are 06:15–06:30 — i.e. **after** the entry, not before it.
---

## C2 — Trade 3 (short 4,131.30 @ 07:30): price fell to ~4,111 near TP but we exited 4,121.51 at 11:45

**VERDICT: CONFIRMED on the low; WRONG on "reached 4,111.22".**

M15 lows, 07:30–11:45: 4121.60, 4119.89, 4119.65, 4120.91, 4120.44, 4116.41, 4115.44, 4118.94, 4118.32,
**4111.86** (09:45), **4111.64** (10:00), 4113.85, 4117.57, 4119.42, 4120.06, 4121.90, 4120.77, 4119.48.

- **Exact low = 4,111.64, printed at 10:09 UTC** (M1 10:09 low 4111.64; M5 10:05 bar low 4111.64; M15 10:00 bar low 4111.64). The 09:45 M15 bar low 4111.86 is the first touch of the 4111–4112 zone (M5 09:55 and 10:00 lows 4111.86).
- **TP 4,111.22 was never reached — missed by 0.42.** No M1/M5/M15 low below 4111.64 anywhere in the trade.
- Left on the table vs the actual 4,121.51 exit: **4121.51 − 4111.64 = 9.87 pts = 0.98R** (1R = 10.04). Against the TP: 0.42 pts = 0.04R.
- Price re-crossed above 4,121.51 at **10:46** (M1 high 4121.54), 37 min after the low — and the exit at 11:45 was a **`time-stop`, not a signal exit**, 59 min after that re-cross. The "close at 11:45" is the real cost, not the 09:45/10:00 low.

## C3 — "Around 13:15 on 20 Oct gold jumped from 4,113.41 to 4,153"

**VERDICT: PARTLY** — right levels, wrong time by ~70 minutes.

M15, 12:00–15:30 (open / high / low / close):

| time | high | low | close |
|---|---|---|---|
| 12:00 | 4124.86 | **4112.58** | 4114.66 |
| 12:15 | 4127.19 | 4112.86 | 4117.53 |
| 12:30 | 4127.05 | 4112.59 | 4123.63 |
| 12:45 | 4126.55 | 4115.68 | 4119.31 |
| 13:00 | 4121.08 | 4113.74 | 4114.59 |
| 13:15 | 4123.93 | **4113.33** | 4122.59 |
| 13:30 | 4131.30 | 4116.28 | 4129.76 |
| 13:45 | 4134.23 | 4123.23 | 4127.60 |
| 14:00 | 4132.72 | 4120.79 | 4131.70 |
| 14:15 | **4153.86** | 4131.29 | 4152.73 |
| 14:30 | **4155.43** | 4144.49 | 4149.38 |
| 14:45 | 4149.97 | 4136.79 | 4143.09 |
| 15:00 | 4144.35 | 4132.62 | 4133.86 |
| 15:15 | 4140.33 | 4132.70 | 4134.35 |
| 15:30 | 4135.94 | 4130.63 | 4134.93 |

- The **low is 4,113.33 at 13:15** (M5 13:15 bar low 4113.33, 13:15–13:20) — matches the claim's 4113.41 to 0.08. (The wider consolidation low is 4112.58 at 12:00.)
- **But the 13:15 bar only reached 4,123.93** (+10.60). 4,153.86 printed at **14:25**, and the peak 4,155.43 at **14:30** — 70–75 min after the low. The vertical leg was 14:05 low 4,120.79 → 14:30 high 4,155.43 (+34.64 in 25 min); the full low-to-high is 4,113.33 → 4,155.43 = **+42.10**.
- A buy was technically catchable, but note what the system actually did: it shorted at 4,134.45 at 15:30, after the top.

---

## C4 — Trade 5 (short 4,114.53 @ 23:45, 20 Oct): ~4,130 at 22:30, 5 down candles, then 4,108 at 01:00

**VERDICT: CONFIRMED** — and the 4,108 low is **AFTER** the 00:30 exit.

M15, 21:30–01:30 (21:00–22:00 has **no data**, daily break):

| time | open | high | low | close |
|---|---|---|---|---|
| 22:00 | 4124.77 | 4128.27 | 4124.77 | 4127.05 |
| 22:15 | 4127.06 | **4131.69** | 4126.88 | 4130.37 |
| 22:30 | 4130.39 | 4130.90 | 4122.05 | 4122.42 |
| 22:45 | 4122.42 | 4123.19 | 4119.97 | 4120.16 |
| 23:00 | 4120.16 | 4120.98 | 4118.36 | 4118.36 |
| 23:15 | 4118.36 | 4118.48 | 4114.79 | 4116.46 |
| 23:30 | 4116.46 | 4118.41 | 4114.51 | 4114.53 |
| **23:45 entry** | 4114.52 | 4116.41 | **4113.50** | 4113.97 |
| 00:00 | 4113.95 | 4118.29 | **4112.01** | 4117.11 |
| 00:15 | 4117.08 | 4120.01 | 4116.12 | 4118.83 |
| 00:30 exit | 4118.77 | 4120.39 | 4116.62 | 4120.04 |
| 00:45 | 4120.04 | 4121.79 | 4116.32 | 4116.96 |
| 01:00 | 4116.93 | 4118.31 | 4106.18* | 4109.02 |
| 01:15 | 4109.09 | 4118.79 | 4107.14 | 4117.36 |

\* M15 01:00 bar low = 4106.18; minute-level low is **4106.18 at 01:05** (M5 01:05 low).

- Swing high before entry: **4,131.69 (22:15)**; decline starts at the **22:30** bar. Exactly **5 consecutive down M15 closes** precede the entry (22:30, 22:45, 23:00, 23:15, 23:30 → 4122.42, 4120.16, 4118.36, 4116.46, 4114.53). "~4,130 at 22:30" is right (open 4130.39, high 4130.90).
- While the trade was open (23:45:04 → 00:30:04) the minimum was **4,112.01 (00:00 bar)** → MFE 2.52 pts = **0.34R**. Exit 4,118.83 = **−0.64R**.
- **4,108 / 4,106 was reached only at 01:05 — 35 minutes AFTER the 00:30:04 exit**, 12.65 pts (1.69R) below the exit. So yes, holding longer would have paid — but nothing in the open window justified it, and the TP (4,099.52) was never hit either (low 4,106.18).

## C5 — Trade 6 (short 4,115.93 @ 02:45, 21 Oct) failed, then price rose to ~4,128 by 05:15

**VERDICT: CONFIRMED (level/time) / PARTLY (implication).**

M15, 02:45–06:00:

| time | high | low | close |
|---|---|---|---|
| 02:45 | 4120.24 | 4114.68 | 4117.65 |
| 03:00 | 4120.99 | 4112.98 | 4116.67 |
| 03:15 | 4121.56 | 4116.03 | 4121.23 |
| 03:30 (exit 4121.01) | 4125.62 | 4119.29 | 4121.18 |
| 03:45 | 4122.60 | 4117.54 | 4117.88 |
| 04:00 | 4123.31 | 4117.27 | 4122.95 |
| 04:15 | 4126.01 | 4114.77 | 4114.79 |
| 04:30 | 4121.80 | 4114.79 | 4115.89 |
| 04:45 | 4116.78 | 4114.11 | 4114.58 |
| 05:00 | 4120.42 | 4114.09 | 4119.90 |
| 05:15 | **4128.57** | 4118.96 | 4128.04 |
| 05:30 | **4129.29** | 4115.38 | 4118.14 |
| 05:45 | 4122.28 | 4115.93 | 4118.04 |

- High of the rally: **4,128.57 in the 05:15 bar, closing 4,128.04** — the claim is exact. Session peak **4,129.29 at 05:30**, which then collapsed 13.91 pts in the same bar.
- Caveat: trade 6 was already closed at **03:30:00 at 4,121.01**, i.e. 1h45 before that high, and a buy at 03:30 would first have gone 7.9 pts against (4,114.09 at 05:00). The rally was not reachable by holding the *short*; it was only reachable by a fresh long 45 min later than the exit.

---

## C6 — Trade 7 (short 4,117.94 @ 06:00): fell to ~4,111, reversed, exit 4,124 at 07:30

**VERDICT: CONFIRMED** — the low came **before** the exit.

M15, 05:45–09:00:

| time | high | low | close |
|---|---|---|---|
| 05:45 | 4122.28 | 4115.93 | 4118.04 |
| 06:00 | 4119.47 | 4114.19 | 4116.96 |
| 06:15 | 4118.03 | 4112.30 | 4115.61 |
| 06:30 | 4119.42 | 4113.40 | 4114.25 |
| 06:45 | 4114.75 | **4110.64** | 4112.23 |
| 07:00 | 4116.36 | 4111.54 | 4114.61 |
| 07:15 | 4124.62 | 4113.11 | 4124.62 |
| 07:30 (exit 4124.37) | 4124.99 | 4119.65 | 4120.53 |
| 07:45 | 4124.07 | 4119.88 | 4123.94 |
| 08:00 | 4124.81 | 4120.36 | 4122.10 |

- **Exact low = 4,110.64, printed at 06:50** (M5 06:50 bar; M15 06:45 bar low 4110.64). MFE = 7.30 pts = **0.70R** (1R = 10.42).
- Closing at 06:45 (M5 close 4,114.10) was **+3.84 pts = +0.37R**; at 06:50 (close 4,111.75) **+6.19 = +0.59R**. So yes, a 06:45–06:50 exit was a profit and the low was **40 min before** the 07:30:01 exit.
- Then a full retrace: 07:15 close 4,116.82, 07:20 4,121.70, 07:25 4,124.62, 07:30 high 4,124.99 → exit 4,124.37 = **−0.62R**. The 14.35 pts from the low to the 07:30 high is more than the whole adverse move; the exit gave back 13.73 pts = 1.32R of the 0.70R gain.

---

## C7 — M5 favourable excursion for all 14 trades

Rule: bars with open strictly before the exit, exit bar excluded if <60 s elapsed; TP-capped when the trade closed on its TP (the resting limit fills before any deeper print). MFE_R = (entry − min low) / |entry − sl|.

| # | opened → closed (UTC) | entry | 1R | **MFE_R** | **time of MFE** | MFE px | first +0.6R | actual R |
|---|---|---|---|---|---|---|---|---|
| 1 | 10-19 23:00 → 10-20 01:01 | 4136.30 | 5.96 | **2.00** | 10-20 01:00 | 4124.37 (TP) | 10-19 23:45 | 1.97 |
| 2 | 10-20 06:15 → 06:19 | 4119.87 | 9.05 | **0.16** | 10-20 06:15 | 4118.44 | — | −0.96 |
| 3 | 10-20 07:30 → 11:45 | 4131.30 | 10.04 | **1.96** | 10-20 10:05 | 4111.64 | 10-20 07:35 | 0.95 |
| 4 | 10-20 15:30 → 19:45 | 4134.45 | 15.01 | **1.14** | 10-20 17:00 | 4117.35 | 10-20 16:15 | 0.95 |
| 5 | 10-20 23:45 → 10-21 00:30 | 4114.53 | 7.51 | **0.34** | 10-21 00:00 | 4112.01 | — | −0.64 |
| 6 | 10-21 02:45 → 03:30 | 4115.93 | 8.77 | **0.34** | 10-21 03:10 | 4112.98 | — | −0.63 |
| 7 | 10-21 06:00 → 07:30 | 4117.94 | 10.42 | **0.70** | 10-21 06:50 | 4110.64 | 10-21 06:50 | −0.70 |
| 8 | 10-21 16:00 → 18:15 | 4131.77 | 10.31 | **0.43** | 10-21 16:35 | 4127.38 | — | −0.65 |
| 9 | 10-22 02:45 → 03:25 | 4116.84 | 9.72 | **2.02** | 10-22 03:20 | 4097.20 (TP) | 10-22 03:00 | 2.03 |
| 10 | 10-22 06:30 → 07:15 | 4091.59 | 12.61 | **0.33** | 10-22 06:40 | 4087.40 | — | −0.59 |
| 11 | 10-22 15:00 → 19:03 | 4059.97 | 15.61 | **2.09** | 10-22 19:00 | 4027.29 (TP) | 10-22 15:30 | 2.04 |
| 12 | 10-23 03:00 → 07:15 | 4017.81 | 15.11 | **1.05** | 10-23 04:50 | 4001.99 | 10-23 04:15 | 0.12 |
| 13 | 10-23 15:00 → 19:15 | 4000.48 | 15.79 | **0.61** | 10-23 17:40 | 3990.90 | 10-23 17:40 | 0.20 |
| 14 | 10-23 19:45 → 20:30 | 3998.93 | 10.10 | **0.35** | 10-23 20:05 | 3995.37 | — | 0.17 |

- **6 of 14 never reached +0.6R** (trades 2, 5, 6, 8, 10, 14); their actual R is also their best case.
- 3 trades went past +0.6R and still finished at or below +0.2R: **trade 12** (MFE 1.05R → +0.12R), **trade 13** (0.61R → +0.20R), **trade 7** (0.70R → −0.70R). These are the only ones the rule clearly fixes.
- Under "flatten at first +0.6R, else the existing exits", the 14 trades return **8 × 0.60 + (−0.96, −0.64, −0.63, −0.65, −0.59, +0.17) = 4.80 − 3.30 = +1.50R** vs the delivered **+4.27R**. On this sample the rule *hurts*, because trades 1, 9 and 11 ran to ~2R and would have been cut at +0.6R.
- Note trade 2's stored `mfe`/`mae` are both 0.0 in Mongo (data bug); recomputed from bars the MFE is 1.43 pts (0.16R).

---

### Summary

| Claim | Verdict |
|---|---|
| C1 Trade 2 late / uptrend / 4132 better | **Wrong** (4132 was earlier, but the trend was down and a 4132 short is stopped at 4134.12) |
| C2 Trade 3 low near TP | **Confirmed** (low 4111.64 @ 10:09, 9.87 pts = 0.98R left); TP 4111.22 never hit (0.42 short) |
| C3 13:15 jump 4113 → 4153 | **Partly** (levels right, the 4153 print was 14:25, peak 4155.43 at 14:30) |
| C4 Trade 5 5 down candles, 4108 later | **Confirmed** (4131.69 high, 5 down closes, 4106.18 at 01:05 = **after** the 00:30 exit) |
| C5 Trade 6 then 4128 by 05:15 | **Confirmed** (4128.57 @ 05:15, peak 4129.29 @ 05:30) but 1h45 after the exit |
| C6 Trade 7 low 4111 then reversed | **Confirmed** (4110.64 @ 06:50, exit 4124.37 @ 07:30 = −0.62R) |
| C7 MFE table | All 14 computed; 6 never reached +0.6R |
