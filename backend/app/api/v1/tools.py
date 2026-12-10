"""M3 tool endpoints: catalogue, enable/disable, invocation test and ACL management."""

from __future__ import annotations

import re
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.exceptions import NotFoundError, UpstreamError, ValidationError
from app.governance.audit import AuditService
from app.governance.auth import Principal, require_permission
from app.models import ToolAcl, ToolRegistry
from app.schemas.common import Page
from app.schemas.tools import (
    McpMountRequest,
    McpMountResponse,
    McpServerOut,
    McpUnmountResponse,
    ToolAclOut,
    ToolAclSetRequest,
    ToolOut,
    ToolStatusUpdate,
    ToolTestRequest,
    ToolTestResponse,
)
from app.tools.contracts import ToolContract
from app.tools.gateway import ToolGateway
from app.tools.mcp_client import McpConnection, discover_mcp_tools

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _to_out(row: ToolRegistry) -> ToolOut:
    contract = ToolContract.from_json(row.contract_json)
    return ToolOut(
        id=row.id,
        name=row.name,
        description=contract.description,
        risk_level=row.risk_level,
        status=row.status,
        endpoint_type=row.endpoint_type,
        version=contract.version,
        timeout_s=contract.timeout_s,
        idempotent=contract.idempotent,
        required_permission=contract.required_permission,
        input_schema=contract.input_schema,
        mcp_server=((row.contract_json or {}).get("mcp") or {}).get("server"),
    )


def _mcp_tool_name(server: str, tool: str, *, prefix: bool) -> str:
    raw = f"{server}__{tool}" if prefix else tool
    return re.sub(r"[^A-Za-z0-9_-]", "_", raw)[:80]


def _acl_out(row: ToolAcl) -> ToolAclOut:
    return ToolAclOut(id=row.id, agent_id=row.agent_id, tool_id=row.tool_id, allowed=row.allowed)


@router.get("", response_model=Page[ToolOut], summary="List tools (paginated)")
async def list_tools(
    principal: Annotated[Principal, Depends(require_permission("tool:read"))],
    session: SessionDep,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    status: str | None = Query(None),
) -> Page[ToolOut]:
    gateway = ToolGateway(session)
    rows, total = await gateway.registry.list_tools(page=page, size=size, status=status)
    return Page[ToolOut](items=[_to_out(r) for r in rows], total=total, page=page, size=size)


@router.post(
    "/sync",
    response_model=list[ToolOut],
    summary="Register/refresh the built-in tool catalogue",
)
async def sync_tools(
    principal: Annotated[Principal, Depends(require_permission("tool:write"))],
    session: SessionDep,
) -> list[ToolOut]:
    rows = await ToolGateway(session).registry.sync_builtins()
    await AuditService(session).record(
        action="tool.sync", object_type="tool_registry", detail={"count": len(rows)}
    )
    await session.commit()
    return [_to_out(r) for r in rows]


@router.get("/mcp", response_model=list[McpServerOut], summary="List mounted MCP servers")
async def list_mcp_servers(
    principal: Annotated[Principal, Depends(require_permission("tool:read"))],
    session: SessionDep,
) -> list[McpServerOut]:
    rows, _ = await ToolGateway(session).registry.list_tools(page=1, size=1000)
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        config = (row.contract_json or {}).get("mcp")
        if row.endpoint_type != "mcp" or not config:
            continue
        server = str(config.get("server") or "unknown")
        entry = grouped.setdefault(
            server,
            {
                "transport": (config.get("connection") or {}).get("transport", "unknown"),
                "tool_count": 0,
            },
        )
        entry["tool_count"] += 1
    return [
        McpServerOut(
            server=server,
            transport=str(entry["transport"]),
            tool_count=int(entry["tool_count"]),
        )
        for server, entry in sorted(grouped.items())
    ]


@router.post(
    "/mcp/mount",
    response_model=McpMountResponse,
    summary="Mount an external MCP server and import its tools",
)
async def mount_mcp_server(
    payload: McpMountRequest,
    principal: Annotated[Principal, Depends(require_permission("tool:write"))],
    session: SessionDep,
) -> McpMountResponse:
    try:
        connection = McpConnection(
            transport=payload.transport,
            timeout_s=payload.timeout_s,
            command=payload.command,
            args=tuple(payload.args),
            cwd=payload.cwd,
            env=payload.env,
            url=payload.url,
            headers=payload.headers,
        )
    except ValueError as exc:
        raise ValidationError(str(exc), code="invalid_mcp_connection") from exc

    try:
        discovered = await discover_mcp_tools(connection)
    except Exception as exc:  # boundary: any client/transport failure becomes 502
        raise UpstreamError(
            f"MCP server {payload.server!r} is unreachable",
            code="mcp_unreachable",
            details={"error": str(exc)},
        ) from exc
    if not discovered:
        raise ValidationError(
            "MCP server exposes no tools", code="mcp_no_tools", details={"server": payload.server}
        )

    registry = ToolGateway(session).registry
    config = {
        "server": payload.server,
        "connection": connection.to_storage(),
    }
    imported: list[ToolOut] = []
    for info in discovered:
        name = _mcp_tool_name(payload.server, info.name, prefix=payload.prefix)
        existing = await registry.get_by_name(name, active_only=False)
        if existing is not None:
            existing_config = (existing.contract_json or {}).get("mcp") or {}
            if existing.endpoint_type != "mcp" or existing_config.get("server") != payload.server:
                raise ValidationError(
                    f"tool name {name!r} is already taken",
                    code="mcp_tool_conflict",
                    details={"tool": name},
                )
        contract = ToolContract(
            name=name,
            description=info.description or f"MCP tool {info.name} from {payload.server}",
            input_schema=info.input_schema,
            output_schema=info.output_schema or {},
            timeout_s=payload.timeout_s,
            idempotent=False,
            risk_level=payload.risk_level,
            endpoint_type="mcp",
        )
        row = await registry.register_external(
            contract,
            mcp_config={**config, "tool_name": info.name},
        )
        imported.append(_to_out(row))

    await AuditService(session).record(
        action="tool.mcp.mount",
        object_type="tool_server",
        object_id=payload.server,
        detail={
            "server": payload.server,
            "transport": payload.transport,
            "tools": [tool.name for tool in imported],
        },
    )
    await session.commit()
    return McpMountResponse(server=payload.server, tools=imported)


