"""``kb_search`` — semantic search over a knowledge-base collection.

Embeds the query through the model gateway, then searches Qdrant. The tool is unavailable
until the RAG services are wired (embeddings + vector store), and says so explicitly rather
than returning fabricated results.
"""

from __future__ import annotations

from typing import Any

from app.tools.context import ToolContext
from app.tools.contracts import ToolContract, ToolExecutionError

CONTRACT = ToolContract(
    name="kb_search",
    description="Semantic search over a knowledge-base collection; returns scored passages.",
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 1, "maxLength": 2000},
            "top_k": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
            "collection": {"type": ["string", "null"], "maxLength": 200},
        },
        "required": ["query"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "collection": {"type": "string"},
            "count": {"type": "integer"},
            "results": {"type": "array"},
        },
        "required": ["collection", "results"],
    },
    timeout_s=20.0,
    idempotent=True,
    risk_level="low",
)


async def _search(qdrant: Any, collection: str, vector: list[float], top_k: int, threshold: float):
    if hasattr(qdrant, "query_points"):
        response = await qdrant.query_points(
            collection_name=collection,
            query=vector,
            limit=top_k,
            score_threshold=threshold or None,
        )
        return list(getattr(response, "points", response))
    return await qdrant.search(  # pragma: no cover - legacy client fallback
        collection_name=collection,
        query_vector=vector,
        limit=top_k,
        score_threshold=threshold or None,
    )


async def run(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    if ctx.models is None or ctx.qdrant is None:
        raise ToolExecutionError("kb_search is unavailable: RAG services are not configured")
    collection = args.get("collection") or ctx.settings.tools__kb_default_collection
    embedding = await ctx.models.embed([args["query"]])
    vector = list(embedding.vectors[0])
    points = await _search(
        ctx.qdrant,
        collection,
        vector,
        int(args.get("top_k", 5)),
        ctx.settings.tools__kb_score_threshold,
    )
    results = []
    for point in points:
        payload = dict(getattr(point, "payload", None) or {})
        text = payload.pop("text", None) or payload.pop("content", None) or ""
        results.append(
            {"score": float(getattr(point, "score", 0.0)), "text": text, "metadata": payload}
        )
    return {"collection": collection, "count": len(results), "results": results}
