"""Collection name constants and idempotent index creation.

The names here are the single vocabulary every layer uses to address Mongo
collections; the singleton documents are addressed by the fixed ids below.
"""

from pymongo import ASCENDING, DESCENDING

from app.db.client import MongoDatabase
from app.timeutil import SECONDS_PER_DAY

TICKS_OHLC = "ticks_ohlc"
TICKS_RAW = "ticks_raw"
PREDICTIONS = "predictions"
TRADES = "trades"
EQUITY_CURVE = "equity_curve"
AGENT_LOGS = "agent_logs"
NEWS_CACHE = "news_cache"
CALENDAR_HISTORY = "calendar_history"
CONFIG_VERSIONS = "config_versions"
RUNTIME_STATE = "runtime_state"
CONFIG = "config"
BACKTEST_RUNS = "backtest_runs"
LLM_USAGE = "llm_usage"
LOOP_STATE = "loop_state"
PRIMARY_WEIGHTS = "primary_weights"
SETUP_DECISIONS = "setup_decisions"

# Fixed ``_id`` values for the singleton documents.
RUNTIME_STATE_ID = "runtime"
CONFIG_ID = "risk"
LOOP_STATE_ID = "loop"
PRIMARY_WEIGHTS_ID = "primary"


async def ensure_indexes(db: MongoDatabase, raw_tick_ttl_days: int) -> None:
    """Create every index the application relies on.

    Idempotent: safe to call on every boot, because MongoDB no-ops when an
    identical index already exists.

    Side effect by design: indexing a non-existent collection creates it, so the
    Phase 4/5 collections (predictions, trades, equity_curve, agent_logs,
    config_versions) come into existence on the first boot.

    The raw-tick TTL is derived from the ``raw_tick_ttl_days`` parameter (never
    hardcoded) so settings stay the single source of truth for retention.

    ``runtime_state`` and ``config`` hold one singleton document each, keyed by
    ``_id`` (RUNTIME_STATE_ID / CONFIG_ID); the implicit ``_id`` index is all
    they need, so no extra index is created for them.
    """
    # ticks_ohlc: a bar is uniquely identified by (symbol, timeframe, time);
    # the (timeframe, time) index serves timeframe-scoped range scans.
    await db[TICKS_OHLC].create_index(
        [("symbol", ASCENDING), ("timeframe", ASCENDING), ("time", ASCENDING)],
        unique=True,
    )
    await db[TICKS_OHLC].create_index([("timeframe", ASCENDING), ("time", ASCENDING)])

    # ticks_raw: TTL expiry on ``ts`` (the TTL field) plus symbol-scoped lookups.
    await db[TICKS_RAW].create_index("ts", expireAfterSeconds=raw_tick_ttl_days * SECONDS_PER_DAY)
    await db[TICKS_RAW].create_index([("symbol", ASCENDING), ("ts", ASCENDING)])

    await db[PREDICTIONS].create_index([("timestamp", ASCENDING)])

    await db[TRADES].create_index([("closedAt", ASCENDING)])
    await db[TRADES].create_index([("openedAt", ASCENDING)])
    await db[TRADES].create_index([("agentRunId", ASCENDING)])
    # Phase 5 live legs are keyed by MT5 ticket (one document per ticket) and
    # listed by open status; both indexes are additive (existing queries keep
    # their plans).
    await db[TRADES].create_index([("ticket", ASCENDING)])
    await db[TRADES].create_index([("status", ASCENDING), ("openedAt", ASCENDING)])

    await db[EQUITY_CURVE].create_index([("timestamp", ASCENDING)])
    # Phase 5 provenance filter for live-vs-reconciled reads (additive).
    await db[EQUITY_CURVE].create_index([("provenance", ASCENDING), ("timestamp", ASCENDING)])

    await db[AGENT_LOGS].create_index([("runId", ASCENDING)])
    await db[AGENT_LOGS].create_index([("timestamp", ASCENDING)])

    # news_cache: same index names as NewsCache.ensure_indexes so both paths
    # no-op against each other. Deliberately NO TTL expiry: expired entries
    # survive as the last-good copy the stale/degraded paths serve (plan §6
    # fail-closed overrides the §11 TTL parenthetical).
    await db[NEWS_CACHE].create_index([("key", ASCENDING)], unique=True, name="news_cache_key")
    await db[NEWS_CACHE].create_index([("fetched_at", DESCENDING)], name="news_cache_fetched_at")

    # calendar_history: audit-only dated calendar snapshots (post-mortem §7.3).
    # Same index names as NewsCache.ensure_indexes so both paths no-op against
    # each other; the unique snapshot_date key makes a same-day refetch replace
    # that day's row rather than append a second one.
    await db[CALENDAR_HISTORY].create_index(
        [("snapshot_date", ASCENDING)], unique=True, name="calendar_history_snapshot_date"
    )
    await db[CALENDAR_HISTORY].create_index(
        [("fetched_at", DESCENDING)], name="calendar_history_fetched_at"
    )

    await db[CONFIG_VERSIONS].create_index([("changedAt", ASCENDING)])

    # backtest_runs: run history is scanned newest-first (plan §9).
    await db[BACKTEST_RUNS].create_index([("startedAt", DESCENDING)])

    # llm_usage: AI cost audit log. Run-scoped reads are chronological;
    # global/agent/model scans are newest-first. The unique
    # (runId, agent, timestamp) key makes usage persistence idempotent:
    # one agent writes at most one audit row per run+timestamp, so a
    # retried persist is a no-op duplicate instead of a double charge.
    await db[LLM_USAGE].create_index(
        [("runId", ASCENDING), ("agent", ASCENDING), ("timestamp", ASCENDING)],
        unique=True,
        name="llm_usage_run_agent_ts",
    )
    await db[LLM_USAGE].create_index([("runId", ASCENDING), ("timestamp", ASCENDING)])
    await db[LLM_USAGE].create_index([("timestamp", DESCENDING)])
    await db[LLM_USAGE].create_index([("agent", ASCENDING), ("timestamp", DESCENDING)])
    await db[LLM_USAGE].create_index([("model", ASCENDING), ("timestamp", DESCENDING)])

    # setup_decisions: one row per M15 scan. The unique setupId makes a retried
    # write idempotent; the TTL keeps 180 days of the ML/audit feed.
    await db[SETUP_DECISIONS].create_index("setupId", unique=True, name="setup_decisions_setup")
    await db[SETUP_DECISIONS].create_index([("triggeredAt", DESCENDING)])
    await db[SETUP_DECISIONS].create_index([("tradeId", ASCENDING)])
    await db[SETUP_DECISIONS].create_index(
        "ts", expireAfterSeconds=180 * SECONDS_PER_DAY, name="setup_decisions_ttl"
    )

    # runtime_state / config / loop_state / primary_weights: singletons keyed by
    # _id (implicit index) — nothing to add.


__all__ = [
    "AGENT_LOGS",
    "BACKTEST_RUNS",
    "CALENDAR_HISTORY",
    "CONFIG",
    "CONFIG_ID",
    "CONFIG_VERSIONS",
    "EQUITY_CURVE",
    "LLM_USAGE",
    "LOOP_STATE",
    "LOOP_STATE_ID",
    "NEWS_CACHE",
    "PREDICTIONS",
    "PRIMARY_WEIGHTS",
    "PRIMARY_WEIGHTS_ID",
    "RUNTIME_STATE",
    "RUNTIME_STATE_ID",
    "SETUP_DECISIONS",
    "TICKS_OHLC",
    "TICKS_RAW",
    "TRADES",
    "ensure_indexes",
]
