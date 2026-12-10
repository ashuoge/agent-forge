"""LangGraph template for planner → executor → critic with bounded rework (M5).

Planner decomposes the request, the executor gathers evidence through tools, and the critic
either accepts the draft or returns a structured diff that triggers at most ``max_rework``
rounds. Every hand-off is sent through :class:`~app.multiagent.a2a.A2AService`, so the run
is replayable from ``a2a_messages`` and from the trace span timeline.
"""

from __future__ import annotations

from typing import Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from app.multiagent.critic import Critique
from app.multiagent.executor import Citation, ExecutionResult, StepArtifact
from app.multiagent.planner import Plan
from app.multiagent.skills import Skill
from app.runtime.events import Event
from app.runtime.spec import AgentSpec

MAX_REWORK_DEFAULT = 2


class PlanExecuteState(TypedDict, total=False):
    messages: list[dict[str, Any]]
    task: str
    plan: Plan | None
    results: list[StepArtifact]
    citations: list[Citation]
    draft: str
    critique: Critique | None
    rounds: int
    final: str | None
    status: str
    turns: int
    error: str | None


def _cfg(config: RunnableConfig | None) -> dict[str, Any]:
    if not config:
        return {}
    return config.get("configurable", {}) or {}


def _task_from(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            return str(message.get("content") or "")
    return ""


async def plan_node(state: PlanExecuteState, config: RunnableConfig) -> dict[str, Any]:
    cfg = _cfg(config)
    planner = cfg["planner"]
    spec: AgentSpec = cfg["spec"]
    skills: list[Skill] = cfg.get("skills") or []
    emit = cfg["emit"]
    a2a = cfg.get("a2a")

    task = _task_from(state.get("messages") or [])
    plan: Plan = planner.plan(task, spec=spec, skills=skills)
    await emit(
        Event(
            "thought",
            {
                "text": "Plan: "
                + " → ".join(f"{index + 1}. {step.title}" for index, step in enumerate(plan.steps))
            },
        )
    )
    if a2a is not None:
        for step in plan.steps:
            await a2a.send(
                from_agent="planner",
                to_agent="executor",
                intent="delegate_step",
                payload={"step": step.to_dict(), "skills": plan.skills},
            )
    return {"task": task, "plan": plan, "rounds": 0, "status": "running"}


async def execute_node(state: PlanExecuteState, config: RunnableConfig) -> dict[str, Any]:
    cfg = _cfg(config)
    executor = cfg["step_executor"]
    emit = cfg["emit"]
    a2a = cfg.get("a2a")
    plan: Plan = state["plan"]  # type: ignore[assignment]
    rounds = int(state.get("rounds") or 0)

    if rounds > 0 and state.get("critique") is not None:
        draft = executor.rework(
            state.get("draft") or "",
            state["critique"],
            list(state.get("citations") or []),
        )
        await emit(Event("thought", {"text": f"Executor: reworking draft (round {rounds})."}))
        results = list(state.get("results") or [])
        citations = list(state.get("citations") or [])
    else:
        result: ExecutionResult = await executor.run(plan, include_citations=False)
        draft = result.draft
        results = result.artifacts
        citations = result.citations
        await emit(
            Event(
                "thought",
                {
                    "text": f"Executor: ran {len(results)} step(s), "
                    f"{len(citations)} citation(s) collected."
                },
            )
        )
    if a2a is not None:
        await a2a.send(
            from_agent="executor",
            to_agent="critic",
            intent="review_draft",
            payload={"draft": draft, "citations": len(citations), "round": rounds},
            artifacts=[item.to_dict() for item in results],
        )
    return {"draft": draft, "results": results, "citations": citations}


async def critique_node(state: PlanExecuteState, config: RunnableConfig) -> dict[str, Any]:
    cfg = _cfg(config)
    critic = cfg["critic"]
    emit = cfg["emit"]
    a2a = cfg.get("a2a")
    max_rework = int(cfg.get("max_rework", MAX_REWORK_DEFAULT))
    rounds = int(state.get("rounds") or 0)
    plan: Plan = state["plan"]  # type: ignore[assignment]
    draft = state.get("draft") or ""
    citations = list(state.get("citations") or [])

    critique: Critique = critic.review(
        task=state.get("task") or "",
        draft=draft,
        artifacts=list(state.get("results") or []),
        citations=citations,
        round_index=rounds,
    )
    await emit(
        Event(
            "thought",
            {"text": "Critic: passed" if critique.passed else f"Critic issues: {critique.issues}"},
        )
    )

    if critique.passed or rounds >= max_rework:
        final = draft
        status = "completed"
        if not critique.passed:
            status = "needs_review"
            final = draft + f"\n\nReview required: {', '.join(critique.issues)}"
        await emit(Event("token", {"text": final}))
        if a2a is not None:
            await a2a.send(
                from_agent="critic",
                to_agent="planner",
                intent="final",
                payload={"status": status, "issues": critique.issues},
                artifacts=[{"draft": final}],
            )
        return {
            "critique": critique,
            "final": final,
            "status": status,
            "turns": len(plan.steps),
        }

    if a2a is not None:
        await a2a.send(
            from_agent="critic",
            to_agent="executor",
            intent="rework",
            payload=critique.to_dict(),
        )
    return {"critique": critique, "rounds": rounds + 1}


def route_after_critique(state: PlanExecuteState) -> str:
    if state.get("final") is not None:
        return "end"
    return "execute"


def initial_state(messages: list[dict[str, Any]]) -> PlanExecuteState:
    return {
        "messages": messages,
        "task": "",
        "plan": None,
        "results": [],
        "citations": [],
        "draft": "",
        "critique": None,
        "rounds": 0,
        "final": None,
        "status": "running",
        "turns": 0,
        "error": None,
    }


def build_plan_execute_graph():  # type: ignore[no-untyped-def]
    """Compile the plan → execute → critique graph."""
    graph = StateGraph(PlanExecuteState)
    graph.add_node("plan", plan_node)
    graph.add_node("execute", execute_node)
    graph.add_node("critique", critique_node)
    graph.add_edge(START, "plan")
    graph.add_edge("plan", "execute")
    graph.add_edge("execute", "critique")
    graph.add_conditional_edges(
        "critique", route_after_critique, {"execute": "execute", "end": END}
    )
    return graph.compile()
