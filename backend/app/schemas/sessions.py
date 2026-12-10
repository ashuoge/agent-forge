"""M2 runtime DTOs: chat sessions and their transcript."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class SessionCreate(BaseModel):
    """Create a session bound to an agent (and optionally a pinned version)."""

    agent_id: uuid.UUID | None = None
    version_id: uuid.UUID | None = None


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    agent_id: uuid.UUID | None = None
    version_id: uuid.UUID | None = None
    status: str
    temporal_run_id: str | None = None
    created_at: datetime
    last_active_at: datetime
    expires_at: datetime | None = None


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: str
    content: str
    tokens: int = 0
    cost: Decimal = Decimal("0")
    trace_id: str | None = None
    artifact_hash: str | None = None
    created_at: datetime


class SessionDetail(SessionOut):
    messages: list[MessageOut] = Field(default_factory=list)


class MessageIn(BaseModel):
    """One user turn; the reply is streamed back as SSE."""

    content: str = Field(min_length=1)
