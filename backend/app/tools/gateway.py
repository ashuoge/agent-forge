"""The tool gateway (a.k.a. MCP gateway).

Every tool call goes through :meth:`ToolGateway.invoke`, in this order:

    catalogue lookup → ACL → policy → argument validation → scheduled execution → audit

Anything that reaches a handler has therefore been authorised, policy-checked and
schema-validated; every attempt (including denied ones) is written to ``tool_invocations``
and the immutable audit trail.
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import NotFoundError, PermissionDenied
from app.core.logging import get_logger
from app.gateway import ModelGateway
from app.governance.audit import AuditService
from app.models import ToolInvocation
from app.tools.acl import ToolAclService
from app.tools.builtin import get_builtin
from app.tools.context import ToolContext
from app.tools.contracts import ToolContract, args_digest
from app.tools.mcp_client import McpConnection, call_mcp_tool
from app.tools.policy import OpaPolicyEngine, PolicyEngine, build_policy_engine
from app.tools.registry import ToolRegistryService
from app.tools.scheduler import ToolScheduler

logger = get_logger("tools.gateway")


@dataclass
class ToolResult:
    """Normalised outcome of one tool invocation."""

    tool: str
    status: str  # success | failed | timeout | blocked
    output: Any = None
    error: str | None = None
    latency_ms: int = 0
    policy_decision: str | None = None


class ToolGateway:
    def __init__(
        self,
        session: AsyncSession,
        *,
        settings: Settings | None = None,
        redis: object | None = None,
        models: Any = None,
        qdrant: Any = None,
        registry: ToolRegistryService | None = None,
        acl: ToolAclService | None = None,
        scheduler: ToolScheduler | None = None,
        policy: PolicyEngine | OpaPolicyEngine | None = None,
    ) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._redis = redis
        self._models = models
        self._qdrant = qdrant
        self._registry = registry or ToolRegistryService(session)
        self._acl = acl or ToolAclService(session)
        self._policy = policy or build_policy_engine(self._settings)
        self._scheduler = scheduler or ToolScheduler(
            max_retries=self._settings.tools__max_retries,
            backoff_base_s=self._settings.tools__backoff_base_s,
            circuit_threshold=self._settings.tools__circuit_threshold,
            circuit_cooldown_s=self._settings.tools__circuit_cooldown_s,
            max_concurrency=self._settings.tools__max_concurrency,
        )
        self._audit = AuditService(session)

    @property
    def registry(self) -> ToolRegistryService:
        return self._registry

    @property
    def acl(self) -> ToolAclService:
        return self._acl

    async def invoke(
        self,
        name: str,
        args: dict[str, Any],
        *,
        agent_id: uuid.UUID | None = None,
        session_id: uuid.UUID | None = None,
        trace_id: str | None = None,
        tenant_id: uuid.UUID | str | None = None,
    ) -> ToolResult:
        row = await self._registry.get_by_name(name, active_only=True)
        if row is None:
            raise NotFoundError(f"tool {name!r} is not available", code="tool_not_found")
        contract = ToolContract.from_json(row.contract_json)
        tenant = _as_uuid(tenant_id) or row.tenant_id

        # 1. ACL (three-dimensional: tenant × agent × tool). Deny by default.
        if agent_id is not None and not await self._acl.is_allowed(
            agent_id=agent_id, tool_id=row.id
        ):
            await self._record(
                row.id,
                args,
                agent_id,
                session_id,
                trace_id,
                tenant,
                status="blocked",
                policy_decision="deny:acl",
                error="acl_denied",
                latency_ms=0,
            )
            raise PermissionDenied(
                f"agent is not authorised to call tool {name!r}",
                code="tool_forbidden",
                details={"tool": name, "agent_id": str(agent_id)},
            )

        # 2. Policy (parameter-level constraints; OPA when configured).
        decision = self._policy.evaluate(
            tool_name=name,
            args=args,
            settings=self._settings,
            risk_level=row.risk_level,
            agent_id=agent_id,
        )
        if inspect.isawaitable(decision):
            decision = await decision
        if not decision.allow:
            tag = f"deny:{decision.rule}"
            await self._record(
                row.id,
                args,
                agent_id,
                session_id,
                trace_id,
                tenant,
                status="blocked",
                policy_decision=tag,
                error=decision.reason,
                latency_ms=0,
                policy_source=decision.source,
            )
            raise PermissionDenied(
                f"tool call denied by policy {decision.rule!r}",
                code="policy_denied",
                details={"tool": name, "rule": decision.rule, "reason": decision.reason},
            )

        # 3. Argument validation against the contract schema.
        errors = contract.validate_args(args)
        if errors:
            await self._record(
                row.id,
                args,
                agent_id,
                session_id,
                trace_id,
                tenant,
                status="failed",
                policy_decision="invalid_arguments",
                error="invalid_arguments",
                latency_ms=0,
            )
            return ToolResult(
                tool=name,
                status="failed",
                error="invalid_arguments",
                output={"errors": errors},
                policy_decision="invalid_arguments",
            )

        # 4. Execute through the scheduler (built-in handler or mounted MCP server).
        handler = self._handler(row, name, args)
        if handler is None:
            error = "tool_handler_unavailable"
            await self._record(
                row.id,
                args,
                agent_id,
                session_id,
                trace_id,
                tenant,
                status="failed",
                policy_decision="allow",
                error=error,
                latency_ms=0,
                policy_source=decision.source,
            )
            return ToolResult(tool=name, status="failed", error=error, policy_decision="allow")

        outcome = await self._scheduler.run(
            tool_name=name,
            timeout_s=contract.timeout_s,
            idempotent=contract.idempotent,
            handler=handler,
        )
        await self._record(
            row.id,
            args,
            agent_id,
            session_id,
            trace_id,
            tenant,
            status=outcome.status,
            policy_decision="allow",
            error=outcome.error,
            latency_ms=outcome.latency_ms,
            policy_source=decision.source,
        )
        return ToolResult(
            tool=name,
            status=outcome.status,
            output=outcome.value,
            error=outcome.error,
            latency_ms=outcome.latency_ms,
            policy_decision="allow",
        )

    def _handler(self, row: Any, name: str, args: dict[str, Any]) -> Callable[[], Any] | None:
        """Pick the built-in implementation or the mounted MCP server for this contract."""
        if row.endpoint_type == "mcp":
            config = (row.contract_json or {}).get("mcp") or {}
            try:
                connection = McpConnection.from_storage(config.get("connection") or {})
            except (TypeError, ValueError):
                return None
            remote_name = str(config.get("tool_name") or name)
            return lambda: call_mcp_tool(connection, remote_name, args)
        builtin = get_builtin(name)
        if builtin is None:
            return None
        return lambda: builtin.run(self._context(), args)

    def _context(self) -> ToolContext:
        models = self._models
        if models is None:
            models = ModelGateway(self._session, settings=self._settings, redis=self._redis)
        return ToolContext(
            settings=self._settings,
            session=self._session,
            models=models,
            qdrant=self._qdrant,
        )

    async def _record(
        self,
        tool_id: uuid.UUID,
        args: dict[str, Any],
        agent_id: uuid.UUID | None,
        session_id: uuid.UUID | None,
        trace_id: str | None,
        tenant: uuid.UUID | None,
        *,
        status: str,
        policy_decision: str,
        error: str | None,
        latency_ms: int,
        policy_source: str = "builtin",
    ) -> None:
        self._session.add(
            ToolInvocation(
                tenant_id=tenant,
                agent_id=agent_id,
                session_id=session_id,
                tool_id=tool_id,
                args_digest=args_digest(args),
                status=status,
                policy_decision=policy_decision,
                latency_ms=latency_ms,
                error=error,
                trace_id=trace_id,
            )
        )
        await self._session.flush()
        await self._audit.record(
            action="tool.invoke",
            object_type="tool",
            object_id=str(tool_id),
            result="success" if status == "success" else "failure",
            tenant_id=tenant,
            detail={
                "status": status,
                "policy_decision": policy_decision,
                "policy_source": policy_source,
                "args_digest": args_digest(args),
                "agent_id": str(agent_id) if agent_id else None,
                "error": error,
            },
        )


def _as_uuid(value: uuid.UUID | str | None) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None
