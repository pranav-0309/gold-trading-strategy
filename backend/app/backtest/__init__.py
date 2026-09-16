"""Deterministic backtest building blocks (Phase 3).

``costs`` and ``stats`` are pure: no backtrader / MT5 / Mongo imports, so they
are unit-testable without IO. Only ``adapter`` and ``bt_strategy`` (added in a
later step) may import backtrader.
"""
