"""Shared MT5 terminal connection context manager for Phase 0 scripts.

Initializes the MetaTrader5 terminal and optionally logs in with credentials
from backend/.env (MT5_LOGIN / MT5_PASSWORD / MT5_SERVER). If credentials are
absent or login fails, falls back to whatever account the terminal already has
open, so scripts still work against an interactive terminal session.
"""

import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import MetaTrader5 as mt5  # noqa: N813
from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent

DEFAULT_TERMINAL_PATH = r"C:\Program Files\MetaTrader 5\terminal64.exe"

INIT_ATTEMPTS = 5
INIT_RETRY_SECONDS = 10


def _login_if_configured() -> None:
    login = os.environ.get("MT5_LOGIN")
    password = os.environ.get("MT5_PASSWORD")
    server = os.environ.get("MT5_SERVER")
    if not (login and password and server):
        print("MT5 credentials not set in .env; using terminal's logged-in account.")
        return
    try:
        login_int = int(login)
    except ValueError:
        print(f"MT5_LOGIN='{login}' is not a number; using terminal's logged-in account.")
        return
    if mt5.login(login_int, password=password, server=server):
        return
    print(f"MT5 login failed ({mt5.last_error()}); using terminal's logged-in account.")


@contextmanager
def mt5_session() -> Iterator[None]:
    load_dotenv(BACKEND_DIR / ".env")
    terminal_path = os.environ.get("MT5_TERMINAL_PATH", DEFAULT_TERMINAL_PATH)
    kwargs = {"path": terminal_path} if os.path.isfile(terminal_path) else {}
    last_error = None
    for _ in range(INIT_ATTEMPTS):
        if mt5.initialize(**kwargs):
            break
        last_error = mt5.last_error()
        mt5.shutdown()
        time.sleep(INIT_RETRY_SECONDS)
    else:
        raise RuntimeError(f"MT5 initialize failed after {INIT_ATTEMPTS} attempts: {last_error}")
    try:
        _login_if_configured()
        account = mt5.account_info()
        if account is not None:
            print(
                f"Connected: account={account.login} server={account.server} "
                f"balance={account.balance} {account.currency}"
            )
        yield
    finally:
        mt5.shutdown()
