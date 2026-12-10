"""M12 Agentic SRE operator API: incidents, actions, recovery and postmortems."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import get_session
from app.governance.auth import Principal, require_permission
from app.models import SreAction
from app.models.sre import SreIncident
from app.schemas.common import Page
from app.schemas.sre import (
    ActionOut,
    ActionRequest,
    DiagnoseOut,
    IncidentDetailOut,
    IncidentSummaryOut,
    PostmortemOut,
    RecoveryOut,
    SreActionOut,
)
from app.sre.service import SreService

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


def _detail_out(row: SreIncident) -> IncidentDetailOut:
    return IncidentDetailOut(
        id=row.id,
        alert_id=row.alert_id,
        rule=row.rule,
        severity=row.severity,
        status=row.status,
        title=row.title,
        service=row.service,
        agent_id=row.agent_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
        resolved_at=row.resolved_at,
        summary=row.summary,
        context=row.context_json or {},
        hypotheses=row.hypotheses_json or [],
        timeline=row.timeline_json or [],
        postmortem_md=row.postmortem_md,
    )


@router.get("/incidents", response_model=Page[IncidentSummaryOut], summary="List incidents")
async def list_incidents(
    principal: Annotated[Principal, Depends(require_permission("sre:read"))],
    session: SessionDep,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    status: str | None = Query(None),
    severity: str | None = Query(None),
) -> Page[IncidentSummaryOut]:
    stmt = select(SreIncident)
    if status:
        stmt = stmt.where(SreIncident.status == status)
    if severity:
        stmt = stmt.where(SreIncident.severity == severity)
    total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows = (
        (
            await session.execute(
                stmt.order_by(SreIncident.created_at.desc()).offset((page - 1) * size).limit(size)
            )
        )
        .scalars()
        .all()
    )
    return Page[IncidentSummaryOut](
        items=[IncidentSummaryOut.model_validate(row) for row in rows],
        total=int(total),
        page=page,
        size=size,
    )


@router.get(
    "/incidents/{incident_id}",
    response_model=IncidentDetailOut,
    summary="Incident detail with context and hypotheses",
)
async def get_incident(
    incident_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("sre:read"))],
    session: SessionDep,
) -> IncidentDetailOut:
    service = SreService(session)
    return _detail_out(await service.get_incident(incident_id))


@router.get(
    "/incidents/{incident_id}/actions",
    response_model=list[SreActionOut],
    summary="Actions recorded for an incident",
)
async def list_actions(
    incident_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("sre:read"))],
    session: SessionDep,
) -> list[SreActionOut]:
    incident = await SreService(session).get_incident(incident_id)
    stmt = select(SreAction)
    if incident.alert_id is not None:
        stmt = stmt.where(SreAction.alert_id == incident.alert_id)
    else:
        stmt = stmt.where(SreAction.created_at >= incident.created_at)
    rows = (await session.execute(stmt.order_by(SreAction.created_at.asc()))).scalars().all()
    return [SreActionOut.model_validate(row) for row in rows]


@router.post(
    "/incidents/{incident_id}/diagnose",
    response_model=DiagnoseOut,
    summary="Re-collect context and regenerate hypotheses (L0, read-only)",
)
async def diagnose(
    incident_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("sre:diagnose"))],
    session: SessionDep,
    settings: SettingsDep,
) -> DiagnoseOut:
    result = await SreService(session, settings=settings).triage(incident_id)
    await session.commit()
    return DiagnoseOut(**result)


@router.post(
    "/incidents/{incident_id}/actions",
    response_model=ActionOut,
    summary="Plan or execute an action through the OPA L0-L3 gate",
)
async def run_action(
    incident_id: uuid.UUID,
    payload: ActionRequest,
    principal: Annotated[Principal, Depends(require_permission("sre:write"))],
    session: SessionDep,
    settings: SettingsDep,
) -> ActionOut:
    result = await SreService(session, settings=settings).execute_action(
        incident_id,
        action=payload.action,
        target=payload.target,
        params=payload.params,
        dry_run=payload.dry_run,
        actor_id=principal.user_id,
    )
    await session.commit()
    return ActionOut(**result.to_dict())


@router.post(
    "/actions/{action_id}/undo",
    response_model=ActionOut,
    summary="Undo a previously executed reversible action",
)
async def undo_action(
    action_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("sre:write"))],
    session: SessionDep,
    settings: SettingsDep,
) -> ActionOut:
    result = await SreService(session, settings=settings).undo_action(
        action_id, actor_id=principal.user_id
    )
    await session.commit()
    return ActionOut(**result.to_dict())


@router.post(
    "/incidents/{incident_id}/recover",
    response_model=RecoveryOut,
    summary="Verify recovery by comparing SLIs before and after",
)
async def verify_recovery(
    incident_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("sre:write"))],
    session: SessionDep,
    settings: SettingsDep,
) -> RecoveryOut:
    result = await SreService(session, settings=settings).verify_recovery(incident_id)
    await session.commit()
    return RecoveryOut(**result)


@router.post(
    "/incidents/{incident_id}/postmortem",
    response_model=PostmortemOut,
    summary="Generate a postmortem draft",
)
async def generate_postmortem(
    incident_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("sre:write"))],
    session: SessionDep,
    settings: SettingsDep,
) -> PostmortemOut:
    service = SreService(session, settings=settings)
    markdown = await service.generate_postmortem(incident_id)
    incident = await service.get_incident(incident_id)
    await session.commit()
    return PostmortemOut(incident_id=str(incident.id), status=incident.status, markdown=markdown)


@router.post(
    "/incidents/{incident_id}/postmortem/archive",
    response_model=IncidentDetailOut,
    summary="Archive a reviewed postmortem",
)
async def archive_postmortem(
    incident_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("sre:write"))],
    session: SessionDep,
    settings: SettingsDep,
) -> IncidentDetailOut:
    incident = await SreService(session, settings=settings).archive_postmortem(incident_id)
    await session.commit()
    return _detail_out(incident)
