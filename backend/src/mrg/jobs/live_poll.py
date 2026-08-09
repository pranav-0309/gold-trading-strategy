"""APScheduler job: 60s live poll -- refresh account cache + position count."""
from __future__ import annotations

from mrg.config import get_settings
from mrg.data.oanda_client import OandaClient
from mrg.db import SessionLocal
from mrg.live.account import fetch_and_cache_account
from mrg.models import Position
from mrg.settings import set_setting


def run_live_poll() -> None:
    settings = get_settings()
    if settings.mode != "live":
        return
    db = SessionLocal()
    try:
        oanda = OandaClient(
            api_key=settings.oanda_api_key,
            account_id=settings.oanda_account_id,
            base_url=settings.oanda_base_url,
        )
        import asyncio
        asyncio.run(fetch_and_cache_account(db, oanda))

        live_open = db.query(Position).filter(
            Position.closed_at.is_(None), Position.mode == "live",
        ).count()
        set_setting(db, "live_position_count", str(live_open))
    finally:
        db.close()
