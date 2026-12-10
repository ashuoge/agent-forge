"""Structured JSON logging.

Every log record carries the ambient request context (``request_id`` / ``tenant_id`` /
``user_id``) via context variables, so lines can be aggregated by request id without
threading the identifiers through every call site.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from app.core.context import request_id_var, tenant_id_var, user_id_var

# Attributes present on every LogRecord; anything else the caller passes via
# ``extra=`` is treated as a structured field.
_RESERVED = {
    "name",
    "msg",
    "args",
    "levelname",
    "levelno",
    "pathname",
    "filename",
    "module",
    "exc_info",
    "exc_text",
    "stack_info",
    "lineno",
    "funcName",
    "created",
    "msecs",
    "relativeCreated",
    "thread",
    "threadName",
    "processName",
    "process",
    "taskName",
    "message",
    "asctime",
}

# Keys whose values must never be written to logs in plaintext.
_SENSITIVE_KEYS = {
    "password",
    "password_hash",
    "api_key",
    "apikey",
    "authorization",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "jwt",
    "fernet_key",
    "aws_secret_access_key",
}


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: ("***" if key.lower() in _SENSITIVE_KEYS else _redact(val))
            for key, val in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


class JsonFormatter(logging.Formatter):
    """Render log records as single-line JSON."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)

        for key, value in record.__dict__.items():
            if key in _RESERVED or key.startswith("_"):
                continue
            payload[key] = _redact(value)

        for name, var in (
            ("request_id", request_id_var),
            ("tenant_id", tenant_id_var),
            ("user_id", user_id_var),
        ):
            value = var.get()
            if value:
                payload.setdefault(name, value)

        return json.dumps(payload, default=str, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    """Human-readable fallback for local debugging."""

    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        ctx = {
            "request_id": request_id_var.get(),
            "tenant_id": tenant_id_var.get(),
        }
        suffix = " ".join(f"{k}={v}" for k, v in ctx.items() if v)
        return f"{base} {suffix}".rstrip()


def configure_logging(level: str = "INFO", json_output: bool = True) -> None:
    """Install the root handler. Safe to call multiple times."""
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level.upper())

    handler = logging.StreamHandler(sys.stdout)
    if json_output:
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(TextFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root.addHandler(handler)

    # Align uvicorn's loggers with ours and avoid duplicate lines.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True

    # Third-party libraries can be noisy at DEBUG.
    for noisy in ("httpx", "httpcore", "asyncio", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    """Return a namespaced logger."""
    return logging.getLogger(f"agentforge.{name}" if not name.startswith("agentforge") else name)
