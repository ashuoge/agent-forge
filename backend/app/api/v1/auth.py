"""Authentication endpoints: login and API-key management."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.exceptions import AuthenticationError
from app.governance.audit import AuditService
from app.governance.auth import CurrentPrincipal, create_access_token, require_permission
from app.governance.security import generate_api_key, hash_api_key, verify_password
from app.models import ApiKey, Tenant, User
from app.models.base import SKIP_TENANT_FILTER
from app.schemas.auth import (
    ApiKeyCreated,
    ApiKeyCreateRequest,
    LoginRequest,
    TokenResponse,
    UserInfo,
)

router = APIRouter()


@router.post("/login", response_model=TokenResponse, summary="Exchange credentials for a JWT")
async def login(
    payload: LoginRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TokenResponse:
    users = (
        (
            await session.execute(
                select(User)
                .where(User.email == payload.email)
                .execution_options(**{SKIP_TENANT_FILTER: True})
            )
        )
        .scalars()
        .all()
    )

    if payload.tenant:
        tenant = (
            await session.execute(
                select(Tenant)
                .where(Tenant.name == payload.tenant)
                .execution_options(**{SKIP_TENANT_FILTER: True})
            )
        ).scalar_one_or_none()
        users = [u for u in users if tenant and u.tenant_id == tenant.id]

    audit = AuditService(session)

    if len(users) != 1:
        # Ambiguous (multi-tenant) or unknown identity: never reveal which. The event is
        # unattributable to a tenant, so it cannot be stored in the tenant-scoped audit
        # trail; the access log still captures the attempt.
        raise AuthenticationError("Invalid credentials", code="invalid_credentials")

    user = users[0]
    if user.status != "active" or not verify_password(payload.password, user.password_hash):
        await audit.record(
            action="auth.login",
            actor_id=user.id,
            result="failure",
            tenant_id=user.tenant_id,
            detail={"reason": "bad_password_or_inactive"},
        )
        await session.commit()
        raise AuthenticationError("Invalid credentials", code="invalid_credentials")

    token, expires_at = create_access_token(user)
    await audit.record(
        action="auth.login",
        actor_id=user.id,
        result="success",
        tenant_id=user.tenant_id,
    )
    await session.commit()

    return TokenResponse(
        access_token=token,
        expires_at=expires_at,
        user=UserInfo(id=user.id, tenant_id=user.tenant_id, email=user.email, role=user.role),
    )


@router.post(
    "/api-keys",
    response_model=ApiKeyCreated,
    status_code=201,
    summary="Create an API key for the caller's tenant",
)
async def create_api_key(
    payload: ApiKeyCreateRequest,
    principal: Annotated[object, Depends(require_permission("admin:write"))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ApiKeyCreated:
    raw = generate_api_key()
    record = ApiKey(
        tenant_id=principal.tenant_id,  # type: ignore[attr-defined]
        key_hash=hash_api_key(raw),
        scopes=payload.scopes,
    )
    session.add(record)
    await session.flush()
    await AuditService(session).record(
        action="auth.api_key.create",
        object_type="api_key",
        object_id=str(record.id),
        tenant_id=principal.tenant_id,  # type: ignore[attr-defined]
        detail={"scopes": payload.scopes},
    )
    await session.commit()
    return ApiKeyCreated(id=record.id, api_key=raw, scopes=payload.scopes)


@router.get("/me", response_model=UserInfo, summary="Current caller identity")
async def me(principal: CurrentPrincipal) -> UserInfo:
    return UserInfo(
        id=principal.user_id or principal.tenant_id,
        tenant_id=principal.tenant_id,
        email=principal.email or "api-key",
        role=principal.role,
    )
