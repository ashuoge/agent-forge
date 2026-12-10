"""Evaluation targets.

A *target* adapts the system under test to the runner: given an :class:`EvalCase` it returns a
:class:`CaseOutcome`. Two targets ship here:

* :class:`RagServiceTarget` — the production path. It drives the real M4 knowledge base
  (retrieval + grounded answering) so an eval run measures exactly what users experience.
* :class:`LocalCorpusTarget` — a fully offline, deterministic target used by the regression CLI
  in CI and the zero-dependency offline path. It ranks the per-case candidate passages by lexical
  overlap and returns the best one, so metrics like ``recall_at_k`` respond to ``top_k`` exactly
  as they would against a real retriever.

No target reaches a model SDK directly: the production target answers through the knowledge-base
service, which in turn uses the model gateway by alias.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any

from app.evals.types import CaseOutcome, EvalCase

_TOKEN = re.compile(r"[a-z0-9]+")
_REFUSAL = "I could not find an answer to that in the knowledge base."


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall((text or "").lower())


def lexical_score(question: str, passage: str) -> float:
    """Count how many of the question tokens appear in the passage (bag of words)."""
    passage_tokens = _tokens(passage)
    if not passage_tokens:
        return 0.0
    counts: dict[str, int] = {}
    for token in passage_tokens:
        counts[token] = counts.get(token, 0) + 1
    return float(sum(counts.get(token, 0) for token in _tokens(question)))


@dataclass
class LocalCorpusTarget:
    """Deterministic offline target over each case's own candidate passages."""

    top_k: int = 5
    min_score: float = 1.0

    async def run_case(self, case: EvalCase) -> CaseOutcome:
        candidates = _candidates(case)
        ranked = sorted(
            candidates,
            key=lambda item: lexical_score(case.question, str(item.get("text", ""))),
            reverse=True,
        )
        retrieved = [str(item.get("doc_id")) for item in ranked]
        selected = ranked[: self.top_k]
        top = selected[0] if selected else None
        trace_id = uuid.uuid4().hex

        if top is None or lexical_score(case.question, str(top.get("text", ""))) < self.min_score:
            return CaseOutcome(
                question=case.question,
                answer=_REFUSAL,
                refused=True,
                retrieved_doc_ids=retrieved[: self.top_k],
                trace_id=trace_id,
                latency_ms=1,
            )
        answer = str(top.get("answer") or top.get("text", ""))
        return CaseOutcome(
            question=case.question,
            answer=answer,
            refused=False,
            retrieved_doc_ids=retrieved[: self.top_k],
            cited_doc_ids=[str(top.get("doc_id"))],
            trace_id=trace_id,
            turns=1,
            latency_ms=1,
        )


def _candidates(case: EvalCase) -> list[dict[str, Any]]:
    meta = case.metadata or {}
    # ``candidates`` is the disk-format key (preserved verbatim by the dataset loader);
    # ``contexts`` is accepted as an alias for cases built programmatically.
    raw = meta.get("candidates") or meta.get("contexts")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict) and item.get("doc_id")]


@dataclass
class RagServiceTarget:
    """Production target: one RAG search + grounded answer per case."""

    service: Any  # KbService
    collection_id: uuid.UUID | None = None
    top_k: int | None = None
    rerank: bool | None = True

    async def run_case(self, case: EvalCase) -> CaseOutcome:
        retrieval = await self.service.search(
            case.question,
            collection_id=self.collection_id,
            top_k=self.top_k,
            rerank=self.rerank,
        )
        answer = await self.service.answer(
            case.question, collection_id=self.collection_id, top_k=self.top_k
        )
        return CaseOutcome(
            question=case.question,
            answer=answer.answer,
            refused=answer.refused,
            retrieved_doc_ids=[chunk.document_id for chunk in retrieval.chunks],
            cited_doc_ids=[citation.document_id for citation in answer.citations],
            turns=1,
            trace_id=uuid.uuid4().hex,
        )


__all__ = ["LocalCorpusTarget", "RagServiceTarget", "lexical_score"]
