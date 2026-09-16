"""Mongo client lifecycle helpers.

No global singletons live here: the application lifespan owns the client and
passes it (or the database handle derived from it) to whatever needs it. This
keeps the client's lifetime tied to the event loop that created it.
"""

from typing import Any

from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

MongoDatabase = AsyncDatabase[dict[str, Any]]

# Fail fast when the server is unreachable instead of hanging the startup path.
_SERVER_SELECTION_TIMEOUT_MS = 2000


async def connect_db(uri: str) -> AsyncMongoClient[dict[str, Any]]:
    """Create a client for ``uri`` and verify connectivity with an admin ping.

    Raises a clear error (and closes the half-open client) when the server
    cannot be reached within the server-selection timeout.
    """
    client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(
        uri, serverSelectionTimeoutMS=_SERVER_SELECTION_TIMEOUT_MS
    )
    try:
        await client.admin.command("ping")
    except Exception as exc:
        await client.close()
        msg = f"MongoDB connection failed for {uri}: {exc}"
        raise RuntimeError(msg) from exc
    return client


async def close_db(client: AsyncMongoClient[dict[str, Any]]) -> None:
    """Close the client and release its connection pool."""
    await client.close()


def get_database(client: AsyncMongoClient[dict[str, Any]], name: str) -> MongoDatabase:
    """Return the named database handle; no IO happens until it is used."""
    return client[name]


__all__ = ["MongoDatabase", "close_db", "connect_db", "get_database"]
