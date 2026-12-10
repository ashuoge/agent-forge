"""M4 retrieval: vector store, full-text search, fusion, rerank, query rewriting."""

from __future__ import annotations

from app.rag.retrieval.fulltext import FullTextHit, FullTextSearcher, tokenize
from app.rag.retrieval.fusion import (
    FUSION_STRATEGIES,
    reciprocal_rank_fusion,
    weighted_fusion,
)
from app.rag.retrieval.query_rewrite import (
    REWRITERS,
    HydeRewriter,
    MultiQueryRewriter,
    NoOpRewriter,
    QueryRewriter,
    build_rewriter,
)
from app.rag.retrieval.rerank import (
    RERANKERS,
    Reranker,
    build_reranker,
)
from app.rag.retrieval.retriever import Retriever
from app.rag.retrieval.store import (
    InMemoryVectorStore,
    QdrantVectorStore,
    VectorHit,
    VectorPoint,
    VectorStore,
    build_vector_store,
    vector_collection_name,
)
from app.rag.retrieval.types import RetrievalResult, RetrievedChunk

__all__ = [
    "FUSION_STRATEGIES",
    "RERANKERS",
    "REWRITERS",
    "FullTextHit",
    "FullTextSearcher",
    "HydeRewriter",
    "InMemoryVectorStore",
    "MultiQueryRewriter",
    "NoOpRewriter",
    "QdrantVectorStore",
    "QueryRewriter",
    "Reranker",
    "RetrievalResult",
    "Retriever",
    "RetrievedChunk",
    "VectorHit",
    "VectorPoint",
    "VectorStore",
    "build_reranker",
    "build_rewriter",
    "build_vector_store",
    "reciprocal_rank_fusion",
    "tokenize",
    "vector_collection_name",
    "weighted_fusion",
]
