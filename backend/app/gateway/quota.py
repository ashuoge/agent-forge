"""Tenant budget enforcement (soft warning, hard 429).

Budgets live on the tenant (daily / monthly). Spending is the sum of the cost ledger
(``llm_calls``) inside the period. A budget of zero means "no allowance" and therefore
blocks immediately, which is also how the load test forces a 429.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import QuotaExceeded
from app.core.logging import get_logger
from app.models import LlmCall, Tenant
from app.models.base import SKIP_TENANT_FILTER

logger = get_logger("gateway.quota")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _day_start(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _month_start(now: datetime) -> datetime:
    return _day_start(now).replace(day=1)


def _next_month(month_start: datetime) -> datetime:
    return (
        month_start.replace(year=month_start.year + 1, month=1)
        if month_start.month == 12
        else month_start.replace(month=month_start.month + 1)
    )


class QuotaService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None) -> None:
        self._session = session
        self._settings = settings or get_settings()

    async def check(self, tenant_id: uuid.UUID | None) -> None:
        """Raise ``QuotaExceeded`` when the tenant is over *any* configured budget."""
        if not self._settings.quota__enabled or tenant_id is None:
            return

        tenant = (
            await self._session.execute(
                select(Tenant)
                .where(Tenant.id == tenant_id)
                .execution_options(**{SKIP_TENANT_FILTER: True})
            )
        ).scalar_one_or_none()
        if tenant is None:
            return

        now = _utcnow()
        daily_start = _day_start(now)
        month_start = _month_start(now)

        daily_spent = await self._spend(tenant_id, daily_start)
        monthly_spent = await self._spend(tenant_id, month_start)

        from app.observability.metrics import observe_budget

        observe_budget(
            tenant=str(tenant_id),
            scope="daily",
            ratio=float(daily_spent / tenant.budget_daily) if tenant.budget_daily else 1.0,
        )
        observe_budget(
            tenant=str(tenant_id),
            scope="monthly",
            ratio=float(monthly_spent / tenant.budget_monthly) if tenant.budget_monthly else 1.0,
        )

        self._enforce(
            scope="daily",
            budget=Decimal(tenant.budget_daily),
            spent=daily_spent,
            reset_at=daily_start + timedelta(days=1),
        )
        self._enforce(
            scope="monthly",
            budget=Decimal(tenant.budget_monthly),
            spent=monthly_spent,
            reset_at=_next_month(month_start),
        )

    def _enforce(self, *, scope: str, budget: Decimal, spent: Decimal, reset_at: datetime) -> None:
        details = {
            "scope": scope,
            "budget": str(budget),
            "spent": str(spent),
            "reset_at": reset_at.isoformat(),
        }
        if budget <= 0 or spent >= budget:
            raise QuotaExceeded(
                f"{scope} budget exhausted",
                details=details,
            )
        soft = budget * Decimal(str(self._settings.quota__soft_ratio))
        if spent >= soft:
            logger.warning("tenant approaching %s budget", scope, extra=details)

    async def _spend(self, tenant_id: uuid.UUID, since: datetime) -> Decimal:
        total = (
            await self._session.execute(
                select(func.coalesce(func.sum(LlmCall.cost), 0))
                .where(LlmCall.tenant_id == tenant_id, LlmCall.created_at >= since)
                .execution_options(**{SKIP_TENANT_FILTER: True})
            )
        ).scalar_one()
        return Decimal(str(total or 0))
