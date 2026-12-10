"""Schemas for the long-term memory API."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field


class MemoryFactCreate(BaseModel):
    content: str = Field(..., min_length=1, max_length=2000)
    kind: str = Field(default="fact", description="fact | preference")
    source: str | None = Field(default=None, max_length=60)
    session_id: uuid.UUID | None = None


class MemoryFactOut(BaseModel):
    id: uuid.UUID
    kind: str
    content: str
    source: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}
