"""Gold/USD keyword sets for news & macro ingestion (plan §6.1, §6.2).

Pure stdlib module: the calendar parser matches the gold-critical event subset
(NFP employment situation, FOMC decision/minutes, CPI) by title keyword, and the
Currents client iterates the fixed query set below. No IO, no config.
"""

from __future__ import annotations

# Substrings matched case-insensitively against Faireconomy event titles to flag
# the gold-critical subset of USD high-impact events. Kept as substrings (not
# exact titles) because the feed wording varies ("Non-Farm Employment Change",
# "FOMC Press Conference", "CPI m/m", ...).
GOLD_CRITICAL_TITLE_KEYWORDS: tuple[str, ...] = (
    "non-farm",
    "nonfarm",
    "nfp",
    "employment situation",
    "payroll",
    "fomc",
    "federal funds rate",
    "cpi",
    "consumer price",
)

# Fixed Currents API query set for gold relevance (plan §6.2): gold itself, the
# dollar-index leg of the joint forecast, and Fed/rate wordings.
CURRENTS_QUERIES: tuple[str, ...] = (
    "gold price",
    "XAU/USD gold",
    "US dollar index",
    "Federal Reserve interest rate decision",
)

# Default `pageSize` per Currents query (plan §6.2: capped, default 20).
CURRENTS_PAGE_SIZE_DEFAULT = 20

# Allowlisted Exa include-domains for macro ingestion (plan §5 A4).
EXA_INCLUDE_DOMAINS: tuple[str, ...] = (
    "reuters.com",
    "bloomberg.com",
    "federalreserve.gov",
    "bls.gov",
    "forexfactory.com",
    "wsj.com",
    "ft.com",
    "cnbc.com",
    "marketwatch.com",
    "investing.com",
    "kitco.com",
    "fxstreet.com",
    "dailyfx.com",
    "goldprice.org",
)


def is_gold_critical(title: str) -> bool:
    """True when a calendar event title belongs to the gold-critical subset."""
    lowered = title.lower()
    return any(keyword in lowered for keyword in GOLD_CRITICAL_TITLE_KEYWORDS)


def is_usd_high_impact(country: str, impact: str) -> bool:
    """True for USD high-impact feed rows — the only rows the parser keeps."""
    return country.strip().upper() == "USD" and impact.strip().lower() == "high"


__all__ = [
    "CURRENTS_PAGE_SIZE_DEFAULT",
    "CURRENTS_QUERIES",
    "EXA_INCLUDE_DOMAINS",
    "GOLD_CRITICAL_TITLE_KEYWORDS",
    "is_gold_critical",
    "is_usd_high_impact",
]
