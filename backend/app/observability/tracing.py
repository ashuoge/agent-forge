"""Distributed tracing for the agent runtime (M7).

Two transports share one logical model:

1. **Database copy** — every span is persisted to ``trace_spans`` so the frontend Trace
   Viewer can render a tree without a running collector (spec DoD).
2. **OpenTelemetry** — when ``observability.otel_enabled`` the same spans are exported via
   OTLP using the **GenAI semantic conventions** attribute names (``gen_ai.*``). Custom
   fields (agent_id, artifact_hash, …) are kept *out* of the ``gen_ai.*`` namespace per the
   spec rule that forbids non-standard ``gen_ai.*`` names.

All recording is best-effort: a tracing failure must never break a model call.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.context import current_span_id, current_tenant_id, current_trace_id
from app.core.logging import get_logger
from app.models.tracing import SPAN_KINDS, SPAN_STATUSES, TraceSpan

log = get_logger(__name__)

_otel_enabled = False


def configure_tracing(settings: Settings) -> None:
    """Initialise the global OTel tracer provider. Safe to call repeatedly; no-op if disabled."""
    global _otel_enabled
    if not settings.observability__otel_enabled:
        _otel_enabled = False
        return
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.sdk.trace.sampling import TraceIdRatioBased

        resource = Resource.create({"service.name": settings.observability__otel_service_name})
        provider = TracerProvider(
            resource=resource,
            sampler=TraceIdRatioBased(
                max(0.0, min(1.0, settings.observability__otel_sample_ratio))
            ),
        )
        provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=settings.observability__otel_endpoint))
        )
        trace.set_tracer_provider(provider)
        _otel_enabled = True
        log.info(
            "otel tracing configured", extra={"endpoint": settings.observability__otel_endpoint}
        )
    except Exception as exc:  # pragma: no cover - environment dependent
        _otel_enabled = False
        log.warning("otel tracing failed to configure", extra={"error": str(exc)})


def otel_enabled() -> bool:
    return _otel_enabled


def gen_ai_attributes(
    *,
    operation: str,
    model: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    finish_reason: str | None = None,
    system: str = "agentforge",
) -> dict[str, Any]:
    """OTel GenAI semantic-convention attributes (standard ``gen_ai.*`` names only)."""
    attrs: dict[str, Any] = {
        "gen_ai.system": system,
        "gen_ai.operation.name": operation,
        "gen_ai.request.model": model,
        "gen_ai.usage.input_tokens": prompt_tokens,
        "gen_ai.usage.output_tokens": completion_tokens,
    }
    if finish_reason:
        attrs["gen_ai.response.finish_reasons"] = [finish_reason]
    return attrs


def _as_uuid(value: object) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


class TraceRecorder:
    """Persist spans to ``trace_spans`` and mirror them to OTel when enabled."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(
        self,
        *,
        name: str,
        kind: str,
        trace_id: str | None = None,
        span_id: str | None = None,
        parent_span_id: str | None = None,
        attributes: dict[str, Any] | None = None,
        status: str = "ok",
        duration_ms: int | None = None,
        tenant_id: uuid.UUID | str | None = None,
    ) -> TraceSpan | None:
        attrs = dict(attributes or {})
        trace_id = trace_id or current_trace_id()
        if not trace_id:
            return None
        tenant = _as_uuid(tenant_id) or _as_uuid(current_tenant_id())
        if tenant is None:
            return None
        if kind not in SPAN_KINDS:
            kind = "system"
        if status not in SPAN_STATUSES:
            status = "ok"
        sid = span_id or uuid.uuid4().hex
        parent = parent_span_id or current_span_id()
        row = TraceSpan(
            tenant_id=tenant,
            trace_id=trace_id,
            span_id=sid,
            parent_span_id=parent,
            name=name,
            kind=kind,
            status=status,
            attributes=attrs,
            duration_ms=duration_ms,
        )
        try:
            self._session.add(row)
            await self._session.flush()
        except Exception:  # pragma: no cover - best-effort
            await self._session.rollback()
            log.warning("trace.record failed", extra={"trace_id": trace_id, "name": name})
            return None
        self._emit_otel(name=name, kind=kind, attrs=attrs, status=status, duration_ms=duration_ms)
        return row

    def _emit_otel(
        self,
        *,
        name: str,
        kind: str,
        attrs: dict[str, Any],
        status: str,
        duration_ms: int | None,
    ) -> None:
        if not _otel_enabled:
            return
        try:
            from opentelemetry import trace

            tracer = trace.get_tracer("agentforge")
            with tracer.start_as_current_span(name) as span:
                for key, value in attrs.items():
                    span.set_attribute(key, value)
                span.set_attribute("agentforge.kind", kind)
                if duration_ms is not None:
                    span.set_attribute("agentforge.duration_ms", duration_ms)
                if status == "error":
                    span.set_status(trace.Status(trace.StatusCode.ERROR))
        except Exception:  # pragma: no cover - best-effort
            pass


def now_ms() -> int:
    return int(time.time() * 1000)
