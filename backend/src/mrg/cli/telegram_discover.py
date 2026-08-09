"""CLI: discover Telegram chat_id and write to .env.

Used when the dashboard /settings page isn't reachable (e.g., backend down).
Run: `python -m mrg.cli.telegram_discover`
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from mrg.alerts import dispatcher
from mrg.alerts.telegram import TelegramBot
from mrg.config import get_settings


async def _run() -> int:
    settings = get_settings()
    if not settings.telegram_bot_token:
        print("ERROR: TELEGRAM_BOT_TOKEN not set in env. Add it to .env and try again.")
        return 1

    print("1. Open Telegram on your phone")
    print("2. Send any message to your bot")
    print("3. Press Enter here when ready...")
    input()

    bot = TelegramBot(settings.telegram_bot_token)
    chat_id = await dispatcher.discover_chat_id(bot=bot)
    await bot.aclose()

    if not chat_id:
        print("No updates found. Did you send a message to the bot?")
        return 2

    print(f"Discovered: chat_id={chat_id}")

    env_path = Path(os.environ.get("ENV_FILE", ".env"))
    if not env_path.exists():
        candidate = Path(__file__).resolve().parents[3] / ".." / ".." / "backend" / ".env"
        if candidate.exists():
            env_path = candidate
        else:
            env_path = Path(".env")
            env_path.touch()

    lines = env_path.read_text().splitlines() if env_path.exists() else []
    new_lines = []
    found = False
    for line in lines:
        if line.startswith("TELEGRAM_CHAT_ID="):
            new_lines.append(f"TELEGRAM_CHAT_ID={chat_id}")
            found = True
        else:
            new_lines.append(line)
    if not found:
        new_lines.append(f"TELEGRAM_CHAT_ID={chat_id}")
    env_path.write_text("\n".join(new_lines) + "\n")
    print(f"Wrote to {env_path}: TELEGRAM_CHAT_ID={chat_id}")
    print("Restart the backend to apply. (Or use the dashboard /settings page.)")
    return 0


def main() -> None:
    rc = asyncio.run(_run())
    sys.exit(rc)


if __name__ == "__main__":
    main()
