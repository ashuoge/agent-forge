"""Generation metrics: rule-based correctness, judge correctness, faithfulness, refusal.

Rule-based scoring is the deterministic floor (used when no judge is available and as a
cross-check in tests). The LLM-as-judge score is produced by :mod:`app.evals.judge` and is
plumbed in from :mod:`app.evals.runner`; this module only holds the pure scoring primitives.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from decimal import Decimal

_WHITESPACE = re.compile(r"\s+")
_PUNCT = re.compile(r"[^\w\s]")


def normalize(text: str | None) -> str:
    """Lower-case, strip punctuation and collapse whitespace for tolerant comparison."""
    if not text:
        return ""
    lowered = _PUNCT.sub(" ", text.lower())
    return _WHITESPACE.sub(" ", lowered).strip()


def rule_correctness(expected: str | None, actual: str | None) -> float:
    """1.0 when the normalized actual contains the normalized expected answer."""
    gold = normalize(expected)
    if not gold:
        return 0.0
    candidate = normalize(actual)
    if not candidate:
        return 0.0
    if gold in candidate or candidate in gold:
        return 1.0
    gold_tokens = set(gold.split())
    candidate_tokens = set(candidate.split())
    if not gold_tokens:
        return 0.0
    overlap = len(gold_tokens & candidate_tokens) / len(gold_tokens)
    return 1.0 if overlap >= 0.8 else 0.0


def citation_coverage(cited: Sequence[str], relevant: Sequence[str]) -> float:
    """Fraction of the cited documents that are gold documents (citation precision)."""
    cited_set = {str(item) for item in cited}
    if not cited_set:
        return 0.0
    gold = {str(item) for item in relevant}
    if not gold:
        return 0.0
    return len(cited_set & gold) / len(cited_set)


def refusal_correctness(*, expected_refusal: bool, refused: bool) -> float:
    """1.0 when the system's refuse/answer decision matches the case expectation."""
    return 1.0 if expected_refusal == refused else 0.0


def expected_refusal_for(expected: str | None, *, refusal_marker: str = "no answer") -> bool:
    """A case expects a refusal when its gold answer is empty or the refusal marker."""
    gold = normalize(expected)
    return not gold or normalize(refusal_marker) in gold


def as_float(value: Decimal | float | int) -> float:
    return float(value)
