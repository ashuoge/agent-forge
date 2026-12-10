"""Authentication: JWT bearer tokens and API keys, plus RBAC dependencies."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

import jwt
from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.context import tenant_id_var, user_id_var
from app.core.database import get_session
from app.core.exceptions import AuthenticationError, PermissionDenied
from app.governance.rbac import has_permission, permissions_for_role
from app.governance.security import hash_api_key
from app.models import ApiKey, User
from app.models.base import SKIP_TENANT_FILTER

TOKEN_TYPE = "access"


@dataclass
class Principal:
    """The authenticated caller for the current request."""

    tenant_id: uuid.UUID
    kind: Literal["user", "api_key"]
    role: str = "viewer"
    user_id: uuid.UUID | None = None
    email: str | None = None
    scopes: list[str] = field(default_factory=list)

    @property
    def grants(self) -> set[str]:
        if self.kind == "api_key":
            return set(self.scopes)
        return permissions_for_role(self.role)


def _jwt_secret() -> str:
    settings = get_settings()
    if settings.jwt_secret:
        return settings.jwt_secret
    if settings.is_production:
        raise AuthenticationError("JWT secret is not configured", code="auth_not_configured")
    return "dev-insecure-secret-do-not-use-in-production"


def create_access_token(user: User) -> tuple[str, datetime]:
    """Issue a signed access token for ``user``; returns (token, expires_at)."""
    settings = get_settings()
    now = datetime.now(UTC)
    expires_at = now + timedelta(minutes=settings.jwt_expire_minutes)
    payload = {
        "sub": str(user.id),
        "tid": str(user.tenant_id),
        "role": user.role,
        "email": user.email,
        "typ": TOKEN_TYPE,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, _jwt_secret(), algorithm=settings.jwt_algorithm)
    return token, expires_at


def decode_access_token(token: str) -> dict:
    settings = get_settings()
    try:
        payload = jwt.decode(token, _jwt_secret(), algorithms=[settings.jwt_algorithm])
    except jwt.ExpiredSignatureError as exc:
        raise AuthenticationError("Token expired", code="token_expired") from exc
    except jwt.PyJWTError as exc:
        raise AuthenticationError("Invalid token", code="token_invalid") from exc
    if payload.get("typ") != TOKEN_TYPE:
        raise AuthenticationError("Invalid token type", code="token_invalid")
    return payload


async def _principal_from_jwt(token: str) -> Principal:
    payload = decode_access_token(token)
    try:
        tenant_id = uuid.UUID(payload["tid"])
        user_id = uuid.UUID(payload["sub"])
    except (KeyError, ValueError) as exc:
        raise AuthenticationError("Malformed token claims") from exc
    return Principal(
        tenant_id=tenant_id,
        kind="user",
        role=payload.get("role", "viewer"),
        user_id=user_id,
        email=payload.get("email"),
    )


async def _principal_from_api_key(session: AsyncSession, raw_key: str) -> Principal:
    key_hash = hash_api_key(raw_key)
    api_key = (
        await session.execute(
            select(ApiKey)
            .where(ApiKey.key_hash == key_hash)
            .execution_options(**{SKIP_TENANT_FILTER: True})
        )
    ).scalar_one_or_none()
    if api_key is None:
        raise AuthenticationError("Invalid API key", code="api_key_invalid")
    api_key.last_used_at = datetime.now(UTC)
    return Principal(
        tenant_id=api_key.tenant_id,
        kind="api_key",
        role="developer",
        scopes=list(api_key.scopes or []),
    )


async def get_principal(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Principal:
    """FastAPI dependency resolving the caller from JWT bearer or ``X-API-Key``."""
    authorization = request.headers.get("authorization", "")
    api_key_header = request.headers.get("x-api-key")

    if authorization.lower().startswith("bearer "):
        principal = await _principal_from_jwt(authorization[7:].strip())
    elif api_key_header:
        principal = await _principal_from_api_key(session, api_key_header)
    else:
        raise AuthenticationError("Authentication credentials were not provided")

    # Publish the caller into the ambient context (drives ORM tenant filtering + logs).
    tenant_id_var.set(str(principal.tenant_id))
    if principal.user_id:
        user_id_var.set(str(principal.user_id))
    return principal


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def require_permission(permission: str):
    """Dependency factory enforcing a single ``resource:action`` permission."""

    async def _dependency(principal: CurrentPrincipal) -> Principal:
        if not has_permission(principal.grants, permission):
            raise PermissionDenied(f"Missing permission: {permission}")
        return principal

    return _dependency


def require_scope(*permissions: str):
    """Dependency requiring *all* of the given permissions."""

    async def _dependency(principal: CurrentPrincipal) -> Principal:
        missing = [p for p in permissions if not has_permission(principal.grants, p)]
        if missing:
            raise PermissionDenied(f"Missing permission(s): {', '.join(missing)}")
        return principal

    return _dependency
