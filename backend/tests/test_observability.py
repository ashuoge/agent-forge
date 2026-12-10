"""M7 observability tests: drift detection, cost ledger, tracing, and the APIs."""

from __future__ import annotations

import random
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from app.core.config import Settings
from app.core.context import span_id_var, tenant_id_var, trace_id_var
from app.core.database import get_session
from app.gateway.providers.base import Usage
from app.gateway.service import ModelGateway
from app.governance.security import hash_password
from app.main import create_app
from app.models import Agent, Base, LlmCall, Session, Tenant, User
from app.models.tracing import TraceSpan
from app.observability import drift as drift_mod
from app.observability.cost_ledger import CostLedger
from app.observability.tracing import (
    TraceRecorder,
    configure_tracing,
    gen_ai_attributes,
    otel_enabled,
)
from app.runtime.executor import AgentExecutor
from app.runtime.session_service import SessionService
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

OWNER_EMAIL = "owner@obs.example.com"
ADMIN_EMAIL = "admin@obs.example.com"
VIEWER_EMAIL = "viewer@obs.example.com"
PASSWORD = "secret-123"


# --------------------------------------------------------------------- pure drift


def test_drift_summarize_and_compare() -> None:
    base = [10.0] * 100 + [11.0] * 20  # mean ~10.17, low variance
    cur = [10.0] * 120
    ok = drift_mod.compare("x", base, cur, z_threshold=2.0, min_samples=20, rel_threshold=0.2)
    assert ok.severity == "ok"

    long_cur = [100.0] * 120  # huge mean shift
    critical = drift_mod.compare(
        "query_length", base, long_cur, z_threshold=2.0, min_samples=20, rel_threshold=0.2
    )
    assert critical.severity == "critical"
    assert "longer" in critical.message
    assert critical.z_score > 2.0

    few = drift_mod.compare("x", [1.0], [2.0], min_samples=20)
    assert few.severity == "ok"
    assert "insufficient" in few.message


def test_drift_warn_boundary() -> None:
    base = [10.0, 10.0, 12.0, 8.0] * 10  # std ~1.3
    cur = [13.0] * 40  # shift ~3, z ~2.3, rel_shift ~0.3
    sig = drift_mod.compare("x", base, cur, z_threshold=2.0, min_samples=10, rel_threshold=0.2)
    assert sig.severity in {"warn", "critical"}


def test_drift_detect_all_and_report() -> None:
    rng = random.Random(7)
    base = {
        "query_length": [rng.gauss(20, 3) for _ in range(60)],
        "cost_per_request": [rng.gauss(0.01, 0.001) for _ in range(60)],
    }
    cur = {
        "query_length": [rng.gauss(80, 5) for _ in range(60)],  # drifted
        "cost_per_request": [rng.gauss(0.01, 0.001) for _ in range(60)],
    }
    samples = {k: (base[k], cur[k]) for k in base}
    signals = drift_mod.detect_all(samples, z_threshold=2.0, min_samples=20, rel_threshold=0.2)
    by_name = {s.name: s for s in signals}
    assert by_name["query_length"].severity == "critical"
    assert by_name["cost_per_request"].severity == "ok"
    assert drift_mod.has_critical(signals)
    report = drift_mod.format_report(signals)
    assert "Drift report" in report and "query_length" in report


# --------------------------------------------------------------------- fixtures


@pytest.fixture(autouse=True)
def _reset_context() -> AsyncIterator[None]:
    yield
    tenant_id_var.set("")
    trace_id_var.set("")
    span_id_var.set("")


@pytest.fixture()
async def session_factory() -> AsyncIterator[async_sessionmaker]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


def _settings(**overrides) -> Settings:
    base = {
        "quota__enabled": False,
        "runtime__default_alias": "balanced",
        "runtime__max_turns": 8,
        "runtime__timeout_s": 5.0,
        "runtime__temperature": 0.2,
        "runtime__loop_threshold": 3,
        "runtime__history_limit": 20,
        "runtime__max_input_chars": 8000,
        "memory__long_term_enabled": False,
    }
    base.update(overrides)
    return Settings(**base)


async def _seed_users(factory) -> dict:
    async with factory() as s:
        tenant = Tenant(
            id=uuid.uuid4(),
            name="obs-test",
            plan="pro",
            budget_daily=Decimal("100"),
            budget_monthly=Decimal("1000"),
        )
        s.add(tenant)
        await s.flush()
        for email, role in [
            (OWNER_EMAIL, "owner"),
            (ADMIN_EMAIL, "admin"),
            (VIEWER_EMAIL, "viewer"),
        ]:
            s.add(
                User(
                    id=uuid.uuid4(),
                    tenant_id=tenant.id,
                    email=email,
                    password_hash=hash_password(PASSWORD),
                    role=role,
                )
            )
        tenant_id_var.set(str(tenant.id))
        await s.commit()
        return {"tenant_id": tenant.id}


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


