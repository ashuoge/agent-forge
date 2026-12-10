"""Shared DTOs: pagination envelope and error body."""

from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    """Standard paginated list response."""

    items: list[T] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    size: int = 20


class ErrorBody(BaseModel):
    """Canonical error payload returned by every handler."""

    code: str
    message: str
    details: Any = None
    request_id: str = ""


class HealthStatus(BaseModel):
    status: str
    checks: dict[str, str] = Field(default_factory=dict)
    version: str = ""
    env: str = ""


def paginate(items: list[T], total: int, page: int, size: int) -> Page[T]:
    return Page[T](items=items, total=total, page=page, size=size)
