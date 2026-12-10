"""Unified error model and FastAPI exception handlers.

Every error response has the shape ``{code, message, details, request_id}``.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.context import request_id_var
from app.core.logging import get_logger

logger = get_logger("errors")


class AgentForgeError(Exception):
    """Base class for all domain errors. Maps cleanly onto an HTTP response."""

    code: str = "internal_error"
    http_status: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    message: str = "Internal server error"

    def __init__(
        self,
        message: str | None = None,
        *,
        details: Any = None,
        code: str | None = None,
        http_status: int | None = None,
    ) -> None:
        self.message = message or self.message
        self.details = details
        if code is not None:
            self.code = code
        if http_status is not None:
            self.http_status = http_status
        super().__init__(self.message)


class ValidationError(AgentForgeError):
    code = "validation_error"
    http_status = 422
    message = "Request validation failed"


class NotFoundError(AgentForgeError):
    code = "not_found"
    http_status = status.HTTP_404_NOT_FOUND
    message = "Resource not found"


class AuthenticationError(AgentForgeError):
    code = "unauthenticated"
    http_status = status.HTTP_401_UNAUTHORIZED
    message = "Authentication required"


class PermissionDenied(AgentForgeError):
    code = "permission_denied"
    http_status = status.HTTP_403_FORBIDDEN
    message = "Permission denied"


class ConflictError(AgentForgeError):
    code = "conflict"
    http_status = status.HTTP_409_CONFLICT
    message = "Resource conflict"


class QuotaExceeded(AgentForgeError):
    code = "quota_exceeded"
    http_status = status.HTTP_429_TOO_MANY_REQUESTS
    message = "Quota exceeded"


class RateLimited(AgentForgeError):
    code = "rate_limited"
    http_status = status.HTTP_429_TOO_MANY_REQUESTS
    message = "Too many requests"


class UpstreamError(AgentForgeError):
    code = "upstream_error"
    http_status = status.HTTP_502_BAD_GATEWAY
    message = "Upstream dependency failed"


class DependencyUnavailable(AgentForgeError):
    code = "dependency_unavailable"
    http_status = status.HTTP_503_SERVICE_UNAVAILABLE
    message = "Required dependency is unavailable"


def error_body(
    code: str,
    message: str,
    details: Any = None,
    *,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Build the canonical error payload."""
    return {
        "code": code,
        "message": message,
        "details": details,
        "request_id": request_id if request_id is not None else request_id_var.get(),
    }


def register_exception_handlers(app: FastAPI) -> None:
    """Attach handlers so nothing leaks a raw traceback to clients."""

    @app.exception_handler(AgentForgeError)
    async def _domain_error(_: Request, exc: AgentForgeError) -> JSONResponse:
        if exc.http_status >= 500:
            logger.error("domain error", extra={"code": exc.code, "details": exc.details})
        return JSONResponse(
            status_code=exc.http_status,
            content=error_body(exc.code, exc.message, exc.details),
            headers=_auth_header(exc),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=error_body("validation_error", "Request validation failed", exc.errors()),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=error_body(f"http_{exc.status_code}", str(exc.detail)),
            headers=_auth_header(exc),
        )

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled exception")
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=error_body("internal_error", "Internal server error"),
        )


def _auth_header(exc: Exception) -> dict[str, str]:
    if isinstance(exc, AgentForgeError) and exc.http_status == status.HTTP_401_UNAUTHORIZED:
        return {"WWW-Authenticate": "Bearer"}
    if isinstance(exc, StarletteHTTPException) and exc.status_code == status.HTTP_401_UNAUTHORIZED:
        return {"WWW-Authenticate": "Bearer"}
    return {}
