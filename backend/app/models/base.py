"""Declarative base helpers: tenant scoping, timestamps, and the ORM tenant filter.

Design rule (spec §5): every *business* table carries ``tenant_id`` and is filtered at the
ORM layer via ``with_loader_criteria``. Application code must never hand-write a tenant
predicate. Platform-global tables (``tenants`` itself, the model registry) intentionally do
not inherit :class:`TenantScoped`.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Uuid, event, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column, with_loader_criteria
from sqlalchemy.types import JSON

from app.core.context import current_tenant_id
from app.core.database import Base

# JSONB on Postgres, plain JSON elsewhere (so unit tests can run on SQLite).
JSONType = JSON().with_variant(JSONB, "postgresql")

__all__ = ["Base", "TenantScoped", "TimestampMixin", "JSONType", "SKIP_TENANT_FILTER"]


class TenantScoped(Base):
    """Abstract base for tenant-scoped tables.

    Concrete subclasses get an indexed ``tenant_id`` and are automatically filtered by the
    ``do_orm_execute`` listener installed at import time.
    """

    __abstract__ = True

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("tenants.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )


class TimestampMixin:
    """Adds a server-defaulted ``created_at``."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# Execution-option key used to opt a query out of tenant filtering (e.g. cross-tenant
# background jobs and the seed script). Business request handlers must NOT use it.
SKIP_TENANT_FILTER = "skip_tenant_filter"


def _apply_tenant_filter(execute_state) -> None:
    if not execute_state.is_select:
        return
    if execute_state.execution_options.get(SKIP_TENANT_FILTER):
        return
    raw = current_tenant_id()
    if not raw:
        return
    try:
        tenant_uuid = uuid.UUID(raw)
    except ValueError:
        return
    execute_state.statement = execute_state.statement.options(
        with_loader_criteria(
            TenantScoped,
            lambda cls: cls.tenant_id == tenant_uuid,
            include_aliases=True,
        )
    )


# Registered once, at import of this module (imported by app.models and Alembic).
event.listen(Session, "do_orm_execute", _apply_tenant_filter)
