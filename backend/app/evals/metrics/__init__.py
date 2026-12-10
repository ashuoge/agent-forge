"""Evaluation metrics (M6).

The package exposes the pure scoring primitives used by the runner and the gate. Keeping
them dependency-free makes both the offline regression CLI and the unit tests deterministic.
"""

from __future__ import annotations

from app.evals.metrics.e2e import mean, mean_decimal, percentile
from app.evals.metrics.generation import (
    citation_coverage,
    expected_refusal_for,
    normalize,
    refusal_correctness,
    rule_correctness,
)
from app.evals.metrics.retrieval import hit_rate, recall_at_k, reciprocal_rank, retrieval_scores

__all__ = [
    "mean",
    "mean_decimal",
    "percentile",
    "citation_coverage",
    "expected_refusal_for",
    "normalize",
    "refusal_correctness",
    "rule_correctness",
    "hit_rate",
    "recall_at_k",
    "reciprocal_rank",
    "retrieval_scores",
]
