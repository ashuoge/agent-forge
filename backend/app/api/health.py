"""Liveness, readiness and metrics endpoints (mounted at the server root)."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Response, status
from fastapi.responses import JSONResponse

from app.core import database, qdrant, redis
from app.core.config import get_settings
from app.observability.metrics import READY, render_metrics
from app.schemas.common import HealthStatus

router = APIRouter(tags=["health"])


@router.get("/healthz", response_model=HealthStatus)
async def healthz() -> HealthStatus:
    """Liveness probe: the process is up and serving."""
    settings = get_settings()
    return HealthStatus(status="ok", version=settings.app__version, env=settings.env)


async def _check(name: str, probe) -> tuple[str, str]:
    try:
        await asyncio.wait_for(probe(), timeout=5)
        return name, "ok"
    except Exception as exc:  # noqa: BLE001 - report any failure as an unhealthy dependency
        return name, f"error: {type(exc).__name__}"


@router.get("/readyz")
async def readyz() -> Response:
    """Readiness probe: 200 only when every required dependency answers."""
    settings = get_settings()
    results = await asyncio.gather(
        _check("postgres", database.ping),
        _check("redis", redis.ping),
        _check("qdrant", qdrant.ping),
    )
    checks = dict(results)
    failed = [name for name, state in checks.items() if state != "ok"]
    ready = not failed
    READY.set(1 if ready else 0)

    body = HealthStatus(
        status="ok" if ready else "unavailable",
        checks=checks,
        version=settings.app__version,
        env=settings.env,
    ).model_dump()
    if not ready:
        body["failed_dependencies"] = failed

    return JSONResponse(
        status_code=status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE,
        content=body,
    )


@router.get("/metrics")
async def metrics() -> Response:
    if not get_settings().observability__metrics_enabled:
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    return Response(content=render_metrics(), media_type="text/plain; version=0.0.4")
