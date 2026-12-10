"""Admin console tests: audit trail, members, API keys, budget and agent scaffolding."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from app.api.v1.agents import (
    _build_scaffold_manifest,
    _parse_scaffold_json,
    _slugify,
)
from app.behavior import BehaviorCompiler
from app.core.context import request_id_var, tenant_id_var, user_id_var
from app.core.database import get_session
from app.core.exceptions import ValidationError
from app.governance.security import hash_password
from app.main import create_app
from app.models import ApiKey, AuditLog, Base, Tenant, User
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

OWNER_EMAIL = "owner@admin.example.com"
VIEWER_EMAIL = "viewer@admin.example.com"
PASSWORD = "admin-pw-123"


@pytest.fixture(autouse=True)
def _reset_context() -> AsyncIterator[None]:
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
        s.add(Tenant(id=tenant_id, name="admin-test"))
        await s.flush()
        s.add_all(
            [
                User(
                    tenant_id=tenant_id,
                    email=OWNER_EMAIL,
                    password_hash=hash_password(PASSWORD),
                    role="owner",
                ),
                User(
                    tenant_id=tenant_id,
                    email=VIEWER_EMAIL,
                    password_hash=hash_password(PASSWORD),
                    role="viewer",
                ),
                ApiKey(tenant_id=tenant_id, key_hash="hashed-key", scopes=["agent:read"]),
                AuditLog(tenant_id=tenant_id, action="tool.invoke", result="success"),
                AuditLog(tenant_id=tenant_id, action="tool.invoke", result="failure"),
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
    monkeypatch.setattr("app.core.database.get_session_factory", lambda: session_factory)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def _token(api: httpx.AsyncClient, email: str) -> str:
    res = await api.post(
        "/api/v1/auth/login",
        json={"email": email, "password": PASSWORD, "tenant": "admin-test"},
    )
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


async def test_admin_requires_authentication(api, seeded) -> None:
    res = await api.get("/api/v1/admin/audit")
    assert res.status_code == 401


async def test_viewer_cannot_read_audit(api, seeded) -> None:
    token = await _token(api, VIEWER_EMAIL)
    res = await api.get("/api/v1/admin/audit", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 403


async def test_owner_lists_audit_with_filters(api, seeded) -> None:
    token = await _token(api, OWNER_EMAIL)
    headers = {"Authorization": f"Bearer {token}"}
    res = await api.get("/api/v1/admin/audit", headers=headers)
    assert res.status_code == 200
    # Login writes an audit row too, so there are at least the two seeded entries.
    assert res.json()["total"] >= 2

    failures = await api.get("/api/v1/admin/audit?result=failure", headers=headers)
    assert failures.status_code == 200
    assert [item["result"] for item in failures.json()["items"]] == ["failure"]


async def test_owner_exports_audit_csv(api, seeded) -> None:
    token = await _token(api, OWNER_EMAIL)
    res = await api.get("/api/v1/admin/audit/export", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/csv")
    assert "tool.invoke" in res.text


async def test_owner_lists_members_and_api_keys(api, seeded) -> None:
    token = await _token(api, OWNER_EMAIL)
    headers = {"Authorization": f"Bearer {token}"}
    users = await api.get("/api/v1/admin/users", headers=headers)
    assert users.status_code == 200
    assert {u["email"] for u in users.json()["items"]} == {OWNER_EMAIL, VIEWER_EMAIL}

    keys = await api.get("/api/v1/admin/api-keys", headers=headers)
    assert keys.status_code == 200
    assert keys.json()["items"][0]["scopes"] == ["agent:read"]
    assert "key_hash" not in keys.json()["items"][0]


async def test_owner_updates_member_role(api, seeded) -> None:
    token = await _token(api, OWNER_EMAIL)
    users = await api.get("/api/v1/admin/users", headers={"Authorization": f"Bearer {token}"})
    viewer = next(u for u in users.json()["items"] if u["email"] == VIEWER_EMAIL)
    res = await api.patch(
        f"/api/v1/admin/users/{viewer['id']}",
        json={"role": "developer"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 200
    assert res.json()["role"] == "developer"


async def test_tenant_budget_reports_usage(api, seeded) -> None:
    token = await _token(api, OWNER_EMAIL)
    res = await api.get("/api/v1/admin/tenant", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    body = res.json()
    assert body["tenant"]["name"] == "admin-test"
    assert body["daily"]["period"] == "daily"
    assert body["monthly"]["period"] == "monthly"


# --------------------------------------------------------------- scaffold helpers


def test_scaffold_json_extraction_handles_fences() -> None:
    draft = _parse_scaffold_json('Here you go:\n```json\n{"name": "x", "system_prompt": "hi"}\n```')
    assert draft["name"] == "x"
    with pytest.raises(ValidationError):
        _parse_scaffold_json("not json")


def test_slugify_normalises_names() -> None:
    assert _slugify("Customer Support Agent!") == "customer-support-agent"
    assert _slugify("   ") == "generated-agent"


def test_build_scaffold_manifest_compiles(tmp_path: Path) -> None:
    settings = SimpleNamespace(repo_root=tmp_path, models__default_alias="balanced")
    draft: dict[str, Any] = {
        "name": "Doc Helper",
        "graph": "rag_chat",
        "system_prompt": "Answer only from provided documents and cite sources.",
        "tools_allow": ["kb_search", "not_a_tool"],
        "tools_deny": ["sql_query"],
        "max_turns": 99,
        "timeout_s": 2,
        "max_tokens_budget": 4000,
    }
    manifest_yaml, name, prompt, notes = _build_scaffold_manifest(
        draft, settings, requested_graph=None
    )
    assert name == "doc-helper"
    assert "dropped unknown tools" in " ".join(notes)
    assert "prompts/generated/doc-helper-" in manifest_yaml
    assert "kb_search" in manifest_yaml and "sql_query" in manifest_yaml
    assert "max_turns: 12" in manifest_yaml

    artifact = BehaviorCompiler(tmp_path).compile_text(manifest_yaml)
    assert artifact.name == "doc-helper"
    assert artifact.graph_template == "rag_chat"
    assert artifact.manifest["spec"]["prompts"]["system"].endswith(artifact.prompt_refs["system"])
    # The compiled manifest references exactly the prompt text that was written.
    written = (tmp_path / "prompts").rglob("*.system.md")
    assert any(path.read_text(encoding="utf-8") == prompt for path in written)
