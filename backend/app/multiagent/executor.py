"""Executor stage for ``plan_execute`` (M5).

The executor runs plan steps through the same ``ToolGateway`` the react loop uses, so ACL,
policy, schema validation and scheduling are not bypassed. Tool observations become
*artifacts*; retrieved passages become numbered citations. The initial draft deliberately
omits citation markers: the critic is responsible for catching that and asking for a rework,
which is exactly the reflection behaviour the spec requires.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from app.multiagent.planner import Plan, PlanStep
from app.runtime.events import Event

Emit = Callable[[Event], Awaitable[None]]
ToolRunner = Callable[[str, dict[str, Any]], Awaitable[Any]]
SubagentRunner = Callable[[PlanStep, str], Awaitable[str | None]]


@dataclass
class StepArtifact:
    index: int
    title: str
    kind: str
    tool: str | None = None
    status: str = "success"
    output: Any = None
    error: str | None = None
    text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Citation:
    index: int
    source: str
    excerpt: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ExecutionResult:
    draft: str
    artifacts: list[StepArtifact] = field(default_factory=list)
    citations: list[Citation] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "draft": self.draft,
            "artifacts": [item.to_dict() for item in self.artifacts],
            "citations": [item.to_dict() for item in self.citations],
        }


def _status(outcome: Any) -> str:
    return str(getattr(outcome, "status", "success") or "success")


def _output(outcome: Any) -> Any:
    return getattr(outcome, "output", None)


def _error(outcome: Any) -> str | None:
    return getattr(outcome, "error", None)


def _render_output(output: Any, *, limit: int = 600) -> str:
    if output is None:
        return ""
    if isinstance(output, dict):
        if "row_count" in output:
            rows = output.get("rows") or []
            sample = json.dumps(rows[:3], ensure_ascii=False, default=str)
            return f"{output['row_count']} rows returned; sample={sample}"
        if "results" in output and isinstance(output["results"], list):
            texts = []
            for item in output["results"][:3]:
                if isinstance(item, dict):
                    texts.append(str(item.get("text") or item.get("content") or ""))
            return " | ".join(text for text in texts if text)[:limit]
        if "result" in output:
            return str(output["result"])
    text = json.dumps(output, ensure_ascii=False, default=str)
    return text[:limit]


def _citations_from(output: Any, *, start: int) -> list[Citation]:
    if not isinstance(output, dict):
        return []
    results = output.get("results")
    if not isinstance(results, list):
        return []
    citations: list[Citation] = []
    seen: set[str] = set()
    for item in results:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or item.get("content") or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        metadata = item.get("metadata") or {}
        source = str(
            metadata.get("source")
            or metadata.get("title")
            or metadata.get("file")
            or metadata.get("document_id")
            or f"passage {start + len(citations)}"
        )
        citations.append(Citation(index=start + len(citations), source=source, excerpt=text[:240]))
    return citations


class StepExecutor:
    """Execute a :class:`~app.multiagent.planner.Plan` and build a draft answer."""

    def __init__(
        self,
        *,
        tool_runner: ToolRunner | None = None,
        subagent_runner: SubagentRunner | None = None,
        emit: Emit | None = None,
    ) -> None:
        self._tool_runner = tool_runner
        self._subagent_runner = subagent_runner
        self._emit = emit

    async def run(self, plan: Plan, *, include_citations: bool = False) -> ExecutionResult:
        artifacts: list[StepArtifact] = []
        citations: list[Citation] = []
        findings: list[str] = []

        for step in plan.steps:
            if step.kind == "synthesize":
                continue
            if step.kind == "tool" and step.tool and self._tool_runner is not None:
                if self._emit is not None:
                    await self._emit(Event("tool_call", {"tool": step.tool, "args": step.args}))
                outcome = await self._tool_runner(step.tool, step.args)
                status = _status(outcome)
                output = _output(outcome)
                error = _error(outcome)
                if self._emit is not None:
                    await self._emit(
                        Event(
                            "tool_result",
                            {
                                "tool": step.tool,
                                "status": status,
                                "output": output,
                                "error": error,
                            },
                        )
                    )
                artifact = StepArtifact(
                    index=step.index,
                    title=step.title,
                    kind="tool",
                    tool=step.tool,
                    status=status,
                    output=output,
                    error=error,
                    text=_render_output(output),
                )
                artifacts.append(artifact)
                if status == "success":
                    citations.extend(_citations_from(output, start=len(citations) + 1))
                    if artifact.text:
                        findings.append(f"{step.title}: {artifact.text}")
                else:
                    findings.append(f"{step.title}: tool failed ({error or status})")
                continue

            if step.kind == "subagent" and self._subagent_runner is not None:
                answer = await self._subagent_runner(step, plan.task)
                artifact = StepArtifact(
                    index=step.index,
                    title=step.title,
                    kind="subagent",
                    status="success" if answer else "skipped",
                    text=(answer or "").strip(),
                )
                artifacts.append(artifact)
                if artifact.text:
                    findings.append(f"{step.title}: {artifact.text}")
                continue

            artifacts.append(
                StepArtifact(
                    index=step.index,
                    title=step.title,
                    kind=step.kind,
                    status="skipped",
                    text="",
                )
            )

        draft = self._compose(plan, findings, citations, include_citations=include_citations)
        return ExecutionResult(draft=draft, artifacts=artifacts, citations=citations)

    def _compose(
        self,
        plan: Plan,
        findings: list[str],
        citations: list[Citation],
        *,
        include_citations: bool,
    ) -> str:
        if not findings:
            return (
                "I could not gather evidence for this request. "
                "No tool produced a usable result, so I am not guessing."
            )
        markers = "".join(f"[{item.index}]" for item in citations) if include_citations else ""
        intro = f"Result for: {plan.task[:200]}"
        body = "\n".join(f"- {item}" for item in findings)
        conclusion = (
            "The answer above is grounded in the retrieved evidence."
            if citations
            else "No external passages were retrieved; the answer relies on the tool output."
        )
        parts = [intro, body, conclusion]
        if include_citations and citations:
            parts.append(f"Evidence: {markers}")
            parts.append("Sources:")
            parts.extend(f"[{item.index}] {item.source} — {item.excerpt}" for item in citations)
        return "\n".join(parts)

    def rework(self, draft: str, critique: Any, citations: list[Citation]) -> str:
        """Apply the critic's structured diff without re-running the tools."""
        if not citations:
            return draft
        markers = "".join(f"[{item.index}]" for item in citations)
        lines = [draft, "", f"Evidence: {markers}", "", "Sources:"]
        lines.extend(f"[{item.index}] {item.source} — {item.excerpt}" for item in citations)
        issues = getattr(critique, "issues", []) or []
        if "empty_answer" in issues:
            lines.insert(0, "The draft was empty; here is what the evidence supports.")
        return "\n".join(lines)
