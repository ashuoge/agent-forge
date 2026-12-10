"""M0/M8 data-layer tests: the ORM tenant filter must be enforced transparently."""

from __future__ import annotations

import uuid

import pytest
from app.core.context import tenant_id_var
from app.models import Base, Tenant, User
from app.models.base import SKIP_TENANT_FILTER
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest.fixture()
async def session_factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


async def _seed_two_tenants(factory) -> tuple[uuid.UUID, uuid.UUID]:
    tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4()
    async with factory() as s:
        # Skip the filter while seeding across tenants.
        s.add_all(
            [
                Tenant(id=tenant_a, name="A"),
                Tenant(id=tenant_b, name="B"),
            ]
        )
        await s.flush()
        s.add_all(
            [
                User(id=uuid.uuid4(), tenant_id=tenant_a, email="a@x.io", password_hash="h"),
                User(id=uuid.uuid4(), tenant_id=tenant_a, email="a2@x.io", password_hash="h"),
                User(id=uuid.uuid4(), tenant_id=tenant_b, email="b@x.io", password_hash="h"),
            ]
        )
        await s.commit()
    return tenant_a, tenant_b


async def test_tenant_filter_isolates_rows(session_factory) -> None:
    tenant_a, tenant_b = await _seed_two_tenants(session_factory)

    token = tenant_id_var.set(str(tenant_a))
    try:
        async with session_factory() as s:
            result = await s.execute(select(User))
            emails = sorted(u.email for u in result.scalars().all())
        assert emails == ["a2@x.io", "a@x.io"]
    finally:
        tenant_id_var.reset(token)

    token = tenant_id_var.set(str(tenant_b))
    try:
        async with session_factory() as s:
            result = await s.execute(select(User))
            emails = [u.email for u in result.scalars().all()]
        assert emails == ["b@x.io"]
    finally:
        tenant_id_var.reset(token)


async def test_tenant_filter_can_be_skipped_explicitly(session_factory) -> None:
    await _seed_two_tenants(session_factory)
    # Cross-tenant (background job / seed) queries opt out explicitly.
    async with session_factory() as s:
        result = await s.execute(select(User).execution_options(**{SKIP_TENANT_FILTER: True}))
        assert len(result.scalars().all()) == 3


async def test_no_tenant_context_returns_all(session_factory) -> None:
    await _seed_two_tenants(session_factory)
    tenant_id_var.set("")
    async with session_factory() as s:
        result = await s.execute(select(User))
        assert len(result.scalars().all()) == 3
