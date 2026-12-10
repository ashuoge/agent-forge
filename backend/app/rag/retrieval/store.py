"""Vector store abstraction.

Two implementations share one interface:

* :class:`QdrantVectorStore` — the production store, backed by an ``AsyncQdrantClient``.
* :class:`InMemoryVectorStore` — a dependency-free store used by tests and by
  zero-dependency local runs; identical filtering semantics.

Both enforce the *retrieval-layer* ACL: a search is always constrained to a tenant, so a
cross-tenant query returns zero hits regardless of what the caller asks for.
"""

from __future__ import annotations

import math
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


def vector_collection_name(prefix: str, collection_id: str) -> str:
    """Deterministic Qdrant collection name for a knowledge-base collection id."""
    import uuid as _uuid

    try:
        token = _uuid.UUID(str(collection_id)).hex
    except (ValueError, AttributeError):
        token = re.sub(r"[^a-zA-Z0-9]", "_", str(collection_id))
    return f"{prefix}{token}"


@dataclass
class VectorPoint:
    id: str
    vector: list[float]
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class VectorHit:
    id: str
    score: float
    payload: dict[str, Any] = field(default_factory=dict)


class VectorStore(ABC):
    """Minimal vector-store contract used by the RAG retrieval layer."""

    @abstractmethod
    async def ensure_collection(self, collection: str, dim: int) -> None:
        """Create the collection if it does not exist."""

    @abstractmethod
    async def upsert(self, collection: str, points: list[VectorPoint]) -> None:
        """Insert or replace points."""

    @abstractmethod
    async def search(
        self,
        collection: str,
        vector: list[float],
        *,
        tenant_id: str,
        limit: int,
        score_threshold: float | None = None,
        document_ids: list[str] | None = None,
    ) -> list[VectorHit]:
        """Return the nearest points for ``vector`` within one tenant."""

    @abstractmethod
    async def delete_document(self, collection: str, document_id: str) -> None:
        """Remove every point belonging to one document."""

    @abstractmethod
    async def delete_collection(self, collection: str) -> None:
        """Drop an entire collection."""


def _cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        raise ValueError("vector dimensions do not match")
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class InMemoryVectorStore(VectorStore):
    """Process-local vector store with the same tenant/document filtering as Qdrant."""

    def __init__(self) -> None:
        self._collections: dict[str, dict[str, VectorPoint]] = {}

    async def ensure_collection(self, collection: str, dim: int) -> None:  # noqa: ARG002
        self._collections.setdefault(collection, {})

    async def upsert(self, collection: str, points: list[VectorPoint]) -> None:
        bucket = self._collections.setdefault(collection, {})
        for point in points:
            bucket[point.id] = point

    async def search(
        self,
        collection: str,
        vector: list[float],
        *,
        tenant_id: str,
        limit: int,
        score_threshold: float | None = None,
        document_ids: list[str] | None = None,
    ) -> list[VectorHit]:
        bucket = self._collections.get(collection, {})
        allow_docs = set(document_ids) if document_ids else None
        hits: list[VectorHit] = []
        for point in bucket.values():
            payload = point.payload
            if str(payload.get("tenant_id")) != str(tenant_id):
                continue
            if allow_docs is not None and str(payload.get("document_id")) not in allow_docs:
                continue
            score = _cosine(vector, point.vector)
            if score_threshold is not None and score < score_threshold:
                continue
            hits.append(VectorHit(id=point.id, score=score, payload=payload))
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:limit]

    async def delete_document(self, collection: str, document_id: str) -> None:
        bucket = self._collections.get(collection)
        if not bucket:
            return
        for point_id in [
            pid
            for pid, point in bucket.items()
            if str(point.payload.get("document_id")) == document_id
        ]:
            del bucket[point_id]

    async def delete_collection(self, collection: str) -> None:
        self._collections.pop(collection, None)


class QdrantVectorStore(VectorStore):
    """``AsyncQdrantClient``-backed store."""

    def __init__(self, client: Any) -> None:
        self._client = client

    async def ensure_collection(self, collection: str, dim: int) -> None:
        from qdrant_client import models

        if await self._client.collection_exists(collection):
            return
        await self._client.create_collection(
            collection_name=collection,
            vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE),
        )

    async def upsert(self, collection: str, points: list[VectorPoint]) -> None:
        from qdrant_client import models

        if not points:
            return
        await self._client.upsert(
            collection_name=collection,
            points=[
                models.PointStruct(id=point.id, vector=point.vector, payload=point.payload)
                for point in points
            ],
        )

    async def search(
        self,
        collection: str,
        vector: list[float],
        *,
        tenant_id: str,
        limit: int,
        score_threshold: float | None = None,
        document_ids: list[str] | None = None,
    ) -> list[VectorHit]:
        from qdrant_client import models

        conditions = [
            models.FieldCondition(key="tenant_id", match=models.MatchValue(value=str(tenant_id)))
        ]
        if document_ids:
            conditions.append(
                models.FieldCondition(key="document_id", match=models.MatchAny(any=document_ids))
            )
        response = await self._client.query_points(
            collection_name=collection,
            query=vector,
            limit=limit,
            score_threshold=score_threshold,
            query_filter=models.Filter(must=conditions),
        )
        points = list(getattr(response, "points", response))
        return [
            VectorHit(
                id=str(point.id), score=float(point.score or 0.0), payload=dict(point.payload or {})
            )
            for point in points
        ]

    async def delete_document(self, collection: str, document_id: str) -> None:
        from qdrant_client import models

        if not await self._client.collection_exists(collection):
            return
        await self._client.delete(
            collection_name=collection,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="document_id", match=models.MatchValue(value=str(document_id))
                        )
                    ]
                )
            ),
        )

    async def delete_collection(self, collection: str) -> None:
        if await self._client.collection_exists(collection):
            await self._client.delete_collection(collection)


def build_vector_store(client: Any | None = None) -> VectorStore:
    """Return the Qdrant store when a client is supplied, else the in-memory store."""
    if client is None:
        return InMemoryVectorStore()
    return QdrantVectorStore(client)
