"""Retrieval metrics: recall@k, MRR and hit rate.

Inputs are plain id lists so the metrics are independent of the retriever implementation:
``relevant`` is the set of document ids a case marks as gold, ``retrieved`` is the ranked
list of ids the system returned for that case.
"""

from __future__ import annotations

from collections.abc import Sequence


def recall_at_k(relevant: Sequence[str], retrieved: Sequence[str], k: int) -> float:
    """Fraction of gold documents that appear in the top ``k`` retrieved ids."""
    gold = {str(item) for item in relevant}
    if not gold:
        return 0.0
    top = [str(item) for item in retrieved[:k]]
    hits = len(gold.intersection(top))
    return hits / len(gold)


def hit_rate(relevant: Sequence[str], retrieved: Sequence[str]) -> float:
    """1.0 when at least one gold document was retrieved, else 0.0."""
    gold = {str(item) for item in relevant}
    if not gold:
        return 0.0
    return 1.0 if gold.intersection(str(item) for item in retrieved) else 0.0


def reciprocal_rank(relevant: Sequence[str], retrieved: Sequence[str]) -> float:
    """Reciprocal of the rank of the first relevant retrieved document (0 if absent)."""
    gold = {str(item) for item in relevant}
    if not gold:
        return 0.0
    for rank, doc_id in enumerate(retrieved, start=1):
        if str(doc_id) in gold:
            return 1.0 / rank
    return 0.0


def retrieval_scores(
    relevant: Sequence[str], retrieved: Sequence[str], *, ks: Sequence[int] = (1, 5, 10)
) -> dict[str, float]:
    """Compute the standard retrieval metric bundle for one case."""
    scores = {f"recall_at_{k}": recall_at_k(relevant, retrieved, k) for k in ks}
    scores["mrr"] = reciprocal_rank(relevant, retrieved)
    scores["hit_rate"] = hit_rate(relevant, retrieved)
    return scores
