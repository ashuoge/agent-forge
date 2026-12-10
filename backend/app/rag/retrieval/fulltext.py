"""Full-text (keyword) retrieval over ``kb_chunks``.

On PostgreSQL this uses native ``tsvector`` ranking; on other dialects (SQLite in tests) it
falls back to a token ``ILIKE`` scan scored in Python. Both paths are tenant-scoped: the ORM
tenant filter applies because the query selects tenant-scoped tables, so a cross-tenant
call yields zero rows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import KbChunk, KbDocument

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_STOPWORDS = {
    "the",
    "a",
    "an",
    "and",
    "or",
    "of",
    "to",
    "in",
    "on",
    "for",
    "is",
    "are",
    "was",
    "were",
    "be",
    "with",
    "as",
    "at",
    "by",
    "it",
    "this",
    "that",
    "what",
    "how",
    "why",
    "when",
    "which",
    "who",
}


@dataclass
class FullTextHit:
    chunk_id: str
    document_id: str
    collection_id: str
    filename: str
    seq: int
    content: str
    score: float
    metadata: dict[str, Any] = field(default_factory=dict)


def tokenize(query: str) -> list[str]:
    """Extract lowercased content tokens, dropping stopwords and single characters."""
    tokens = [match.group(0).lower() for match in _TOKEN_RE.finditer(query or "")]
    seen: set[str] = set()
    result: list[str] = []
    for token in tokens:
        if len(token) < 2 or token in _STOPWORDS or token in seen:
            continue
        seen.add(token)
        result.append(token)
    return result


class FullTextSearcher:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _dialect(self) -> str:
        bind = self._session.bind
        sync_engine = getattr(bind, "sync_engine", bind)
        return sync_engine.dialect.name if sync_engine is not None else ""

    async def search(
        self,
        query: str,
        *,
        limit: int = 10,
        collection_ids: list[str] | None = None,
    ) -> list[FullTextHit]:
        tokens = tokenize(query)
        if not tokens:
            return []
        if self._dialect() == "postgresql":
            return await self._search_postgres(tokens, limit, collection_ids)
        return await self._search_generic(tokens, limit, collection_ids)

    async def _search_postgres(
        self, tokens: list[str], limit: int, collection_ids: list[str] | None
    ) -> list[FullTextHit]:
        from sqlalchemy import func

        ts_vector = func.to_tsvector("simple", KbChunk.content)
        ts_query = func.to_tsquery("simple", " | ".join(tokens))
        rank = func.ts_rank(ts_vector, ts_query).label("rank")
        stmt = (
            select(KbChunk, KbDocument.filename, rank)
            .join(KbDocument, KbDocument.id == KbChunk.document_id)
            .where(ts_vector.op("@@")(ts_query))
            .order_by(rank.desc())
            .limit(limit)
        )
        if collection_ids:
            stmt = stmt.where(
                KbDocument.collection_id.in_([_uuid(value) for value in collection_ids])
            )
        rows = (await self._session.execute(stmt)).all()
        return [_to_hit(chunk, filename, float(score or 0.0)) for chunk, filename, score in rows]

    async def _search_generic(
        self, tokens: list[str], limit: int, collection_ids: list[str] | None
    ) -> list[FullTextHit]:
        conditions = [KbChunk.content.ilike(f"%{token}%") for token in tokens]
        stmt = (
            select(KbChunk, KbDocument.filename)
            .join(KbDocument, KbDocument.id == KbChunk.document_id)
            .where(or_(*conditions))
            .limit(max(limit * 5, limit))
        )
        if collection_ids:
            stmt = stmt.where(
                KbDocument.collection_id.in_([_uuid(value) for value in collection_ids])
            )
        rows = (await self._session.execute(stmt)).all()
        hits: list[FullTextHit] = []
        for chunk, filename in rows:
            lowered = chunk.content.lower()
            matched = sum(1 for token in tokens if token in lowered)
            if matched:
                hits.append(_to_hit(chunk, filename, matched / len(tokens)))
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:limit]


def _to_hit(chunk: KbChunk, filename: str, score: float) -> FullTextHit:
    return FullTextHit(
        chunk_id=str(chunk.id),
        document_id=str(chunk.document_id),
        collection_id=str(chunk.metadata_json.get("collection_id", ""))
        if chunk.metadata_json
        else "",
        filename=filename,
        seq=chunk.seq,
        content=chunk.content,
        score=score,
        metadata=dict(chunk.metadata_json or {}),
    )


def _uuid(value: str):
    import uuid as _uuid_module

    try:
        return _uuid_module.UUID(str(value))
    except ValueError:
        return None
