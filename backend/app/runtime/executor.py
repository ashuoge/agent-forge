"""The agent executor: turns a user message into a stream of SSE events and a transcript.

The executor is the only place that knows how to combine the model gateway (M1) and the
tool gateway (M3) into a run:

    system + history → react graph → (thought | tool_call | tool_result | token | error) → done

Every model call goes through :class:`~app.gateway.ModelGateway` by *alias* and every tool
call through :class:`~app.tools.gateway.ToolGateway`, so authorisation, policy, validation,
scheduling and audit are never bypassed. The transcript (user + final assistant message) is
persisted so a session can be resumed by id after a disconnect.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.context import span_id_var, trace_id_var
from app.core.exceptions import AgentForgeError, ValidationError
from app.core.logging import get_logger
from app.gateway import ModelGateway
from app.gateway.providers.base import ChatMessage
from app.memory import LayeredBudgeter, LongTermMemory, ShortTermMemory
from app.models import Agent, AgentVersion, Session
from app.runtime.events import Event
from app.runtime.graph import build_graph, react
from app.runtime.session_service import SessionService
from app.runtime.spec import AgentSpec
from app.tools.contracts import ToolContract
from app.tools.gateway import ToolGateway

logger = get_logger("runtime.executor")


@dataclass
class RunResult:
    """Terminal summary of one agent run."""

    session_id: str
    run_id: str
    status: str
    final: str = ""
    turns: int = 0
    tokens: int = 0
    cost: str = "0"
    artifact_hash: str | None = None
    trace_id: str = ""
    engine: str = "inline"

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "run_id": self.run_id,
            "status": self.status,
            "final": self.final,
            "turns": self.turns,
            "tokens": self.tokens,
            "cost": self.cost,
            "artifact_hash": self.artifact_hash,
            "trace_id": self.trace_id,
            "engine": self.engine,
        }


@dataclass
class _Stats:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost: Decimal = Decimal("0")

    def add(self, outcome: Any) -> None:
        usage = getattr(outcome, "usage", None)
        if usage is not None:
            self.prompt_tokens += getattr(usage, "prompt_tokens", 0)
            self.completion_tokens += getattr(usage, "completion_tokens", 0)
        self.cost += getattr(outcome, "cost", Decimal("0")) or Decimal("0")

    @property
    def tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class _Prepared:
    spec: AgentSpec
    artifact_hash: str | None
    messages: list[dict[str, Any]]
    stats: _Stats = field(default_factory=_Stats)
    result: RunResult | None = None
    run_start: float = 0.0
    root_span_id: str = ""
    trim_report: dict[str, Any] = field(default_factory=dict)


class AgentExecutor:
    """Runs one turn of an agent session and streams its events."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        settings: Settings | None = None,
        gateway: Any = None,
        tool_gateway: Any = None,
        run_id: str | None = None,
        engine: str = "inline",
    ) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._gateway = gateway
        self._tools = tool_gateway
        self._run_id = run_id or f"local-{uuid.uuid4().hex}"
        self._engine = engine
        self._service = SessionService(session, settings=self._settings)

    # ------------------------------------------------------------------ public API

    async def run(
        self,
        *,
        session_row: Session,
        user_message: str,
        trace_id: str | None = None,
    ) -> RunResult:
        """Run to completion and return the terminal summary (no streaming)."""
        result: RunResult | None = None
        async for event in self.stream(
            session_row=session_row, user_message=user_message, trace_id=trace_id
        ):
            if event.type == "done":
                result = _result_from(event.data)
        if result is None:  # pragma: no cover - the stream always ends with `done`
            raise ValidationError("agent run produced no result", code="run_incomplete")
        return result

    async def stream(
        self,
        *,
        session_row: Session,
        user_message: str,
        trace_id: str | None = None,
    ) -> AsyncIterator[Event]:
        """Stream the run as SSE events, ending with a terminal ``done`` event."""
        trace_id = trace_id or uuid.uuid4().hex
        root_span_id = uuid.uuid4().hex
        trace_token = trace_id_var.set(trace_id)
        span_token = span_id_var.set(root_span_id)
        run_start = time.perf_counter()
        prepared = await self._prepare(session_row, user_message, trace_id)
        prepared.run_start = run_start
        prepared.root_span_id = root_span_id
        queue: asyncio.Queue[Event | None] = asyncio.Queue()

        async def emit(event: Event) -> None:
            await queue.put(event)

        async def driver() -> None:
            try:
                graph = build_graph(prepared.spec.graph_template)
                if prepared.spec.graph_template == "plan_execute":
                    from app.multiagent import initial_state as multiagent_initial_state

                    initial = multiagent_initial_state(prepared.messages)
                else:
                    initial = react.initial_state(prepared.messages)
                final_state = await asyncio.wait_for(
                    graph.ainvoke(
                        initial,
                        config={
                            "configurable": self._configurable(
                                prepared, emit, trace_id, session_row
                            )
                        },
                    ),
                    timeout=prepared.spec.timeout_s,
                )
                await self._finalise(prepared, session_row, trace_id, final_state, status=None)
            except TimeoutError:
                await emit(
                    Event(
                        "error",
                        {
                            "code": "timeout",
                            "message": f"run exceeded timeout_s={prepared.spec.timeout_s}",
                        },
                    )
                )
                await self._finalise(prepared, session_row, trace_id, None, status="timeout")
            except AgentForgeError as exc:
                await emit(Event("error", {"code": exc.code, "message": exc.message}))
                await self._finalise(
                    prepared, session_row, trace_id, None, status="error", error=exc.code
                )
            except Exception as exc:  # never leak a raw traceback to the stream
                logger.exception("agent run failed")
                await emit(Event("error", {"code": "runtime_error", "message": str(exc)}))
                await self._finalise(
                    prepared, session_row, trace_id, None, status="error", error="runtime_error"
                )
            finally:
                result = prepared.result or _fallback_result(
                    self._run_id, session_row, self._engine
                )
                await emit(Event("done", result.to_dict()))
                await queue.put(None)

        task = asyncio.create_task(driver())
        try:
            while True:
                event = await queue.get()
                if event is None:
                    break
                yield event
        finally:
            await task
            trace_id_var.reset(trace_token)
            span_id_var.reset(span_token)

    # ------------------------------------------------------------------ preparation

    def _short_term(self) -> ShortTermMemory | None:
        """Lazy, best-effort Redis short-term cache (None when disabled/unavailable)."""
        if not self._settings.memory__short_term_enabled:
            return None
        try:
            from app.core.redis import get_redis

            return ShortTermMemory(get_redis(), ttl_s=self._settings.memory__short_term_ttl_s)
        except Exception:  # pragma: no cover - best-effort
            return None

    async def _record_root_span(
        self, prepared: _Prepared, session_row: Session, trace_id: str, status: str
    ) -> None:
        """Persist the root agent.run span (best-effort)."""
        if not prepared.root_span_id:
            return
        try:
            from app.observability.tracing import TraceRecorder

            duration_ms = (
                int((time.perf_counter() - prepared.run_start) * 1000)
                if prepared.run_start
                else None
            )
            await TraceRecorder(self._session).record(
                name=f"agent.run {self._engine}",
                kind="agent",
                trace_id=trace_id,
                span_id=prepared.root_span_id,
                parent_span_id=None,
                attributes={
                    "agentforge.agent_id": str(session_row.agent_id)
                    if session_row.agent_id
                    else None,
                    "agentforge.session_id": str(session_row.id),
                    "agentforge.artifact_hash": prepared.artifact_hash,
                    "agentforge.turns": int(getattr(prepared.result, "turns", 0) or 0),
                    "agentforge.tokens": prepared.stats.tokens,
                    "agentforge.cost": str(prepared.stats.cost),
                    "agentforge.status": status,
                    "agentforge.context_trim": dict(prepared.trim_report),
                },
                status="error" if status in {"error", "timeout"} else "ok",
                duration_ms=duration_ms,
                tenant_id=session_row.tenant_id,
            )
        except Exception:  # pragma: no cover - best-effort
            pass

    async def _record_tool_span(
        self,
        tool: str,
        trace_id: str,
        status: str,
        duration_ms: int,
        tenant_id=None,
    ) -> None:
        try:
            from app.observability.metrics import observe_tool
            from app.observability.tracing import TraceRecorder

            observe_tool(tool=tool, latency_ms=duration_ms, status=status)
            if not trace_id:
                return
            await TraceRecorder(self._session).record(
                name=f"tool.invoke {tool}",
                kind="tool",
                trace_id=trace_id,
                attributes={"agentforge.tool": tool, "agentforge.status": status},
                status="error" if status in {"blocked", "error", "failed"} else "ok",
                duration_ms=duration_ms,
                tenant_id=tenant_id,
            )
        except Exception:  # pragma: no cover - best-effort
            pass

    async def _prepare(self, session_row: Session, user_message: str, trace_id: str) -> _Prepared:
        if len(user_message) > self._settings.runtime__max_input_chars:
            raise ValidationError(
                f"message exceeds max_input_chars={self._settings.runtime__max_input_chars}",
                code="input_too_long",
            )

        spec, artifact_hash = await self._resolve_spec(session_row)

        await self._service.add_message(
            session_id=session_row.id,
            role="user",
            content=user_message,
            trace_id=trace_id,
            artifact_hash=artifact_hash,
        )
        stm = self._short_term()
        if stm is not None:
            await stm.append(str(session_row.id), "user", user_message)
        history = await self._service.history(
            session_row.id, limit=self._settings.runtime__history_limit
        )
        system_content = await self._system_prompt(spec)
        # Long-term memory: surface known user facts in the system prompt (best-effort).
        if spec.memory and self._settings.memory__long_term_enabled and session_row.user_id:
            try:
                block = await LongTermMemory(
                    self._session, max_facts=self._settings.memory__long_term_max_facts
                ).prompt_block(session_row.user_id)
                if block:
                    system_content = system_content + "\n\n" + block
            except Exception:  # pragma: no cover - best-effort
                logger.debug("long_term recall failed", exc_info=True)
        messages: list[dict[str, Any]] = [
            {"role": "system", "layer": "system", "content": system_content}
        ]
        messages.extend(
            {
                "role": m.role,
                "layer": "tool_results" if m.role == "tool" else "task",
                "content": m.content,
            }
            for m in history
        )
        # Context budget: trim by context layer priority, never naive truncation.
        budget = spec.max_tokens_budget or self._settings.runtime__context_budget_tokens
        messages, trim_report = LayeredBudgeter(budget).trim(messages)
        return _Prepared(
            spec=spec,
            artifact_hash=artifact_hash,
            messages=messages,
            trim_report=trim_report.to_dict(),
        )

    async def _resolve_spec(self, session_row: Session) -> tuple[AgentSpec, str | None]:
        agent: Agent | None = None
        if session_row.agent_id is not None:
            agent = await self._session.get(Agent, session_row.agent_id)
        version: AgentVersion | None = None
        if session_row.version_id is not None:
            version = await self._session.get(AgentVersion, session_row.version_id)

        raw: dict[str, Any] = {}
        if agent is not None:
            raw.update(agent.spec_json or {})
            raw.setdefault("graph_template", agent.graph_template or "react")
        if version is not None:
            raw.update(version.spec_json or {})
        raw.setdefault("model_alias", self._settings.runtime__default_alias)
        raw.setdefault("max_turns", self._settings.runtime__max_turns)
        raw.setdefault("timeout_s", self._settings.runtime__timeout_s)
        raw.setdefault("temperature", self._settings.runtime__temperature)
        return AgentSpec.from_dict(raw), (version.artifact_hash if version else None)

    async def _system_prompt(self, spec: AgentSpec) -> str:
        lines = [spec.system_prompt.strip() or "You are a helpful AI assistant."]
        catalogue = await self._tool_catalogue(spec)
        if catalogue:
            lines.append(
                "You may call tools. Reply with a single JSON object and nothing else:\n"
                '  {"action": "tool", "tool": "<name>", "args": {<arguments>}, "thought": "<why>"}\n'
                "When you are ready to answer, reply with:\n"
                '  {"action": "final", "content": "<answer>"}\n'
                "Available tools:"
            )
            for name, description, schema in catalogue:
                lines.append(f"- {name}: {description}\n  arguments schema: {json.dumps(schema)}")
        else:
            lines.append(
                "Answer the user directly. If you need to reply in JSON, use "
                '{"action": "final", "content": "<answer>"}.'
            )
        return "\n".join(lines)

    async def _tool_catalogue(self, spec: AgentSpec) -> list[tuple[str, str, dict[str, Any]]]:
        if not spec.tools:
            return []
        registry = getattr(self._tools, "registry", None)
        catalogue: list[tuple[str, str, dict[str, Any]]] = []
        for name in spec.tools:
            if registry is None:
                catalogue.append((name, "", {}))
                continue
            row = await registry.get_by_name(name, active_only=True)
            if row is None:
                continue
            contract = ToolContract.from_json(row.contract_json)
            catalogue.append((name, contract.description, contract.input_schema))
        return catalogue

    # ------------------------------------------------------------------ graph wiring

    def _configurable(
        self, prepared: _Prepared, emit: Any, trace_id: str, session_row: Session
    ) -> dict[str, Any]:
        async def reasoner(messages: list[dict[str, Any]], spec: AgentSpec) -> react.Action:
            gateway = self._gateway or ModelGateway(self._session, settings=self._settings)
            outcome = await gateway.complete(
                _to_chat_messages(messages),
                alias=spec.model_alias,
                temperature=spec.temperature,
                agent_id=session_row.agent_id,
                session_id=session_row.id,
                artifact_hash=prepared.artifact_hash,
                trace_id=trace_id,
            )
            prepared.stats.add(outcome)
            return react.parse_action(outcome.text)

        async def tool_runner(tool: str, args: dict[str, Any]) -> react.ToolOutcome:
            gateway = self._tools or ToolGateway(self._session, settings=self._settings)
            start = time.perf_counter()
            try:
                result = await gateway.invoke(
                    tool,
                    args,
                    agent_id=session_row.agent_id,
                    session_id=session_row.id,
                    trace_id=trace_id,
                )
            except AgentForgeError as exc:
                await self._record_tool_span(
                    tool,
                    trace_id,
                    "blocked",
                    int((time.perf_counter() - start) * 1000),
                    tenant_id=session_row.tenant_id,
                )
                return react.ToolOutcome(tool=tool, status="blocked", error=exc.code)
            await self._record_tool_span(
                tool,
                trace_id,
                result.status,
                int((time.perf_counter() - start) * 1000),
                tenant_id=session_row.tenant_id,
            )
            return react.ToolOutcome(
                tool=tool, status=result.status, output=result.output, error=result.error
            )

        config: dict[str, Any] = {
            "spec": prepared.spec,
            "reasoner": reasoner,
            "tool_runner": tool_runner,
            "emit": emit,
            "loop_threshold": self._settings.runtime__loop_threshold,
            "budgeter": LayeredBudgeter(
                prepared.spec.max_tokens_budget or self._settings.runtime__context_budget_tokens
            ),
            "trim_sink": prepared.trim_report,
        }
        if prepared.spec.graph_template == "plan_execute":
            from app.multiagent import (
                A2AService,
                Critic,
                Planner,
                SkillRegistry,
                StepExecutor,
            )

            config.update(
                {
                    "planner": Planner(),
                    "step_executor": StepExecutor(tool_runner=tool_runner, emit=emit),
                    "critic": Critic(),
                    "skills": SkillRegistry().resolve(prepared.spec.skills),
                    "a2a": A2AService(
                        self._session,
                        tenant_id=session_row.tenant_id,
                        trace_id=trace_id,
                        session_id=session_row.id,
                    ),
                    "max_rework": 2,
                }
            )
        return config

    # ------------------------------------------------------------------ persistence

    async def _finalise(
        self,
        prepared: _Prepared,
        session_row: Session,
        trace_id: str,
        final_state: dict[str, Any] | None,
        *,
        status: str | None,
        error: str | None = None,
    ) -> None:
        final = str((final_state or {}).get("final") or "")
        turns = int((final_state or {}).get("turns") or 0)
        state_status = str((final_state or {}).get("status") or "")
        resolved_status = status or (
            state_status if state_status and state_status != "running" else "completed"
        )

        if final:
            await self._service.add_message(
                session_id=session_row.id,
                role="assistant",
                content=final,
                tokens=prepared.stats.tokens,
                cost=prepared.stats.cost,
                trace_id=trace_id,
                artifact_hash=prepared.artifact_hash,
            )
            stm = self._short_term()
            if stm is not None:
                await stm.append(str(session_row.id), "assistant", final)
        await self._service.touch(session_row)

        prepared.result = RunResult(
            session_id=str(session_row.id),
            run_id=self._run_id,
            status=resolved_status,
            final=final,
            turns=turns,
            tokens=prepared.stats.tokens,
            cost=str(prepared.stats.cost),
            artifact_hash=prepared.artifact_hash,
            trace_id=trace_id,
            engine=self._engine,
        )
        await self._record_root_span(prepared, session_row, trace_id, resolved_status)
        if error is not None:
            logger.info(
                "agent run ended with error",
                extra={"run_id": self._run_id, "status": resolved_status, "error": error},
            )