async def _login(api: httpx.AsyncClient, email: str) -> str:
    res = await api.post(
        "/api/v1/auth/login",
        json={"email": email, "password": PASSWORD, "tenant": "obs-test"},
    )
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


# ---------------------------------------------------------------- cost ledger


async def _insert_call(session, *, tenant_id, model="gpt-x", prompt=10, completion=5, cost=0.001):
    session.add(
        LlmCall(
            tenant_id=tenant_id,
            alias="balanced",
            model=model,
            prompt_tokens=prompt,
            completion_tokens=completion,
            cost=Decimal(str(cost)),
            latency_ms=10,
        )
    )


async def test_cost_ledger_totals_and_breakdown(session_factory) -> None:
    tid = uuid.uuid4()
    async with session_factory() as s:
        s.add(Tenant(id=tid, name="c", plan="pro", budget_monthly=Decimal("1000")))
        tenant_id_var.set(str(tid))
        await _insert_call(s, tenant_id=tid, model="a", cost=0.01)
        await _insert_call(s, tenant_id=tid, model="a", cost=0.02)
        await _insert_call(s, tenant_id=tid, model="b", cost=0.05)
        await s.commit()

    async with session_factory() as s:
        tenant_id_var.set(str(tid))
        ledger = CostLedger(s)
        totals = await ledger.totals()
        assert totals["calls"] == 3
        assert Decimal(totals["cost"]) == Decimal("0.08")
        breakdown = await ledger.breakdown("model")
        keys = [b["key"] for b in breakdown]
        assert "a" in keys and "b" in keys
        a = next(b for b in breakdown if b["key"] == "a")
        assert Decimal(a["cost"]) == Decimal("0.03")

        budget = await ledger.budget_usage()
        assert Decimal(budget["budget"]) == Decimal("1000")
        assert Decimal(budget["used"]) == Decimal("0.08")
        assert 0 < budget["ratio"] < 0.01


async def test_cost_ledger_tenant_isolation(session_factory) -> None:
    tid_a = uuid.uuid4()
    tid_b = uuid.uuid4()
    async with session_factory() as s:
        for tid in (tid_a, tid_b):
            s.add(
                Tenant(id=tid, name=f"t-{tid.hex[:4]}", plan="pro", budget_monthly=Decimal("100"))
            )
        tenant_id_var.set(str(tid_a))
        await _insert_call(s, tenant_id=tid_a, model="a", cost=0.1)
        tenant_id_var.set(str(tid_b))
        await _insert_call(s, tenant_id=tid_b, model="b", cost=0.2)
        await s.commit()

    async with session_factory() as s:
        tenant_id_var.set(str(tid_a))
        totals = await CostLedger(s).totals()
        assert totals["calls"] == 1
        assert Decimal(totals["cost"]) == Decimal("0.1")


# ----------------------------------------------------------------- trace recorder


async def test_trace_recorder_persists_span(session_factory) -> None:
    tid = uuid.uuid4()
    async with session_factory() as s:
        s.add(Tenant(id=tid, name="tr", plan="pro", budget_monthly=Decimal("1")))
        tenant_id_var.set(str(tid))
        trace_id_var.set("trace-1")
        rec = TraceRecorder(s)
        root = await rec.record(
            name="agent.run",
            kind="agent",
            trace_id="trace-1",
            span_id="root-1",
            attributes={"k": "v"},
            duration_ms=12,
        )
        child = await rec.record(
            name="gen_ai.chat",
            kind="gen_ai",
            trace_id="trace-1",
            parent_span_id="root-1",
            attributes={"gen_ai.request.model": "x"},
        )
        await s.commit()
        assert root is not None and child is not None

    async with session_factory() as s:
        tenant_id_var.set(str(tid))
        rows = list(
            (await s.execute(select(TraceSpan).where(TraceSpan.trace_id == "trace-1"))).scalars()
        )
        by_id = {r.span_id: r for r in rows}
        assert "root-1" in by_id and by_id["root-1"].kind == "agent"
        assert by_id[list(by_id)[0] if "root-1" not in by_id else "root-1"].duration_ms == 12
        child_row = next(r for r in rows if r.parent_span_id == "root-1")
        assert child_row.kind == "gen_ai"
        assert child_row.attributes["gen_ai.request.model"] == "x"


