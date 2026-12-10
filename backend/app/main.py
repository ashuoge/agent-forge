"""FastAPI application factory and ASGI entrypoint."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.health import router as health_router
from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.database import dispose_engine
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.middleware import AuditMiddleware, RequestContextMiddleware
from app.core.qdrant import close_qdrant
from app.core.redis import close_redis
from app.observability.metrics import BUILD_INFO
from app.observability.tracing import configure_tracing

logger = get_logger("main")

DESCRIPTION = """
**AgentForge** is an AI-native agent platform in which runtime *behaviour*
(agent graph, prompts, tool allow-lists, guardrail policies, evaluation suites)
is a first-class artifact that can be versioned, canaried and rolled back
independently of the code.

Authentication: send `Authorization: Bearer <JWT>` or `X-API-Key: <key>`.
Every response carries `X-Request-ID`; behaviour-served responses also carry
`X-Artifact-Hash`.
""".strip()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.logging__level, settings.logging__json)
    configure_tracing(settings)
    BUILD_INFO.labels(version=settings.app__version, env=settings.env).set(1)
    logger.info(
        "agentforge starting",
        extra={
            "env": settings.env,
            "version": settings.app__version,
            "config_digest": settings.config_digest,
        },
    )
    worker_task: asyncio.Task[None] | None = None
    if settings.temporal__enabled:
        from app.runtime.worker import run_worker

        worker_task = asyncio.create_task(run_worker(settings))
    try:
        yield
    finally:
        if worker_task is not None:
            worker_task.cancel()
            with suppress(asyncio.CancelledError):
                await worker_task
        await dispose_engine()
        await close_redis()
        await close_qdrant()
        logger.info("agentforge stopped")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="AgentForge API",
        version=settings.app__version,
        description=DESCRIPTION,
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
    )

    app.add_middleware(AuditMiddleware)
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.server__cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "X-Artifact-Hash"],
    )

    register_exception_handlers(app)

    app.include_router(health_router)
    app.include_router(api_router, prefix="/api/v1")

    return app


app = create_app()
