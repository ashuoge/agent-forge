"""Server-Sent Event types emitted by the agent runtime.

The wire contract is the six event kinds required by the spec: ``token``, ``thought``,
``tool_call``, ``tool_result``, ``done`` and ``error``. A client can render the
"think → call → observe → answer" sequence from these alone.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

SSE_EVENT_TYPES = ("token", "thought", "tool_call", "tool_result", "done", "error")

SSE_DONE_SENTINEL = "done"


@dataclass
class Event:
    """One SSE frame."""

    type: str
    data: dict[str, Any] = field(default_factory=dict)

    def to_sse(self) -> str:
        """Render as an SSE frame (``event:`` + ``data:`` + blank line)."""
        payload = json.dumps(self.data, ensure_ascii=False, default=str)
        return f"event: {self.type}\ndata: {payload}\n\n"


def run_channel(run_id: str) -> str:
    """Redis pub/sub channel carrying events for one durable run."""
    return f"agentforge:run:{run_id}"
