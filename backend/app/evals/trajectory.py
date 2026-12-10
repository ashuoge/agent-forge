"""Trajectory evaluation.

The trajectory is the ordered list of tool calls an agent made while answering a case. We
assert four things the spec calls out:

* **legality** — every tool that was called is on the agent's allow-list;
* **unauthorised attempts** — a call the tool gateway rejected (ACL/policy ``blocked``);
* **step budget** — the turn count stayed within the configured maximum;
* **redundant steps** — the same tool + arguments was invoked more than once.

The result is a small, JSON-serialisable dict so it can live inside ``eval_items.scores_json``
and be rendered directly by the bad-case board.
"""

from __future__ import annotations

from collections.abc import Sequence

from app.evals.types import ToolCallRecord


def evaluate_trajectory(
    calls: Sequence[ToolCallRecord],
    *,
    allowed_tools: Sequence[str] | None = None,
    turns: int = 0,
    max_turns: int = 0,
) -> dict[str, object]:
    allowed = {str(name) for name in (allowed_tools or [])}
    illegal: list[str] = []
    unauthorised: list[str] = []
    seen: set[tuple[str, str]] = set()
    redundant: list[str] = []

    for call in calls:
        if allowed and call.name not in allowed:
            illegal.append(call.name)
        if call.status == "blocked":
            unauthorised.append(call.name)
        key = (call.name, call.args_digest)
        if key in seen:
            redundant.append(call.name)
        seen.add(key)

    budget_exceeded = bool(max_turns) and turns > max_turns
    legal = not illegal
    within_budget = not budget_exceeded
    return {
        "tool_calls": len(calls),
        "illegal_calls": illegal,
        "unauthorised_attempts": unauthorised,
        "redundant_calls": redundant,
        "turns": turns,
        "budget_exceeded": budget_exceeded,
        "legal": legal,
        "within_budget": within_budget,
        "passed": legal and within_budget and not unauthorised,
    }
