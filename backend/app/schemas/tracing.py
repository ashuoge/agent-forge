"""Schemas for the Trace Viewer and observability APIs (M7)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class SpanOut(BaseModel):
    id: uuid.UUID
    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    name: str
    kind: str
    status: str
    attributes: dict[str, Any] = Field(default_factory=dict)
    duration_ms: int | None = None
    started_at: datetime

    model_config = {"from_attributes": True}


class TraceSummaryOut(BaseModel):
    trace_id: str
    started_at: datetime
    span_count: int
    root_name: str | None = None
    has_error: bool = False


class TraceTreeNode(BaseModel):
    span: SpanOut
    children: list[TraceTreeNode] = Field(default_factory=list)


TraceTreeNode.model_rebuild()


class TraceOut(BaseModel):
    trace_id: str
    spans: list[SpanOut]
    tree: list[TraceTreeNode]
