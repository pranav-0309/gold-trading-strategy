"""Strategy engine: regime, signals, sizing, exits (single source of truth).

Phase 0 ships:
- `compute_position_size(equity, atr, regime, mode=...)` — pure function with
  small-account-mode parameters coded but not yet exercised by any caller.
- `evaluate_regime` re-exported from `regime.py` for convenience.

Phase 1+ will add: `evaluate_signal`, `update_position`, position state
machine (FLAT -> LONG -> TRIM1 -> TRIM2 -> TRAILING -> FLAT) and small-account
mode alternative path (FLAT -> LONG -> TP at +1xATR -> FLAT).
"""
