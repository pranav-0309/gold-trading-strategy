"""Typed exceptions raised by the OANDA client."""

from __future__ import annotations


class OandaError(Exception):
    """Base class for all OANDA client errors."""


class OandaAuthError(OandaError):
    """401/403 — API key missing, invalid, or revoked."""


class OandaRateLimitError(OandaError):
    """429 — too many requests. Caller should back off."""


class OandaServerError(OandaError):
    """5xx — OANDA server-side issue. Retryable per the policy in this client."""


class OandaOrderError(OandaError):
    """Order was rejected by OANDA (insufficient margin, invalid price, etc.)."""
