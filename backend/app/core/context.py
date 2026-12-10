"""Request-scoped ambient context.

Values set here are visible to structured logging and to the ORM-level tenant filter
without being threaded through every function signature.
"""

from __future__ import annotations

from contextvars import ContextVar

request_id_var: ContextVar[str] = ContextVar("request_id", default="")
tenant_id_var: ContextVar[str] = ContextVar("tenant_id", default="")
user_id_var: ContextVar[str] = ContextVar("user_id", default="")
trace_id_var: ContextVar[str] = ContextVar("trace_id", default="")
span_id_var: ContextVar[str] = ContextVar("span_id", default="")


def current_tenant_id() -> str | None:
    """Return the active tenant id, or ``None`` outside a tenant-scoped request."""
    value = tenant_id_var.get()
    return value or None


def current_user_id() -> str | None:
    return user_id_var.get() or None


def current_trace_id() -> str | None:
    value = trace_id_var.get()
    return value or None


def current_span_id() -> str | None:
    value = span_id_var.get()
    return value or None
