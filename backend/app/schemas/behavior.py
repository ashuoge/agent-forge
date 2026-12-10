"""M10 behaviour-artifact DTOs: agents, versions, publish, rollback, slots and diff."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class AgentCreateRequest(BaseModel):
    """Create (or update) an agent by compiling an ``agent.yaml`` document."""

    manifest_yaml: str = Field(min_length=1, description="The full agent.yaml document")
    publish: bool = Field(
        default=False,
        description="When true the compiled version is registered as `production`.",
    )


class AgentOut(BaseModel):
    id: uuid.UUID
    name: str
    graph_template: str
    status: str
    spec: dict[str, Any]
    created_at: datetime


class AgentVersionOut(BaseModel):
    id: uuid.UUID
    agent_id: uuid.UUID
    version: str
    artifact_hash: str
    status: str
    parent_hash: str | None = None
    prompt_refs: dict[str, str] = Field(default_factory=dict)
    spec: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class AgentCompileResponse(BaseModel):
    """Result of ``POST /agents``."""

    agent: AgentOut
    version: AgentVersionOut
    artifact_hash: str
    created_agent: bool
    created_version: bool


class PublishRequest(BaseModel):
    version_id: uuid.UUID
    status: Literal["staging", "production"] = "production"


class RollbackRequest(BaseModel):
    version_id: uuid.UUID
    env: str = "local"


class SlotEntry(BaseModel):
    version_id: uuid.UUID
    traffic_pct: int = Field(ge=0, le=100)


class SlotsUpdateRequest(BaseModel):
    slots: list[SlotEntry] = Field(default_factory=list)
    env: str = "local"


class SlotOut(BaseModel):
    id: uuid.UUID
    agent_id: uuid.UUID
    version_id: uuid.UUID
    traffic_pct: int
    env: str


class DiffResponse(BaseModel):
    from_hash: str
    to_hash: str
    from_version: str
    to_version: str
    changed: bool
    changes: list[dict[str, Any]] = Field(default_factory=list)
    prompts: list[dict[str, Any]] = Field(default_factory=list)
    tools: dict[str, list[str]] = Field(default_factory=dict)
    sections: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)


class ReleaseRequest(BaseModel):
    """Gate-check a behaviour version; promote to a slot only when the gates pass."""

    promote: bool = Field(
        default=False,
        description="When true and gates pass, hot-load the version into the slot.",
    )
    env: str = Field(default="staging", description="Target slot environment (staging/prod).")


class AgentScaffoldRequest(BaseModel):
    """Natural-language description that is turned into a validated ``agent.yaml`` draft."""

    description: str = Field(min_length=1, max_length=2000)
    alias: str | None = Field(default=None, max_length=120)
    graph: Literal["react", "rag_chat", "plan_execute"] | None = None


class AgentScaffoldResponse(BaseModel):
    manifest_yaml: str
    name: str
    system_prompt: str
    artifact_hash: str
    attempts: int
    notes: list[str] = Field(default_factory=list)


class ImpactReportOut(BaseModel):
    changed: list[str] = Field(default_factory=list)
    suites: list[str] = Field(default_factory=list)
    summary: str = ""


class ReleaseOut(BaseModel):
    version_id: uuid.UUID
    agent_id: uuid.UUID
    passed: bool
    promoted: bool
    gate_failures: list[str] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    impact: ImpactReportOut = Field(default_factory=ImpactReportOut)
    note: str = ""
