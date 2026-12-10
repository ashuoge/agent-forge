"""M4 embedding: batched, retrying embedding via the model gateway."""

from __future__ import annotations

from app.rag.embedding.service import Embedder, EmbeddingService

__all__ = ["Embedder", "EmbeddingService"]
