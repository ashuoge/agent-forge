"""``AgentSpec`` — the behaviour-artifact runtime contract (M2).

An ``AgentSpec`` is the part of a behaviour artifact that tells the runtime *how* to run
an agent: which graph template, which model alias, which tools it may call, its guardrail
policy and its turn/timeout/cost budget. It is stored as ``spec_json`` on ``agents`` and
``agent_versions`` and is therefore data, not code — it can be versioned, canaried and
rolled back independently of the service image.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator

# Graph templates implemented by the runtime.
GRAPH_TEMPLATES = ("react", "plan_execute")


class AgentSpec(BaseModel):
    """Validated runtime configuration for one agent version."""

    graph_template: str = "react"
    model_alias: str = "balanced"
    system_prompt: str = ""
    tools: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    guardrails: dict[str, Any] = Field(default_factory=dict)
    memory: bool = True
    max_tokens_budget: int | None = None  # context-window budget; None -> settings default
    max_turns: int = Field(default=8, ge=1, le=50)
    timeout_s: float = Field(default=60.0, gt=0)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    cost_budget_usd: float | None = Field(default=None, gt=0)

    @field_validator("graph_template")
    @classmethod
    def _known_template(cls, value: str) -> str:
        if value not in GRAPH_TEMPLATES:
            raise ValueError(f"graph_template must be one of {sorted(GRAPH_TEMPLATES)}")
        return value

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> AgentSpec:
        """Build a spec from stored JSON, tolerating unknown keys."""
        return cls.model_validate(data or {})

    @classmethod
    def from_agent(cls, agent: Any) -> AgentSpec:
        """Build a spec from an ``Agent`` row (``graph_template`` overrides ``spec_json``)."""
        raw = dict(getattr(agent, "spec_json", None) or {})
        raw.setdefault("graph_template", getattr(agent, "graph_template", "react"))
        return cls.from_dict(raw)

    @classmethod
    def from_version(cls, version: Any, fallback: AgentSpec | None = None) -> AgentSpec:
        """Build a spec from an ``AgentVersion`` row, falling back when it is empty."""
        raw = dict(getattr(version, "spec_json", None) or {})
        if not raw and fallback is not None:
            return fallback
        return cls.from_dict(raw)
