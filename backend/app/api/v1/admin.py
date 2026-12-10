"""Admin endpoints: immutable audit trail, tenant members, API keys and budgets (M8/M9).

Every list endpoint is paginated and tenant-scoped by the ORM filter, so an admin only
ever sees rows belonging to the caller's tenant. The audit trail is append-only at the
database level; this module exposes reads (including a CSV export) and role changes only.
"""

from __future__ import annotations

import csv
import io
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import current_tenant_id
from app.core.database import get_session
from app.governance.audit import AuditService
from app.governance.auth import Principal, require_permission
from app.models import ApiKey, AuditLog, Tenant, User
from app.observability.cost_ledger import CostLedger
from app.schemas.admin import (
    AdminUserOut,
    AdminUserUpdate,
    ApiKeyOut,
    AuditOut,
    BudgetUsageOut,
    TenantBudgetOut,
    TenantOut,
)
from app.schemas.common import Page

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _audit_out(row: AuditLog) -> AuditOut:
    return AuditOut(
        id=row.id,
        actor_id=row.actor_id,
        action=row.action,
        object_type=row.object_type,
        object_id=row.object_id,
        result=row.result,
        ip=row.ip,
        request_id=row.request_id,
        detail=dict(row.detail_json or {}),
        created_at=row.created_at,
    )


def _user_out(row: User) -> AdminUserOut:
    return AdminUserOut(
        id=row.id,
        email=row.email,
        role=row.role,
        status=row.status,
        created_at=row.created_at,
    )


def _tenant_out(row: Tenant) -> TenantOut:
    return TenantOut(
        id=row.id,
        name=row.name,
        plan=row.plan,
        budget_daily=row.budget_daily,
        budget_monthly=row.budget_monthly,
        created_at=row.created_at,
    )


def _audit_query(action: str | None, result: str | None):
    stmt = select(AuditLog)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if result:
        stmt = stmt.where(AuditLog.result == result)
    return stmt.order_by(AuditLog.created_at.desc())


@router.get("/audit", response_model=Page[AuditOut], summary="List audit entries (paginated)")
async def list_audit(
    principal: Annotated[Principal, Depends(require_permission("admin:read"))],
    session: SessionDep,
    action: str | None = Query(None, max_length=80),
    result: str | None = Query(None, max_length=20),
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
) -> Page[AuditOut]:
    stmt = _audit_query(action, result)
    total = int(
        (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
    )
    window = list((await session.execute(stmt.offset((page - 1) * size).limit(size))).scalars())
    return Page[AuditOut](items=[_audit_out(r) for r in window], total=total, page=page, size=size)


@router.get("/audit/export", summary="Export the audit trail as CSV")
async def export_audit(
    principal: Annotated[Principal, Depends(require_permission("admin:read"))],
    session: SessionDep,
    action: str | None = Query(None, max_length=80),
    result: str | None = Query(None, max_length=20),
) -> Response:
    rows = list((await session.execute(_audit_query(action, result).limit(5000))).scalars())
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "id",
            "created_at",
            "actor_id",
            "action",
            "object_type",
            "object_id",
            "result",
            "ip",
            "request_id",
        ]
    )
    for row in rows:
        writer.writerow(
            [
                row.id,
                row.created_at.isoformat(),
                row.actor_id or "",
                row.action,
                row.object_type or "",
                row.object_id or "",
                row.result,
                row.ip or "",
                row.request_id or "",
            ]
        )
    await AuditService(session).record(
        action="admin.audit.export",
        object_type="audit_log",
        detail={"rows": len(rows)},
    )
    await session.commit()
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="audit-log.csv"'},
    )


@router.get("/users", response_model=Page[AdminUserOut], summary="List tenant members")
async def list_users(
    principal: Annotated[Principal, Depends(require_permission("admin:read"))],
    session: SessionDep,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
) -> Page[AdminUserOut]:
    rows = list(
        (
            await session.execute(
                select(User).order_by(User.created_at.asc()).offset((page - 1) * size).limit(size)
            )
        ).scalars()
    )
    total = int((await session.execute(select(func.count()).select_from(User))).scalar() or 0)
    return Page[AdminUserOut](items=[_user_out(r) for r in rows], total=total, page=page, size=size)


@router.patch(
    "/users/{user_id}", response_model=AdminUserOut, summary="Change a member role/status"
)
async def update_user(
    user_id: uuid.UUID,
    payload: AdminUserUpdate,
    principal: Annotated[Principal, Depends(require_permission("admin:write"))],
    session: SessionDep,
) -> AdminUserOut:
    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    if payload.role is not None:
        user.role = payload.role
    if payload.status is not None:
        user.status = payload.status
    await AuditService(session).record(
        action="admin.user.update",
        object_type="user",
        object_id=str(user.id),
        detail={"role": user.role, "status": user.status},
    )
    await session.commit()
    return _user_out(user)


@router.get(
    "/api-keys", response_model=Page[ApiKeyOut], summary="List API keys (hashes never shown)"
)
async def list_api_keys(
    principal: Annotated[Principal, Depends(require_permission("admin:read"))],
    session: SessionDep,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
) -> Page[ApiKeyOut]:
    stmt = select(ApiKey).order_by(ApiKey.created_at.desc())
    rows = list((await session.execute(stmt.offset((page - 1) * size).limit(size))).scalars())
    total = int((await session.execute(select(func.count()).select_from(ApiKey))).scalar() or 0)
    return Page[ApiKeyOut](
        items=[
            ApiKeyOut(
                id=row.id,
                scopes=list(row.scopes or []),
                last_used_at=row.last_used_at,
                created_at=row.created_at,
            )
            for row in rows
        ],
        total=total,
        page=page,
        size=size,
    )


@router.get("/tenant", response_model=TenantBudgetOut, summary="Tenant profile and budget usage")
async def tenant_budget(
    principal: Annotated[Principal, Depends(require_permission("admin:read"))],
    session: SessionDep,
) -> TenantBudgetOut:
    tenant_id = current_tenant_id()
    tenant = await session.get(Tenant, uuid.UUID(tenant_id)) if tenant_id else None
    if tenant is None:
        raise HTTPException(status_code=404, detail="tenant not found")
    ledger = CostLedger(session)
    daily = await ledger.budget_usage(period="daily")
    monthly = await ledger.budget_usage(period="monthly")
    return TenantBudgetOut(
        tenant=_tenant_out(tenant),
        daily=BudgetUsageOut(period="daily", **daily),
        monthly=BudgetUsageOut(period="monthly", **monthly),
    )
