# Updating these docs

**Rule:** a change that alters behaviour, defaults, interfaces, or the file map is not finished until
the living docs describe the new reality **in the same commit**. Git records what changed; the log in
§6 records whether the docs were updated for it.

This file is for any agent (or human) making a code change. It is deliberately short: read §1–§4,
do the work, append one row to §6.

## 1. What requires a doc update

| Change | Update docs? |
|---|---|
| Detector rule, exit geometry, sizing, gate, session logic | **Yes** — behaviour |
| Any shipped default (even one number) | **Yes** — behaviour |
| Method selector semantics (`detector_only`, `multi_agent`, …) | **Yes** — behaviour |
| New/removed/renamed REST route, WS event, Mongo field or collection | **Yes** — interface |
| New/changed setting or env var | **Yes** — interface |
| File moved, module split/merged, new package | **Yes** — map |
| New script, command, or verification gate | **Yes** — workflow |
| Pure refactor, test-only change, comment/typo | No — unless a documented fact changed |

When in doubt, update. A one-line correction is cheaper than an agent acting on a stale map.

## 2. Living vs dated documents

| Kind | Files | Rule |
|---|---|---|
| **Living** | [`architecture.md`](architecture.md), [`strategy.md`](strategy.md), [`backtesting.md`](backtesting.md), [`data-and-api.md`](data-and-api.md), [`workflows.md`](workflows.md), [`glossary.md`](glossary.md), [`../operations/testing-guide.md`](../operations/testing-guide.md) | Must match the code today. Edit freely. |
| **Dated** | `docs/strategy/**`, `docs/plans/**`, `docs/handoffs/**`, `docs/research/**`, `docs/product/**`, `docs/operations/broker-facts.md` | Evidence records. Do **not** rewrite conclusions. Add a new dated file, or note the drift in a living doc. |

`docs/README.md` is the only index. A new document must be linked there, and code-facing docs must
also appear in the onboarding table of [`README.md`](README.md).

## 3. Change → document map

| You changed | Edit these sections |
|---|---|
| Detector entry/exit rules | [`strategy.md`](strategy.md) §5 (rules) and §4 (knobs); [`glossary.md`](glossary.md) if a new term/reason code |
| Strategy parameter or default | [`strategy.md`](strategy.md) §4 (shipped/experimental table) + §6 (parity rows) |
| Risk gates, sizing, trailing, time stop | [`strategy.md`](strategy.md) §2, §6; [`glossary.md`](glossary.md) §4 |
| Method selector / AI layer | [`strategy.md`](strategy.md) §3; [`architecture.md`](architecture.md) §5 |
| Backtest engine, validation, scripts | [`backtesting.md`](backtesting.md) §2–§5, §10 |
| REST route, WS event, DTO, collection | [`data-and-api.md`](data-and-api.md) §2–§6; `frontend/src/api/contract.ts` |
| Settings / env | [`data-and-api.md`](data-and-api.md) §7 |
| Live loop / lifecycle / orders | [`architecture.md`](architecture.md) §5; [`workflows.md`](workflows.md) §6, §10 |
| Broker / MT5 behaviour | [`architecture.md`](architecture.md) §1, §7; [`../operations/broker-facts.md`](../operations/broker-facts.md) if newly measured |
| Frontend structure/state | [`architecture.md`](architecture.md) §4; [`data-and-api.md`](data-and-api.md) §6 |
| Folder/module move | [`architecture.md`](architecture.md) §2, §6; [`workflows.md`](workflows.md) §9 if tests moved |
| Commands, test layout, done criteria | [`workflows.md`](workflows.md) §2, §9, §12; `AGENTS.md` |

## 4. Strategy changes (the high-risk case)

The strategy has one source file but many knobs, methods and historical run rows. A strategy edit is
the easiest way to make docs lie. Do all five:

1. **Edit the code**, keeping the parity invariant: shared detector/risk logic, new knobs default to
   today's behaviour.
2. **Update [`strategy.md`](strategy.md)** — the changed rule in §5, the knob's row in §4
   (`shipped` vs `experimental`, default, evidence), and any affected parity row in §6.
3. **Record the evidence** — run ids, date range, OOS/PBO/DSR or risk-gate numbers. A default flip
   without a full-history sweep must not ship; if it is still experimental, say so.
4. **Check the other affected guides** — `backtesting.md` if the harness or script changed,
   `glossary.md` if a term/reason code is new, `data-and-api.md` if a field is persisted.
5. **Append a row to §6** with old → new values.

