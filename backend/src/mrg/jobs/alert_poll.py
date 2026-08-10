"""APScheduler job: poll Telegram getUpdates for chat_id discovery.

Runs every 60s while `telegram_chat_id` is unset. Once a chat_id is found,
the job persists it and becomes a no-op (the `_get_bot()` path also caches
the bot, so subsequent invocations are cheap). Discovered via the dashboard
`/api/alerts/discover` endpoint takes the same path.
"""
from __future__ import annotations

from datetime import datetime, timezone

from mrg.alerts import dispatcher
from mrg.settings import get_setting, set_setting_no_audit
from mrg.utils import iso_utc
from mrg.utils.logging import get_logger

log = get_logger("mrg.jobs.alert_poll")


async def run_alert_poll(db) -> None:
    existing = get_setting(db, "telegram_chat_id", default="")
    if existing:
        return  # already discovered; auto-disable

    bot = dispatcher._get_bot()
    if bot is None:
        return  # no token configured

    try:
        updates = await bot.get_updates()
    except Exception as e:
        log.warning("alert_poll_failed", error=str(e))
        return

    if not updates:
        return

    latest = updates[-1]
    chat_id = str(latest["message"]["chat"]["id"])
    set_setting_no_audit(db, "telegram_chat_id", chat_id)
    set_setting_no_audit(db, "telegram_chat_id_discovered_at", iso_utc(datetime.now(timezone.utc)))
    db.commit()
    log.info("alert_poll_discovered", chat_id=chat_id)
