"""Temporal wiring for the durable agent run (workflow + activities)."""

from __future__ import annotations

from app.runtime.workflow.activities import ACTIVITIES
from app.runtime.workflow.workflow import AgentRunWorkflow

WORKFLOWS = [AgentRunWorkflow]

__all__ = ["ACTIVITIES", "WORKFLOWS", "AgentRunWorkflow"]