**Baseline at last verification (2026-10-25):** `detector_only`, `time_stop_bars=16`,
`risk_reward=2.0`, `atr_sl_multiplier=1.5`, `maxPositionPct=150`, `regime_gate_enabled=False`,
`metaFilterMode="off"`, `primaryWeightMode="off"`, `exitJudgeMode="off"`. If the code no longer shows
these, either the docs are stale (fix them) or a default was flipped (show the evidence).

## 5. Drift checks (run before claiming done)

From the repo root unless noted:

```powershell
# 1. Shipped strategy defaults — compare with strategy.md §4 + the baseline above (from backend/)
cd backend
uv run python -c "from dataclasses import asdict; import json; from app.strategy.params import StrategyParams; print(json.dumps(asdict(StrategyParams()), indent=2, default=str))"

# 2. Shipped risk defaults — compare with strategy.md §4 and glossary.md §4 (from backend/)
uv run python -c "from app.db.models import DEFAULT_RISK_CONFIG as c; print(c.model_dump_json(indent=2))"

# 3. Route list — compare with data-and-api.md §4 (from the repo root)
cd ..
rg -n --glob 'routes_*.py' '^@router\.(get|post|put|delete)' backend/app/api

# 4. Doc links resolve (from the repo root)
Get-ChildItem docs -Recurse -Filter *.md | ForEach-Object {
  $f = $_; $d = $f.DirectoryName
  [regex]::Matches((Get-Content -Raw $f.FullName), '\[[^\]]*\]\(([^)#]+)') | ForEach-Object {
    $t = $_.Groups[1].Value
    if ($t -notmatch '^https?:' -and -not (Test-Path (Join-Path $d $t))) { "BROKEN: $t in $($f.FullName)" }
  }
}
```

If a check prints something different from the docs, the doc is wrong until proven otherwise.

## 6. Doc change log

Newest first. One row per behaviour/interface/map change. Keep it terse; details live in the doc.
`Docs pending` means the task is **not done** — resolve it or leave the row visible.

| Date | Code change | Docs updated | Evidence / notes |
|---|---|---|---|
| 2026-10-26 | Backtest closed-bar fix (`bt_strategy._closed_upto`: H4/H1 bars enter only once closed by the trigger M15 close); exit-judge loss floor enforced before the judge fallback + new `closeReason="loss-floor"`; live MAE/MFE over the M15 bars overlapping `[entry, exit]`; H4 single-writer (aggregator stops emitting H4, live-loop `bars_sink_fn` persists MT5-anchored H4; new `scripts/purge_aggregator_h4.py`); decision diagnostics (`DecisionDoc.touchedLevel`, `rsi` actually filled); `RiskConfig.allowLongs`/`counterTrendEnabled` overlay `StrategyParams` per scan | `strategy.md` §2/§4/§5/§6/§7/§8, `workflows.md` §4/§6, `data-and-api.md` §2/§3/§6/§9, `architecture.md` §2/§3/§5, `backtesting.md` §2/§5/§6/§7, `glossary.md` §1/§2/§3/§4/§7/§8, `AGENTS.md`, `README.md` §1/§4 | Docs-only pass over pending code changes; every documented claim re-read from the code on 2026-10-26. Pre-2026-10-26 backtest/sweep results are leak-contaminated and must be re-baselined (see `backtesting.md` §2) |
| 2026-10-25 | Added agent documentation set; reorganized `docs/` into `agent/`, `operations/`, `product/`, `strategy/`, `research/`; moved three root research files; fixed `DOCS_PATH` in `seed_recent_history.py` | `docs/README.md`, `docs/agent/*`, `docs/agent/updating-guide.md`, `AGENTS.md`, all moved-path references | No strategy behaviour change; structure verified against code |
| 2026-10-25 | *(baseline row)* Current shipped defaults recorded | `strategy.md` §4, §6 | `detector_only`, ts16, rr 2.0, ATR-SL 1.5, `maxPositionPct=150` |

## 7. Done checklist

- [ ] The living doc that owns the changed behaviour is updated (not just a comment in code).
- [ ] Numbers/defaults in the doc were re-read from code (`strategy.md` for strategy, `data-and-api.md` for config/API).
- [ ] New or moved file is in the `architecture.md` map and in `docs/README.md`.
- [ ] Dated records were not rewritten; drift is noted in the living doc.
- [ ] Relative links resolve; no secret/credential added.
- [ ] One row appended to §6 with the date, change, docs and evidence.
- [ ] `docs/agent/README.md` "Last verified" rows bumped for the docs you re-checked.
