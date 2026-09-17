"""News & macro ingestion package (Phase 4, plan §6)."""

from app.news.cache import (
    CALENDAR_CACHE_KEY,
    NEWS_CACHE_COLLECTION,
    CalendarCacheRecord,
    HeadlineCacheRecord,
    NewsCache,
)
from app.news.calendar import (
    CalendarConfig,
    CalendarFetchError,
    CalendarParseError,
    HighImpactEvent,
    ParseResult,
)
from app.news.currents import CurrentsClient, CurrentsConfig, Headline, NewsResult
from app.news.keywords import CURRENTS_QUERIES
from app.news.windows import CalendarSnapshot, WindowsConfig

__all__ = [
    "CALENDAR_CACHE_KEY",
    "CURRENTS_QUERIES",
    "NEWS_CACHE_COLLECTION",
    "CalendarCacheRecord",
    "CalendarConfig",
    "CalendarFetchError",
    "CalendarParseError",
    "CalendarSnapshot",
    "CurrentsClient",
    "CurrentsConfig",
    "Headline",
    "HeadlineCacheRecord",
    "HighImpactEvent",
    "NewsCache",
    "NewsResult",
    "ParseResult",
    "WindowsConfig",
]
