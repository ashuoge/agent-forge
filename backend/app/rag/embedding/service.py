"""Batch embedding with bounded concurrency and per-batch retry.

Embeddings always flow through the model gateway (never a provider SDK). Texts are sent in
batches of ``rag__embedding_batch_size``; a failed batch is retried with exponential backoff
up to ``rag__embedding_max_retries`` times before the error propagates, so a transient
provider hiccup does not fail an entire ingestion.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any, Protocol

from app.core.config import Settings
from app.core.exceptions import UpstreamError
from app.core.logging import get_logger

logger = get_logger("rag.embedding")

_MAX_BACKOFF_S = 4.0


class Embedder(Protocol):
    """Anything that can turn texts into vectors (the model gateway satisfies this)."""

    async def embed(self, texts: Sequence[str], *, alias: str | None = ...) -> Any: ...


class EmbeddingService:
    def __init__(self, gateway: Embedder, *, settings: Settings) -> None:
        self._gateway = gateway
        self._settings = settings
        self._batch_size = max(1, settings.rag__embedding_batch_size)
        self._attempts = max(1, settings.rag__embedding_max_retries)
        self._alias = settings.rag__embedding_alias or None

    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed ``texts`` in order, returning one vector per input text."""
        if not texts:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            vectors.extend(await self._embed_batch(batch))
        return vectors

    async def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        attempt = 0
        while True:
            try:
                result = await self._gateway.embed(batch, alias=self._alias)
                vectors = [list(vector) for vector in result.vectors]
            except Exception as exc:  # retried below; always re-raised once attempts run out
                attempt += 1
                if attempt >= self._attempts:
                    if isinstance(exc, UpstreamError):
                        raise
                    raise UpstreamError(
                        f"embedding failed after {attempt} attempt(s): {exc}",
                        details={"batch_size": len(batch)},
                    ) from exc
                delay = min(0.2 * (2 ** (attempt - 1)), _MAX_BACKOFF_S)
                logger.info(
                    "retrying embedding batch",
                    extra={"attempt": attempt, "delay_s": delay, "batch_size": len(batch)},
                )
                await asyncio.sleep(delay)
                continue
            if len(vectors) != len(batch):
                raise UpstreamError(
                    "embedding provider returned a mismatched vector count",
                    details={"expected": len(batch), "got": len(vectors)},
                )
            return vectors
