"""Admin-console DTOs: audit trail, tenant members, API keys and budget usage."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, EmailStr, Field


class AuditOut(BaseModel):
    id: uuid.UUID
    actor_id: uuid.UUID | None = None
    action: str
    object_type: str | None = None
    object_id: str | None = None
    result: str
    ip: str | None = None
    request_id: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class AdminUserOut(BaseModel):
    id: uuid.UUID
    email: EmailStr
    role: str
    status: str
    created_at: datetime


class AdminUserUpdate(BaseModel):
    role: Literal["owner", "admin", "developer", "viewer"] | None = None
    status: Literal["active", "disabled"] | None = None


class ApiKeyOut(BaseModel):
    id: uuid.UUID
    scopes: list[str] = Field(default_factory=list)
    last_used_at: datetime | None = None
    created_at: datetime


class TenantOut(BaseModel):
    id: uuid.UUID
    name: str
    plan: str
    budget_daily: Decimal
    budget_monthly: Decimal
    created_at: datetime


class BudgetUsageOut(BaseModel):
    period: str
    budget: Decimal
    used: Decimal
    ratio: float


class TenantBudgetOut(BaseModel):
    tenant: TenantOut
    daily: BudgetUsageOut
    monthly: BudgetUsageOut
