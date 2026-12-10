"""M5 multi-agent tests: skills, planner, executor/critic rework, A2A and Agent Cards."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.core.context import tenant_id_var
from app.core.database import get_session
from app.governance.security import hash_password
from app.main import create_app
from app.models import A2aMessage, Agent, Base, Tenant, TraceSpan, User
from app.multiagent.a2a import A2AService
from app.multiagent.critic import Critic
from app.multiagent.executor import StepExecutor
from app.multiagent.graph import build_plan_execute_graph, initial_state
from app.multiagent.planner import Planner
from app.multiagent.skills import SkillRegistry
from app.runtime.spec import AgentSpec
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

OWNER_EMAIL = "owner@multi.io"
PASSWORD = "multi-pass-123"
TENANT_NAME = "multi-test"
TASK = "先查数据 select id from orders 再查制度 报销 然后汇总"


@pytest.fixture(autouse=True)
def _reset_context() -> AsyncIterator[None]:
    tenant_id_var.set("")
    yield
    tenant_id_var.set("")


@pytest.fixture()
async def session_factory() -> AsyncIterator[async_sessionmaker]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest.fixture()
async def api(session_factory, monkeypatch) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()

    async def _override():
        async with session_factory() as s:
            try:
                yield s
            except Exception:
                await s.rollback()
                raise

    app.dependency_overrides[get_session] = _override
    monkeypatch.setattr("app.core.database.get_session_factory", lambda: session_factory)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def _seed_tenant(factory) -> uuid.UUID:
    async with factory() as session:
        tenant = Tenant(
            id=uuid.uuid4(), name=TENANT_NAME, plan="pro", budget_daily=100, budget_monthly=1000
        )
        session.add(tenant)
        await session.flush()
        session.add(
            User(
                id=uuid.uuid4(),
                tenant_id=tenant.id,
                email=OWNER_EMAIL,
                password_hash=hash_password(PASSWORD),
                role="owner",
                status="active",
            )
        )
        tenant_id_var.set(str(tenant.id))
        await session.commit()
        return tenant.id


async def _login(api: httpx.AsyncClient) -> str:
    res = await api.post(
        "/api/v1/auth/login",
        json={"email": OWNER_EMAIL, "password": PASSWORD, "tenant": TENANT_NAME},
    )
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


class _Outcome:
    def __init__(self, output: Any, status: str = "success") -> None:
        self.output = output
        self.status = status
        self.error = None if status == "success" else "failed"


def _tool_runner_calls() -> tuple[Any, list[tuple[str, dict[str, Any]]]]:
    calls: list[tuple[str, dict[str, Any]]] = []

    async def runner(tool: str, args: dict[str, Any]) -> _Outcome:
        calls.append((tool, args))
        if tool == "kb_search":
            return _Outcome(
                {
                    "results": [
                        {
                            "text": "Expense reimbursement limit is 500 USD per trip.",
                            "metadata": {"source": "policy/expenses.md"},
                        }
                    ]
                }
            )
        return _Outcome({"row_count": 3, "rows": [{"id": 1}, {"id": 2}, {"id": 3}]})

    return runner, calls


def _spec() -> AgentSpec:
    return AgentSpec(
        graph_template="plan_execute",
        model_alias="balanced",
        system_prompt="You are a multi-agent assistant.",
        tools=["sql_query", "kb_search"],
        skills=["policy-qa"],
    )


# ------------------------------------------------------------------------ skills


def test_skill_registry_hot_reload(tmp_path: Path) -> None:
    path = tmp_path / "policy-qa.yaml"
    path.write_text(
        """
apiVersion: agentforge/v1
kind: Skill
metadata: {name: policy-qa, version: "1.0.0", description: v1}
spec:
  tools: [kb_search]
  prompt_fragment: cite sources
""",
        encoding="utf-8",
    )
    registry = SkillRegistry(root=tmp_path)
    first = registry.get("policy-qa")
    assert first.version == "1.0.0"
    assert first.tools == ["kb_search"]

    path.write_text(
        """
apiVersion: agentforge/v1
kind: Skill
metadata: {name: policy-qa, version: "2.0.0", description: v2}
spec:
  tools: [kb_search, file_read]
  prompt_fragment: cite every claim
