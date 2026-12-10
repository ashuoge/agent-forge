"""Hybrid retriever: query rewriting → vector + full-text search → fusion → rerank.

The retriever is the single place that assembles evidence for an answer. It is always
tenant-scoped: the vector channel filters on the ``tenant_id`` payload field and the
full-text channel relies on the ORM tenant filter, so a caller can never read another
tenant's documents. Retrieved text is scanned for indirect prompt injection before it is
handed to :mod:`app.rag.answer`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.context import current_tenant_id
from app.core.exceptions import ValidationError
from app.rag.embedding import EmbeddingService
from app.rag.injection import InjectionFinding, sanitize_text
from app.rag.retrieval.fulltext import FullTextHit, FullTextSearcher
from app.rag.retrieval.fusion import reciprocal_rank_fusion, weighted_fusion
from app.rag.retrieval.query_rewrite import QueryRewriter, build_rewriter
from app.rag.retrieval.rerank import Reranker, build_reranker
from app.rag.retrieval.store import VectorHit, VectorStore, vector_collection_name
from app.rag.retrieval.types import RetrievalResult, RetrievedChunk


class Retriever:
    def __init__(
        self,
        session: AsyncSession,
        *,
        store: VectorStore,
        embedder: EmbeddingService,
        settings: Settings,
        gateway: Any | None = None,
        reranker: Reranker | None = None,
        rewriter: QueryRewriter | None = None,
        fulltext: FullTextSearcher | None = None,
    ) -> None:
        self._session = session
        self._store = store
        self._embedder = embedder
        self._settings = settings
        self._gateway = gateway
        self._reranker = reranker or build_reranker(settings, gateway)
        self._rewriter = rewriter or build_rewriter(settings, gateway)
        self._fulltext = fulltext or FullTextSearcher(session)

    async def retrieve(
        self,
        query: str,
        *,
        collection_ids: Sequence[str] | None = None,
        top_k: int | None = None,
        tenant_id: str | None = None,
        rerank: bool | None = None,
    ) -> RetrievalResult:
        tenant = str(tenant_id or current_tenant_id() or "")
        if not tenant:
            raise ValidationError("retrieval requires a tenant context", code="tenant_required")
        query = (query or "").strip()
        if not query:
            raise ValidationError("query must not be empty", code="invalid_query")

        limit = top_k or self._settings.rag__top_k
        collections = [str(cid) for cid in (collection_ids or [])]

        queries = await self._rewriter.rewrite(query)
        vectors = await self._embedder.embed_texts(queries)

        vector_channel = await self._vector_channel(collections, queries, vectors, limit, tenant)
        fulltext_channel = await self._fulltext_channel(collections, queries, limit)
        channels = self._channels(vector_channel, fulltext_channel)

        chunks = self._fuse(vector_channel, fulltext_channel, limit)
        if not chunks:
            return RetrievalResult(query=query, rewritten_queries=queries, channels=channels)

        if rerank is None:
            rerank = self._settings.rag__rerank != "none"
        if rerank:
            chunks = await self._reranker.rerank(query, chunks, top_n=limit)
        else:
            chunks = chunks[:limit]

        injections = self._scan(chunks)
        return RetrievalResult(
            query=query,
            rewritten_queries=queries,
            chunks=chunks,
            channels=channels,
            injections=injections,
        )

    async def _vector_channel(
        self,
        collections: list[str],
        queries: list[str],
        vectors: list[list[float]],
        limit: int,
        tenant: str,
    ) -> tuple[list[list[str]], dict[str, VectorHit]]:
        """Return (one ranked id list per query per collection, id -> hit) for vectors."""
        rankings: list[list[str]] = []
        hits: dict[str, VectorHit] = {}
        if not collections:
            return [], {}
        for collection_id in collections:
            name = vector_collection_name(self._settings.rag__collection_prefix, collection_id)
            for vector in vectors:
                found = await self._store.search(
                    name,
                    vector,
                    tenant_id=tenant,
                    limit=limit,
                    score_threshold=self._settings.rag__score_threshold or None,
                )
                rankings.append([hit.id for hit in found])
                for hit in found:
                    hits.setdefault(hit.id, hit)
        return rankings, hits

    async def _fulltext_channel(
        self, collections: list[str], queries: list[str], limit: int
    ) -> tuple[list[list[str]], dict[str, FullTextHit]]:
        rankings: list[list[str]] = []
        hits: dict[str, FullTextHit] = {}
        for query in queries:
            found = await self._fulltext.search(
                query, limit=limit, collection_ids=collections or None
            )
            rankings.append([hit.chunk_id for hit in found])
            for hit in found:
                hits.setdefault(hit.chunk_id, hit)
        return rankings, hits

    def _fuse(
        self,
        vector: tuple[list[list[str]], dict[str, VectorHit]],
        fulltext: tuple[list[list[str]], dict[str, FullTextHit]],
        limit: int,
    ) -> list[RetrievedChunk]:
        vector_rankings, vector_hits = vector
        fulltext_rankings, fulltext_hits = fulltext
        fused: list[tuple[str, float]] = []
        if self._settings.rag__fusion == "weighted":
            vector_scores = {cid: hit.score for cid, hit in vector_hits.items()}
            fulltext_scores = {cid: hit.score for cid, hit in fulltext_hits.items()}
            fused = weighted_fusion(
                vector_scores,
                fulltext_scores,
                vector_weight=self._settings.rag__vector_weight,
                fulltext_weight=self._settings.rag__fulltext_weight,
            )
        else:
            rankings = [r for r in vector_rankings if r] + [r for r in fulltext_rankings if r]
            weights = [self._settings.rag__vector_weight] * len(
                [r for r in vector_rankings if r]
            ) + [self._settings.rag__fulltext_weight] * len([r for r in fulltext_rankings if r])
            fused = reciprocal_rank_fusion(
                rankings, k=self._settings.rag__rrf_k, weights=weights or None
            )

        chunks: list[RetrievedChunk] = []
        for chunk_id, score in fused[: max(limit * 3, limit)]:
            chunk = self._hydrate(chunk_id, score, vector_hits, fulltext_hits)
            if chunk is not None:
                chunks.append(chunk)
        return chunks

    def _hydrate(
        self,
        chunk_id: str,
        score: float,
        vector_hits: dict[str, VectorHit],
        fulltext_hits: dict[str, FullTextHit],
    ) -> RetrievedChunk | None:
        channels: list[str] = []
        payload: dict[str, Any] = {}
        if chunk_id in vector_hits:
            channels.append("vector")
            payload = dict(vector_hits[chunk_id].payload or {})
        if chunk_id in fulltext_hits:
            channels.append("fulltext")
            hit = fulltext_hits[chunk_id]
            payload.setdefault("text", hit.content)
            payload.setdefault("filename", hit.filename)
            payload.setdefault("document_id", hit.document_id)
            payload.setdefault("collection_id", hit.collection_id)
            payload.setdefault("seq", hit.seq)
            payload.setdefault("metadata", hit.metadata)
        if not payload:
            return None
        metadata = dict(payload.get("metadata") or {})
        return RetrievedChunk(
            chunk_id=chunk_id,
            document_id=str(payload.get("document_id", "")),
            collection_id=str(payload.get("collection_id", "")),
            filename=str(payload.get("filename", "")),
            seq=int(payload.get("seq", 0) or 0),
            text=str(payload.get("text", "")),
            score=score,
            page=metadata.get("page"),
            heading=metadata.get("heading"),
            metadata=metadata,
            channels=channels,
        )

    def _scan(self, chunks: list[RetrievedChunk]) -> list[InjectionFinding]:
        if not self._settings.rag__injection_scan:
            return []
        findings: list[InjectionFinding] = []
        for chunk in chunks:
            cleaned, chunk_findings = sanitize_text(chunk.text)
            if chunk_findings:
                chunk.text = cleaned
                chunk.sanitized = True
                findings.extend(chunk_findings)
        return findings

    @staticmethod
    def _channels(
        vector: tuple[list[str], dict[str, VectorHit]],
        fulltext: tuple[list[str], dict[str, FullTextHit]],
    ) -> list[str]:
        used = []
        if vector[0]:
            used.append("vector")
        if fulltext[0]:
            used.append("fulltext")
        return used
