"""Immutable audit trail.

Every write produces an ``audit_logs`` row. The table is append-only at the database
level (see the initial migration), so this service only ever inserts.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import current_tenant_id, current_user_id, request_id_var
from app.models import AuditLog


class AuditService:
    """Records audit entries for the current request context."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(
        self,
        *,
        action: str,
        object_type: str | None = None,
        object_id: str | None = None,
        result: str = "success",
        tenant_id: uuid.UUID | str | None = None,
        actor_id: uuid.UUID | str | None = None,
        ip: str | None = None,
        request_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> AuditLog:
        entry = AuditLog(
            tenant_id=_as_uuid(tenant_id) or _as_uuid(current_tenant_id()),
            actor_id=_as_uuid(actor_id) or _as_uuid(current_user_id()),
            action=action,
            object_type=object_type,
            object_id=object_id,
            result=result,
            ip=ip,
            request_id=request_id or request_id_var.get() or None,
            detail_json=detail or {},
        )
        self._session.add(entry)
        await self._session.flush()
        return entry


def _as_uuid(value: uuid.UUID | str | None) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None
