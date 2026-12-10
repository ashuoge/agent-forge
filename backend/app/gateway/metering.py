"""Cost ledger.

One ``llm_calls`` row per model invocation, attributed along the four dimensions the spec
requires: tenant / agent / model / agent_version (artifact hash) — plus session and trace.
"""

from __future__ import annotations

import uuid
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import current_tenant_id
from app.gateway.providers.base import Usage
from app.models import LlmCall

_CENTS = Decimal("0.000001")


def compute_cost(usage: Usage, unit_price: Decimal) -> Decimal:
    """Cost = tokens / 1000 * unit_price, quantised to the column's 6 decimals."""
    total = Decimal(usage.total_tokens) / Decimal(1000) * Decimal(unit_price)
    return total.quantize(_CENTS, rounding=ROUND_HALF_UP)


class MeteringService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(
        self,
        *,
        alias: str,
        model: str,
        usage: Usage,
        unit_price: Decimal,
        latency_ms: int,
        cache_hit: bool = False,
        fallback_from: str | None = None,
        tenant_id: uuid.UUID | str | None = None,
        agent_id: uuid.UUID | None = None,
        session_id: uuid.UUID | None = None,
        artifact_hash: str | None = None,
        trace_id: str | None = None,
    ) -> LlmCall:
        entry = LlmCall(
            tenant_id=_as_uuid(tenant_id) or _as_uuid(current_tenant_id()),
            agent_id=agent_id,
            session_id=session_id,
            alias=alias,
            model=model,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            cost=Decimal("0") if cache_hit else compute_cost(usage, unit_price),
            latency_ms=latency_ms,
            cache_hit=cache_hit,
            fallback_from=fallback_from,
            artifact_hash=artifact_hash,
            trace_id=trace_id,
        )
        self._session.add(entry)
        await self._session.flush()
        return entry


def _as_uuid(value: uuid.UUID | str | None) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None