""",
        encoding="utf-8",
    )
    stat = path.stat()
    os.utime(path, (stat.st_atime + 10, stat.st_mtime + 10))
    upgraded = registry.get("policy-qa")
    assert upgraded.version == "2.0.0"
    assert upgraded.tools == ["kb_search", "file_read"]


def test_planner_decomposes_composite_task() -> None:
    skills = SkillRegistry().resolve(["policy-qa"])
    plan = Planner().plan(TASK, spec=_spec(), skills=skills)
    assert len(plan.steps) >= 3
    assert plan.steps[0].kind == "tool"
    assert plan.steps[0].tool == "sql_query"
    assert "select id from orders" in plan.steps[0].args["sql"].lower()
    assert any(step.tool == "kb_search" for step in plan.steps)
    assert plan.steps[-1].kind == "synthesize"
    assert plan.skills == ["policy-qa"]


async def test_executor_critic_rework_adds_citations() -> None:
    runner, calls = _tool_runner_calls()
    plan = Planner().plan(TASK, spec=_spec(), skills=[])
    executor = StepExecutor(tool_runner=runner)
    result = await executor.run(plan)
    assert calls and calls[0][0] == "sql_query"
    assert result.citations
    assert "[1]" not in result.draft

    critic = Critic()
    critique = critic.review(
        task=TASK, draft=result.draft, artifacts=result.artifacts, citations=result.citations
    )
    assert critique.passed is False
    assert "missing_citations" in critique.issues
    assert critique.diff["add"]

    reworked = executor.rework(result.draft, critique, result.citations)
    assert "[1]" in reworked
    assert "Sources:" in reworked
    assert critic.review(
        task=TASK, draft=reworked, artifacts=result.artifacts, citations=result.citations
    ).passed


async def test_plan_execute_graph_records_a2a_and_trace(session_factory) -> None:
    tenant_id = await _seed_tenant(session_factory)
    runner, _calls = _tool_runner_calls()
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(event) -> None:
        events.append((event.type, event.data))

    trace_id = "trace-multi-1"
    async with session_factory() as session:
        tenant_id_var.set(str(tenant_id))
        a2a = A2AService(session, tenant_id=tenant_id, trace_id=trace_id)
        config = {
            "configurable": {
                "spec": _spec(),
                "planner": Planner(),
                "step_executor": StepExecutor(tool_runner=runner, emit=emit),
                "critic": Critic(),
                "skills": SkillRegistry().resolve(["policy-qa"]),
                "a2a": a2a,
                "emit": emit,
                "max_rework": 2,
            }
        }
        graph = build_plan_execute_graph()
        final = await graph.ainvoke(
            initial_state([{"role": "user", "content": TASK}]), config=config
        )
        assert final["status"] == "completed"
        assert final["turns"] >= 3
        assert "[1]" in final["final"]
        assert any(kind == "token" for kind, _ in events)

        messages = (
            (await session.execute(select(A2aMessage).where(A2aMessage.trace_id == trace_id)))
            .scalars()
            .all()
        )
        intents = {row.intent for row in messages}
        assert {"delegate_step", "review_draft", "rework", "final"} <= intents

        spans = (
            (await session.execute(select(TraceSpan).where(TraceSpan.trace_id == trace_id)))
            .scalars()
            .all()
        )
        names = {span.name for span in spans}
        assert "a2a planner->executor" in names
        assert all(span.kind == "agent" for span in spans)


# --------------------------------------------------------------------------- API


async def test_skills_and_agent_cards_api(api, session_factory) -> None:
    tenant_id = await _seed_tenant(session_factory)
    spec = _spec()
    async with session_factory() as session:
        tenant_id_var.set(str(tenant_id))
        session.add(
            Agent(
                tenant_id=tenant_id,
                name="multi-agent",
                spec_json=spec.model_dump(),
                graph_template="plan_execute",
                status="active",
            )
        )
        await session.commit()

    token = await _login(api)
    headers = {"Authorization": f"Bearer {token}"}

    skills = await api.get("/api/v1/skills", headers=headers)
    assert skills.status_code == 200, skills.text
    names = {item["name"] for item in skills.json()["items"]}
    assert {"policy-qa", "data-analysis", "doc-summarize"} <= names

    one = await api.get("/api/v1/skills/policy-qa", headers=headers)
    assert one.status_code == 200
    assert one.json()["version"]

    cards = await api.get("/api/v1/a2a/agents", headers=headers)
    assert cards.status_code == 200, cards.text
    card = next(item for item in cards.json()["items"] if item["name"] == "multi-agent")
    assert card["capabilities"]["streaming"] is True
    assert any(skill["id"] == "policy-qa" for skill in card["skills"])

    single = await api.get("/api/v1/a2a/agents/multi-agent/card", headers=headers)
    assert single.status_code == 200
    assert single.json()["version"] == "draft"

    async with session_factory() as session:
        tenant_id_var.set(str(tenant_id))
        await A2AService(session, tenant_id=tenant_id, trace_id="trace-api").send(
            from_agent="planner",
            to_agent="executor",
            intent="delegate_step",
            payload={"step": {"index": 0}},
        )
        await session.commit()

    replay = await api.get("/api/v1/a2a/traces/trace-api", headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json()["items"][0]["intent"] == "delegate_step"
