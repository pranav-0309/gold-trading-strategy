"""APScheduler job: 5-min reconciliation in live mode."""
from __future__ import annotations

from mrg.config import get_settings
from mrg.data.oanda_client import OandaClient
from mrg.db import SessionLocal
from mrg.live.killswitch import get_kill_switch_state
from mrg.live.reconcile import reconcile_positions


def run_reconcile() -> None:
    """Run one reconciliation cycle. Skipped if mode != 'live' or kill_switch ON."""
    settings = get_settings()
    if settings.mode != "live":
        return
    db = SessionLocal()
    try:
        if get_kill_switch_state(db) == "ON":
            return
        oanda = OandaClient(
            api_key=settings.oanda_api_key,
            account_id=settings.oanda_account_id,
            base_url=settings.oanda_base_url,
        )
        import asyncio
        asyncio.run(reconcile_positions(db, oanda))
    finally:
        db.close()
