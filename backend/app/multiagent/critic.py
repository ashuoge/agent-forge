"""Critic stage for ``plan_execute`` (M5).

The critic returns a *structured diff*, not free-form prose, so the executor can act on it:
which requirement is missing, and what to add. The main check is citation coverage — if the
run retrieved passages but the draft does not cite them, the executor must rework (at most
``max_rework`` rounds).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from app.multiagent.executor import Citation, StepArtifact

_CITATION_RE = re.compile(r"\[(\d+)\]")


@dataclass
class Critique:
    passed: bool
    issues: list[str] = field(default_factory=list)
    diff: dict[str, Any] = field(default_factory=dict)
    instructions: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Critic:
    """Validate the draft against the evidence gathered by the executor."""

    def review(
        self,
        *,
        task: str,
        draft: str,
        artifacts: list[StepArtifact],
        citations: list[Citation],
        round_index: int = 0,
    ) -> Critique:
        issues: list[str] = []
        additions: list[dict[str, Any]] = []

        if not draft.strip():
            issues.append("empty_answer")

        cited = {int(match) for match in _CITATION_RE.findall(draft)}
        if citations and not cited:
            issues.append("missing_citations")
            additions.extend(
                {"index": item.index, "source": item.source, "excerpt": item.excerpt}
                for item in citations
            )
        if citations and "Sources:" not in draft:
            issues.append("missing_sources")

        tool_artifacts = [item for item in artifacts if item.kind == "tool"]
        if tool_artifacts and all(item.status != "success" for item in tool_artifacts):
            issues.append("all_tools_failed")

        passed = not issues
        diff = {
            "missing": issues,
            "add": additions,
            "task": task[:200],
            "round": round_index,
        }
        instructions = (
            "Add [n] citation markers for every retrieved passage and list the sources."
            if "missing_citations" in issues or "missing_sources" in issues
            else "Address the listed issues before answering."
            if issues
            else "Draft passes the critique."
        )
        return Critique(
            passed=passed,
            issues=issues,
            diff=diff,
            instructions=instructions,
        )
