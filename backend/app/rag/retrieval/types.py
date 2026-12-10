"""Shared retrieval value objects."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.rag.injection import InjectionFinding


@dataclass
class RetrievedChunk:
    """One retrieved passage, hydrated with everything a citation needs."""

    chunk_id: str
    document_id: str
    collection_id: str
    filename: str
    seq: int
    text: str
    score: float = 0.0
    page: int | None = None
    heading: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    channels: list[str] = field(default_factory=list)
    sanitized: bool = False


@dataclass
class RetrievalResult:
    query: str
    rewritten_queries: list[str] = field(default_factory=list)
    chunks: list[RetrievedChunk] = field(default_factory=list)
    channels: list[str] = field(default_factory=list)
    injections: list[InjectionFinding] = field(default_factory=list)

    @property
    def has_evidence(self) -> bool:
        return bool(self.chunks)
