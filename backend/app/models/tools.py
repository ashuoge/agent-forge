"""M3 tool catalogue, ACL and invocation log."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import JSONType, TenantScoped, TimestampMixin


class ToolRegistry(TimestampMixin, TenantScoped):
    __tablename__ = "tool_registry"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    contract_json: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    endpoint_type: Mapped[str] = mapped_column(String(40), default="builtin", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)
    risk_level: Mapped[str] = mapped_column(String(20), default="low", nullable=False)


class ToolAcl(TenantScoped):
    __tablename__ = "tool_acl"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("agents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    tool_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tool_registry.id", ondelete="CASCADE"), index=True, nullable=False
    )
    allowed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class ToolInvocation(TenantScoped):
    __tablename__ = "tool_invocations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    tool_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    args_digest: Mapped[str | None] = mapped_column(String(80), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    policy_decision: Mapped[str | None] = mapped_column(String(20), nullable=True)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
