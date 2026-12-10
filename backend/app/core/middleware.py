"""Request-scoped middleware.

Implemented as *pure ASGI* middleware rather than ``BaseHTTPMiddleware`` so that context
variables set deep inside a request (tenant id, user id) remain visible to the middleware
on the way out — which the audit middleware depends on.
"""

from __future__ import annotations

import time
import uuid

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.context import request_id_var, tenant_id_var, user_id_var
from app.core.logging import get_logger

logger = get_logger("http")

REQUEST_ID_HEADER = "X-Request-ID"

# Methods that mutate state and therefore must be audited.
_MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# Paths excluded from access logging / auditing (probes and metrics).
_EXCLUDED_PREFIXES = ("/healthz", "/readyz", "/metrics", "/docs", "/redoc", "/openapi.json")


class RequestContextMiddleware:
    """Assign a request id, measure latency and emit one structured access log."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        request_id = headers.get(REQUEST_ID_HEADER) or uuid.uuid4().hex
        request_id_var.set(request_id)
        tenant_id_var.set("")
        user_id_var.set("")

        path = scope.get("path", "")
        method = scope.get("method", "")
        skipped = path.startswith(_EXCLUDED_PREFIXES)
        status_code = {"value": 500}
        start = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_code["value"] = message["status"]
                headers_out = MutableHeaders(scope=message)
                headers_out[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            if not skipped:
                logger.exception(
                    "request failed",
                    extra={"method": method, "path": path},
                )
            raise
        finally:
            if not skipped:
                logger.info(
                    "request",
                    extra={
                        "method": method,
                        "path": path,
                        "status": status_code["value"],
                        "latency_ms": round((time.perf_counter() - start) * 1000, 2),
                    },
                )


class AuditMiddleware:
    """Append one audit row for every successful mutating request.

    Fine-grained domain events (login, publish, rollback, ...) are additionally recorded
    by their handlers; this middleware guarantees the baseline "all writes are audited"
    invariant uniformly.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") not in _MUTATING_METHODS:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path.startswith(_EXCLUDED_PREFIXES):
            await self.app(scope, receive, send)
            return

        status_code = {"value": 500}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_code["value"] = message["status"]
            await send(message)

        await self.app(scope, receive, send_wrapper)

        # Runs in the same task, so tenant/user context set by auth is still visible.
        try:
            await self._record(scope, path, status_code["value"])
        except Exception:  # never let auditing break the response
            logger.exception("failed to write audit row")

    async def _record(self, scope: Scope, path: str, status_code: int) -> None:
        from app.core.context import current_tenant_id
        from app.core.database import get_session_factory
        from app.governance.audit import AuditService

        # audit_logs.tenant_id is NOT NULL; unauthenticated writes are audited by the
        # handlers that can attribute them (e.g. login).
        if not current_tenant_id():
            return

        headers = Headers(scope=scope)
        client = scope.get("client") or ("", 0)
        async with get_session_factory()() as session:
            await AuditService(session).record(
                action=f"http:{scope.get('method', '').lower()}",
                object_type="http_request",
                object_id=path,
                result="success" if status_code < 400 else "failure",
                ip=client[0] if client else None,
                request_id=request_id_var.get(),
                detail={"status": status_code, "user_agent": headers.get("user-agent")},
            )
            await session.commit()
