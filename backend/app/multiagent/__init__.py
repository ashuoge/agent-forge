"""M5 multi-agent collaboration: planner, executor, critic, A2A and skills."""

from __future__ import annotations

from app.multiagent.a2a import A2AService, message_out
from app.multiagent.critic import Critic, Critique
from app.multiagent.executor import Citation, ExecutionResult, StepArtifact, StepExecutor
from app.multiagent.graph import build_plan_execute_graph, initial_state
from app.multiagent.planner import Plan, Planner, PlanStep
from app.multiagent.skills import Skill, SkillRegistry

__all__ = [
    "A2AService",
    "Citation",
    "Critic",
    "Critique",
    "ExecutionResult",
    "Plan",
    "PlanStep",
    "Planner",
    "Skill",
    "SkillRegistry",
    "StepArtifact",
    "StepExecutor",
    "build_plan_execute_graph",
    "initial_state",
    "message_out",
]
