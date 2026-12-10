"""M12 Agentic SRE: incident records, hypotheses, timeline and postmortem drafts.

``Alert`` and ``SreAction`` already live in :mod:`app.models.governance`; this module adds
the incident that ties an alert to collected context, ranked hypotheses, an execution
timeline and the generated postmortem.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import JSONType, TenantScoped, TimestampMixin

INCIDENT_STATUSES = (
    "open",
    "diagnosing",
    "mitigated",
    "resolved",
    "postmortem_draft",
    "archived",
)

INCIDENT_SEVERITIES = ("P0", "P1", "P2", "P3")

#: Default response targets per severity (spec M12 item 6).
SEVERITY_RESPONSE_MINUTES = {"P0": 5, "P1": 15, "P2": 60, "P3": 240}


class SreIncident(TenantScoped, TimestampMixin):
    """One incident per (alert, tenant) with its diagnostic context and timeline."""

    __tablename__ = "sre_incidents"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    alert_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("alerts.id", ondelete="SET NULL"), nullable=True
    )
    rule: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    severity: Mapped[str] = mapped_column(String(4), default="P2", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="open", nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    service: Mapped[str | None] = mapped_column(String(200), nullable=True)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, index=True)
    context_json: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    hypotheses_json: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    timeline_json: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    postmortem_md: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
