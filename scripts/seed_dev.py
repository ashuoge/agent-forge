#!/usr/bin/env python
"""Seed development data: a tenant, users, an API key, the model registry and aliases.

Idempotent: re-running updates budgets/aliases rather than duplicating rows.

Usage (from the repository root, with the backend venv active):
    python scripts/seed_dev.py
"""

from __future__ import annotations

import asyncio
import sys
from decimal import Decimal
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.behavior.compiler import BehaviorCompiler  # noqa: E402
from app.behavior.registry import BehaviorRegistry  # noqa: E402
from app.behavior.slots import SlotService  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.context import tenant_id_var  # noqa: E402
from app.core.database import dispose_engine, get_session_factory  # noqa: E402
from app.governance.security import generate_api_key, hash_api_key, hash_password  # noqa: E402
from app.models import (  # noqa: E402
    ApiKey,
    ModelAlias,
    ModelRegistry,
    Tenant,
    ToolAcl,
    ToolRegistry,
    User,
)
from app.models.base import SKIP_TENANT_FILTER  # noqa: E402
from app.tools.builtin import builtin_contracts  # noqa: E402
from sqlalchemy import select  # noqa: E402

DEFAULT_TENANT = "default"
DEV_PASSWORD = "agentforge123"

# unit_price is USD per 1,000 tokens.
MODELS = [
    {
        "name": "qwen2.5-3b-local",
        "provider": "ollama",
        "model_ref": "qwen2.5:3b-instruct",
        "context_window": 32768,
        "unit_price": Decimal(0),
        "capability_tags_json": ["chat", "fast"],
        "status": "production",
    },
    {
        "name": "qwen2.5-7b-local",
        "provider": "ollama",
        "model_ref": "qwen2.5:7b-instruct",
        "context_window": 32768,
        "unit_price": Decimal(0),
        "capability_tags_json": ["chat", "reasoning", "tools"],
        "status": "production",
    },
    {
        "name": "gpt-4o-mini",
        "provider": "openai",
        "model_ref": "gpt-4o-mini",
        "context_window": 128000,
        "unit_price": Decimal("0.000150"),
        "capability_tags_json": ["chat", "tools", "long_context"],
        "status": "production",
    },
]

ALIASES = {
    "cheap": ("ollama", "qwen2.5-3b-local", None),
    "balanced": ("ollama", "qwen2.5-7b-local", "qwen2.5-3b-local"),
    "powerful": ("openai", "gpt-4o-mini", "qwen2.5-7b-local"),
}


async def _get_or_create_tenant(session) -> Tenant:
    existing = (
        await session.execute(
            select(Tenant)
            .where(Tenant.name == DEFAULT_TENANT)
            .execution_options(**{SKIP_TENANT_FILTER: True})
        )
    ).scalar_one_or_none()
    if existing is not None:
        existing.budget_daily = Decimal(5)
        existing.budget_monthly = Decimal(100)
        return existing
    tenant = Tenant(
        name=DEFAULT_TENANT,
        plan="pro",
        budget_daily=Decimal(5),
        budget_monthly=Decimal(100),
    )
    session.add(tenant)
    await session.flush()
    return tenant


async def _ensure_users(session, tenant: Tenant) -> None:
    wanted = [
        ("owner@agentforge.local", "owner"),
        ("dev@agentforge.local", "developer"),
        ("viewer@agentforge.local", "viewer"),
    ]
    for email, role in wanted:
        exists = (
            await session.execute(
                select(User)
                .where(User.email == email, User.tenant_id == tenant.id)
                .execution_options(**{SKIP_TENANT_FILTER: True})
            )
        ).scalar_one_or_none()
        if exists is None:
            session.add(
                User(
                    tenant_id=tenant.id,
                    email=email,
                    password_hash=hash_password(DEV_PASSWORD),
                    role=role,
                    status="active",
                )
            )


