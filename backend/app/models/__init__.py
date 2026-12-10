"""SQLAlchemy ORM models.

Importing this package registers every mapper on ``Base.metadata`` (used by Alembic
autogenerate) and installs the ORM-level tenant filter (see ``app.models.base``).
"""

from __future__ import annotations

from app.models.a2a import A2aMessage
from app.models.base import Base, JSONType, TenantScoped, TimestampMixin
from app.models.behavior import Agent, AgentVersion, BehaviorSlot
from app.models.evals import EvalDataset, EvalItem, EvalRun
from app.models.governance import Alert, AuditLog, SreAction
from app.models.kb import KbChunk, KbCollection, KbDocument
from app.models.memory import MemoryFact
from app.models.model_registry import LlmCall, ModelAlias, ModelRegistry
from app.models.runtime import Message, Session
from app.models.sre import SreIncident
from app.models.tenant import ApiKey, Tenant, User
from app.models.tools import ToolAcl, ToolInvocation, ToolRegistry
from app.models.tracing import TraceSpan

__all__ = [
    "Base",
    "TenantScoped",
    "TimestampMixin",
    "JSONType",
    "Tenant",
    "User",
    "ApiKey",
    "Agent",
    "AgentVersion",
    "BehaviorSlot",
    "Session",
    "Message",
    "ToolRegistry",
    "ToolAcl",
    "ToolInvocation",
    "KbCollection",
    "KbDocument",
    "KbChunk",
    "MemoryFact",
    "ModelRegistry",
    "ModelAlias",
    "LlmCall",
    "EvalDataset",
    "EvalRun",
    "EvalItem",
    "AuditLog",
    "Alert",
    "SreAction",
    "SreIncident",
    "TraceSpan",
    "A2aMessage",
]
