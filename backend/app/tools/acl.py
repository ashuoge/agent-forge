"""Tool-level ACL: tenant × agent × tool authorisation, deny by default."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import current_tenant_id
from app.core.exceptions import ConflictError
from app.models import ToolAcl


class ToolAclService:
    """Resolves whether an agent may call a tool; absence of a grant means *denied*."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def is_allowed(self, *, agent_id: uuid.UUID, tool_id: uuid.UUID) -> bool:
        row = (
            await self._session.execute(
                select(ToolAcl).where(ToolAcl.agent_id == agent_id, ToolAcl.tool_id == tool_id)
            )
        ).scalar_one_or_none()
        return bool(row and row.allowed)

    async def grant(
        self, *, agent_id: uuid.UUID, tool_id: uuid.UUID, allowed: bool = True
    ) -> ToolAcl:
        row = (
            await self._session.execute(
                select(ToolAcl).where(ToolAcl.agent_id == agent_id, ToolAcl.tool_id == tool_id)
            )
        ).scalar_one_or_none()
        if row is not None:
            row.allowed = allowed
            await self._session.flush()
            return row
        tenant = _as_uuid(current_tenant_id())
        if tenant is None:
            raise ConflictError("cannot grant tool access without a tenant context")
        row = ToolAcl(tenant_id=tenant, agent_id=agent_id, tool_id=tool_id, allowed=allowed)
        self._session.add(row)
        await self._session.flush()
        return row

    async def list_for_tool(self, tool_id: uuid.UUID) -> list[ToolAcl]:
        rows = (
            (
                await self._session.execute(
                    select(ToolAcl).where(ToolAcl.tool_id == tool_id).order_by(ToolAcl.agent_id)
                )
            )
            .scalars()
            .all()
        )
        return list(rows)

    async def list_for_agent(self, agent_id: uuid.UUID) -> list[ToolAcl]:
        rows = (
            (
                await self._session.execute(
                    select(ToolAcl).where(ToolAcl.agent_id == agent_id).order_by(ToolAcl.tool_id)
                )
            )
            .scalars()
            .all()
        )
        return list(rows)


def _as_uuid(value: Any) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None
