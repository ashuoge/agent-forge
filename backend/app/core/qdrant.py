"""Qdrant vector store client wrapper.

The concrete abstraction lives in ``app.rag`` (added in a later step); this module
only owns the connection used by health checks and the store implementation.
"""

from __future__ import annotations

from qdrant_client import AsyncQdrantClient

from app.core.config import get_settings

_client: AsyncQdrantClient | None = None


def get_qdrant() -> AsyncQdrantClient:
    global _client
    if _client is None:
        _client = AsyncQdrantClient(url=get_settings().qdrant__url, timeout=5)
    return _client


async def ping() -> None:
    """Raise if Qdrant is not reachable."""
    await get_qdrant().get_collections()


async def close_qdrant() -> None:
    global _client
    if _client is not None:
        await _client.close()
        _client = None
