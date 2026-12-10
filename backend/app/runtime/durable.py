"""Durable run streaming: start a Temporal workflow and relay its events from Redis.

When ``temporal.enabled`` is set the API does not run the graph in-process. Instead it
subscribes to the run's Redis channel *before* starting the workflow, then relays every
SSE frame the activities publish. That keeps a run resumable: the workflow keeps going
even if the HTTP client disconnects, and the terminal state is still persisted.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator

from temporalio.client import Client

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.redis import get_redis
from app.runtime.events import Event, run_channel
from app.runtime.workflow import AgentRunWorkflow

logger = get_logger("runtime.durable")


def _event_from_frame(frame: str) -> Event | None:
    """Parse one SSE frame back into an :class:`Event`."""
    event_type = ""
    data = "{}"
    for line in frame.splitlines():
        if line.startswith("event: "):
            event_type = line[len("event: ") :].strip()
        elif line.startswith("data: "):
            data = line[len("data: ") :]
    if not event_type:
        return None
    try:
        payload = json.loads(data)
    except json.JSONDecodeError:
        payload = {"raw": data}
    return Event(event_type, payload if isinstance(payload, dict) else {"value": payload})


async def stream_durable(
    *,
    session_id: uuid.UUID,
    user_message: str,
    trace_id: str,
    run_id: str,
    loop_threshold: int = 3,
    settings: Settings | None = None,
) -> AsyncIterator[Event]:
    """Start the workflow and yield its events until the terminal ``done`` frame."""
    settings = settings or get_settings()
    redis = get_redis()
    pubsub = redis.pubsub()
    channel = run_channel(run_id)
    await pubsub.subscribe(channel)
    client = await Client.connect(settings.temporal__host, namespace=settings.temporal__namespace)
    try:
        await client.start_workflow(
            AgentRunWorkflow.run,
            {
                "session_id": str(session_id),
                "user_message": user_message,
                "trace_id": trace_id,
                "run_id": run_id,
                "loop_threshold": loop_threshold,
            },
            id=f"agent-run-{run_id}",
            task_queue=settings.temporal__task_queue,
        )
        async for message in pubsub.listen():
            if message.get("type") != "message":
                continue
            event = _event_from_frame(str(message.get("data") or ""))
            if event is None:
                continue
            yield event
            if event.type == "done":
                return
    finally:
        await pubsub.unsubscribe(channel)
        await pubsub.aclose()
