"""P2 behaviour release pipeline tests: impact analysis, eval gates, and slot promotion.

The gate check runs the version's eval suite against an injected target and only promotes
the version into a slot when every declared gate passes. Thresholds live in the suite /
manifest YAML, not in the test or the code.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from app.behavior import BehaviorCompiler, BehaviorRegistry, SlotService, content_hash
from app.behavior.release import BehaviorReleaseService, impact_analysis
from app.core.config import get_settings
from app.core.context import tenant_id_var
from app.core.database import get_session
from app.evals.runner import FunctionTarget
from app.evals.targets import LocalCorpusTarget
from app.evals.types import CaseOutcome
from app.governance.security import hash_password
from app.main import create_app
from app.models import Base, Tenant, User
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

OWNER_EMAIL = "owner@release.example.com"
PASSWORD = "agentforge123"


@pytest.fixture(autouse=True)
def _tenant_context() -> AsyncIterator[None]:
    token = tenant_id_var.set("")
    yield
    tenant_id_var.reset(token)


@pytest.fixture()
async def session_factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


async def _seed_tenant_and_owner(factory) -> dict:
    async with factory() as s:
        tenant = Tenant(
            id=uuid.uuid4(),
            name=f"rel-{uuid.uuid4().hex[:8]}",
            plan="pro",
            budget_daily=Decimal("100"),
            budget_monthly=Decimal("1000"),
        )
        s.add(tenant)
        await s.flush()
        owner = User(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            email=OWNER_EMAIL,
            password_hash=hash_password(PASSWORD),
            role="owner",
        )
        s.add(owner)
        tenant_id_var.set(str(tenant.id))
        await s.commit()
        return {"tenant_id": tenant.id, "owner_id": owner.id, "tenant_name": tenant.name}


def _write_eval_artifacts(root: Path, *, gates: dict | None = None) -> Path:
    """Write a passing dataset + suite under root; return the absolute suite path."""
    (root / "datasets").mkdir(parents=True, exist_ok=True)
    dataset = root / "datasets" / "cases.jsonl"
    dataset.write_text(
        (
            '{"question":"vacation days","expected":"15","relevant_doc_ids":["doc1"],'
            '"candidates":[{"doc_id":"doc1","text":"employees get 15 vacation days","answer":"15"},'
            '{"doc_id":"doc2","text":"the cat is gray"}]}\n'
        ),
        encoding="utf-8",
    )
    gates = gates or {"absolute": {"success_rate": 0.5, "recall_at_5": 0.5}}
    suite = root / "suite.yaml"
    import yaml

    suite.write_text(
        yaml.safe_dump(
            {
                "metadata": {"name": "unit-suite"},
                "spec": {
                    "dataset": str(dataset),
                    "config": {"top_k": 5, "recall_ks": [1, 5]},
                    "gates": gates,
                },
            }
        ),
        encoding="utf-8",
    )
    return suite


def _manifest_text(root: Path, suite_path: Path, *, version: str = "1.0.0") -> str:
    prompt = "You are a helpful support assistant."
    (root / "prompts").mkdir(parents=True, exist_ok=True)
    (root / "prompts" / "system.md").write_text(prompt, encoding="utf-8")
    digest = content_hash(prompt)
    return (
        "apiVersion: agentforge/v1\n"
        "kind: Agent\n"
        "metadata:\n"
        "  name: support\n"
        f"  version: {version}\n"
        "spec:\n"
        "  graph: react\n"
        "  model:\n"
        "    alias: balanced\n"
        "  prompts:\n"
        f"    system: prompts/system.md@{digest}\n"
        "  evaluation:\n"
        f"    suite: {suite_path}\n"
    )


async def _register_version(factory, manifest: str, root: Path, *, status: str = "staging"):
    async with factory() as session:
        artifact = BehaviorCompiler(root).compile_text(manifest)
        registry = BehaviorRegistry(session)
        agent, _ = await registry.upsert_agent(
            name=artifact.name,
            runtime_spec=artifact.runtime_spec,
            graph_template=artifact.graph_template,
        )
        version, _ = await registry.register_version(agent, artifact, status=status)
        await session.commit()
        return agent.id, version.id


# ------------------------------------------------------------------- impact analysis


def test_impact_analysis_detects_capability_changes() -> None:
    old = {"tools": ["a"], "model_alias": "balanced", "max_turns": 4}
    new = {
        "tools": ["a", "b"],
        "model_alias": "fast",
        "max_turns": 4,
        "evaluation": {"suite": "evals/x.yaml"},
    }
    report = impact_analysis(old, new)
    assert "tools" in report.changed
    assert "model" in report.changed
    assert "evaluation" in report.changed
    assert report.suites == ["evals/x.yaml"]


def test_impact_analysis_no_changes() -> None:
    spec = {"tools": ["a"], "model_alias": "balanced"}
    report = impact_analysis(spec, spec)
    assert report.changed == []
    assert "no behaviour changes" in report.summary


# ----------------------------------------------------------------- service: release


async def test_release_passes_gates_and_promotes_to_staging(session_factory, tmp_path):
    await _seed_tenant_and_owner(session_factory)
    suite = _write_eval_artifacts(tmp_path)
    manifest = _manifest_text(tmp_path, suite)
    agent_id, version_id = await _register_version(session_factory, manifest, tmp_path)

    settings = get_settings()
    async with session_factory() as session:
        service = BehaviorReleaseService(session, settings=settings)
        result = await service.release(
            version_id, target=LocalCorpusTarget(top_k=5), env="staging", promote=True
        )
        await session.commit()

    assert result.passed is True
    assert result.promoted is True
    assert result.gate_failures == []
    assert result.metrics.get("success_rate") == 1.0
    assert "promoted to staging" in result.note

    async with session_factory() as session:
        slots = await SlotService(session).list(agent_id, env="staging")
        assert slots and slots[0].version_id == version_id
        assert slots[0].traffic_pct == 100


async def test_release_blocks_promotion_when_gates_fail(session_factory, tmp_path):
    await _seed_tenant_and_owner(session_factory)
    suite = _write_eval_artifacts(tmp_path, gates={"absolute": {"success_rate": 0.99}})
    manifest = _manifest_text(tmp_path, suite)
    agent_id, version_id = await _register_version(session_factory, manifest, tmp_path)

    async def _bad(case):
        return CaseOutcome(
            question=case.question, answer="", refused=True, retrieved_doc_ids=[], trace_id="t"
        )

    settings = get_settings()
    async with session_factory() as session:
        service = BehaviorReleaseService(session, settings=settings)
        result = await service.release(
            str(version_id),
            target=FunctionTarget(fn=_bad),
            env="staging",
            promote=True,
        )
        await session.commit()

    assert result.passed is False
    assert result.promoted is False
    assert result.gate_failures  # non-empty
    assert any("B" in f for f in result.gate_failures)

    async with session_factory() as session:
        slots = await SlotService(session).list(agent_id, env="staging")
        assert slots == []  # nothing promoted


async def test_release_skips_gates_without_suite(session_factory, tmp_path):
    await _seed_tenant_and_owner(session_factory)
    # manifest with no evaluation block
    prompt = "x"
    (tmp_path / "prompts").mkdir(parents=True, exist_ok=True)
    (tmp_path / "prompts" / "system.md").write_text(prompt, encoding="utf-8")
    manifest = (
        "apiVersion: agentforge/v1\nkind: Agent\nmetadata:\n  name: support\n  version: 1.0.0\n"
        "spec:\n  graph: react\n  model:\n    alias: balanced\n  prompts:\n"
        f"    system: prompts/system.md@{content_hash(prompt)}\n"
    )
    _, version_id = await _register_version(session_factory, manifest, tmp_path)

    settings = get_settings()
    async with session_factory() as session:
        service = BehaviorReleaseService(session, settings=settings)
        result = await service.release(version_id, target=LocalCorpusTarget(top_k=5), promote=False)
        await session.commit()

    assert result.passed is True
    assert result.promoted is False
    assert "gates skipped" in result.note


# ----------------------------------------------------------------------- HTTP


@pytest.fixture()
def forge_app(session_factory, monkeypatch):
    """The FastAPI app bound to the throwaway DB; tests can set dependency overrides on it."""
    app = create_app()

    async def _override_get_session():
        async with session_factory() as s:
            try:
                yield s
            except Exception:
                await s.rollback()
                raise

    app.dependency_overrides[get_session] = _override_get_session
    monkeypatch.setattr("app.core.database.get_session_factory", lambda: session_factory)
    return app


@pytest.fixture()
async def api(forge_app) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=forge_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def _login(api: httpx.AsyncClient, tenant_name: str) -> httpx.Response:
    return await api.post(
        "/api/v1/auth/login",
        json={"email": OWNER_EMAIL, "password": PASSWORD, "tenant": tenant_name},
    )


async def test_release_endpoint_returns_501_without_target(api, session_factory, tmp_path):
    seeded = await _seed_tenant_and_owner(session_factory)
    suite = _write_eval_artifacts(tmp_path)
    manifest = _manifest_text(tmp_path, suite)
    agent_id, version_id = await _register_version(session_factory, manifest, tmp_path)

    res = await _login(api, seeded["tenant_name"])
    assert res.status_code == 200, res.text
    token = res.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    out = await api.post(
        f"/api/v1/agents/{agent_id}/versions/{version_id}/release",
        headers=headers,
        json={"promote": True},
    )
    assert out.status_code == 501


async def test_release_endpoint_promotes_with_overridden_target(
    api, forge_app, session_factory, tmp_path
):
    from app.api.v1.agents import get_behavior_release_target

    seeded = await _seed_tenant_and_owner(session_factory)
    suite = _write_eval_artifacts(tmp_path)
    manifest = _manifest_text(tmp_path, suite)
    agent_id, version_id = await _register_version(session_factory, manifest, tmp_path)

    forge_app.dependency_overrides[get_behavior_release_target] = lambda: LocalCorpusTarget(top_k=5)

    res = await _login(api, seeded["tenant_name"])
    token = res.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    out = await api.post(
        f"/api/v1/agents/{agent_id}/versions/{version_id}/release",
        headers=headers,
        json={"promote": True, "env": "staging"},
    )
    assert out.status_code == 200, out.text
    body = out.json()
    assert body["passed"] is True
    assert body["promoted"] is True
    assert body["impact"]["suites"] == [str(suite)]