async def test_trace_recorder_skips_without_context(session_factory) -> None:
    tid = uuid.uuid4()
    async with session_factory() as s:
        s.add(Tenant(id=tid, name="tr2", plan="pro", budget_monthly=Decimal("1")))
        await s.commit()
        # no tenant context
        rec = TraceRecorder(s)
        assert await rec.record(name="x", kind="agent", trace_id="t") is None
        tenant_id_var.set(str(tid))
        # no trace id
        assert await rec.record(name="x", kind="agent", trace_id=None) is None


def test_gen_ai_attributes_standard_keys() -> None:
    attrs = gen_ai_attributes(
        operation="chat", model="m", prompt_tokens=3, completion_tokens=4, finish_reason="stop"
    )
    assert attrs["gen_ai.operation.name"] == "chat"
    assert attrs["gen_ai.request.model"] == "m"
    assert attrs["gen_ai.usage.input_tokens"] == 3
    assert attrs["gen_ai.response.finish_reasons"] == ["stop"]
    # only standard gen_ai.* names are used; custom fields are added by the caller under agentforge.*
    standard_keys = {
        "gen_ai.system",
        "gen_ai.operation.name",
        "gen_ai.request.model",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.response.finish_reasons",
    }
    assert all(k in standard_keys for k in attrs if k.startswith("gen_ai."))
    assert not any(k.startswith("agentforge.") for k in attrs)


def test_configure_tracing_disabled_is_noop() -> None:
    s = _settings()
    assert s.observability__otel_enabled is False
    configure_tracing(s)
    assert otel_enabled() is False


# ----------------------------------------------------------- gateway records span


async def test_gateway_records_gen_ai_span(session_factory) -> None:
    tid = uuid.uuid4()
    async with session_factory() as s:
        s.add(Tenant(id=tid, name="gw", plan="pro", budget_monthly=Decimal("1")))
        tenant_id_var.set(str(tid))
        trace_id_var.set("trace-gw")
        gw = ModelGateway(s, settings=_settings())
        await gw._record_span(
            tenant=tid,
            alias="balanced",
            model="test-model",
            usage=Usage(prompt_tokens=12, completion_tokens=7),
            latency_ms=42,
            cache_hit=False,
            fallback_from=None,
            agent_id=None,
            session_id=None,
            artifact_hash="hash-1",
            trace_id="trace-gw",
            finish_reason="stop",
        )
        await s.commit()

    async with session_factory() as s:
        tenant_id_var.set(str(tid))
        row = (
            await s.execute(select(TraceSpan).where(TraceSpan.trace_id == "trace-gw"))
        ).scalar_one()
        assert row.kind == "gen_ai"
        assert row.attributes["gen_ai.request.model"] == "test-model"
        assert row.attributes["gen_ai.usage.input_tokens"] == 12
        assert row.attributes["agentforge.artifact_hash"] == "hash-1"
        assert row.duration_ms == 42


# ----------------------------------------------------------- executor span wiring


@dataclass
class _Usage:
    prompt_tokens: int = 10
    completion_tokens: int = 5


class FakeGateway:
    def __init__(self, script):
        self._script = list(script)
        self.calls = 0

    async def complete(self, messages, **kwargs):  # noqa: ANN001
        text = self._script[min(self.calls, len(self._script) - 1)]
        self.calls += 1
        return SimpleNamespace(text=text, usage=_Usage(), cost=Decimal("0.001"))


class FakeToolGateway:
    registry = None

    def __init__(self):
        self.calls = []

    async def invoke(self, name, args, **kwargs):  # noqa: ANN001
        self.calls.append((name, args))
        return SimpleNamespace(tool=name, status="success", output={"ok": True}, error=None)


async def _seed_session(factory, *, spec: dict | None = None) -> uuid.UUID:
    async with factory() as s:
        tenant = Tenant(id=uuid.uuid4(), name="exec", plan="pro", budget_monthly=Decimal("1"))
        s.add(tenant)
        await s.flush()
        tenant_id_var.set(str(tenant.id))
        agent = Agent(
            tenant_id=tenant.id, name="assistant", spec_json=spec or {}, graph_template="react"
        )
        s.add(agent)
        await s.flush()
        row = Session(tenant_id=tenant.id, agent_id=agent.id, status="active")
        s.add(row)
        await s.commit()
        return row.id