async def _ensure_api_key(session, tenant: Tenant) -> str | None:
    # One development key per tenant is enough; only create when none exists yet.
    existing = (
        (
            await session.execute(
                select(ApiKey)
                .where(ApiKey.tenant_id == tenant.id)
                .execution_options(**{SKIP_TENANT_FILTER: True})
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        return None
    raw = generate_api_key()
    session.add(
        ApiKey(
            tenant_id=tenant.id, key_hash=hash_api_key(raw), scopes=["agent:*", "tool:*", "kb:*"]
        )
    )
    return raw


async def _ensure_models(session) -> dict[str, ModelRegistry]:
    catalog: dict[str, ModelRegistry] = {}
    for spec in MODELS:
        model = (
            await session.execute(select(ModelRegistry).where(ModelRegistry.name == spec["name"]))
        ).scalar_one_or_none()
        if model is None:
            model = ModelRegistry(**spec)
            session.add(model)
            await session.flush()
        catalog[spec["name"]] = model
    return catalog


async def _ensure_aliases(session, catalog: dict[str, ModelRegistry]) -> None:
    for alias, (provider, target, fallback) in ALIASES.items():
        existing = (
            await session.execute(select(ModelAlias).where(ModelAlias.name == alias))
        ).scalar_one_or_none()
        target_model = catalog[target]
        fallback_model = catalog.get(fallback) if fallback else None
        if existing is None:
            session.add(
                ModelAlias(
                    name=alias,
                    provider=provider,
                    model_id=target_model.id,
                    fallback_model_id=fallback_model.id if fallback_model else None,
                )
            )
        else:
            existing.provider = provider
            existing.model_id = target_model.id
            existing.fallback_model_id = fallback_model.id if fallback_model else None


async def _ensure_tools(session, tenant: Tenant) -> int:
    """Register the built-in tool catalogue for the default tenant (idempotent)."""
    count = 0
    for contract in builtin_contracts():
        existing = (
            await session.execute(
                select(ToolRegistry)
                .where(ToolRegistry.tenant_id == tenant.id, ToolRegistry.name == contract.name)
                .execution_options(**{SKIP_TENANT_FILTER: True})
            )
        ).scalar_one_or_none()
        if existing is None:
            session.add(
                ToolRegistry(
                    tenant_id=tenant.id,
                    name=contract.name,
                    contract_json=contract.to_json(),
                    endpoint_type=contract.endpoint_type,
                    status="active",
                    risk_level=contract.risk_level,
                )
            )
            count += 1
    return count


async def _ensure_agents(session, tenant: Tenant) -> list[str]:
    """Compile and publish the checked-in agents, then grant their tool ACLs."""
    settings = get_settings()
    tenant_id_var.set(str(tenant.id))
    compiler = BehaviorCompiler(settings.repo_root)
    registry = BehaviorRegistry(session)
    slots = SlotService(session)
    published: list[str] = []
    for relative in ("agents/customer-support/agent.yaml", "agents/multi-agent/agent.yaml"):
        path = settings.repo_root / relative
        if not path.is_file():
            continue
        artifact = compiler.compile_file(path)
        agent, _created = await registry.upsert_agent(
            name=artifact.name,
            runtime_spec=artifact.runtime_spec,
            graph_template=artifact.graph_template,
        )
        version, _created_version = await registry.register_version(
            agent, artifact, status="production"
        )
        await slots.set_slots(agent.id, [(version.id, 100)], env=settings.env)
        await _grant_tool_acl(
            session, tenant, agent.id, list(artifact.runtime_spec.get("tools", []))
        )
        published.append(artifact.name)
    return published


async def _grant_tool_acl(session, tenant: Tenant, agent_id, tool_names: list[str]) -> None:
    for name in tool_names:
        tool = (
            await session.execute(
                select(ToolRegistry)
                .where(ToolRegistry.tenant_id == tenant.id, ToolRegistry.name == name)
                .execution_options(**{SKIP_TENANT_FILTER: True})
            )
        ).scalar_one_or_none()
        if tool is None:
            continue
        grant = (
            await session.execute(
                select(ToolAcl)
                .where(ToolAcl.agent_id == agent_id, ToolAcl.tool_id == tool.id)
                .execution_options(**{SKIP_TENANT_FILTER: True})
            )
        ).scalar_one_or_none()
        if grant is None:
            session.add(
                ToolAcl(tenant_id=tenant.id, agent_id=agent_id, tool_id=tool.id, allowed=True)
            )
        else:
            grant.allowed = True


async def main() -> None:
    factory = get_session_factory()
    async with factory() as session:
        tenant = await _get_or_create_tenant(session)
        await _ensure_users(session, tenant)
        raw_key = await _ensure_api_key(session, tenant)
        catalog = await _ensure_models(session)
        await _ensure_aliases(session, catalog)
        tool_count = await _ensure_tools(session, tenant)
        published = await _ensure_agents(session, tenant)
        await session.commit()

    print("Seed complete.")
    print(f"  tenant      : {DEFAULT_TENANT}")
    print(
        f"  users       : owner@agentforge.local / dev@agentforge.local / viewer@agentforge.local  (password: {DEV_PASSWORD})"
    )
    if raw_key:
        print(f"  api key     : {raw_key}   (store it now; only its hash is kept)")
    else:
        print("  api key     : (already created previously)")
    print(f"  model aliases: {', '.join(ALIASES)}")
    print(f"  tools       : {', '.join(c.name for c in builtin_contracts())}")
    if tool_count:
        print(f"  (registered {tool_count} built-in tools)")
    print(f"  agents      : {', '.join(published) if published else '(none compiled)'}")

    await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
