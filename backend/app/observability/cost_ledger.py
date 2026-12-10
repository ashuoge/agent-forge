"""Four-dimensional cost attribution over the ``llm_calls`` ledger (M7).

Queries are tenant-scoped automatically (``LlmCall`` inherits ``TenantScoped``), so a
tenant sees only its own spend. Aggregations power the Grafana cost panel and the
"budget > 80%" / "cost up > 20%" alert checks.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import current_tenant_id
from app.models import LlmCall, Tenant

_DIMENSIONS = {
    "model": LlmCall.model,
    "alias": LlmCall.alias,
    "agent": LlmCall.agent_id,
    "artifact_hash": LlmCall.artifact_hash,
}


def _as_uuid(value: object):
    import uuid

    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


class CostLedger:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def totals(
        self, *, since: datetime | None = None, until: datetime | None = None
    ) -> dict[str, Any]:
        stmt = select(
            func.count(LlmCall.id).label("calls"),
            func.coalesce(func.sum(LlmCall.prompt_tokens), 0).label("prompt_tokens"),
            func.coalesce(func.sum(LlmCall.completion_tokens), 0).label("completion_tokens"),
            func.coalesce(func.sum(LlmCall.cost), Decimal("0")).label("cost"),
        )
        stmt = self._window(stmt, since, until)
        row = (await self._session.execute(stmt)).one()
        calls = int(row.calls or 0)
        cost = Decimal(str(row.cost or 0))
        return {
            "calls": calls,
            "prompt_tokens": int(row.prompt_tokens or 0),
            "completion_tokens": int(row.completion_tokens or 0),
            "cost": str(cost),
            "avg_cost_per_call": str(cost / calls) if calls else "0",
        }

    async def breakdown(
        self,
        dimension: str,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        column = _DIMENSIONS.get(dimension)
        if column is None:
            raise ValueError(
                f"unknown dimension {dimension!r}; expected one of {list(_DIMENSIONS)}"
            )
        stmt = (
            select(
                column.label("key"),
                func.count(LlmCall.id).label("calls"),
                func.coalesce(func.sum(LlmCall.prompt_tokens), 0).label("prompt_tokens"),
                func.coalesce(func.sum(LlmCall.completion_tokens), 0).label("completion_tokens"),
                func.coalesce(func.sum(LlmCall.cost), Decimal("0")).label("cost"),
            )
            .group_by(column)
            .order_by(func.sum(LlmCall.cost).desc())
            .limit(limit)
        )
        stmt = self._window(stmt, since, until)
        rows = (await self._session.execute(stmt)).all()
        return [
            {
                "key": str(r.key) if r.key is not None else "unknown",
                "calls": int(r.calls or 0),
                "prompt_tokens": int(r.prompt_tokens or 0),
                "completion_tokens": int(r.completion_tokens or 0),
                "cost": str(Decimal(str(r.cost or 0))),
            }
            for r in rows
        ]

    async def budget_usage(self, *, period: str = "monthly") -> dict[str, Any]:
        """Return {budget, used, ratio} for the current tenant over the period."""
        tenant_id = _as_uuid(current_tenant_id())
        if tenant_id is None:
            return {"budget": "0", "used": "0", "ratio": 0.0}
        tenant = await self._session.get(Tenant, tenant_id)
        budget = Decimal(str(getattr(tenant, "budget_monthly", 0) or 0))
        since = None
        now = datetime.now(UTC)
        if period == "monthly":
            since = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        elif period == "daily":
            since = now.replace(hour=0, minute=0, second=0, microsecond=0)
        stmt = select(func.coalesce(func.sum(LlmCall.cost), Decimal("0")))
        stmt = self._window(stmt, since, None)
        used = Decimal(str((await self._session.execute(stmt)).scalar() or 0))
        ratio = float(used / budget) if budget > 0 else 0.0
        return {"budget": str(budget), "used": str(used), "ratio": ratio}

    async def daily_series(
        self, *, since: datetime, until: datetime | None = None
    ) -> list[dict[str, Any]]:
        until = until or datetime.now(UTC)
        stmt = select(LlmCall.created_at, LlmCall.cost).where(
            LlmCall.created_at >= since, LlmCall.created_at <= until
        )
        rows = (await self._session.execute(stmt)).all()
        buckets: dict[str, list[Decimal]] = defaultdict(list)
        for created_at, cost in rows:
            day = created_at.date().isoformat()
            buckets[day].append(Decimal(str(cost or 0)))
        return [
            {
                "date": day,
                "calls": len(vals),
                "cost": str(sum(vals, Decimal("0"))),
                "avg_cost": str(sum(vals, Decimal("0")) / len(vals)) if vals else "0",
            }
            for day, vals in sorted(buckets.items())
        ]

    def _window(self, stmt, since, until):
        if since is not None:
            stmt = stmt.where(LlmCall.created_at >= since)
        if until is not None:
            stmt = stmt.where(LlmCall.created_at <= until)
        return stmt


def utc_now() -> datetime:
    return datetime.now(UTC)


def days_ago(n: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=n)
