"""Pluggable reranking of candidate passages.

``none`` keeps the fused order; ``llm`` asks the model to score each passage against the
query and reorders; ``cross_encoder`` uses a local cross-encoder when the optional
``sentence-transformers`` dependency is installed, otherwise it degrades to ``none`` with a
warning (never a silent failure).
"""

from __future__ import annotations

import importlib
import json
import re
from abc import ABC, abstractmethod
from typing import Any

from app.core.config import Settings
from app.core.logging import get_logger
from app.rag.retrieval.types import RetrievedChunk

logger = get_logger("rag.rerank")

RERANKERS = ("none", "llm", "cross_encoder")

_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


class Reranker(ABC):
    name: str = "none"

    @abstractmethod
    async def rerank(
        self, query: str, chunks: list[RetrievedChunk], *, top_n: int
    ) -> list[RetrievedChunk]:
        """Return the reranked passages (best first)."""


class NoOpReranker(Reranker):
    name = "none"

    async def rerank(
        self,
        query: str,
        chunks: list[RetrievedChunk],
        *,
        top_n: int,  # noqa: ARG002
    ) -> list[RetrievedChunk]:
        return chunks[:top_n]


class LlmReranker(Reranker):
    name = "llm"

    def __init__(self, gateway: Any, *, alias: str | None = None) -> None:
        self._gateway = gateway
        self._alias = alias

    async def rerank(
        self, query: str, chunks: list[RetrievedChunk], *, top_n: int
    ) -> list[RetrievedChunk]:
        if len(chunks) <= 1:
            return chunks[:top_n]
        listing = "\n".join(
            f"[{index}] {chunk.text[:500]}" for index, chunk in enumerate(chunks, start=1)
        )
        prompt = (
            "Score how relevant each passage is to the query on a 0-10 scale.\n"
            f"Query: {query}\n\nPassages:\n{listing}\n\n"
            'Respond with JSON only: {"scores": [{"index": 1, "score": 7.5}, ...]}'
        )
        from app.gateway.providers.base import ChatMessage

        outcome = await self._gateway.complete(
            [ChatMessage(role="user", content=prompt)], alias=self._alias, temperature=0.0
        )
        scores = _parse_scores(outcome.text)
        if not scores:
            logger.warning("LLM reranker returned no parsable scores; keeping fused order")
            return chunks[:top_n]
        indexed = list(enumerate(chunks, start=1))
        indexed.sort(key=lambda pair: scores.get(pair[0], 0.0), reverse=True)
        return [chunk for _, chunk in indexed][:top_n]


class CrossEncoderReranker(Reranker):
    """Local cross-encoder reranker backed by the optional ``sentence-transformers`` package.

    The model runtime is imported lazily by name so the business layer never takes a static
    dependency on a model SDK; if the package is missing, :func:`build_reranker` degrades to
    ``none``.
    """

    name = "cross_encoder"

    def __init__(self, model_name: str) -> None:
        module = importlib.import_module("sentence_transformers")
        self._model = module.CrossEncoder(model_name)

    async def rerank(
        self, query: str, chunks: list[RetrievedChunk], *, top_n: int
    ) -> list[RetrievedChunk]:
        if not chunks:
            return []
        pairs = [(query, chunk.text) for chunk in chunks]
        scores = self._model.predict(pairs)
        ranked = [
            chunk
            for _, chunk in sorted(
                zip(scores, chunks, strict=True), key=lambda item: item[0], reverse=True
            )
        ]
        return ranked[:top_n]


def _parse_scores(text: str) -> dict[int, float]:
    match = _JSON_RE.search(text or "")
    if not match:
        return {}
    try:
        payload = json.loads(match.group(0))
    except json.JSONDecodeError:
        return {}
    scores: dict[int, float] = {}
    for entry in payload.get("scores", []) if isinstance(payload, dict) else []:
        try:
            scores[int(entry["index"])] = float(entry["score"])
        except (KeyError, TypeError, ValueError):
            continue
    return scores


def build_reranker(settings: Settings, gateway: Any | None) -> Reranker:
    """Build the configured reranker, degrading safely when a dependency is missing."""
    choice = (settings.rag__rerank or "none").lower()
    if choice == "llm":
        if gateway is None:
            logger.warning("rag.rerank=llm requires a model gateway; falling back to none")
            return NoOpReranker()
        return LlmReranker(gateway, alias=settings.rag__rerank_model or None)
    if choice == "cross_encoder":
        try:
            return CrossEncoderReranker(settings.rag__rerank_model or "BAAI/bge-reranker-base")
        except ImportError:
            logger.warning(
                "rag.rerank=cross_encoder requires 'sentence-transformers'; falling back to none"
            )
            return NoOpReranker()
    return NoOpReranker()
