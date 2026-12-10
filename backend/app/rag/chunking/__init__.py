"""M4 chunking: pluggable splitting strategies."""

from __future__ import annotations

from app.rag.chunking.splitter import STRATEGIES, Chunk, ChunkConfig, split_segments

__all__ = ["STRATEGIES", "Chunk", "ChunkConfig", "split_segments"]