async def test_executor_records_root_and_tool_spans(session_factory) -> None:
    session_id = await _seed_session(session_factory, spec={"tools": ["calculator"]})
    gateway = FakeGateway(
        [
            '{"action": "tool", "tool": "calculator", "args": {"x": 1}, "thought": "t"}',
            '{"action": "final", "content": "done"}',
        ]
    )
    tools = FakeToolGateway()
    assert trace_id_var.get() == ""
    async with session_factory() as session:
        row = await SessionService(session).get(session_id)
        executor = AgentExecutor(
            session, settings=_settings(), gateway=gateway, tool_gateway=tools, run_id="run-obs"
        )
        async for _ in executor.stream(session_row=row, user_message="hi", trace_id="tr-exec"):
            pass
        await session.commit()
    # context vars are reset after the stream finishes
    assert trace_id_var.get() == ""
    assert span_id_var.get() == ""

    assert tools.calls, "tool was not invoked by the engine"
    async with session_factory() as s:
        rows = list(
            (await s.execute(select(TraceSpan).where(TraceSpan.trace_id == "tr-exec"))).scalars()
        )
        kinds = {r.kind for r in rows}
        assert "agent" in kinds  # root span recorded by executor
        assert "tool" in kinds  # tool span recorded by executor tool_runner
        root = next(r for r in rows if r.kind == "agent")
        tool = next(r for r in rows if r.kind == "tool")
        assert tool.parent_span_id == root.span_id  # tool attaches under root


# ------------------------------------------------------------------- API tests


async def test_observability_cost_and_budget_api(api, session_factory) -> None:
    seeded = await _seed_users(session_factory)
    tid = seeded["tenant_id"]
    async with session_factory() as s:
        tenant_id_var.set(str(tid))
        await _insert_call(s, tenant_id=tid, model="m1", cost=0.03)
        await _insert_call(s, tenant_id=tid, model="m2", cost=0.07)
        await s.commit()

    token = await _login(api, ADMIN_EMAIL)
    h = {"Authorization": f"Bearer {token}"}
    cost = await api.get("/api/v1/observability/cost?dimension=model", headers=h)
    assert cost.status_code == 200, cost.text
    body = cost.json()
    assert body["totals"]["calls"] == 2
    assert Decimal(body["totals"]["cost"]) == Decimal("0.10")
    keys = {b["key"] for b in body["breakdown"]}
    assert keys == {"m1", "m2"}

    budget = await api.get("/api/v1/observability/cost/budget", headers=h)
    assert budget.status_code == 200
    assert "ratio" in budget.json()


async def test_observability_cost_forbidden_for_viewer(api, session_factory) -> None:
    await _seed_users(session_factory)
    token = await _login(api, VIEWER_EMAIL)
    res = await api.get("/api/v1/observability/cost", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 403


async def test_observability_drift_api(api, session_factory) -> None:
    await _seed_users(session_factory)
    token = await _login(api, ADMIN_EMAIL)
    res = await api.post(
        "/api/v1/observability/drift",
        headers={"Authorization": f"Bearer {token}"},
        json={"baseline": {"query_length": [10] * 40}, "current": {"query_length": [90] * 40}},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["has_critical"] is True
    assert any(s["name"] == "query_length" and s["severity"] == "critical" for s in body["signals"])
    assert "Drift report" in body["report"]


async def test_traces_api_lists_and_tree(api, session_factory) -> None:
    seeded = await _seed_users(session_factory)
    tid = seeded["tenant_id"]
    async with session_factory() as s:
        tenant_id_var.set(str(tid))
        trace_id_var.set("tr-api")
        rec = TraceRecorder(s)
        await rec.record(
            name="agent.run",
            kind="agent",
            trace_id="tr-api",
            span_id="r",
            parent_span_id=None,
            attributes={},
        )
        await rec.record(
            name="gen_ai.chat",
            kind="gen_ai",
            trace_id="tr-api",
            parent_span_id="r",
            attributes={"gen_ai.request.model": "m"},
        )
        await s.commit()

    token = await _login(api, ADMIN_EMAIL)
    h = {"Authorization": f"Bearer {token}"}
    listed = await api.get("/api/v1/traces", headers=h)
    assert listed.status_code == 200
    assert any(t["trace_id"] == "tr-api" for t in listed.json())

    detail = await api.get("/api/v1/traces/tr-api", headers=h)
    assert detail.status_code == 200
    tree = detail.json()["tree"]
    assert len(tree) == 1 and tree[0]["span"]["kind"] == "agent"
    assert tree[0]["children"][0]["span"]["kind"] == "gen_ai"

    missing = await api.get("/api/v1/traces/does-not-exist", headers=h)
    assert missing.status_code == 404


async def test_observability_requires_auth(api) -> None:
    assert (await api.get("/api/v1/observability/cost")).status_code == 401
    assert (await api.get("/api/v1/traces")).status_code == 401
