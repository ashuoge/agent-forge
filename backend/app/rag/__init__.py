"""M4 RAG knowledge base: parsing, chunking, embedding, hybrid retrieval, grounded answers."""

from __future__ import annotations

from app.rag.answer import REFUSAL, AnswerResult, Citation, answer_question, build_context
from app.rag.chunking import Chunk, ChunkConfig, split_segments
from app.rag.embedding import EmbeddingService
from app.rag.ingestion import IngestionService, document_path, storage_root
from app.rag.injection import (
    INJECTION_PATTERNS,
    InjectionFinding,
    sanitize_text,
    scan_text,
    wrap_untrusted,
)
from app.rag.parsers import ParsedDocument, ParsedSegment, ParseError, parse_document
from app.rag.retrieval import (
    FullTextSearcher,
    InMemoryVectorStore,
    QdrantVectorStore,
    RetrievalResult,
    RetrievedChunk,
    Retriever,
    VectorStore,
    build_vector_store,
    vector_collection_name,
)
from app.rag.service import KbService

__all__ = [
    "INJECTION_PATTERNS",
    "REFUSAL",
    "AnswerResult",
    "Chunk",
    "ChunkConfig",
    "Citation",
    "EmbeddingService",
    "FullTextSearcher",
    "InMemoryVectorStore",
    "IngestionService",
    "InjectionFinding",
    "KbService",
    "ParseError",
    "ParsedDocument",
    "ParsedSegment",
    "QdrantVectorStore",
    "RetrievalResult",
    "Retriever",
    "RetrievedChunk",
    "VectorStore",
    "answer_question",
    "build_context",
    "build_vector_store",
    "document_path",
    "parse_document",
    "sanitize_text",
    "scan_text",
    "split_segments",
    "storage_root",
    "vector_collection_name",
    "wrap_untrusted",
]
