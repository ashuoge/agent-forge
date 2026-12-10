"""M2 runtime endpoints: chat sessions and the streaming message turn."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.behavior import SlotService
from app.core.config import Settings, get_settings
from app.core.context import current_tenant_id, request_id_var
from app.core.database import get_session
from app.evals.online import OnlineEvalStore, new_sample, should_sample
from app.governance.auth import Principal, require_permission
from app.models import AgentVersion, Message, Session
from app.runtime.durable import stream_durable
from app.runtime.events import Event
from app.runtime.executor import AgentExecutor
from app.runtime.session_service import SessionService
from app.schemas.common import Page
from app.schemas.sessions import MessageIn, MessageOut, SessionCreate, SessionDetail, SessionOut

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _message_out(row: Message) -> MessageOut:
    return MessageOut.model_validate(row)


@router.post("", response_model=SessionOut, summary="Create a chat session")
async def create_session(
    payload: SessionCreate,
    principal: Annotated[Principal, Depends(require_permission("agent:write"))],
    session: SessionDep,
) -> SessionOut:
    record = await SessionService(session).create(
        agent_id=payload.agent_id,
        version_id=payload.version_id,
        user_id=principal.user_id,
    )
    await session.commit()
    return SessionOut.model_validate(record)


@router.get("", response_model=Page[SessionOut], summary="List sessions (paginated)")
async def list_sessions(
    principal: Annotated[Principal, Depends(require_permission("agent:read"))],
    session: SessionDep,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
) -> Page[SessionOut]:
    rows, total = await SessionService(session).list(page=page, size=size)
    return Page[SessionOut](
        items=[SessionOut.model_validate(r) for r in rows], total=total, page=page, size=size
    )


@router.get(
    "/{session_id}",
    response_model=SessionDetail,
    summary="Get a session and its transcript",
)
async def get_session_detail(
    session_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("agent:read"))],
    session: SessionDep,
) -> SessionDetail:
    service = SessionService(session)
    record = await service.get(session_id)
    messages = await service.messages(session_id)
    return SessionDetail(
        id=record.id,
        agent_id=record.agent_id,
        version_id=record.version_id,
        status=record.status,
        temporal_run_id=record.temporal_run_id,
        created_at=record.created_at,
        last_active_at=record.last_active_at,
        expires_at=record.expires_at,
        messages=[_message_out(m) for m in messages],
    )


@router.post(
    "/{session_id}/messages",
    summary="Send a message; the agent's reply is streamed as Server-Sent Events",
)
async def post_message(
    session_id: uuid.UUID,
    payload: MessageIn,
    principal: Annotated[Principal, Depends(require_permission("agent:invoke"))],
    session: SessionDep,
) -> StreamingResponse:
    settings = get_settings()
    record = await SessionService(session, settings=settings).get(session_id)
    trace_id = request_id_var.get() or uuid.uuid4().hex
    run_id = f"run-{uuid.uuid4().hex}"

    # Pin the behaviour version for this session (M10): an explicit version_id wins,
    # otherwise the version is resolved from the agent's traffic slots. The resolved
    # artifact hash is recorded on every message and returned as a response header so any
    # answer can be traced back to the behaviour version that produced it.
    artifact_hash = await _resolve_version(session, record, settings)
    headers = dict(SSE_HEADERS)
    if artifact_hash:
        headers["X-Artifact-Hash"] = artifact_hash

    if settings.temporal__enabled:
        record.temporal_run_id = run_id
        await session.commit()
        events = stream_durable(
            session_id=record.id,
            user_message=payload.content,
            trace_id=trace_id,
            run_id=run_id,
            loop_threshold=settings.runtime__loop_threshold,
            settings=settings,
        )
    else:
        events = _inline_events(session, record, payload.content, trace_id, run_id, settings)

    return StreamingResponse(_as_sse(events), media_type="text/event-stream", headers=headers)


async def _resolve_version(
    session: AsyncSession, record: Session, settings: Settings
) -> str | None:
    """Return the artifact hash for this session, pinning a version when needed."""
    if record.version_id is None and record.agent_id is not None:
        version = await SlotService(session).select_version(record.agent_id, env=settings.env)
        if version is not None:
            record.version_id = version.id
    if record.version_id is None:
        return None
    version_row = await session.get(AgentVersion, record.version_id)
    return version_row.artifact_hash if version_row is not None else None


async def _inline_events(
    session: AsyncSession,
    record: Session,
    content: str,
    trace_id: str,
    run_id: str,
    settings: Settings,
) -> AsyncIterator[Event]:
    """Run the graph in-process, committing the transcript once the stream ends."""
    executor = AgentExecutor(session, settings=settings, run_id=run_id)
    final_payload: dict[str, Any] | None = None
    try:
        async for event in executor.stream(
            session_row=record, user_message=content, trace_id=trace_id
        ):
            if event.type == "done":
                final_payload = event.data
            yield event
    finally:
        await session.commit()
        _maybe_sample_online(settings, record, content, final_payload, trace_id)


def _maybe_sample_online(
    settings: Settings,
    record: Session,
    question: str,
    final_payload: dict[str, Any] | None,
    trace_id: str,
) -> None:
    """Enqueue a sampled live interaction for asynchronous online scoring (M6.6 / M7).

    Sampling is best-effort: a failure here must never affect the user's answer.
    """
    if not settings.online_eval__enabled:
        return
    if not should_sample(settings.online_eval__sample_ratio):
        return
    try:
        tenant = current_tenant_id()
        if not tenant:
            return
        data = final_payload or {}
        sample = new_sample(
            question=question,
            answer=str(data.get("final") or ""),
            refused=not bool(data.get("final")),
            session_id=str(record.id),
            trace_id=trace_id,
        )
        OnlineEvalStore(settings, tenant).enqueue(sample)
    except Exception:  # pragma: no cover - best-effort
        pass


async def _as_sse(events: AsyncIterator[Event]) -> AsyncIterator[str]:
    async for event in events:
        yield event.to_sse()
