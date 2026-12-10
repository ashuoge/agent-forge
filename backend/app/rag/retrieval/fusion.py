"""Rank fusion for the hybrid retriever.

Two interchangeable strategies combine the vector ranking and the full-text ranking:

* :func:`reciprocal_rank_fusion` (RRF) — rank-based, scale-free; the default.
* :func:`weighted_fusion` — min/max-normalised score blend, for when scores are comparable.

Both return an ordered ``[(id, score), ...]`` list (highest score first).
"""

from __future__ import annotations

from collections.abc import Iterable

FUSION_STRATEGIES = ("rrf", "weighted")


def _dedupe(ids: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in ids:
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def reciprocal_rank_fusion(
    rankings: list[list[str]], *, k: int = 60, weights: list[float] | None = None
) -> list[tuple[str, float]]:
    """Fuse ranked id lists with RRF: ``score = Σ weight / (k + rank)`` (rank is 1-based)."""
    scores: dict[str, float] = {}
    for index, ranking in enumerate(rankings):
        weight = weights[index] if weights is not None else 1.0
        for rank, item in enumerate(_dedupe(ranking), start=1):
            scores[item] = scores.get(item, 0.0) + weight / (k + rank)
    return sorted(scores.items(), key=lambda pair: pair[1], reverse=True)


def _normalize(scores: dict[str, float]) -> dict[str, float]:
    if not scores:
        return {}
    values = list(scores.values())
    low, high = min(values), max(values)
    if high - low <= 1e-12:
        return {key: 1.0 for key in scores}
    return {key: (value - low) / (high - low) for key, value in scores.items()}


def weighted_fusion(
    vector_scores: dict[str, float],
    fulltext_scores: dict[str, float],
    *,
    vector_weight: float = 0.6,
    fulltext_weight: float = 0.4,
) -> list[tuple[str, float]]:
    """Blend two score maps after min/max normalisation within each channel."""
    normalized_vector = _normalize(vector_scores)
    normalized_fulltext = _normalize(fulltext_scores)
    keys = set(normalized_vector) | set(normalized_fulltext)
    fused = {
        key: vector_weight * normalized_vector.get(key, 0.0)
        + fulltext_weight * normalized_fulltext.get(key, 0.0)
        for key in keys
    }
    return sorted(fused.items(), key=lambda pair: pair[1], reverse=True)
