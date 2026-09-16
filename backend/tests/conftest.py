"""Shared pytest fixtures for the backend test suite.

Ownership: this file is written once by the foundation wave. Later waves MUST NOT
edit it — if a test module needs an extra fixture, define it locally in that
module. The fixtures here are deliberately generic so they keep working as the
suite grows.

Async note: ``pyproject.toml`` sets ``asyncio_mode = "auto"``, so async tests and
async fixtures need no decorator. pytest-asyncio 1.4 removed the ``event_loop``
fixture (it now manages the loop itself); do not reintroduce one.

Mongo note: ``AsyncMongoClient`` binds itself to the event loop it was created on
and pytest-asyncio gives each test a fresh loop, so the client fixture is
function-scoped. The *database name* is still unique per session, so parallel
test runs against the same local service never see each other's data.
"""

from collections.abc import AsyncIterator, Iterator
from uuid import uuid4

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError

from app.broker.fake import FakeBroker
from app.settings import get_settings, reset_settings_cache

MONGO_PING_TIMEOUT_MS = 2000


@pytest.fixture(autouse=True)
def _isolate_settings() -> Iterator[None]:
    """Clear the settings cache around every test so no state leaks between them."""
    reset_settings_cache()
    yield
    reset_settings_cache()


@pytest.fixture
def fake_broker() -> FakeBroker:
    """Return an empty, connected ``FakeBroker``.

    No symbols are registered, which mirrors a real terminal before symbol select:
    calls for an unknown symbol raise ``SymbolMissing``. Register symbols with
    ``broker.hidden("USDX.")`` (present but unselected) or by inserting a
    ``make_spec`` result into ``broker.specs``. Inject failures with
    ``broker.fail_with["positions"] = TransientIpcError("IPC timeout")``.
    """
    return FakeBroker()


@pytest.fixture(scope="session")
def test_db_name() -> str:
    """A database name unique per test session, so concurrent runs never collide."""
    return f"gold_trading_test_{uuid4().hex[:8]}"


@pytest.fixture
async def test_db(test_db_name: str) -> AsyncIterator[AsyncDatabase[dict[str, object]]]:
    """A clean ``AsyncDatabase`` on the local service, dropped after every test.

    Skips (rather than errors) when MongoDB is unreachable, so the suite still
    proves its pure-logic tests on a machine without the service running.
    """
    uri = get_settings().mongodb_uri
    client: AsyncMongoClient[dict[str, object]] = AsyncMongoClient(
        uri, serverSelectionTimeoutMS=MONGO_PING_TIMEOUT_MS
    )
    try:
        await client.admin.command("ping")
    except (PyMongoError, OSError) as exc:
        await client.close()
        pytest.skip(f"MongoDB is not reachable at {uri}: {exc}")
    await client.drop_database(test_db_name)
    try:
        yield client[test_db_name]
    finally:
        await client.drop_database(test_db_name)
        await client.close()
