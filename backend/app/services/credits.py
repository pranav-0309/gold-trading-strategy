"""Read-only Vercel AI Gateway credit balance for the dashboard.

One HTTP operation against ``GET {ai_gateway_base_url}/credits``, which returns
``{"balance": "95.50", "total_used": "4.50"}`` — both decimal strings in USD.
This service never raises: every upstream failure (missing key, timeout, non-2xx,
malformed body) degrades to :class:`AiCredits` with ``source="missing"`` and a
short ``error`` so the route stays a 200 instead of leaking a 5xx.
"""

import logging
import math
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import httpx

from app.settings import Settings

logger = logging.getLogger(__name__)

AI_GATEWAY_CREDITS_PATH = "/credits"


@dataclass(frozen=True)
class AiCredits:
    """Credit balance and lifetime spend in USD, plus provenance."""

    balance: float
    total_used: float
    source: str = "gateway"
    error: str | None = None


def _coerce_usd(value: object) -> float:
    """Coerce a gateway decimal (string/int/float/Decimal) to a finite float.

    Non-finite values (NaN/inf) and anything unparseable yield ``0.0``; the
    upstream sends decimal strings, so parsing goes through :class:`Decimal`.
    """
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        if isinstance(value, Decimal):
            parsed = value
        elif isinstance(value, (int, float)):
            parsed = Decimal(str(value))
        elif isinstance(value, str):
            parsed = Decimal(value.strip())
        else:
            return 0.0
    except (InvalidOperation, ValueError):
        return 0.0
    if not parsed.is_finite():
        return 0.0
    result = float(parsed)
    return result if math.isfinite(result) else 0.0


class CreditsService:
    """Fetches the AI Gateway credit balance in one degraded-never request."""

    def __init__(
        self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._settings = settings
        self._transport = transport

    async def fetch(self) -> AiCredits:
        """Return the current balance, or a degraded ``source="missing"`` record."""
        key = self._settings.ai_gateway_api_key or self._settings.openrouter_api_key
        if not key:
            return AiCredits(
                balance=0.0,
                total_used=0.0,
                source="missing",
                error="no API key configured",
            )
        url = self._settings.ai_gateway_base_url.rstrip("/") + AI_GATEWAY_CREDITS_PATH
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=10.0) as client:
                response = await client.get(url, headers={"Authorization": f"Bearer {key}"})
        except httpx.HTTPError as exc:
            logger.warning("ai credits unreachable", extra={"error": str(exc)})
            return AiCredits(
                balance=0.0,
                total_used=0.0,
                source="missing",
                error="gateway unreachable",
            )
        if not response.is_success:
            return AiCredits(
                balance=0.0,
                total_used=0.0,
                source="missing",
                error=f"gateway http {response.status_code}",
            )
        try:
            payload = response.json()
        except ValueError:
            return AiCredits(
                balance=0.0,
                total_used=0.0,
                source="missing",
                error="gateway bad payload",
            )
        if not isinstance(payload, dict):
            return AiCredits(
                balance=0.0,
                total_used=0.0,
                source="missing",
                error="gateway bad payload",
            )
        return AiCredits(
            balance=_coerce_usd(payload.get("balance")),
            total_used=_coerce_usd(payload.get("total_used")),
            source="gateway",
        )


__all__ = ["AI_GATEWAY_CREDITS_PATH", "AiCredits", "CreditsService"]
