"""Temporal activities for the durable agent run.

Each graph node is an activity (spec M2 §3), so every model call and every tool call is
individually retried, timed out and recorded by Temporal. Activities publish their SSE
events to Redis so the API can stream a durable run just like an in-process one.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from temporalio import activity

from app.core.config import get_settings
from app.core.context import tenant_id_var
from app.core.database import get_session_factory
from app.core.exceptions import AgentForgeError
from app.core.logging import get_logger
from app.core.redis import get_redis
from app.gateway import ModelGateway
from app.gateway.providers.base import ChatMessage
from app.models import Agent, AgentVersion, Message, Session
from app.models.base import SKIP_TENANT_FILTER
from app.runtime.events import Event, run_channel
from app.runtime.graph import react
from app.runtime.spec import AgentSpec
from app.tools.gateway import ToolGateway

logger = get_logger("runtime.workflow")


@dataclass
class BeginRunRequest:
    session_id: str
    user_message: str
    trace_id: str
    run_id: str


@dataclass
class BeginRunResult:
    messages: list[dict[str, str]]
    spec: dict[str, Any]
    artifact_hash: str | None


@dataclass
class ReasonRequest:
    session_id: str
    messages: list[dict[str, str]]
    spec: dict[str, Any]
    artifact_hash: str | None
    trace_id: str
    run_id: str


@dataclass
class ReasonResult:
    action: dict[str, Any]
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost: str = "0"


@dataclass
class ToolRequest:
    session_id: str
    tool: str
    args: dict[str, Any]
    trace_id: str
    run_id: str


@dataclass
class ToolResultData:
    tool: str
    status: str
    output: Any = None
    error: str | None = None


@dataclass
class FinishRunRequest:
    session_id: str
    run_id: str
    trace_id: str
    artifact_hash: str | None
    status: str
    final: str = ""
    turns: int = 0
    tokens: int = 0
    cost: str = "0"
    error_code: str | None = None
    error_message: str | None = None


@dataclass
class FinishRunResult:
    status: str
    final: str = ""
    turns: int = 0
    tokens: int = 0
    cost: str = "0"


async def _publish(run_id: str, event: Event) -> None:
    """Best-effort event fan-out; a missing Redis must not fail the run."""
    try:
        redis = get_redis()
        await redis.publish(run_channel(run_id), event.to_sse())
    except Exception as exc:  # noqa: BLE001 - streaming is advisory, not critical
        logger.warning("failed to publish run event", extra={"run_id": run_id, "error": str(exc)})


async def _load_session(session_row_id: uuid.UUID) -> Session:
    async with get_session_factory()() as session:
        row = (
            await session.execute(
                select(Session)
                .where(Session.id == session_row_id)
                .execution_options(**{SKIP_TENANT_FILTER: True})
            )
        ).scalar_one_or_none()
        if row is None:
            raise AgentForgeError("session not found", code="session_not_found", http_status=404)
        return row


def _spec_from_rows(
    agent: Agent | None, version: AgentVersion | None
) -> tuple[AgentSpec, str | None]:
    settings = get_settings()
    raw: dict[str, Any] = {}
    if agent is not None:
        raw.update(agent.spec_json or {})
        raw.setdefault("graph_template", agent.graph_template or "react")
    if version is not None:
        raw.update(version.spec_json or {})
    raw.setdefault("model_alias", settings.runtime__default_alias)
    raw.setdefault("max_turns", settings.runtime__max_turns)
    raw.setdefault("timeout_s", settings.runtime__timeout_s)
    raw.setdefault("temperature", settings.runtime__temperature)
    return AgentSpec.from_dict(raw), (version.artifact_hash if version else None)


@activity.defn
async def begin_run_activity(request: BeginRunRequest) -> BeginRunResult:
    """Persist the user message, load history and resolve the behaviour spec."""
    session_uuid = uuid.UUID(request.session_id)
    row = await _load_session(session_uuid)
    tenant_id_var.set(str(row.tenant_id))
    settings = get_settings()

    async with get_session_factory()() as session:
        agent = await session.get(Agent, row.agent_id) if row.agent_id else None
        version = await session.get(AgentVersion, row.version_id) if row.version_id else None
        spec, artifact_hash = _spec_from_rows(agent, version)

        session.add(
            Message(
                tenant_id=row.tenant_id,
                session_id=row.id,
                role="user",
                content=request.user_message,
                trace_id=request.trace_id,
                artifact_hash=artifact_hash,
                created_at=datetime.now(UTC),
            )
        )
        await session.flush()
        history = (
            (
                await session.execute(
                    select(Message)
                    .where(Message.session_id == row.id)
                    .order_by(Message.created_at.desc(), Message.id.desc())
                    .limit(settings.runtime__history_limit)
                )
            )
            .scalars()
            .all()
        )
        await session.commit()

    messages: list[dict[str, str]] = [{"role": "user", "content": request.user_message}]
    messages = [{"role": m.role, "content": m.content} for m in reversed(history)]
    # Ensure the just-added user message is present even if the window is tiny.
    if not messages or messages[-1]["content"] != request.user_message:
        messages.append({"role": "user", "content": request.user_message})
    return BeginRunResult(messages=messages, spec=spec.model_dump(), artifact_hash=artifact_hash)


@activity.defn
async def reason_activity(request: ReasonRequest) -> ReasonResult:
    """Run one model step and publish the resulting ``thought``/``token`` events."""
    spec = AgentSpec.from_dict(request.spec)
    session_uuid = uuid.UUID(request.session_id)
    row = await _load_session(session_uuid)
    tenant_id_var.set(str(row.tenant_id))

    async with get_session_factory()() as session:
        gateway = ModelGateway(session, settings=get_settings())
        outcome = await gateway.complete(
            _to_chat(request.messages),
            alias=spec.model_alias,
            temperature=spec.temperature,
            agent_id=row.agent_id,
            session_id=row.id,
            artifact_hash=request.artifact_hash,
            trace_id=request.trace_id,
        )
        await session.commit()

    action = react.parse_action(outcome.text)
    if action.thought:
        await _publish(request.run_id, Event("thought", {"text": action.thought}))
    if action.kind == "final":
        await _publish(request.run_id, Event("token", {"text": action.content}))

    return ReasonResult(
        action={
            "kind": action.kind,
            "content": action.content,
            "thought": action.thought,
            "tool": action.tool,
            "args": action.args,
        },
        prompt_tokens=outcome.usage.prompt_tokens,
        completion_tokens=outcome.usage.completion_tokens,
        cost=str(outcome.cost),
    )


@activity.defn
async def tool_activity(request: ToolRequest) -> ToolResultData:
    """Invoke one tool through the gateway and publish ``tool_call``/``tool_result``."""
    session_uuid = uuid.UUID(request.session_id)
    row = await _load_session(session_uuid)
    tenant_id_var.set(str(row.tenant_id))

    await _publish(request.run_id, Event("tool_call", {"tool": request.tool, "args": request.args}))
    async with get_session_factory()() as session:
        gateway = ToolGateway(session, settings=get_settings())
        try:
            result = await gateway.invoke(
                request.tool,
                request.args,
                agent_id=row.agent_id,
                session_id=row.id,
                trace_id=request.trace_id,
            )
        except AgentForgeError as exc:
            await session.commit()
            await _publish(
                request.run_id,
                Event(
                    "tool_result", {"tool": request.tool, "status": "blocked", "error": exc.code}
                ),
            )
            return ToolResultData(tool=request.tool, status="blocked", error=exc.code)
        await session.commit()

    await _publish(
        request.run_id,
        Event(
            "tool_result",
            {
                "tool": request.tool,
                "status": result.status,
                "output": result.output,
                "error": result.error,
            },
        ),
    )
    return ToolResultData(
        tool=request.tool, status=result.status, output=result.output, error=result.error
    )


@activity.defn
async def finish_run_activity(request: FinishRunRequest) -> FinishRunResult:
    """Persist the assistant reply, refresh the session and publish the terminal events."""
    session_uuid = uuid.UUID(request.session_id)
    row = await _load_session(session_uuid)
    tenant_id_var.set(str(row.tenant_id))

    if request.error_code:
        await _publish(
            request.run_id,
            Event("error", {"code": request.error_code, "message": request.error_message or ""}),
        )

    if request.final:
        async with get_session_factory()() as session:
            session.add(
                Message(
                    tenant_id=row.tenant_id,
                    session_id=row.id,
                    role="assistant",
                    content=request.final,
                    tokens=request.tokens,
                    cost=Decimal(request.cost or "0"),
                    trace_id=request.trace_id,
                    artifact_hash=request.artifact_hash,
                    created_at=datetime.now(UTC),
                )
            )
            await session.commit()

    await _publish(
        request.run_id,
        Event(
            "done",
            {
                "session_id": request.session_id,
                "run_id": request.run_id,
                "status": request.status,
                "final": request.final,
                "turns": request.turns,
                "tokens": request.tokens,
                "cost": request.cost,
                "artifact_hash": request.artifact_hash,
                "trace_id": request.trace_id,
                "engine": "temporal",
            },
        ),
    )
    return FinishRunResult(
        status=request.status,
        final=request.final,
        turns=request.turns,
        tokens=request.tokens,
        cost=request.cost,
    )


def _to_chat(messages: list[dict[str, Any]]) -> list[ChatMessage]:
    chat: list[ChatMessage] = []
    for message in messages:
        role = message.get("role", "user")
        content = str(message.get("content", ""))
        if role == "tool":
            chat.append(ChatMessage(role="user", content=f"Observation:\n{content}"))
        else:
            chat.append(ChatMessage(role=role, content=content))  # type: ignore[arg-type]
    return chat


ACTIVITIES = [begin_run_activity, reason_activity, tool_activity, finish_run_activity]

__all__ = [
    "ACTIVITIES",
    "BeginRunRequest",
    "BeginRunResult",
    "FinishRunRequest",
    "FinishRunResult",
    "ReasonRequest",
    "ReasonResult",
    "ToolRequest",
    "ToolResultData",
    "begin_run_activity",
    "finish_run_activity",
    "reason_activity",
    "tool_activity",
]
