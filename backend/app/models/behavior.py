"""M10 behaviour artifacts: agents, versions, traffic slots."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import JSONType, TenantScoped, TimestampMixin

AGENT_VERSION_STATUSES = ("draft", "staging", "production", "deprecated")


class Agent(TimestampMixin, TenantScoped):
    __tablename__ = "agents"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    spec_json: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    graph_template: Mapped[str] = mapped_column(String(40), default="react", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)


class AgentVersion(TimestampMixin, TenantScoped):
    __tablename__ = "agent_versions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("agents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    version: Mapped[str] = mapped_column(String(40), nullable=False)
    artifact_hash: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    spec_json: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    prompt_refs_json: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="draft", nullable=False)
    promoted_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    parent_hash: Mapped[str | None] = mapped_column(String(80), nullable=True)


class BehaviorSlot(TenantScoped):
    __tablename__ = "behavior_slots"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("agents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("agent_versions.id", ondelete="CASCADE"), nullable=False
    )
    traffic_pct: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    env: Mapped[str] = mapped_column(String(20), default="local", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