@router.delete(
    "/mcp/{server}",
    response_model=McpUnmountResponse,
    summary="Unmount an MCP server and remove its imported tools",
)
async def unmount_mcp_server(
    server: str,
    principal: Annotated[Principal, Depends(require_permission("tool:write"))],
    session: SessionDep,
) -> McpUnmountResponse:
    registry = ToolGateway(session).registry
    rows, _ = await registry.list_tools(page=1, size=1000)
    targets = [
        row
        for row in rows
        if row.endpoint_type == "mcp"
        and ((row.contract_json or {}).get("mcp") or {}).get("server") == server
    ]
    if not targets:
        raise NotFoundError(f"MCP server {server!r} is not mounted", code="mcp_not_mounted")
    for row in targets:
        await session.delete(row)
    await AuditService(session).record(
        action="tool.mcp.unmount",
        object_type="tool_server",
        object_id=server,
        detail={"server": server, "deleted": len(targets)},
    )
    await session.commit()
    return McpUnmountResponse(server=server, deleted=len(targets))


@router.get("/{tool_id}", response_model=ToolOut, summary="Get one tool")
async def get_tool(
    tool_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("tool:read"))],
    session: SessionDep,
) -> ToolOut:
    return _to_out(await ToolGateway(session).registry.get(tool_id))


@router.patch("/{tool_id}", response_model=ToolOut, summary="Enable or disable a tool")
async def update_tool(
    tool_id: uuid.UUID,
    payload: ToolStatusUpdate,
    principal: Annotated[Principal, Depends(require_permission("tool:write"))],
    session: SessionDep,
) -> ToolOut:
    row = await ToolGateway(session).registry.set_status(tool_id, payload.status)
    await AuditService(session).record(
        action="tool.status",
        object_type="tool",
        object_id=str(row.id),
        detail={"status": row.status},
    )
    await session.commit()
    return _to_out(row)


@router.post("/{tool_id}/test", response_model=ToolTestResponse, summary="Invoke a tool")
async def test_tool(
    tool_id: uuid.UUID,
    payload: ToolTestRequest,
    principal: Annotated[Principal, Depends(require_permission("tool:write"))],
    session: SessionDep,
) -> ToolTestResponse:
    gateway = ToolGateway(session)
    row = await gateway.registry.get(tool_id)
    result = await gateway.invoke(row.name, payload.args, agent_id=payload.agent_id)
    await session.commit()
    return ToolTestResponse(
        tool=result.tool,
        status=result.status,
        output=result.output,
        error=result.error,
        latency_ms=result.latency_ms,
        policy_decision=result.policy_decision,
    )


@router.get("/{tool_id}/acl", response_model=list[ToolAclOut], summary="List tool ACL grants")
async def list_acl(
    tool_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("tool:read"))],
    session: SessionDep,
) -> list[ToolAclOut]:
    gateway = ToolGateway(session)
    await gateway.registry.get(tool_id)
    return [_acl_out(r) for r in await gateway.acl.list_for_tool(tool_id)]


@router.put("/{tool_id}/acl", response_model=ToolAclOut, summary="Grant/revoke agent access")
async def set_acl(
    tool_id: uuid.UUID,
    payload: ToolAclSetRequest,
    principal: Annotated[Principal, Depends(require_permission("tool:write"))],
    session: SessionDep,
) -> ToolAclOut:
    gateway = ToolGateway(session)
    await gateway.registry.get(tool_id)
    row = await gateway.acl.grant(
        agent_id=payload.agent_id, tool_id=tool_id, allowed=payload.allowed
    )
    await AuditService(session).record(
        action="tool.acl.set",
        object_type="tool",
        object_id=str(tool_id),
        detail={"agent_id": str(payload.agent_id), "allowed": payload.allowed},
    )
    await session.commit()
    return _acl_out(row)
