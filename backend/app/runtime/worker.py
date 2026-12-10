"""Temporal worker entrypoint for the durable agent run.

Run it as ``python -m app.runtime.worker`` (or let the API lifespan start it when
``temporal.enabled`` is true). It registers the :class:`AgentRunWorkflow` and every
activity on the configured task queue.
"""

from __future__ import annotations

import asyncio

from temporalio.client import Client
from temporalio.worker import Worker

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.runtime.workflow import ACTIVITIES, WORKFLOWS

logger = get_logger("runtime.worker")


async def build_worker(settings: Settings | None = None) -> tuple[Client, Worker]:
    """Connect to Temporal and build a worker bound to the configured task queue."""
    settings = settings or get_settings()
    client = await Client.connect(settings.temporal__host, namespace=settings.temporal__namespace)
    worker = Worker(
        client,
        task_queue=settings.temporal__task_queue,
        workflows=WORKFLOWS,
        activities=ACTIVITIES,
    )
    return client, worker


async def run_worker(settings: Settings | None = None) -> None:
    """Blocking worker loop; returns immediately when Temporal is disabled."""
    settings = settings or get_settings()
    if not settings.temporal__enabled:
        logger.info("temporal disabled; worker not started")
        return
    _, worker = await build_worker(settings)
    logger.info(
        "temporal worker started",
        extra={"task_queue": settings.temporal__task_queue, "host": settings.temporal__host},
    )
    await worker.run()


def main() -> None:
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
