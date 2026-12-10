"""M4 knowledge-base DTOs: collections, documents, chunks, retrieval and answers."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class CollectionCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    embedding_model: str | None = Field(default=None, max_length=120)
    chunk_config: dict[str, Any] | None = None


class CollectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    embedding_model: str
    chunk_config: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    collection_id: uuid.UUID
    filename: str
    mime: str
    size: int
    status: str
    error: str | None = None
    checksum: str | None = None
    created_at: datetime


class ChunkOut(BaseModel):
    seq: int
    text: str
    page: int | None = None
    heading: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    collection_id: uuid.UUID | None = None
    top_k: int | None = Field(default=None, ge=1, le=50)
    rerank: bool | None = None


class SearchHitOut(BaseModel):
    chunk_id: str
    document_id: str
    collection_id: str
    filename: str
    seq: int
    score: float
    page: int | None = None
    heading: str | None = None
    channels: list[str] = Field(default_factory=list)
    sanitized: bool = False
    text: str


class InjectionOut(BaseModel):
    pattern: str
    severity: str
    excerpt: str


class SearchResponse(BaseModel):
    query: str
    rewritten_queries: list[str] = Field(default_factory=list)
    channels: list[str] = Field(default_factory=list)
    injections: list[InjectionOut] = Field(default_factory=list)
    chunks: list[SearchHitOut] = Field(default_factory=list)


class AnswerRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    collection_id: uuid.UUID | None = None
    top_k: int | None = Field(default=None, ge=1, le=50)


class CitationOut(BaseModel):
    index: int
    chunk_id: str
    document_id: str
    filename: str
    page: int | None = None
    heading: str | None = None
    snippet: str = ""


class AnswerResponse(BaseModel):
    answer: str
    refused: bool = False
    citations: list[CitationOut] = Field(default_factory=list)
    injections: list[InjectionOut] = Field(default_factory=list)
