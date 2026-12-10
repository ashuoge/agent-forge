"""M10 behaviour endpoints: compile/register agents, versions, publish, rollback, slots, diff.

Creating an agent compiles its ``agent.yaml`` and registers the resulting immutable
artifact as a version (idempotent on the artifact hash). Publishing promotes a version and
rollback/slots re-point traffic without restarting the process — the runtime resolves the
version per request from these slots and records its ``artifact_hash`` on every message.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Annotated, Any

import yaml
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.behavior import (
    BehaviorCompiler,
    BehaviorRegistry,
    SlotService,
    content_hash,
    diff_versions,
)
from app.core.config import Settings, get_settings
from app.core.database import get_session
from app.core.exceptions import ValidationError
from app.core.redis import get_redis
from app.evals.runner import EvalTarget
from app.gateway import ModelGateway
from app.gateway.providers.base import ChatMessage
from app.governance.audit import AuditService
from app.governance.auth import Principal, require_permission
from app.models import Agent, AgentVersion
from app.schemas.behavior import (
    AgentCompileResponse,
    AgentCreateRequest,
    AgentOut,
    AgentScaffoldRequest,
    AgentScaffoldResponse,
    AgentVersionOut,
    DiffResponse,
    PublishRequest,
    ReleaseOut,
    ReleaseRequest,
    RollbackRequest,
    SlotOut,
    SlotsUpdateRequest,
)
from app.schemas.common import Page

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]

#: System prompt that turns a plain-language request into a JSON agent draft.
_SCAFFOLD_PROMPT_PATH = "prompts/scaffold/agent-spec.system.md"
_SCAFFOLD_TOOLS = ("calculator", "kb_search", "sql_query", "http_fetch", "file_read")
_SCAFFOLD_GRAPHS = ("react", "rag_chat", "plan_execute")
_SCAFFOLD_MAX_PROMPT_CHARS = 6000
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)
_SLUG_RE = re.compile(r"[^a-z0-9-]+")


def get_scaffold_gateway(session: SessionDep) -> ModelGateway:
    """Model gateway used to draft an agent from a description (overridable in tests)."""
    return ModelGateway(session, settings=get_settings(), redis=get_redis())


ScaffoldGatewayDep = Annotated[ModelGateway, Depends(get_scaffold_gateway)]


def get_behavior_release_target() -> EvalTarget:
    """Override in deployments/tests to supply a target that runs the candidate version.

    By default the gate is driven by the ``eval_regression`` CLI/CI, which constructs the
    target explicitly; the HTTP path is for deployments that wire a target in.
    """
    raise HTTPException(
        status_code=501,
        detail=(
            "behavior release target is not configured; override "
            "get_behavior_release_target or run the gate via the eval_regression CLI"
        ),
    )


def _agent_out(row: Agent) -> AgentOut:
    return AgentOut(
        id=row.id,
        name=row.name,
        graph_template=row.graph_template,
        status=row.status,
        spec=dict(row.spec_json or {}),
        created_at=row.created_at,
    )


def _version_out(row: AgentVersion) -> AgentVersionOut:
    return AgentVersionOut(
        id=row.id,
        agent_id=row.agent_id,
        version=row.version,
        artifact_hash=row.artifact_hash,
        status=row.status,
        parent_hash=row.parent_hash,
        prompt_refs=dict(row.prompt_refs_json or {}),
        spec=dict(row.spec_json or {}),
        created_at=row.created_at,
    )


def _slot_out(row) -> SlotOut:  # noqa: ANN001 - ORM row
    return SlotOut(
        id=row.id,
        agent_id=row.agent_id,
        version_id=row.version_id,
        traffic_pct=row.traffic_pct,
        env=row.env,
    )


@router.post(
    "",
    response_model=AgentCompileResponse,
    summary="Compile an agent.yaml and register it as a behaviour version",
)
async def create_agent(
    payload: AgentCreateRequest,
    principal: Annotated[Principal, Depends(require_permission("agent:write"))],
    session: SessionDep,
) -> AgentCompileResponse:
    settings = get_settings()
    artifact = BehaviorCompiler(settings.repo_root).compile_text(payload.manifest_yaml)

    registry = BehaviorRegistry(session)
    agent, created_agent = await registry.upsert_agent(
        name=artifact.name,
        runtime_spec=artifact.runtime_spec,
        graph_template=artifact.graph_template,
        created_by=principal.user_id,
    )
    status = "production" if payload.publish else "draft"
    version, created_version = await registry.register_version(
        agent, artifact, status=status, promoted_by=principal.user_id
    )
    if payload.publish:
        await SlotService(session).set_slots(agent.id, [(version.id, 100)], env=settings.env)
    await AuditService(session).record(
        action="behavior.compile",
        object_type="agent_version",
        object_id=str(version.id),
        detail={
            "agent": agent.name,
            "artifact_hash": artifact.artifact_hash,
            "created_version": created_version,
        },
    )
    await session.commit()
    return AgentCompileResponse(
        agent=_agent_out(agent),
        version=_version_out(version),
        artifact_hash=artifact.artifact_hash,
        created_agent=created_agent,
        created_version=created_version,
    )


def _slugify(value: str) -> str:
    slug = _SLUG_RE.sub("-", value.lower()).strip("-")
    return slug[:60].strip("-") or "generated-agent"


def _clamp_int(value: Any, *, low: int, high: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _clean_tools(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    tools: list[str] = []
    for item in value:
        name = str(item).strip()
        if name in _SCAFFOLD_TOOLS and name not in tools:
            tools.append(name)
    return tools


def _unknown_tools(value: Any) -> set[str]:
    if not isinstance(value, list):
        return set()
    return {str(item) for item in value if str(item) not in _SCAFFOLD_TOOLS}


def _parse_scaffold_json(text: str) -> dict[str, Any]:
    match = _FENCE_RE.search(text)
    raw = (match.group(1) if match else text).strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValidationError(
            "scaffold reply is not valid JSON", code="scaffold_invalid_json"
        ) from exc
    if not isinstance(data, dict):
        raise ValidationError("scaffold reply must be a JSON object", code="scaffold_invalid_json")
    return data


def _build_scaffold_manifest(
    draft: dict[str, Any], settings: Settings, *, requested_graph: str | None
) -> tuple[str, str, str, list[str]]:
    """Write the drafted system prompt, then return (yaml, name, prompt, notes)."""
    name = _slugify(str(draft.get("name") or "generated-agent"))
    graph = requested_graph or str(draft.get("graph") or "react")
    notes: list[str] = []
    if graph not in _SCAFFOLD_GRAPHS:
        notes.append(f"unknown graph {graph!r}; using 'react'")
        graph = "react"

    system_prompt = str(draft.get("system_prompt") or "").strip()
    if not system_prompt:
        raise ValidationError("scaffold reply has an empty system_prompt", code="scaffold_invalid")
    if len(system_prompt) > _SCAFFOLD_MAX_PROMPT_CHARS:
        system_prompt = system_prompt[:_SCAFFOLD_MAX_PROMPT_CHARS]
        notes.append(f"system prompt truncated to {_SCAFFOLD_MAX_PROMPT_CHARS} characters")

    digest = content_hash(system_prompt)
    prompt_rel = f"prompts/generated/{name}-{digest.split(':', 1)[1][:8]}.system.md"
    prompt_path = settings.repo_root / prompt_rel
    prompt_path.parent.mkdir(parents=True, exist_ok=True)
    prompt_path.write_text(system_prompt, encoding="utf-8")

    allow = _clean_tools(draft.get("tools_allow"))
    deny = _clean_tools(draft.get("tools_deny"))
    unknown = _unknown_tools(draft.get("tools_allow")) | _unknown_tools(draft.get("tools_deny"))
    if unknown:
        notes.append("dropped unknown tools: " + ", ".join(sorted(unknown)))
    allow = [tool for tool in allow if tool not in deny]

    manifest = {
        "apiVersion": "agentforge/v1",
        "kind": "Agent",
        "metadata": {"name": name, "version": "0.1.0"},
        "spec": {
            "graph": graph,
            "model": {
                "alias": str(draft.get("alias") or settings.models__default_alias),
                "fallback": "cheap",
                "max_tokens_budget": _clamp_int(
                    draft.get("max_tokens_budget"), low=1000, high=32000, default=8000
                ),
            },
            "prompts": {"system": f"{prompt_rel}@{digest}"},
            "tools": {"allow": allow, "deny": deny},
            "memory": {"short_term": "summarize_after_8_turns", "long_term": "enabled"},
            "limits": {
                "max_turns": _clamp_int(draft.get("max_turns"), low=1, high=12, default=8),
                "timeout_s": _clamp_int(draft.get("timeout_s"), low=5, high=120, default=60),
            },
        },
    }
    rendered = yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True)
    return rendered, name, system_prompt, notes


@router.post(
    "/scaffold",
    response_model=AgentScaffoldResponse,
    summary="Draft a validated agent.yaml from a natural-language description",
)
async def scaffold_agent(
    payload: AgentScaffoldRequest,
    principal: Annotated[Principal, Depends(require_permission("agent:write"))],
    gateway: ScaffoldGatewayDep,
    session: SessionDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> AgentScaffoldResponse:
    """Generate an agent draft, validate it with the behaviour compiler, and retry once."""
    system_prompt = (settings.repo_root / _SCAFFOLD_PROMPT_PATH).read_text(encoding="utf-8")
    compiler = BehaviorCompiler(settings.repo_root)
    feedback = ""
    last_error = ""
    manifest_yaml = ""
    artifact = None
    name = ""
    generated_prompt = ""
    notes: list[str] = []
    attempts = 0
    while attempts < 2:
        attempts += 1
        user_text = payload.description
        if feedback:
            user_text += (
                "\n\nYour previous reply failed validation:\n"
                f"{feedback}\nReturn corrected JSON only."
            )
        outcome = await gateway.complete(
            [
                ChatMessage(role="system", content=system_prompt),
                ChatMessage(role="user", content=user_text),
            ],
            alias=payload.alias or settings.models__default_alias,
            temperature=0.2,
            max_tokens=1200,
        )
        try:
            draft = _parse_scaffold_json(outcome.text)
            if payload.alias:
                draft["alias"] = payload.alias
            manifest_yaml, name, generated_prompt, notes = _build_scaffold_manifest(
                draft, settings, requested_graph=payload.graph
            )
            artifact = compiler.compile_text(manifest_yaml)
        except ValidationError as exc:
            last_error = exc.message
            feedback = exc.message
            continue
        break

    if artifact is None:
        raise ValidationError(
            "could not generate a valid agent.yaml",
            code="scaffold_failed",
            details={"reason": last_error},
        )

    await AuditService(session).record(
        action="behavior.scaffold",
        object_type="agent",
        detail={"name": name, "artifact_hash": artifact.artifact_hash, "attempts": attempts},
    )
    await session.commit()
    return AgentScaffoldResponse(
        manifest_yaml=manifest_yaml,
        name=name,
        system_prompt=generated_prompt,
        artifact_hash=artifact.artifact_hash,
        attempts=attempts,
        notes=notes,
    )


@router.get("", response_model=Page[AgentOut], summary="List agents (paginated)")
async def list_agents(
    principal: Annotated[Principal, Depends(require_permission("agent:read"))],
    session: SessionDep,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    status: str | None = Query(None),
) -> Page[AgentOut]:
    rows, total = await BehaviorRegistry(session).list_agents(page=page, size=size, status=status)
    return Page[AgentOut](items=[_agent_out(r) for r in rows], total=total, page=page, size=size)


@router.get("/{agent_id}", response_model=AgentOut, summary="Get one agent")
async def get_agent(
    agent_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("agent:read"))],
    session: SessionDep,
) -> AgentOut:
    return _agent_out(await BehaviorRegistry(session).get_agent(agent_id))


@router.get(
    "/{agent_id}/versions",
    response_model=Page[AgentVersionOut],
    summary="List an agent's behaviour versions",
)
async def list_versions(
    agent_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("agent:read"))],
    session: SessionDep,
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
) -> Page[AgentVersionOut]:
    registry = BehaviorRegistry(session)
    await registry.get_agent(agent_id)
    rows = await registry.list_versions(agent_id)
    window = rows[(page - 1) * size : (page - 1) * size + size]
    return Page[AgentVersionOut](
        items=[_version_out(r) for r in window], total=len(rows), page=page, size=size
    )


@router.get(
    "/{agent_id}/versions/{version_id}",
    response_model=AgentVersionOut,
    summary="Get one behaviour version",
)
async def get_version(
    agent_id: uuid.UUID,
    version_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("agent:read"))],
    session: SessionDep,
) -> AgentVersionOut:
    registry = BehaviorRegistry(session)
    await registry.get_agent(agent_id)
    return _version_out(await registry.get_version(version_id))


@router.get(
    "/{agent_id}/diff",
    response_model=DiffResponse,
    summary="Structured diff between two behaviour versions",
)
async def diff(
    agent_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("agent:read"))],
    session: SessionDep,
    from_version: Annotated[uuid.UUID, Query(description="Base version id")],
    to_version: Annotated[uuid.UUID, Query(description="Target version id")],
) -> DiffResponse:
    registry = BehaviorRegistry(session)
    await registry.get_agent(agent_id)
    old = await registry.get_version(from_version)
    new = await registry.get_version(to_version)
    return DiffResponse(**diff_versions(old, new))


@router.post(
    "/{agent_id}/publish",
    response_model=AgentVersionOut,
    summary="Promote a version to staging or production",
)
async def publish(
    agent_id: uuid.UUID,
    payload: PublishRequest,
    principal: Annotated[Principal, Depends(require_permission("behavior:write"))],
    session: SessionDep,
) -> AgentVersionOut:
    registry = BehaviorRegistry(session)
    await registry.get_agent(agent_id)
    version = await registry.promote(
        agent_id, payload.version_id, payload.status, promoted_by=principal.user_id
    )
    await AuditService(session).record(
        action="behavior.publish",
        object_type="agent_version",
        object_id=str(version.id),
        detail={"agent_id": str(agent_id), "status": payload.status},
    )
    await session.commit()
    return _version_out(version)


@router.post(
    "/{agent_id}/rollback",
    response_model=AgentVersionOut,
    summary="Roll an environment back to a previous version (no restart)",
)
async def rollback(
    agent_id: uuid.UUID,
    payload: RollbackRequest,
    principal: Annotated[Principal, Depends(require_permission("behavior:write"))],
    session: SessionDep,
) -> AgentVersionOut:
    registry = BehaviorRegistry(session)
    await registry.get_agent(agent_id)
    version, _ = await SlotService(session).rollback(agent_id, payload.version_id, env=payload.env)
    await AuditService(session).record(
        action="behavior.rollback",
        object_type="agent_version",
        object_id=str(version.id),
        detail={"agent_id": str(agent_id), "env": payload.env, "hash": version.artifact_hash},
    )
    await session.commit()
    return _version_out(version)


@router.post(
    "/{agent_id}/versions/{version_id}/release",
    response_model=ReleaseOut,
    summary="Run the eval gate for a version and promote on success",
)
async def release_version(
    agent_id: uuid.UUID,
    version_id: uuid.UUID,
    payload: ReleaseRequest,
    principal: Annotated[Principal, Depends(require_permission("behavior:write"))],
    session: SessionDep,
    settings: Annotated[Settings, Depends(get_settings)],
    target: Annotated[EvalTarget, Depends(get_behavior_release_target)],
) -> ReleaseOut:
    from app.behavior.release import BehaviorReleaseService

    await BehaviorRegistry(session).get_agent(agent_id)
    service = BehaviorReleaseService(session, settings=settings)
    result = await service.release(
        version_id,
        target=target,
        env=payload.env,
        promote=payload.promote,
        principal_id=str(principal.user_id),
    )
    await session.commit()
    return ReleaseOut(**result.to_dict())


@router.get(
    "/{agent_id}/slots",
    response_model=list[SlotOut],
    summary="List traffic slots",
)
async def list_slots(
    agent_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("agent:read"))],
    session: SessionDep,
    env: str | None = Query(None),
) -> list[SlotOut]:
    await BehaviorRegistry(session).get_agent(agent_id)
    rows = await SlotService(session).list(agent_id, env=env)
    return [_slot_out(r) for r in rows]


@router.put(
    "/{agent_id}/slots",
    response_model=list[SlotOut],
    summary="Replace the traffic slots for an environment",
)
async def set_slots(
    agent_id: uuid.UUID,
    payload: SlotsUpdateRequest,
    principal: Annotated[Principal, Depends(require_permission("behavior:write"))],
    session: SessionDep,
) -> list[SlotOut]:
    await BehaviorRegistry(session).get_agent(agent_id)
    entries = [(entry.version_id, entry.traffic_pct) for entry in payload.slots]
    rows = await SlotService(session).set_slots(agent_id, entries, env=payload.env)
    await AuditService(session).record(
        action="behavior.slots.set",
        object_type="agent",
        object_id=str(agent_id),
        detail={"env": payload.env, "slots": len(entries)},
    )
    await session.commit()
    return [_slot_out(r) for r in rows]
