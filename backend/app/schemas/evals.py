"""M6 evaluation DTOs: datasets, runs, bad cases, judge calibration and the online queue."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class CaseIn(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    expected: str | None = None
    relevant_doc_ids: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    source: str = "hand"
    metadata: dict[str, Any] = Field(default_factory=dict)


class DatasetCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    version: str = Field(default="1", max_length=40)
    source: Literal["hand", "synthetic", "production"] = "hand"
    cases: list[CaseIn] | None = None
    data: str | None = Field(default=None, description="Raw CSV/JSON/JSONL payload")
    format: Literal["json", "jsonl", "csv"] | None = None


class DatasetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    version: str
    item_count: int
    source: str
    created_at: datetime


class RunCreateRequest(BaseModel):
    dataset_id: uuid.UUID
    agent_version_id: uuid.UUID | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    dataset_id: uuid.UUID
    agent_version_id: uuid.UUID | None = None
    status: str
    judge_version: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    metrics: dict[str, Any] = Field(default_factory=dict)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class BadCaseOut(BaseModel):
    id: uuid.UUID
    question: str
    expected: str | None = None
    actual: str | None = None
    failure_type: str | None = None
    trace_id: str | None = None
    scores: dict[str, Any] = Field(default_factory=dict)


class CalibrationOut(BaseModel):
    judge_version: str
    kappa: float
    agreement: float
    n: int
    passed: bool
    labels_source: str = ""
    labels: list[str] = Field(default_factory=list)


class OnlineSampleOut(BaseModel):
    id: str
    question: str
    answer: str = ""
    refused: bool = False
    session_id: str | None = None
    trace_id: str = ""
    score: float | None = None
    feedback: str | None = None
    created_at: str


class OnlinePromoteRequest(BaseModel):
    dataset_id: uuid.UUID
    expected: str | None = None
    relevant_doc_ids: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
