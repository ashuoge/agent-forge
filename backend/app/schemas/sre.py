"""DTOs for the Agentic SRE API and the Alertmanager webhook (M12)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class IncidentSummaryOut(BaseModel):
    id: uuid.UUID
    alert_id: uuid.UUID | None = None
    rule: str
    severity: str
    status: str
    title: str
    service: str | None = None
    agent_id: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None = None

    model_config = {"from_attributes": True}


class IncidentDetailOut(IncidentSummaryOut):
    summary: str = ""
    context: dict[str, Any] = Field(default_factory=dict)
    hypotheses: list[dict[str, Any]] = Field(default_factory=list)
    timeline: list[dict[str, Any]] = Field(default_factory=list)
    postmortem_md: str | None = None


class ActionRequest(BaseModel):
    action: str = Field(min_length=1, max_length=120)
    target: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    dry_run: bool = False


class ActionOut(BaseModel):
    action_id: str | None = None
    action: str
    target: str | None = None
    level: str
    executed: bool
    dry_run: bool
    reversible: bool
    result: str
    decision: dict[str, Any] = Field(default_factory=dict)
    detail: dict[str, Any] = Field(default_factory=dict)


class SreActionOut(BaseModel):
    id: uuid.UUID
    alert_id: uuid.UUID | None = None
    level: str
    action: str
    target: str | None = None
    result: str | None = None
    dry_run: bool
    reversible: bool
    audit_id: uuid.UUID | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class RecoveryOut(BaseModel):
    incident_id: str
    status: str
    recovered: bool
    before: dict[str, Any] = Field(default_factory=dict)
    after: dict[str, Any] = Field(default_factory=dict)
    thresholds: dict[str, Any] = Field(default_factory=dict)
    auto: bool = False


class PostmortemOut(BaseModel):
    incident_id: str
    status: str
    markdown: str


class DiagnoseOut(BaseModel):
    incident_id: str
    hypotheses: list[dict[str, Any]] = Field(default_factory=list)
    golden_signals: dict[str, Any] = Field(default_factory=dict)
    auto: bool = False


class AlertmanagerResult(BaseModel):
    processed: int
    results: list[dict[str, Any]] = Field(default_factory=list)
