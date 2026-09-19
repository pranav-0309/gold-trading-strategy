"""News & macro ingestion package (Phase 4, plan §6)."""

from app.news.cache import (
    CALENDAR_CACHE_KEY,
    NEWS_CACHE_COLLECTION,
    CalendarCacheRecord,
    Headline,
    HeadlineCacheRecord,
    NewsResult,
    NewsCache,
)
from app.news.calendar import (
    CalendarConfig,
    CalendarFetchError,
    CalendarParseError,
    HighImpactEvent,
    ParseResult,
)
from app.news.windows import CalendarSnapshot, WindowsConfig

__all__ = [
    "CALENDAR_CACHE_KEY",
    "NEWS_CACHE_COLLECTION",
    "CalendarCacheRecord",
    "CalendarConfig",
    "CalendarFetchError",
    "CalendarParseError",
    "CalendarSnapshot",
    "Headline",
    "HeadlineCacheRecord",
    "HighImpactEvent",
    "NewsCache",
    "NewsResult",
    "ParseResult",
    "WindowsConfig",
]
