"""M8 governance tests: JWT/API-key auth, RBAC, and immutable audit trail.

The auth surface depends on a database, so these tests bind the app to a throwaway
in-memory SQLite engine: the ``get_session`` dependency is overridden and the session
factory used by ``AuditMiddleware`` is monkeypatched to the same engine.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from app.core.context import request_id_var, tenant_id_var, user_id_var
from app.core.database import get_session
from app.governance.security import hash_password
from app.main import create_app
from app.models import AuditLog, Base, Tenant, User
from app.models.base import SKIP_TENANT_FILTER
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

OWNER_EMAIL = "owner@example.com"
VIEWER_EMAIL = "viewer@example.com"
PASSWORD = "s3cret-pw"


@pytest.fixture(autouse=True)
def _reset_context() -> AsyncIterator[None]:
    # Starlette runs the app in the test's task, so contextvars set by auth leak out.
    yield
    request_id_var.set("")
    tenant_id_var.set("")
    user_id_var.set("")


@pytest.fixture()
async def session_factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest.fixture()
async def seeded(session_factory) -> dict[str, uuid.UUID]:
    tenant_id = uuid.uuid4()
    async with session_factory() as s:
        s.add(Tenant(id=tenant_id, name="auth-test"))
        await s.flush()
        s.add_all(
            [
                User(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    email=OWNER_EMAIL,
                    password_hash=hash_password(PASSWORD),
                    role="owner",
                ),
                User(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    email=VIEWER_EMAIL,
                    password_hash=hash_password(PASSWORD),
                    role="viewer",
                ),
            ]
        )
        await s.commit()
    return {"tenant_id": tenant_id}


@pytest.fixture()
async def api(session_factory, monkeypatch) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()

    async def _override_get_session() -> AsyncIterator:
        async with session_factory() as s:
            try:
                yield s
            except Exception:
                await s.rollback()
                raise

    app.dependency_overrides[get_session] = _override_get_session
    # AuditMiddleware resolves this lazily via ``app.core.database``.
    monkeypatch.setattr("app.core.database.get_session_factory", lambda: session_factory)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def _login(api: httpx.AsyncClient, email: str, password: str = PASSWORD) -> httpx.Response:
    return await api.post(
        "/api/v1/auth/login", json={"email": email, "password": password, "tenant": "auth-test"}
    )


async def _audit_rows(factory, action: str | None = None) -> list[AuditLog]:
    async with factory() as s:
        stmt = select(AuditLog).execution_options(**{SKIP_TENANT_FILTER: True})
        if action is not None:
            stmt = stmt.where(AuditLog.action == action)
        return list((await s.execute(stmt)).scalars().all())


async def test_login_success_returns_jwt(api, seeded) -> None:
    res = await _login(api, OWNER_EMAIL)
    assert res.status_code == 200
    body = res.json()
    assert body["access_token"]
    assert body["token_type"] == "bearer"
    assert body["user"]["email"] == OWNER_EMAIL
    assert body["user"]["role"] == "owner"


async def test_login_wrong_password_rejected(api, seeded) -> None:
    res = await _login(api, OWNER_EMAIL, password="wrong")
    assert res.status_code == 401
    assert res.json()["code"] == "invalid_credentials"


async def test_login_unknown_user_rejected(api, seeded) -> None:
    res = await _login(api, "nobody@example.com")
    assert res.status_code == 401
    assert res.json()["code"] == "invalid_credentials"


async def test_me_requires_authentication(api, seeded) -> None:
    res = await api.get("/api/v1/auth/me")
    assert res.status_code == 401
    assert res.json()["code"] == "unauthenticated"


async def test_me_with_jwt_returns_identity(api, seeded) -> None:
    token = (await _login(api, OWNER_EMAIL)).json()["access_token"]
    res = await api.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    assert res.json()["email"] == OWNER_EMAIL


async def test_viewer_cannot_create_api_key(api, seeded) -> None:
    token = (await _login(api, VIEWER_EMAIL)).json()["access_token"]
    res = await api.post(
        "/api/v1/auth/api-keys",
        json={"scopes": ["agent:*"]},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 403
    assert res.json()["code"] == "permission_denied"


async def test_api_key_authenticates_following_requests(api, seeded) -> None:
    token = (await _login(api, OWNER_EMAIL)).json()["access_token"]
    created = await api.post(
        "/api/v1/auth/api-keys",
        json={"scopes": ["agent:read"]},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert created.status_code == 201
    raw_key = created.json()["api_key"]
    assert raw_key.startswith("af_")

    me = await api.get("/api/v1/auth/me", headers={"X-API-Key": raw_key})
    assert me.status_code == 200
    assert me.json()["tenant_id"] == str(seeded["tenant_id"])


async def test_successful_login_is_audited(api, session_factory, seeded) -> None:
    await _login(api, OWNER_EMAIL)
    rows = await _audit_rows(session_factory, action="auth.login")
    assert any(r.result == "success" for r in rows)
    assert all(r.tenant_id == seeded["tenant_id"] for r in rows)


async def test_failed_login_is_audited_without_leaking_cause(api, session_factory, seeded) -> None:
    await _login(api, OWNER_EMAIL, password="wrong")
    rows = await _audit_rows(session_factory, action="auth.login")
    assert rows and rows[-1].result == "failure"
    assert rows[-1].detail_json["reason"] == "bad_password_or_inactive"


async def test_mutating_request_writes_baseline_audit_row(api, session_factory, seeded) -> None:
    token = (await _login(api, OWNER_EMAIL)).json()["access_token"]
    await api.post(
        "/api/v1/auth/api-keys",
        json={"scopes": ["agent:read"]},
        headers={"Authorization": f"Bearer {token}"},
    )
    # The handler records the domain event; the middleware records the raw HTTP write.
    assert await _audit_rows(session_factory, action="auth.api_key.create")
    http_rows = await _audit_rows(session_factory, action="http:post")
    assert http_rows and http_rows[0].object_id == "/api/v1/auth/api-keys"
    assert http_rows[0].result == "success"


async def test_audit_row_records_request_id(api, session_factory, seeded) -> None:
    token = (await _login(api, OWNER_EMAIL)).json()["access_token"]
    await api.post(
        "/api/v1/auth/api-keys",
        json={"scopes": ["agent:read"]},
        headers={"Authorization": f"Bearer {token}", "X-Request-ID": "trace-42"},
    )
    rows = await _audit_rows(session_factory, action="http:post")
    assert rows[0].request_id == "trace-42"
