"""Observability API: cost attribution, budget usage, drift detection and the
Alertmanager webhook that starts Agentic SRE triage (M7 / M12)."""

from __future__ import annotations

import hmac
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.context import tenant_id_var
from app.core.database import get_session
from app.core.exceptions import PermissionDenied, ValidationError
from app.governance.auth import Principal, require_permission
from app.models import Tenant
from app.observability import drift as drift_mod
from app.observability.cost_ledger import CostLedger, days_ago
from app.schemas.sre import AlertmanagerResult
from app.sre.service import SreService

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


async def _resolve_webhook_tenant(
    session: AsyncSession, payload: dict[str, Any], settings: Settings
) -> uuid.UUID:
    """Resolve which tenant an Alertmanager payload belongs to.

    Precedence: ``labels.tenant_id`` -> ``labels.tenant`` -> ``sre.tenant`` -> the only
    tenant in the database. Ambiguity is rejected instead of guessing.
    """
    alerts = payload.get("alerts")
    labels: dict[str, Any] = {}
    if isinstance(alerts, list) and alerts:
        labels = alerts[0].get("labels") or {}
    elif isinstance(payload.get("labels"), dict):
        labels = payload["labels"]

    raw_id = labels.get("tenant_id")
    if raw_id:
        try:
            return uuid.UUID(str(raw_id))
        except ValueError as exc:
            raise ValidationError("tenant_id label is not a UUID", code="invalid_tenant") from exc

    slug = str(labels.get("tenant") or settings.sre__tenant or "")
    if slug:
        tenant = (
            await session.execute(select(Tenant).where(Tenant.name == slug))
        ).scalar_one_or_none()
        if tenant is None:
            raise ValidationError(f"tenant {slug!r} not found", code="tenant_not_found")
        return tenant.id

    tenants = list((await session.execute(select(Tenant).limit(2))).scalars().all())
    if len(tenants) == 1:
        return tenants[0].id
    raise ValidationError(
        "tenant label is required when more than one tenant exists",
        code="tenant_required",
    )


@router.post(
    "/alerts",
    response_model=AlertmanagerResult,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Alertmanager webhook: ingest alerts and start SRE triage",
)
async def alertmanager_webhook(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
) -> AlertmanagerResult:
    if settings.sre__webhook_token:
        supplied = request.headers.get("x-alertmanager-token", "")
        if not hmac.compare_digest(supplied, settings.sre__webhook_token):
            raise PermissionDenied("invalid Alertmanager webhook token")

    payload = await request.json()
    if not isinstance(payload, dict):
        raise ValidationError("Alertmanager payload must be a JSON object", code="invalid_payload")

    tenant_id = await _resolve_webhook_tenant(session, payload, settings)
    tenant_id_var.set(str(tenant_id))
    result = await SreService(session, settings=settings).handle_alertmanager(payload)
    await session.commit()
    return AlertmanagerResult(**result)


@router.get("/cost", summary="Cost totals and breakdown by dimension")
async def cost(
    principal: Annotated[Principal, Depends(require_permission("cost:read"))],
    session: SessionDep,
    dimension: str = Query(default="model"),
    days: int = Query(default=7, ge=1, le=90),
) -> dict[str, Any]:
    since = days_ago(days)
    ledger = CostLedger(session)
    return {
        "window_days": days,
        "totals": await ledger.totals(since=since),
        "breakdown": await ledger.breakdown(dimension, since=since),
    }


@router.get("/cost/budget", summary="Current budget usage ratio")
async def budget(
    principal: Annotated[Principal, Depends(require_permission("cost:read"))],
    session: SessionDep,
) -> dict[str, Any]:
    usage = await CostLedger(session).budget_usage()
    settings = get_settings()
    usage["alert_threshold"] = settings.observability__alert_budget_ratio
    usage["breached"] = usage["ratio"] >= settings.observability__alert_budget_ratio
    return usage


class DriftRequest(BaseModel):
    baseline: dict[str, list[float]] = Field(default_factory=dict)
    current: dict[str, list[float]] = Field(default_factory=dict)
    z_threshold: float | None = None
    min_samples: int | None = None
    rel_threshold: float | None = None


@router.post("/drift", summary="Run drift detection over supplied sample distributions")
async def drift(
    payload: DriftRequest,
    principal: Annotated[Principal, Depends(require_permission("trace:read"))],
) -> dict[str, Any]:
    settings = get_settings()
    samples: dict[str, tuple[list[float], list[float]]] = {}
    for name in set(payload.baseline) | set(payload.current):
        samples[name] = (payload.baseline.get(name, []), payload.current.get(name, []))
    signals = drift_mod.detect_all(
        samples,
        z_threshold=payload.z_threshold or settings.observability__drift_z_threshold,
        min_samples=payload.min_samples or settings.observability__drift_min_samples,
        rel_threshold=payload.rel_threshold or settings.observability__drift_rel_threshold,
    )
    return {
        "signals": [s.to_dict() for s in signals],
        "report": drift_mod.format_report(signals),
        "has_critical": drift_mod.has_critical(signals),
    }
