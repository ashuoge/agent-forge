"""Value objects shared across the M6 evaluation platform.

An evaluation is defined by three moving parts, kept deliberately separate:

* an :class:`EvalCase` (a golden-set row: the question and what a good answer looks like);
* an *evaluation target* that turns a case into a :class:`CaseOutcome` (what the system under
  test actually did — retrieved documents, the answer, the tool trajectory, cost, latency);
* a set of metrics/gates computed over the outcomes (see :mod:`app.evals.metrics` and
  :mod:`app.evals.gate`).

The target abstraction is what makes the platform both runnable in CI (a deterministic local
target) and meaningful in production (a target wired to the RAG service): the metrics never
care which one produced the outcome.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any


@dataclass
class ToolCallRecord:
    """One tool call observed on the agent trajectory."""

    name: str
    args_digest: str = ""
    status: str = "success"  # success | failed | timeout | blocked
    policy_decision: str | None = None
    error: str | None = None


@dataclass
class EvalCase:
    """A golden-set item."""

    question: str
    expected: str | None = None
    relevant_doc_ids: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    source: str = "hand"  # hand | synthetic | production
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "expected": self.expected,
            "relevant_doc_ids": list(self.relevant_doc_ids),
            "tags": list(self.tags),
            "source": self.source,
            "metadata": dict(self.metadata),
        }


@dataclass
class CaseOutcome:
    """What the system under test did for one case."""

    question: str
    answer: str | None = None
    refused: bool = False
    retrieved_doc_ids: list[str] = field(default_factory=list)
    cited_doc_ids: list[str] = field(default_factory=list)
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    turns: int = 0
    cost: Decimal = Decimal("0")
    latency_ms: int = 0
    trace_id: str = ""
    error: str | None = None


@dataclass
class CaseScore:
    """Per-case metrics plus the attribution label used by the bad-case board."""

    question: str
    expected: str | None
    actual: str | None
    retrieval: dict[str, float] = field(default_factory=dict)
    generation: dict[str, float] = field(default_factory=dict)
    e2e: dict[str, float] = field(default_factory=dict)
    trajectory: dict[str, Any] = field(default_factory=dict)
    failure_type: str | None = None
    trace_id: str = ""
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "expected": self.expected,
            "actual": self.actual,
            "retrieval": dict(self.retrieval),
            "generation": dict(self.generation),
            "e2e": dict(self.e2e),
            "trajectory": dict(self.trajectory),
            "failure_type": self.failure_type,
            "trace_id": self.trace_id,
            "tags": list(self.tags),
        }
