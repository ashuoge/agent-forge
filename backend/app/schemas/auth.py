"""Auth DTOs."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, EmailStr, Field


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)
    tenant: str | None = Field(
        default=None, description="Disambiguate when an email exists in multiple tenants"
    )


class UserInfo(BaseModel):
    id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    role: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: datetime
    user: UserInfo


class ApiKeyCreateRequest(BaseModel):
    scopes: list[str] = Field(default_factory=lambda: ["agent:*", "tool:*", "kb:*"])


class ApiKeyCreated(BaseModel):
    id: uuid.UUID
    api_key: str = Field(description="Shown only once; only the hash is stored.")
    scopes: list[str]