def _to_chat_messages(messages: list[dict[str, Any]]) -> list[ChatMessage]:
    """Map internal transcript messages to provider messages.

    Tool observations are rendered as ``user`` turns ("Observation:") so the loop works
    even with local models that do not implement the ``tool`` role.
    """
    chat: list[ChatMessage] = []
    for message in messages:
        role = message.get("role", "user")
        content = str(message.get("content", ""))
        if role == "tool":
            chat.append(ChatMessage(role="user", content=f"Observation:\n{content}"))
        else:
            chat.append(ChatMessage(role=role, content=content))  # type: ignore[arg-type]
    return chat


def _result_from(payload: dict[str, Any]) -> RunResult:
    return RunResult(
        session_id=payload.get("session_id", ""),
        run_id=payload.get("run_id", ""),
        status=payload.get("status", "completed"),
        final=payload.get("final", ""),
        turns=int(payload.get("turns") or 0),
        tokens=int(payload.get("tokens") or 0),
        cost=str(payload.get("cost") or "0"),
        artifact_hash=payload.get("artifact_hash"),
        trace_id=payload.get("trace_id", ""),
        engine=payload.get("engine", "inline"),
    )


def _fallback_result(run_id: str, session_row: Session, engine: str) -> RunResult:
    return RunResult(session_id=str(session_row.id), run_id=run_id, status="error", engine=engine)
