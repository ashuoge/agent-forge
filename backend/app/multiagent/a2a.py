"""A2A transport (M5): persist structured hand-offs and mirror them as trace spans.

The A2A log is the replayable record of how a multi-agent run reached its answer. Each
message is also written to ``trace_spans`` (kind ``agent``) so the existing Trace Viewer
renders the planner → executor → critic timeline without a frontend change.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models import A2aMessage
from app.observability.tracing import TraceRecorder

logger = get_logger("multiagent.a2a")


class A2AService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        trace_id: str,
        session_id: uuid.UUID | None = None,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._trace_id = trace_id
        self._session_id = session_id

    async def send(
        self,
        *,
        from_agent: str,
        to_agent: str,
        intent: str,
        payload: dict[str, Any] | None = None,
        artifacts: list[dict[str, Any]] | None = None,
    ) -> A2aMessage:
        message_id = uuid.uuid4()
        payload = payload or {}
        artifacts = artifacts or []
        span_attributes = {
            "agentforge.a2a.message_id": str(message_id),
            "agentforge.a2a.from": from_agent,
            "agentforge.a2a.to": to_agent,
            "agentforge.a2a.intent": intent,
            "agentforge.a2a.payload": payload,
            "agentforge.a2a.artifacts": artifacts,
        }
        try:
            await TraceRecorder(self._session).record(
                name=f"a2a {from_agent}->{to_agent}",
                kind="agent",
                trace_id=self._trace_id,
                span_id=message_id.hex,
                attributes=span_attributes,
                tenant_id=self._tenant_id,
            )
        except Exception:  # pragma: no cover - tracing is best-effort
            logger.debug("a2a span failed", exc_info=True)
        row = A2aMessage(
            id=message_id,
            tenant_id=self._tenant_id,
            session_id=self._session_id,
            trace_id=self._trace_id,
            from_agent=from_agent,
            to_agent=to_agent,
            intent=intent,
            payload_json=payload,
            artifacts_json=artifacts,
        )
        self._session.add(row)
        await self._session.flush()
        return row

    async def list_for_trace(self, trace_id: str) -> list[A2aMessage]:
        rows = (
            (
                await self._session.execute(
                    select(A2aMessage)
                    .where(A2aMessage.trace_id == trace_id)
                    .order_by(A2aMessage.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        return list(rows)


def message_out(row: A2aMessage) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "session_id": str(row.session_id) if row.session_id else None,
        "trace_id": row.trace_id,
        "from_agent": row.from_agent,
        "to_agent": row.to_agent,
        "intent": row.intent,
        "payload": row.payload_json or {},
        "artifacts": row.artifacts_json or [],
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
