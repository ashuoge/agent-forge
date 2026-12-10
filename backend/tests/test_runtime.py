"""M2 runtime tests: AgentSpec, react graph, executor streaming and session persistence.

Everything runs against an in-memory SQLite database. The model gateway and tool gateway are
replaced with scripted fakes so the react protocol, loop/turn safety valves and the SSE event
sequence can be asserted deterministically without any network access.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.core.config import Settings
from app.core.context import tenant_id_var
from app.core.exceptions import ValidationError
from app.models import Agent, Base, Session, Tenant
from app.runtime.events import SSE_EVENT_TYPES, Event, run_channel
from app.runtime.executor import AgentExecutor
from app.runtime.graph import available_templates, build_graph, react
from app.runtime.session_service import SessionService
from app.runtime.spec import AgentSpec
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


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
        "runtime__default_alias": "balanced",
        "runtime__max_turns": 8,
        "runtime__timeout_s": 5.0,
        "runtime__temperature": 0.2,
        "runtime__loop_threshold": 3,
        "runtime__history_limit": 20,
        "runtime__max_input_chars": 8000,
    }
    base.update(overrides)
    return Settings(**base)


@dataclass
class _Usage:
    prompt_tokens: int = 10
    completion_tokens: int = 5


class FakeGateway:
    """Minimal stand-in for ``ModelGateway`` driven by a script of model messages."""

    def __init__(self, script: list[str]) -> None:
        self._script = list(script)
        self.calls = 0

    async def complete(self, messages, **kwargs):  # noqa: ANN001, ANN003, ARG002
        text = self._script[min(self.calls, len(self._script) - 1)]
        self.calls += 1
        return SimpleNamespace(text=text, usage=_Usage(), cost=Decimal("0.001"))


class FakeToolGateway:
    """Minimal stand-in for ``ToolGateway``; records invocations."""

    registry = None

    def __init__(self, output=None) -> None:  # noqa: ANN001
        self.calls: list[tuple[str, dict]] = []
        self._output = {"ok": True} if output is None else output

    async def invoke(self, name, args, **kwargs):  # noqa: ANN001, ANN003, ARG002
        self.calls.append((name, args))
        return SimpleNamespace(
            tool=name,
            status="success",
            output=self._output,
            error=None,
            latency_ms=1,
            policy_decision="allow",
        )


async def _seed(factory, *, spec: dict | None = None, with_agent: bool = True) -> uuid.UUID:
    async with factory() as session:
        tenant = Tenant(
            id=uuid.uuid4(),
            name=f"t-{uuid.uuid4().hex[:8]}",
            plan="pro",
            budget_daily=Decimal("100"),
            budget_monthly=Decimal("1000"),
        )
        session.add(tenant)
        await session.flush()
        tenant_id_var.set(str(tenant.id))
        agent_id = None
        if with_agent:
            agent = Agent(
                tenant_id=tenant.id,
                name="assistant",
                spec_json=spec or {},
                graph_template="react",
            )
            session.add(agent)
            await session.flush()
            agent_id = agent.id
        record = Session(tenant_id=tenant.id, agent_id=agent_id, status="active")
        session.add(record)
        await session.commit()
        return record.id


# ------------------------------------------------------------------------ pure helpers


def test_parse_action_variants() -> None:
    assert react.parse_action("plain answer").kind == "final"
    assert react.parse_action("plain answer").content == "plain answer"

    tool = react.parse_action('{"action": "tool", "tool": "calc", "args": {"x": 1}}')
    assert tool.kind == "tool"
    assert tool.tool == "calc"
    assert tool.args == {"x": 1}

    final = react.parse_action('{"action": "final", "content": "hi", "thought": "done"}')
    assert final.kind == "final"
    assert final.content == "hi"
    assert final.thought == "done"

    embedded = react.parse_action('Sure: {"action": "final", "content": "ok"}')
    assert embedded.kind == "final"
    assert embedded.content == "ok"


def test_args_digest_is_stable() -> None:
    assert react.args_digest("t", {"a": 1, "b": 2}) == react.args_digest("t", {"b": 2, "a": 1})
    assert react.args_digest("t", {"a": 1}) != react.args_digest("t", {"a": 2})


def test_event_sse_and_channel() -> None:
    frame = Event("token", {"text": "hi"}).to_sse()
    assert frame.startswith("event: token\n")
    assert frame.endswith("\n\n")
    assert '"text": "hi"' in frame
    assert run_channel("abc") == "agentforge:run:abc"
    assert set(SSE_EVENT_TYPES) == {
        "token",
        "thought",
        "tool_call",
        "tool_result",
        "done",
        "error",
    }


def test_agent_spec_defaults_and_validation() -> None:
    spec = AgentSpec.from_dict({"tools": ["calculator"]})
    assert spec.graph_template == "react"
    assert spec.model_alias == "balanced"
    assert spec.tools == ["calculator"]
    assert spec.max_turns == 8
    with pytest.raises(ValueError):
        AgentSpec.from_dict({"graph_template": "does-not-exist"})


def test_build_graph_registry() -> None:
    assert available_templates() == ("plan_execute", "react")
    assert build_graph("plan_execute") is not None
    with pytest.raises(ValidationError):
        build_graph("does-not-exist")


def test_temporal_workflow_registered() -> None:
    from app.runtime.workflow import ACTIVITIES, WORKFLOWS

    assert len(ACTIVITIES) == 4
    assert [w.__name__ for w in WORKFLOWS] == ["AgentRunWorkflow"]


# -------------------------------------------------------------------------- executor


async def test_executor_final_only(session_factory) -> None:
    session_id = await _seed(session_factory, spec={})
    gateway = FakeGateway(['{"action": "final", "content": "hello world"}'])
    async with session_factory() as session:
        row = await SessionService(session).get(session_id)
        executor = AgentExecutor(session, settings=_settings(), gateway=gateway, run_id="run-1")
        events = [
            event
            async for event in executor.stream(session_row=row, user_message="hi", trace_id="t1")
        ]

    types = [event.type for event in events]
    assert types[-1] == "done"
    assert "token" in types
    done = events[-1].data
    assert done["status"] == "completed"
    assert done["final"] == "hello world"
    assert done["engine"] == "inline"
    assert done["tokens"] == 15


async def test_executor_tool_then_final(session_factory) -> None:
    session_id = await _seed(session_factory, spec={"tools": ["calculator"]})
    gateway = FakeGateway(
        [
            '{"action": "tool", "tool": "calculator", "args": {"expression": "2+2"}, '
            '"thought": "compute"}',
            '{"action": "final", "content": "4"}',
        ]
    )
    tools = FakeToolGateway(output={"result": 4})
    async with session_factory() as session:
        row = await SessionService(session).get(session_id)
        executor = AgentExecutor(
            session, settings=_settings(), gateway=gateway, tool_gateway=tools, run_id="run-2"
        )
        events = [
            event
            async for event in executor.stream(
                session_row=row, user_message="what is 2+2", trace_id="t2"
            )
        ]

    types = [event.type for event in events]
    assert types.index("thought") < types.index("tool_call") < types.index("tool_result")
    assert types.index("tool_result") < types.index("token") < types.index("done")
    assert tools.calls == [("calculator", {"expression": "2+2"})]
    assert events[-1].data["status"] == "completed"
    assert events[-1].data["final"] == "4"


async def test_executor_detects_loop(session_factory) -> None:
    session_id = await _seed(session_factory, spec={"tools": ["calculator"]})
    repeat = '{"action": "tool", "tool": "calculator", "args": {"expression": "1+1"}}'
    gateway = FakeGateway([repeat])
    async with session_factory() as session:
        row = await SessionService(session).get(session_id)
        executor = AgentExecutor(
            session,
            settings=_settings(runtime__loop_threshold=3),
            gateway=gateway,
            tool_gateway=FakeToolGateway(),
            run_id="run-3",
        )
        events = [
            event
            async for event in executor.stream(session_row=row, user_message="loop", trace_id="t3")
        ]

    assert events[-1].data["status"] == "loop_detected"
    assert any(event.type == "error" and event.data["code"] == "loop_detected" for event in events)


async def test_executor_stops_at_max_turns(session_factory) -> None:
    session_id = await _seed(session_factory, spec={"tools": ["calculator"], "max_turns": 2})
    gateway = FakeGateway(
        [
            '{"action": "tool", "tool": "calculator", "args": {"expression": "1"}}',
            '{"action": "tool", "tool": "calculator", "args": {"expression": "2"}}',
            '{"action": "tool", "tool": "calculator", "args": {"expression": "3"}}',
        ]
    )
    async with session_factory() as session:
        row = await SessionService(session).get(session_id)
        executor = AgentExecutor(
            session,
            settings=_settings(),
            gateway=gateway,
            tool_gateway=FakeToolGateway(),
            run_id="run-4",
        )
        events = [
            event
            async for event in executor.stream(session_row=row, user_message="many", trace_id="t4")
        ]

    assert events[-1].data["status"] == "max_turns_exceeded"
    assert any(
        event.type == "error" and event.data["code"] == "max_turns_exceeded" for event in events
    )


async def test_executor_blocks_disallowed_tool(session_factory) -> None:
    session_id = await _seed(session_factory, spec={"tools": []})
    gateway = FakeGateway(
        [
            '{"action": "tool", "tool": "calculator", "args": {"expression": "1+1"}}',
            '{"action": "final", "content": "done"}',
        ]
    )
    tools = FakeToolGateway()
    async with session_factory() as session:
        row = await SessionService(session).get(session_id)
        executor = AgentExecutor(
            session, settings=_settings(), gateway=gateway, tool_gateway=tools, run_id="run-5"
        )
        events = [
            event
            async for event in executor.stream(session_row=row, user_message="x", trace_id="t5")
        ]

    results = [event for event in events if event.type == "tool_result"]
    assert len(results) == 1
    assert results[0].data["status"] == "blocked"
    assert results[0].data["error"] == "tool_not_allowed"
    assert tools.calls == []  # the gateway is never reached


async def test_executor_rejects_overlong_input(session_factory) -> None:
    session_id = await _seed(session_factory, spec={})
    async with session_factory() as session:
        row = await SessionService(session).get(session_id)
        executor = AgentExecutor(
            session,
            settings=_settings(runtime__max_input_chars=4),
            gateway=FakeGateway(["x"]),
            run_id="run-6",
        )
        with pytest.raises(ValidationError):
            await executor.run(session_row=row, user_message="too long", trace_id="t6")


async def test_session_persists_transcript_and_resumes(session_factory) -> None:
    session_id = await _seed(session_factory, spec={})
    gateway = FakeGateway(['{"action": "final", "content": "answer"}'])
    async with session_factory() as session:
        service = SessionService(session)
        row = await service.get(session_id)
        executor = AgentExecutor(session, settings=_settings(), gateway=gateway, run_id="run-7")
        result = await executor.run(session_row=row, user_message="question", trace_id="t7")
        await session.commit()

    assert result.status == "completed"
    assert result.final == "answer"

    # A fresh session (simulating a reconnect by id) sees the committed transcript.
    async with session_factory() as session:
        messages = await SessionService(session).messages(session_id)
    assert [m.role for m in messages] == ["user", "assistant"]
    assert messages[0].content == "question"
    assert messages[1].content == "answer"
