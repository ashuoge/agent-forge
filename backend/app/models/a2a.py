"""M5 A2A (agent-to-agent) message log.

Every structured hand-off between planner, executor and critic is persisted so it can be
replayed in the Trace Viewer: ``from_agent``/``to_agent``/``intent``/``payload``/``artifacts``
plus the ``trace_id`` that ties it to the run's span tree.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import JSONType, TenantScoped


class A2aMessage(TenantScoped):
    __tablename__ = "a2a_messages"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, index=True)
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    from_agent: Mapped[str] = mapped_column(String(120), nullable=False)
    to_agent: Mapped[str] = mapped_column(String(120), nullable=False)
    intent: Mapped[str] = mapped_column(String(80), nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    artifacts_json: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
