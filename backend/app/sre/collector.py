"""Incident context collection for M12.

Everything here is read-only (L0). The collector answers the questions an on-call
engineer would ask first:

* What happened? Golden signals over the lookback window (errors, p95 latency, cost,
  tool failure rate, budget usage).
* Where? Error and slow spans for the affected traces, plus failing tools.
* What changed? Audit-log entries for deployments, publishes, rollbacks and policy edits.
* Has this happened before? Similar incidents by alert rule.

Thresholds come from ``observability.*`` settings, never from hard-coded constants
(spec rule 7).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.models import AuditLog, LlmCall, Tenant, ToolInvocation, ToolRegistry, TraceSpan
from app.models.sre import SreIncident

#: Audit actions that represent a change worth correlating with an incident.
_CHANGE_PREFIXES = ("behavior.", "tool.", "agent.", "model.", "admin.", "sre.", "kb.")


def _percentile(values: list[int], pct: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int(round((pct / 100) * (len(ordered) - 1)))))
    return int(ordered[index])


def _safe_float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _rate(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


@dataclass
class GoldenSignals:
    """The four golden signals plus cost and tool health for one window."""

    window_minutes: int
    spans_total: int = 0
    spans_error: int = 0
    error_rate: float = 0.0
    p95_latency_ms: int = 0
    llm_calls: int = 0
    llm_p95_latency_ms: int = 0
    llm_cost_usd: float = 0.0
    tool_calls: int = 0
    tool_failures: int = 0
    tool_failure_rate: float = 0.0
    budget_usage_ratio: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "window_minutes": self.window_minutes,
            "spans_total": self.spans_total,
            "spans_error": self.spans_error,
            "error_rate": self.error_rate,
            "p95_latency_ms": self.p95_latency_ms,
            "llm_calls": self.llm_calls,
            "llm_p95_latency_ms": self.llm_p95_latency_ms,
            "llm_cost_usd": round(self.llm_cost_usd, 6),
            "tool_calls": self.tool_calls,
            "tool_failures": self.tool_failures,
            "tool_failure_rate": self.tool_failure_rate,
            "budget_usage_ratio": self.budget_usage_ratio,
        }


@dataclass
class IncidentContext:
    """Collected evidence for one incident."""

    window_minutes: int
    golden_signals: GoldenSignals
    error_spans: list[dict[str, Any]] = field(default_factory=list)
    slow_spans: list[dict[str, Any]] = field(default_factory=list)
    top_failing_tools: list[dict[str, Any]] = field(default_factory=list)
    recent_changes: list[dict[str, Any]] = field(default_factory=list)
    similar_incidents: list[dict[str, Any]] = field(default_factory=list)
    services: list[str] = field(default_factory=list)
    trace_ids: list[str] = field(default_factory=list)
    collected_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "window_minutes": self.window_minutes,
            "golden_signals": self.golden_signals.to_dict(),
            "error_spans": self.error_spans,
            "slow_spans": self.slow_spans,
            "top_failing_tools": self.top_failing_tools,
            "recent_changes": self.recent_changes,
            "similar_incidents": self.similar_incidents,
            "services": self.services,
            "trace_ids": self.trace_ids,
            "collected_at": self.collected_at,
        }


async def collect_signals(
    session: AsyncSession,
    *,
    window_minutes: int = 60,
    now: datetime | None = None,
) -> GoldenSignals:
    """Aggregate trace, model-call and tool-call health for the window."""
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(minutes=max(1, window_minutes))
    signals = GoldenSignals(window_minutes=window_minutes)

    span_rows = list(
        (
            await session.execute(
                select(TraceSpan)
                .where(TraceSpan.started_at >= cutoff)
                .order_by(TraceSpan.started_at.desc())
                .limit(5000)
            )
        )
        .scalars()
        .all()
    )
    signals.spans_total = len(span_rows)
    signals.spans_error = sum(1 for row in span_rows if row.status == "error")
    signals.error_rate = _rate(signals.spans_error, signals.spans_total)
    signals.p95_latency_ms = _percentile(
        [row.duration_ms for row in span_rows if row.duration_ms is not None], 95
    )

    llm_rows = list(
        (await session.execute(select(LlmCall).where(LlmCall.created_at >= cutoff).limit(5000)))
        .scalars()
        .all()
    )
    signals.llm_calls = len(llm_rows)
    signals.llm_p95_latency_ms = _percentile([row.latency_ms for row in llm_rows], 95)
    signals.llm_cost_usd = sum(_safe_float(row.cost) for row in llm_rows)

    tool_rows = list(
        (
            await session.execute(
                select(ToolInvocation).where(ToolInvocation.created_at >= cutoff).limit(5000)
            )
        )
        .scalars()
        .all()
    )
    signals.tool_calls = len(tool_rows)
    signals.tool_failures = sum(1 for row in tool_rows if row.status != "success")
    signals.tool_failure_rate = _rate(signals.tool_failures, signals.tool_calls)

    tenant_raw = await _tenant_id(session)
    if tenant_raw is not None:
        tenant = await session.get(Tenant, tenant_raw)
        if tenant is not None and _safe_float(tenant.budget_daily) > 0:
            day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            day_rows = list(
                (
                    await session.execute(
                        select(LlmCall).where(LlmCall.created_at >= day_start).limit(5000)
                    )
                )
                .scalars()
                .all()
            )
            spent = sum(_safe_float(row.cost) for row in day_rows)
            signals.budget_usage_ratio = round(spent / _safe_float(tenant.budget_daily), 4)
    return signals


async def collect_context(
    session: AsyncSession,
    *,
    incident: SreIncident,
    window_minutes: int | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> IncidentContext:
    """Collect traces, changes and similar incidents for ``incident``."""
    settings = settings or get_settings()
    window_minutes = window_minutes or max(1, settings.sre__lookback_hours * 60)
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(minutes=window_minutes)

    signals = await collect_signals(session, window_minutes=window_minutes, now=now)
    context = IncidentContext(
        window_minutes=window_minutes,
        golden_signals=signals,
        collected_at=now.isoformat(),
    )

    spans = list(
        (
            await session.execute(
                select(TraceSpan)
                .where(TraceSpan.started_at >= cutoff)
                .order_by(TraceSpan.started_at.desc())
                .limit(5000)
            )
        )
        .scalars()
        .all()
    )
    for span in spans:
        attrs = span.attributes or {}
        service = attrs.get("service")
        if service and service not in context.services:
            context.services.append(str(service))
    error_spans = [span for span in spans if span.status == "error"][:20]
    context.trace_ids = list(dict.fromkeys(span.trace_id for span in error_spans))[:10]
    context.error_spans = [_span_ref(span) for span in error_spans]
    context.slow_spans = [
        _span_ref(span)
        for span in sorted(spans, key=lambda s: s.duration_ms or 0, reverse=True)[:10]
    ]

    tool_rows = list(
        (
            await session.execute(
                select(ToolInvocation)
                .where(ToolInvocation.created_at >= cutoff, ToolInvocation.status != "success")
                .limit(5000)
            )
        )
        .scalars()
        .all()
    )
    counts: dict[uuid.UUID, int] = {}
    for row in tool_rows:
        if row.tool_id is not None:
            counts[row.tool_id] = counts.get(row.tool_id, 0) + 1
    if counts:
        registry = {
            row.id: row.name
            for row in (
                await session.execute(select(ToolRegistry).where(ToolRegistry.id.in_(counts)))
            )
            .scalars()
            .all()
        }
        ranked = sorted(counts.items(), key=lambda item: item[1], reverse=True)[:5]
        context.top_failing_tools = [
            {"tool": registry.get(tool_id, str(tool_id)), "failures": count}
            for tool_id, count in ranked
        ]

    changes = list(
        (
            await session.execute(
                select(AuditLog)
                .where(AuditLog.created_at >= cutoff)
                .order_by(AuditLog.created_at.desc())
                .limit(100)
            )
        )
        .scalars()
        .all()
    )
    for row in changes:
        if not row.action.startswith(_CHANGE_PREFIXES):
            continue
        context.recent_changes.append(
            {
                "action": row.action,
                "object_type": row.object_type,
                "object_id": row.object_id,
                "result": row.result,
                "at": row.created_at.isoformat(),
                "detail": row.detail_json or {},
            }
        )
        if len(context.recent_changes) >= 20:
            break

    similar = list(
        (
            await session.execute(
                select(SreIncident)
                .where(SreIncident.rule == incident.rule, SreIncident.id != incident.id)
                .order_by(SreIncident.created_at.desc())
                .limit(5)
            )
        )
        .scalars()
        .all()
    )
    context.similar_incidents = [
        {
            "id": str(row.id),
            "severity": row.severity,
            "status": row.status,
            "title": row.title,
            "created_at": row.created_at.isoformat(),
            "resolved_at": row.resolved_at.isoformat() if row.resolved_at else None,
        }
        for row in similar
    ]

    if incident.service and incident.service not in context.services:
        context.services.insert(0, incident.service)
    return context


def _span_ref(span: TraceSpan) -> dict[str, Any]:
    attrs = span.attributes or {}
    return {
        "trace_id": span.trace_id,
        "span_id": span.span_id,
        "name": span.name,
        "kind": span.kind,
        "status": span.status,
        "duration_ms": span.duration_ms,
        "started_at": span.started_at.isoformat(),
        "error": attrs.get("error"),
    }


async def _tenant_id(session: AsyncSession) -> uuid.UUID | None:
    from app.core.context import current_tenant_id

    raw = current_tenant_id()
    if not raw:
        return None
    try:
        return uuid.UUID(str(raw))
    except ValueError:
        return None
