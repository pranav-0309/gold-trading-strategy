"""Fetch OANDA account state and cache it in settings for fast dashboard reads."""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from mrg.data.oanda_client import OandaClient
from mrg.settings import set_setting


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


async def fetch_and_cache_account(db: Session, oanda: OandaClient) -> None:
    """Pull account state from OANDA and write to settings keys for /api/live/*."""
    account = await oanda.get_account()
    set_setting(db, "live_account_balance", str(account.balance))
    set_setting(db, "live_account_margin_used", str(account.margin_used))
    set_setting(db, "live_account_margin_available", str(account.margin_available))
    set_setting(db, "live_account_unrealized_pnl", str(account.unrealized_pnl))
    set_setting(db, "live_account_currency", account.currency)
    set_setting(db, "live_account_tradeable", "true" if account.tradeable else "false")
    set_setting(db, "live_poll_at", _now_iso())