"""Execution context handed to tool handlers.

Handlers receive everything they need through this object rather than reaching for
process globals, which keeps them testable and keeps the model gateway as the only path
to a model.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings


@dataclass
class ToolContext:
    """Services available to a built-in tool handler during one invocation."""

    settings: Settings
    session: AsyncSession | None = None
    # A `ModelGateway`-compatible object exposing ``embed(texts, alias=...)``.
    models: Any = None
    # An ``AsyncQdrantClient``-compatible object.
    qdrant: Any = None
