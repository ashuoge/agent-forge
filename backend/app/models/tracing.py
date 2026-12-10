"""Trace span persistence for the built-in Trace Viewer (M7 / spec §12).

Spans are also emitted via OpenTelemetry when ``observability.otel_enabled`` is on, but the
platform keeps its own copy so the frontend Trace Viewer works without a running collector.
Every span carries the ambient tenant so the viewer honours tenant isolation.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import JSONType, TenantScoped, TimestampMixin

#: Allowed span kinds — kept narrow so the viewer can render icons by kind.
SPAN_KINDS = ("agent", "gen_ai", "tool", "rag", "system")
SPAN_STATUSES = ("ok", "error")


class TraceSpan(TenantScoped, TimestampMixin):
    __tablename__ = "trace_spans"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    span_id: Mapped[str] = mapped_column(String(64), nullable=False)
    parent_span_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="ok", nullable=False)
    attributes: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_trace_spans_trace_span", "trace_id", "span_id"),)
