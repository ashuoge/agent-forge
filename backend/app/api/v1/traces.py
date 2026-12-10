"""Trace Viewer API: list recent traces and render one trace as a span tree (M7)."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.governance.auth import Principal, require_permission
from app.models.tracing import TraceSpan
from app.schemas.tracing import (
    SpanOut,
    TraceOut,
    TraceSummaryOut,
    TraceTreeNode,
)

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _build_tree(spans: list[TraceSpan]) -> list[TraceTreeNode]:
    nodes: dict[str, TraceTreeNode] = {}
    for sp in spans:
        nodes[sp.span_id] = TraceTreeNode(span=SpanOut.model_validate(sp))
    roots: list[TraceTreeNode] = []
    for sp in spans:
        node = nodes[sp.span_id]
        parent = nodes.get(sp.parent_span_id) if sp.parent_span_id else None
        if parent is not None:
            parent.children.append(node)
        else:
            roots.append(node)
    return roots


@router.get("", response_model=list[TraceSummaryOut], summary="List recent traces")
async def list_traces(
    principal: Annotated[Principal, Depends(require_permission("trace:read"))],
    session: SessionDep,
    hours: int = 24,
    limit: int = 50,
) -> list[TraceSummaryOut]:
    cutoff = datetime.now(UTC) - timedelta(hours=max(1, hours))
    stmt = (
        select(TraceSpan)
        .where(TraceSpan.started_at >= cutoff)
        .order_by(TraceSpan.started_at.desc())
        .limit(2000)
    )
    rows = list((await session.execute(stmt)).scalars().all())
    grouped: dict[str, list[TraceSpan]] = defaultdict(list)
    for row in rows:
        grouped[row.trace_id].append(row)
    summaries: list[TraceSummaryOut] = []
    for trace_id, spans in grouped.items():
        ordered = sorted(spans, key=lambda s: s.started_at)
        root = ordered[0]
        summaries.append(
            TraceSummaryOut(
                trace_id=trace_id,
                started_at=root.started_at,
                span_count=len(ordered),
                root_name=root.name,
                has_error=any(s.status == "error" for s in ordered),
            )
        )
    summaries.sort(key=lambda s: s.started_at, reverse=True)
    return summaries[:limit]


@router.get("/{trace_id}", response_model=TraceOut, summary="Get a trace tree")
async def get_trace(
    trace_id: str,
    principal: Annotated[Principal, Depends(require_permission("trace:read"))],
    session: SessionDep,
) -> TraceOut:
    stmt = (
        select(TraceSpan).where(TraceSpan.trace_id == trace_id).order_by(TraceSpan.started_at.asc())
    )
    spans = list((await session.execute(stmt)).scalars().all())
    if not spans:
        raise HTTPException(status_code=404, detail="trace not found")
    return TraceOut(
        trace_id=trace_id, spans=[SpanOut.model_validate(s) for s in spans], tree=_build_tree(spans)
    )
