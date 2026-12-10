"""Planner for the ``plan_execute`` graph (M5).

The planner turns one composite request into an ordered plan. It is deterministic by
design: intent keywords and the agent's tool allow-list decide whether a step is a tool
call or an LLM sub-task. That keeps planning testable and lets the zero-cost local stack
produce the same three-step plan the DoD requires ("query data → check policy → summarize")
without depending on a model's JSON discipline.

Skills contribute their tool preferences and prompt fragments to the plan.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from app.multiagent.skills import Skill
from app.runtime.spec import AgentSpec

DATA_HINTS = ("sql", "数据", "统计", "查询", "报表", "指标", "query", "dataset", "analysis")
POLICY_HINTS = (
    "制度",
    "政策",
    "规定",
    "流程",
    "报销",
    "合规",
    "policy",
    "policies",
    "kb",
    "知识库",
    "文档",
    "document",
)
SUMMARY_HINTS = ("汇总", "总结", "summarize", "summary", "report", "对比", "整理", "结论")

_SEGMENT_RE = re.compile(r"(?:然后|再|并且|而且|最后|，|,|;|；|\bthen\b)", re.IGNORECASE)
_SQL_RE = re.compile(r"(?is)\b(select\b.+?)(?=\b(?:then|再|然后|最后|并且|，|,|;|；)\b|$)")


@dataclass
class PlanStep:
    index: int
    title: str
    kind: str  # tool | synthesize | subagent
    tool: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    instruction: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Plan:
    task: str
    steps: list[PlanStep]
    skills: list[str] = field(default_factory=list)
    rationale: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "steps": [step.to_dict() for step in self.steps],
            "skills": list(self.skills),
            "rationale": self.rationale,
        }


def _contains(text: str, hints: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(hint.lower() in lowered for hint in hints)


class Planner:
    """Deterministic decomposition with a minimum of three steps for composite tasks."""

    def plan(self, task: str, *, spec: AgentSpec, skills: list[Skill] | None = None) -> Plan:
        skills = skills or []
        allowed = set(spec.tools or ())
        skill_tools = {tool for skill in skills for tool in skill.tools}
        usable = allowed | (skill_tools & allowed)

        wants_data = _contains(task, DATA_HINTS)
        wants_policy = _contains(task, POLICY_HINTS)
        wants_summary = _contains(task, SUMMARY_HINTS) or (wants_data and wants_policy)
        composite = sum([wants_data, wants_policy, wants_summary]) >= 2

        steps: list[PlanStep] = []
        sql = _extract_sql(task)

        if wants_data and sql:
            if "sql_query" in usable:
                steps.append(
                    PlanStep(
                        index=0,
                        title="Query the requested data",
                        kind="tool",
                        tool="sql_query",
                        args={"sql": sql, "limit": 100},
                        instruction="Run the read-only SELECT and summarise its row count.",
                    )
                )
            else:
                steps.append(
                    PlanStep(
                        index=0,
                        title="Query the requested data",
                        kind="subagent",
                        instruction="A data sub-agent must query the requested dataset.",
                    )
                )
        elif wants_data:
            if "sql_query" in usable:
                steps.append(
                    PlanStep(
                        index=0,
                        title="Identify the data needed",
                        kind="subagent",
                        instruction=(
                            "Write the read-only SELECT for the request, then summarise it. "
                            "No SQL was supplied by the user."
                        ),
                    )
                )
            else:
                steps.append(
                    PlanStep(
                        index=0,
                        title="Identify the data needed",
                        kind="subagent",
                        instruction="A data sub-agent must locate the requested figures.",
                    )
                )

        if wants_policy:
            query = _segment_for(task, POLICY_HINTS) or task
            if "kb_search" in usable:
                steps.append(
                    PlanStep(
                        index=len(steps),
                        title="Search policy / knowledge base",
                        kind="tool",
                        tool="kb_search",
                        args={"query": query[:2000], "top_k": 3},
                        instruction="Retrieve the passages that govern this request.",
                    )
                )
            else:
                steps.append(
                    PlanStep(
                        index=len(steps),
                        title="Check the governing policy",
                        kind="subagent",
                        instruction="A policy sub-agent must verify the applicable rules.",
                    )
                )

        if wants_summary or not steps:
            fragments = [skill.prompt_fragment for skill in skills if skill.prompt_fragment]
            steps.append(
                PlanStep(
                    index=len(steps),
                    title="Summarise and cite",
                    kind="synthesize",
                    instruction=(
                        "Combine the step results into one answer. Cite retrieved passages "
                        "as [n] and list the sources."
                        + (f"\nSkill guidance: {' '.join(fragments)}" if fragments else "")
                    ),
                )
            )

        if composite and len(steps) < 3:
            steps.append(
                PlanStep(
                    index=len(steps),
                    title="Cross-check the combined result",
                    kind="synthesize",
                    instruction="Verify the numbers and policy statements agree before answering.",
                )
            )

        rationale = (
            f"data={wants_data} policy={wants_policy} summary={wants_summary}; "
            f"tools allowed={sorted(allowed)}; skills={[s.name for s in skills]}"
        )
        return Plan(
            task=task,
            steps=steps,
            skills=[skill.name for skill in skills],
            rationale=rationale,
        )


def _extract_sql(task: str) -> str | None:
    match = _SQL_RE.search(task)
    if match is None:
        return None
    sql = match.group(1).strip()
    return sql or None


def _segment_for(task: str, hints: tuple[str, ...]) -> str | None:
    for segment in _SEGMENT_RE.split(task):
        cleaned = segment.strip()
        if cleaned and _contains(cleaned, hints):
            return cleaned
    return None
