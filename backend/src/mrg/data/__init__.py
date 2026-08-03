"""Async OANDA v20 REST client.

Thin wrapper over the endpoints we need in Phase 0:
- GET /v3/instruments/{instrument}/candles
- GET /v3/accounts/{id}
- GET /v3/accounts/{id}/positions

Designed for:
- Auth header injection (Bearer token)
- Practice vs live URL (caller passes base URL from config)
- Retry with exponential backoff via tenacity (3 attempts: 2s, 4s, 8s)
- Typed exceptions (OandaAuthError, OandaRateLimitError, OandaServerError)
- Pagination of candle history (5000 candles per OANDA max)

For 4H candles we always request alignmentTimezone=UTC, dailyAlignment=0,
smooth=false so candle boundaries are UTC-aligned and DST-stable.
"""
