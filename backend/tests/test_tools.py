"""M3 tool-gateway tests: contracts, built-in tools, policy, scheduling, ACL and MCP.

Everything runs against an in-memory SQLite database; ``respx`` intercepts HTTP so no
external service is needed.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
import respx
from app.core.config import Settings
from app.core.context import tenant_id_var
from app.core.exceptions import NotFoundError, PermissionDenied
from app.models import Agent, AuditLog, Base, Tenant, ToolInvocation
from app.models.base import SKIP_TENANT_FILTER
from app.tools.builtin import BUILTIN_TOOLS, builtin_contracts, get_builtin
from app.tools.context import ToolContext
from app.tools.contracts import ToolContract, ToolExecutionError
from app.tools.gateway import ToolGateway
from app.tools.mcp_client import McpConnection
from app.tools.mcp_server import build_mcp_server
from app.tools.policy import OpaPolicyEngine, PolicyEngine, build_policy_engine
from app.tools.registry import ToolRegistryService
from app.tools.scheduler import CircuitBreaker, ToolScheduler
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

OLLAMA_DIM = 8


@pytest.fixture(autouse=True)
def _tenant_context() -> AsyncIterator[None]:
    token = tenant_id_var.set("")
    yield
    tenant_id_var.reset(token)


@pytest.fixture()
async def session_factory() -> AsyncIterator[async_sessionmaker]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def _settings(**overrides) -> Settings:
    base = {
        "quota__enabled": False,
        "tools__max_retries": 0,
        "tools__backoff_base_s": 0.0,
        "tools__circuit_threshold": 5,
        "tools__circuit_cooldown_s": 10.0,
        "tools__http_allowlist": [],
        "tools__sql_allowlist": [],
        "tools__kb_default_collection": "kb_default",
    }
    base.update(overrides)
    return Settings(**base)


async def _seed(factory) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    async with factory() as s:
        tenant = Tenant(
            id=uuid.uuid4(),
            name=f"t-{uuid.uuid4().hex[:8]}",
            plan="pro",
            budget_daily=Decimal("100"),
            budget_monthly=Decimal("1000"),
        )
        s.add(tenant)
        await s.flush()
        tenant_id_var.set(str(tenant.id))
        rows = await ToolRegistryService(s).sync_builtins()
        await s.commit()
        return tenant.id, {r.name: r.id for r in rows}


def _ctx(settings: Settings, **kwargs) -> ToolContext:
    return ToolContext(settings=settings, **kwargs)


# --------------------------------------------------------------------------- contracts


def test_contract_validation_accepts_and_rejects() -> None:
    contract = get_builtin("calculator").contract
    assert contract.validate_args({"expression": "1+1"}) == []
    assert contract.validate_args({}) != []  # missing required
    assert contract.validate_args({"expression": 5}) != []  # wrong type
    assert contract.validate_args({"expression": "1+1", "extra": 1}) != []  # additionalProperties


def test_builtin_catalogue_has_five_tools() -> None:
    assert set(BUILTIN_TOOLS) == {
        "kb_search",
        "sql_query",
        "http_fetch",
        "file_read",
        "calculator",
    }
    assert len(builtin_contracts()) == 5


def test_contract_roundtrip() -> None:
    contract = get_builtin("sql_query").contract
    restored = ToolContract.from_json(contract.to_json())
    assert restored == contract


# ----------------------------------------------------------------------- builtin tools


async def test_calculator_evaluates_and_blocks_code() -> None:
    run = get_builtin("calculator").run
    ctx = _ctx(_settings())
    assert (await run(ctx, {"expression": "(1 + 2) * 3"}))["result"] == 9
    assert (await run(ctx, {"expression": "sqrt(16)"}))["result"] == 4.0
    with pytest.raises(ToolExecutionError):
        await run(ctx, {"expression": "__import__('os').system('echo hi')"})
    with pytest.raises(ToolExecutionError):
        await run(ctx, {"expression": "1/0"})


async def test_file_read_sandbox(tmp_path) -> None:
    (tmp_path / "notes.txt").write_text("hello", encoding="utf-8")
    (tmp_path.parent / "secret.txt").write_text("nope", encoding="utf-8")
    ctx = _ctx(_settings(tools__file_sandbox_dir=str(tmp_path)))
    run = get_builtin("file_read").run

    result = await run(ctx, {"path": "notes.txt"})
    assert result["content"] == "hello"

    with pytest.raises(ToolExecutionError):
        await run(ctx, {"path": "../secret.txt"})
    with pytest.raises(ToolExecutionError):
        await run(ctx, {"path": "/etc/passwd"})
    with pytest.raises(ToolExecutionError):
        await run(ctx, {"path": "missing.txt"})


@respx.mock
async def test_http_fetch_respects_allowlist() -> None:
    respx.get("https://api.example.com/data").mock(
        return_value=httpx.Response(200, text="payload", headers={"content-type": "text/plain"})
    )
    ctx = _ctx(_settings(tools__http_allowlist=["example.com"]))
    run = get_builtin("http_fetch").run

    result = await run(ctx, {"url": "https://api.example.com/data"})
    assert result["status"] == 200
    assert result["body"] == "payload"

    with pytest.raises(ToolExecutionError):
        await run(ctx, {"url": "https://evil.test/data"})
    with pytest.raises(ToolExecutionError):
        await run(ctx, {"url": "ftp://api.example.com/data"})


async def test_sql_query_guards(session_factory) -> None:
    await _seed(session_factory)
    async with session_factory() as session:
        run = get_builtin("sql_query").run
        allowed = _ctx(_settings(tools__sql_allowlist=["tenants"]), session=session)
        result = await run(allowed, {"sql": "SELECT name FROM tenants", "limit": 10})
        assert result["row_count"] >= 1

        with pytest.raises(ToolExecutionError):
            await run(allowed, {"sql": "DROP TABLE tenants"})
        with pytest.raises(ToolExecutionError):
            await run(allowed, {"sql": "WITH x AS (SELECT 1) DELETE FROM tenants"})
        with pytest.raises(ToolExecutionError):
            await run(allowed, {"sql": "SELECT * FROM users"})  # not allow-listed
        denied = _ctx(_settings(tools__sql_allowlist=[]), session=session)
        with pytest.raises(ToolExecutionError):
            await run(denied, {"sql": "SELECT name FROM tenants"})


async def test_kb_search_requires_rag_services() -> None:
    with pytest.raises(ToolExecutionError):
        await get_builtin("kb_search").run(_ctx(_settings()), {"query": "anything"})


async def test_kb_search_uses_embeddings_and_store() -> None:
    class Store:
        async def query_points(self, **_kwargs):
            class Point:
                score = 0.9
                payload = {"text": "annual leave is 15 days", "doc": "policy.pdf"}

            class Response:
                points = [Point()]

            return Response()

    class Models:
        async def embed(self, texts):  # noqa: ARG002
            return SimpleNamespace(vectors=[[0.0] * OLLAMA_DIM])

    ctx = _ctx(_settings(), models=Models(), qdrant=Store())
    result = await get_builtin("kb_search").run(ctx, {"query": "leave", "top_k": 3})
    assert result["count"] == 1
    assert "15 days" in result["results"][0]["text"]
    assert result["results"][0]["metadata"] == {"doc": "policy.pdf"}


# ---------------------------------------------------------------------------- policy


def test_policy_engine_branches() -> None:
    engine = PolicyEngine()
    settings = _settings(tools__http_allowlist=["example.com"])

    allow = engine.evaluate(tool_name="calculator", args={"expression": "1+1"}, settings=settings)
    assert allow.allow and allow.rule == "default_allow"

    deny_sql = engine.evaluate(
        tool_name="sql_query", args={"sql": "DROP TABLE tenants"}, settings=settings
    )
    assert not deny_sql.allow and deny_sql.rule == "sql_read_only"

    deny_path = engine.evaluate(
        tool_name="file_read", args={"path": "/etc/passwd"}, settings=settings
    )
    assert not deny_path.allow and deny_path.rule == "file_path_guard"

    deny_host = engine.evaluate(
        tool_name="http_fetch", args={"url": "https://evil.test/x"}, settings=settings
    )
    assert not deny_host.allow and deny_host.rule == "http_domain_guard"


# ------------------------------------------------------------------------- scheduler


async def test_scheduler_timeout() -> None:
    scheduler = ToolScheduler(max_retries=0, backoff_base_s=0.0)

    async def slow() -> str:
        import asyncio

        await asyncio.sleep(0.2)
        return "late"

    outcome = await scheduler.run(tool_name="t", timeout_s=0.05, idempotent=True, handler=slow)
    assert outcome.status == "timeout"


async def test_scheduler_retries_only_idempotent() -> None:
    calls = {"n": 0}

    async def flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise ToolExecutionError("boom")
        return "ok"

    idem = ToolScheduler(max_retries=3, backoff_base_s=0.0)
    outcome = await idem.run(tool_name="t", timeout_s=1.0, idempotent=True, handler=flaky)
    assert outcome.status == "success"
    assert outcome.attempts == 3

    calls["n"] = 0
    non_idem = ToolScheduler(max_retries=3, backoff_base_s=0.0)
    outcome2 = await non_idem.run(tool_name="t", timeout_s=1.0, idempotent=False, handler=flaky)
    assert outcome2.attempts == 1
    assert calls["n"] == 1


async def test_scheduler_circuit_opens_after_failures() -> None:
    scheduler = ToolScheduler(max_retries=0, backoff_base_s=0.0, circuit_threshold=2)

    async def always_fail() -> str:
        raise ToolExecutionError("nope")

    first = await scheduler.run(tool_name="t", timeout_s=1.0, idempotent=False, handler=always_fail)
    second = await scheduler.run(
        tool_name="t", timeout_s=1.0, idempotent=False, handler=always_fail
    )
    third = await scheduler.run(tool_name="t", timeout_s=1.0, idempotent=False, handler=always_fail)
    assert first.status == "failed"
    assert second.status == "failed"
    assert third.error == "circuit_open"
    assert third.attempts == 0


def test_circuit_breaker_recovers_after_cooldown() -> None:
    now = {"t": 0.0}
    breaker = CircuitBreaker(threshold=2, cooldown_s=10.0, clock=lambda: now["t"])
    breaker.record_failure("t")
    assert not breaker.is_open("t")
    breaker.record_failure("t")
    assert breaker.is_open("t")
    now["t"] = 5.0
    assert breaker.is_open("t")  # still inside the cooldown window
    now["t"] = 11.0
    assert not breaker.is_open("t")  # cooldown elapsed -> closed again


# --------------------------------------------------------------------------- gateway


async def test_gateway_success_records_invocation_and_audit(session_factory) -> None:
    tenant_id, _ = await _seed(session_factory)
    async with session_factory() as session:
        gateway = ToolGateway(session, settings=_settings())
        result = await gateway.invoke("calculator", {"expression": "2+2"})
        await session.commit()

    assert result.status == "success"
    assert result.output == {"result": 4}

    async with session_factory() as session:
        invocations = (
            (
                await session.execute(
                    select(ToolInvocation).execution_options(**{SKIP_TENANT_FILTER: True})
                )
            )
            .scalars()
            .all()
        )
        audits = (
            (
                await session.execute(
                    select(AuditLog).execution_options(**{SKIP_TENANT_FILTER: True})
                )
            )
            .scalars()
            .all()
        )
    assert len(invocations) == 1
    assert invocations[0].status == "success"
    assert invocations[0].tenant_id == tenant_id
    assert any(a.action == "tool.invoke" for a in audits)


async def test_gateway_invalid_arguments_blocks_handler(session_factory) -> None:
    await _seed(session_factory)
    async with session_factory() as session:
        gateway = ToolGateway(session, settings=_settings())
        result = await gateway.invoke("calculator", {"expression": "1+1", "unexpected": True})
        await session.commit()

    assert result.status == "failed"
    assert result.error == "invalid_arguments"
    assert result.policy_decision == "invalid_arguments"

    async with session_factory() as session:
        row = (
            await session.execute(
                select(ToolInvocation).execution_options(**{SKIP_TENANT_FILTER: True})
            )
        ).scalar_one()
    assert row.status == "failed"
    assert row.error == "invalid_arguments"


async def test_gateway_unknown_tool_is_404(session_factory) -> None:
    await _seed(session_factory)
    async with session_factory() as session:
        gateway = ToolGateway(session, settings=_settings())
        with pytest.raises(NotFoundError):
            await gateway.invoke("does-not-exist", {})


async def test_gateway_acl_denies_and_logs_attempt(session_factory) -> None:
    tenant_id, tools = await _seed(session_factory)
    agent_id = uuid.uuid4()
    async with session_factory() as session:
        session.add(Agent(id=agent_id, tenant_id=tenant_id, name="a1"))
        await session.commit()

    async with session_factory() as session:
        gateway = ToolGateway(session, settings=_settings())
        with pytest.raises(PermissionDenied) as excinfo:
            await gateway.invoke("calculator", {"expression": "1"}, agent_id=agent_id)
        await session.commit()

    assert excinfo.value.http_status == 403
    assert excinfo.value.code == "tool_forbidden"

    async with session_factory() as session:
        row = (
            await session.execute(
                select(ToolInvocation).execution_options(**{SKIP_TENANT_FILTER: True})
            )
        ).scalar_one()
    assert row.status == "blocked"
    assert row.policy_decision == "deny:acl"
    assert row.agent_id == agent_id


async def test_gateway_acl_grant_allows(session_factory) -> None:
    tenant_id, tools = await _seed(session_factory)
    agent_id = uuid.uuid4()
    async with session_factory() as session:
        session.add(Agent(id=agent_id, tenant_id=tenant_id, name="a1"))
        await session.commit()

    async with session_factory() as session:
        gateway = ToolGateway(session, settings=_settings())
        await gateway.acl.grant(agent_id=agent_id, tool_id=tools["calculator"], allowed=True)
        result = await gateway.invoke("calculator", {"expression": "3*3"}, agent_id=agent_id)
        await session.commit()
    assert result.output == {"result": 9}


async def test_gateway_policy_denial_is_403_and_recorded(session_factory) -> None:
    await _seed(session_factory)
    async with session_factory() as session:
        gateway = ToolGateway(session, settings=_settings(tools__http_allowlist=[]))
        with pytest.raises(PermissionDenied) as excinfo:
            await gateway.invoke("http_fetch", {"url": "https://evil.test/x"})
        await session.commit()

    assert excinfo.value.code == "policy_denied"

    async with session_factory() as session:
        row = (
            await session.execute(
                select(ToolInvocation).execution_options(**{SKIP_TENANT_FILTER: True})
            )
        ).scalar_one()
    assert row.status == "blocked"
    assert row.policy_decision == "deny:http_domain_guard"


# -------------------------------------------------------------------------- registry


async def test_registry_sync_and_list(session_factory) -> None:
    await _seed(session_factory)
    async with session_factory() as session:
        service = ToolRegistryService(session)
        rows, total = await service.list_tools(page=1, size=3)
        assert total == 5
        assert len(rows) == 3

        disabled = await service.set_status(rows[0].id, "disabled")
        assert disabled.status == "disabled"
        active_rows, active_total = await service.list_tools(status="active")
        assert active_total == 4


# ------------------------------------------------------------------------------- MCP


async def test_mcp_server_exposes_and_routes_builtins() -> None:
    seen: list[tuple[str, dict]] = []

    async def invoke(name: str, args: dict) -> dict:
        seen.append((name, args))
        return {"status": "success", "output": {"echo": name}}

    server = build_mcp_server(invoke=invoke)
    tools = await server.list_tools()
    assert {t.name for t in tools} == set(BUILTIN_TOOLS)

    result = await server.call_tool("calculator", {"expression": "1+1"})
    assert not result.is_error
    assert seen[0][0] == "calculator"
    assert "calculator" in result.content[0].text


def test_mcp_exposed_schemas_match_contracts() -> None:
    """The MCP-facing parameter names must stay aligned with the tool contracts."""
    expected = {
        "calculator": {"expression"},
        "kb_search": {"query", "top_k", "collection"},
        "sql_query": {"sql", "limit"},
        "http_fetch": {"url", "method"},
        "file_read": {"path"},
    }
    for name, params in expected.items():
        schema = get_builtin(name).contract.input_schema
        assert set(schema["properties"]) == params


# ------------------------------------------------------------------ MCP client + OPA


def test_mcp_connection_encrypts_credentials_at_rest() -> None:
    connection = McpConnection(
        transport="streamable_http",
        url="https://mcp.example.com/mcp",
        headers={"Authorization": "Bearer super-secret"},
        env={"API_KEY": "also-secret"},
    )
    stored = connection.to_storage()
    serialized = json.dumps(stored)
    assert "headers" not in stored and "env" not in stored
    assert "super-secret" not in serialized
    assert "also-secret" not in serialized
    assert stored["headers_encrypted"] and stored["env_encrypted"]

    restored = McpConnection.from_storage(stored)
    assert restored.headers["Authorization"] == "Bearer super-secret"
    assert restored.env["API_KEY"] == "also-secret"


async def test_gateway_dispatches_to_mounted_mcp_tool(session_factory, monkeypatch) -> None:
    await _seed(session_factory)
    contract = ToolContract(
        name="echo__say",
        description="Echo text",
        input_schema={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
        timeout_s=5.0,
        idempotent=False,
        endpoint_type="mcp",
    )
    connection = McpConnection(transport="streamable_http", url="https://mcp.test/mcp")
    async with session_factory() as session:
        await ToolRegistryService(session).register_external(
            contract,
            mcp_config={
                "server": "echo",
                "tool_name": "say",
                "connection": connection.to_storage(),
            },
        )
        await session.commit()

    calls: list[tuple[str, dict]] = []

    async def fake_call(conn: McpConnection, tool_name: str, arguments: dict) -> dict:
        calls.append((tool_name, arguments))
        return {"content": [{"type": "text", "text": "hi"}], "isError": False}

    monkeypatch.setattr("app.tools.gateway.call_mcp_tool", fake_call)
    async with session_factory() as session:
        result = await ToolGateway(session, settings=_settings()).invoke(
            "echo__say", {"text": "hi"}
        )
        await session.commit()

    assert result.status == "success"
    assert result.output["isError"] is False
    assert calls == [("say", {"text": "hi"})]


def test_policy_engine_choice_follows_settings() -> None:
    assert isinstance(build_policy_engine(_settings()), PolicyEngine)
    assert isinstance(
        build_policy_engine(_settings(tools__opa_url="http://opa:8181")), OpaPolicyEngine
    )


@respx.mock
async def test_opa_engine_uses_sidecar_decision() -> None:
    route = respx.post("http://opa.test/v1/data/agentforge/tools/decision").mock(
        return_value=httpx.Response(
            200,
            json={"result": {"allow": False, "rule": "http_domain_guard", "reason": "denied"}},
        )
    )
    engine = OpaPolicyEngine("http://opa.test")
    decision = await engine.evaluate(
        tool_name="http_fetch", args={"url": "https://evil.test"}, settings=_settings()
    )
    assert route.called
    assert decision.source == "opa"
    assert decision.allow is False
    assert decision.rule == "http_domain_guard"


@respx.mock
async def test_opa_engine_falls_back_to_builtin_rules_on_failure() -> None:
    respx.post("http://opa.test/v1/data/agentforge/tools/decision").mock(
        return_value=httpx.Response(503)
    )
    engine = OpaPolicyEngine("http://opa.test")
    decision = await engine.evaluate(
        tool_name="sql_query",
        args={"sql": "DROP TABLE users"},
        settings=_settings(),
    )
    assert decision.source == "builtin_fallback"
    assert decision.allow is False
    assert decision.rule == "sql_read_only"
