"""M5 APIs: skill catalogue and A2A Agent Cards / message replay."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.behavior.registry import BehaviorRegistry
from app.core.database import get_session
from app.core.exceptions import NotFoundError
from app.governance.auth import Principal, require_permission
from app.multiagent.a2a import A2AService, message_out
from app.multiagent.skills import SkillRegistry
from app.runtime.spec import AgentSpec

skills_router = APIRouter()
a2a_router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]


@skills_router.get("", summary="List registered skills")
async def list_skills(
    principal: Annotated[Principal, Depends(require_permission("agent:read"))],
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
) -> dict[str, Any]:
    skills = SkillRegistry().list()
    start = (page - 1) * size
    return {
        "items": [skill.to_dict() for skill in skills[start : start + size]],
        "total": len(skills),
        "page": page,
        "size": size,
    }


@skills_router.get("/{name}", summary="Get one skill")
async def get_skill(
    name: str,
    principal: Annotated[Principal, Depends(require_permission("agent:read"))],
) -> dict[str, Any]:
    try:
        return SkillRegistry().get(name).to_dict()
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.message) from exc


async def _card(session: AsyncSession, agent) -> dict[str, Any]:  # noqa: ANN001 - ORM row
    registry = BehaviorRegistry(session)
    version = await registry.production_version(agent.id)
    spec = AgentSpec.from_dict(
        {**(agent.spec_json or {}), "graph_template": agent.graph_template or "react"}
    )
    skills = SkillRegistry().resolve(spec.skills)
    description = (spec.system_prompt.strip().splitlines() or [agent.name])[0][:280]
    return {
        "name": agent.name,
        "description": description,
        "url": f"/api/v1/a2a/agents/{agent.name}/card",
        "version": version.version if version else "draft",
        "artifact_hash": version.artifact_hash if version else None,
        "capabilities": {"streaming": True, "multi_turn": True},
        "skills": [skill.to_card() for skill in skills],
        "defaultInputModes": ["text"],
        "defaultOutputModes": ["text"],
    }


@a2a_router.get("/agents", summary="Discover Agent Cards")
async def list_agent_cards(
    principal: Annotated[Principal, Depends(require_permission("agent:read"))],
    session: SessionDep,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
) -> dict[str, Any]:
    agents, total = await BehaviorRegistry(session).list_agents(page=page, size=size)
    return {
        "items": [await _card(session, agent) for agent in agents],
        "total": total,
        "page": page,
        "size": size,
    }


@a2a_router.get("/agents/{name}/card", summary="Agent Card for one agent")
async def get_agent_card(
    name: str,
    principal: Annotated[Principal, Depends(require_permission("agent:read"))],
    session: SessionDep,
) -> dict[str, Any]:
    agent = await BehaviorRegistry(session).get_agent_by_name(name)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"agent {name!r} not found")
    return await _card(session, agent)


@a2a_router.get("/traces/{trace_id}", summary="Replay A2A messages for a trace")
async def replay_trace(
    trace_id: str,
    principal: Annotated[Principal, Depends(require_permission("trace:read"))],
    session: SessionDep,
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    service = A2AService(session, tenant_id=principal.tenant_id, trace_id=trace_id)
    rows = await service.list_for_trace(trace_id)
    start = (page - 1) * size
    return {
        "items": [message_out(row) for row in rows[start : start + size]],
        "total": len(rows),
        "page": page,
        "size": size,
    }
