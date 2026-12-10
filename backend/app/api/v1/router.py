"""Aggregate router for ``/api/v1``.

Sub-routers are added here as modules land (chat, agents, tools, kb, eval, traces,
admin, behavior). Keeping one aggregation point makes the mounted API surface explicit.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.admin import router as admin_router
from app.api.v1.agents import router as agents_router
from app.api.v1.auth import router as auth_router
from app.api.v1.evals import router as evals_router
from app.api.v1.kb import router as kb_router
from app.api.v1.memory import router as memory_router
from app.api.v1.multiagent import a2a_router, skills_router
from app.api.v1.observability import router as observability_router
from app.api.v1.sessions import router as sessions_router
from app.api.v1.sre import router as sre_router
from app.api.v1.tools import router as tools_router
from app.api.v1.traces import router as traces_router

api_router = APIRouter()

api_router.include_router(auth_router, prefix="/auth", tags=["auth"])
api_router.include_router(agents_router, prefix="/agents", tags=["agents"])
api_router.include_router(tools_router, prefix="/tools", tags=["tools"])
api_router.include_router(kb_router, prefix="/kb", tags=["kb"])
api_router.include_router(sessions_router, prefix="/sessions", tags=["sessions"])
api_router.include_router(evals_router, prefix="/evals", tags=["evals"])
api_router.include_router(memory_router, prefix="/memory", tags=["memory"])
api_router.include_router(observability_router, prefix="/observability", tags=["observability"])
api_router.include_router(traces_router, prefix="/traces", tags=["traces"])
api_router.include_router(admin_router, prefix="/admin", tags=["admin"])
api_router.include_router(sre_router, prefix="/sre", tags=["sre"])
api_router.include_router(skills_router, prefix="/skills", tags=["skills"])
api_router.include_router(a2a_router, prefix="/a2a", tags=["a2a"])
