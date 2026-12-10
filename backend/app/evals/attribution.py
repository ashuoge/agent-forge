"""Bad-case attribution.

Every failed case is labelled with a single root-cause category so the board can be grouped
and the report can summarise where releases actually lose quality (spec M6.7):

``retrieval_miss`` · ``answer_wrong`` · ``tool_failure`` · ``turn_budget`` ·
``unauthorized_attempt`` · ``refusal_error``.

The classifier is intentionally ordered from "most specific structural cause" to "the model
just got it wrong", because a structural cause (a blocked tool, a missed retrieval) is the
actionable one to surface first.
"""

from __future__ import annotations

from app.evals.types import CaseScore

FAILURE_TYPES = (
    "retrieval_miss",
    "answer_wrong",
    "tool_failure",
    "turn_budget",
    "unauthorized_attempt",
    "refusal_error",
)

SUCCESS_THRESHOLD = 0.5


def is_success(case: CaseScore) -> bool:
    return float(case.generation.get("correctness", 0.0)) >= SUCCESS_THRESHOLD


def classify(case: CaseScore) -> str | None:
    """Return a failure category for a failed case, or ``None`` when it succeeded."""
    if is_success(case):
        return None
    trajectory = case.trajectory or {}
    if trajectory.get("budget_exceeded"):
        return "turn_budget"
    if trajectory.get("unauthorised_attempts"):
        return "unauthorized_attempt"
    if case.generation.get("refusal_accuracy") == 0.0:
        return "refusal_error"
    statuses = {str(call.get("status")) for call in (trajectory.get("calls") or [])}
    if {"failed", "timeout"} & statuses:
        return "tool_failure"
    if float(case.retrieval.get("hit_rate", 1.0)) == 0.0:
        return "retrieval_miss"
    return "answer_wrong"
