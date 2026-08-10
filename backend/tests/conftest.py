"""Shared pytest fixtures: per-session SQLite + settings override.

The conftest sets env vars at import time (before any mrg.* modules are
loaded by tests), so the engine created at `mrg.db` import time is
already pointed at the test database.
"""

from __future__ import annotations

import os
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

# Ensure src/ is on sys.path so `from mrg import ...` works regardless of
# how the test runner is invoked. Idempotent: skip if already on path.
_BACKEND_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _BACKEND_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

# Configure env BEFORE any mrg.* imports. `mrg.db` reads DATABASE_URL at
# import time to construct the engine.
_TEST_DB_DIR = Path(tempfile.gettempdir()) / "mrg_pytest"
_TEST_DB_DIR.mkdir(parents=True, exist_ok=True)
_TEST_DB_PATH = _TEST_DB_DIR / "mrg_test.db"
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_TEST_DB_PATH}")
os.environ.setdefault("MODE", "paper")
os.environ.setdefault("DASHBOARD_USERNAME", "tester")
os.environ.setdefault("DASHBOARD_PASSWORD", "secret123")
os.environ.setdefault("OANDA_API_KEY_PRACTICE", "test_key")
os.environ.setdefault("OANDA_ACCOUNT_ID_PRACTICE", "101-001-1234567-001")
os.environ.setdefault("FMP_API_KEY", "fmp_test")
os.environ.setdefault("FRED_API_KEY", "fred_test")

import pytest
from sqlalchemy.orm import Session, sessionmaker


def _wipe_tables() -> None:
    """Truncate all data so each test starts with a clean schema."""
    from mrg import db as db_module
    from mrg.db import Base

    Base.metadata.drop_all(db_module.engine)
    Base.metadata.create_all(db_module.engine)


@pytest.fixture(autouse=True)
def _clean_db() -> Iterator[None]:
    """Wipe tables before each test for isolation."""
    from mrg.config import get_settings

    get_settings.cache_clear()
    _wipe_tables()
    yield


@pytest.fixture
def db_session() -> Iterator[Session]:
    from mrg import db as db_module

    SessionLocal = sessionmaker(bind=db_module.engine, autoflush=False, autocommit=False, future=True)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def app_with_db():
    """A bare FastAPI app for unit-testing dependencies without the full app."""
    from fastapi import FastAPI

    app = FastAPI()
    yield app
