"""Tool catalogue: registration, discovery, enable/disable and contract storage."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import current_tenant_id
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.models import ToolRegistry
from app.tools.builtin import builtin_contracts, get_builtin
from app.tools.contracts import ToolContract

TOOL_STATUSES = ("active", "disabled")


class ToolRegistryService:
    """Persists tool contracts, scoped to the current tenant by the ORM filter."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_tools(
        self, *, page: int = 1, size: int = 20, status: str | None = None
    ) -> tuple[list[ToolRegistry], int]:
        stmt = select(ToolRegistry)
        count_stmt = select(func.count()).select_from(ToolRegistry)
        if status:
            stmt = stmt.where(ToolRegistry.status == status)
            count_stmt = count_stmt.where(ToolRegistry.status == status)
        total = (await self._session.execute(count_stmt)).scalar_one()
        stmt = stmt.order_by(ToolRegistry.name).offset((page - 1) * size).limit(size)
        rows = (await self._session.execute(stmt)).scalars().all()
        return list(rows), total

    async def get(self, tool_id: uuid.UUID) -> ToolRegistry:
        row = (
            await self._session.execute(select(ToolRegistry).where(ToolRegistry.id == tool_id))
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError("tool not found", details={"tool_id": str(tool_id)})
        return row

    async def get_by_name(self, name: str, *, active_only: bool = True) -> ToolRegistry | None:
        stmt = select(ToolRegistry).where(ToolRegistry.name == name)
        if active_only:
            stmt = stmt.where(ToolRegistry.status == "active")
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def register(
        self,
        contract: ToolContract,
        *,
        tenant_id: uuid.UUID | None = None,
        status: str = "active",
    ) -> ToolRegistry:
        if status not in TOOL_STATUSES:
            raise ValidationError(f"status must be one of {TOOL_STATUSES}")
        existing = await self.get_by_name(contract.name, active_only=False)
        if existing is not None:
            existing.contract_json = contract.to_json()
            existing.endpoint_type = contract.endpoint_type
            existing.risk_level = contract.risk_level
            existing.status = status
            await self._session.flush()
            return existing
        tenant = tenant_id or _as_uuid(current_tenant_id())
        if tenant is None:
            raise ConflictError("cannot register a tool without a tenant context")
        row = ToolRegistry(
            tenant_id=tenant,
            name=contract.name,
            contract_json=contract.to_json(),
            endpoint_type=contract.endpoint_type,
            status=status,
            risk_level=contract.risk_level,
        )
        self._session.add(row)
        await self._session.flush()
        return row

    async def sync_builtins(self) -> list[ToolRegistry]:
        """Ensure every built-in tool exists for the current tenant; returns the catalogue."""
        rows: list[ToolRegistry] = []
        for contract in builtin_contracts():
            rows.append(await self.register(contract))
        return rows

    async def register_external(
        self,
        contract: ToolContract,
        *,
        mcp_config: dict[str, Any],
        status: str = "active",
    ) -> ToolRegistry:
        """Register (or refresh) a tool imported from an external MCP server."""
        if contract.endpoint_type != "mcp":
            raise ValidationError("external tools must use endpoint_type='mcp'")
        row = await self.register(contract, status=status)
        stored = dict(row.contract_json or {})
        stored["endpoint_type"] = "mcp"
        stored["mcp"] = mcp_config
        row.contract_json = stored
        row.endpoint_type = "mcp"
        await self._session.flush()
        return row

    async def delete_by_name(self, name: str) -> bool:
        row = await self.get_by_name(name, active_only=False)
        if row is None:
            return False
        await self._session.delete(row)
        await self._session.flush()
        return True

    async def set_status(self, tool_id: uuid.UUID, status: str) -> ToolRegistry:
        if status not in TOOL_STATUSES:
            raise ValidationError(f"status must be one of {TOOL_STATUSES}")
        row = await self.get(tool_id)
        row.status = status
        await self._session.flush()
        return row

    @staticmethod
    def contract_of(row: ToolRegistry) -> ToolContract:
        return ToolContract.from_json(row.contract_json)

    @staticmethod
    def has_handler(row: ToolRegistry) -> bool:
        if row.endpoint_type == "mcp":
            return bool((row.contract_json or {}).get("mcp"))
        return row.contract_json.get("endpoint_type", "builtin") == "builtin" and (
            get_builtin(row.name) is not None
        )


def _as_uuid(value: Any) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None
