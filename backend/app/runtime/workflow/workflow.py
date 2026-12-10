"""The durable agent-run workflow (Temporal).

One workflow execution models one user turn and is orchestrated as
``begin → (reason → act)* → finish``. Every graph node is an activity, so each model and
tool call is individually retried and timed out, and a run survives worker restarts. The
safety valves (loop detection and the turn budget) live in the workflow itself, so they
still hold when an activity is retried.
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from decimal import Decimal
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from app.runtime.workflow import activities

LOOP_DETECTED = "loop_detected"
MAX_TURNS_EXCEEDED = "max_turns_exceeded"

_BEGIN_TIMEOUT = timedelta(seconds=60)
_REASON_TIMEOUT = timedelta(seconds=180)
_TOOL_TIMEOUT = timedelta(seconds=120)
_FINISH_TIMEOUT = timedelta(seconds=60)
_RETRY = RetryPolicy(maximum_attempts=2)


def _digest(tool: str, args: dict[str, Any]) -> str:
    canonical = json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(f"{tool}:{canonical}".encode()).hexdigest()


def _render_assistant(action: dict[str, Any]) -> str:
    return json.dumps(
        {
            "thought": action.get("thought") or "",
            "tool": action.get("tool"),
            "args": action.get("args") or {},
        },
        ensure_ascii=False,
        default=str,
    )


def _observed(tool: str, status: str, output: Any, error: str | None) -> str:
    return json.dumps(
        {"tool": tool, "status": status, "output": output, "error": error},
        ensure_ascii=False,
        default=str,
    )


@workflow.defn
class AgentRunWorkflow:
    """Durable execution of a single agent turn."""

    @workflow.run
    async def run(self, request: dict[str, Any]) -> dict[str, Any]:
        session_id = str(request["session_id"])
        user_message = str(request["user_message"])
        trace_id = str(request.get("trace_id") or "")
        run_id = str(request["run_id"])

        begin = await workflow.execute_activity(
            activities.begin_run_activity,
            activities.BeginRunRequest(
                session_id=session_id,
                user_message=user_message,
                trace_id=trace_id,
                run_id=run_id,
            ),
            start_to_close_timeout=_BEGIN_TIMEOUT,
            retry_policy=_RETRY,
        )
        spec: dict[str, Any] = begin.spec or {}
        messages: list[dict[str, Any]] = list(begin.messages)
        max_turns = int(spec.get("max_turns") or 8)
        loop_threshold = int(spec.get("loop_threshold") or request.get("loop_threshold") or 3)

        seen: dict[str, int] = {}
        turns = 0
        prompt_tokens = 0
        completion_tokens = 0
        cost = Decimal("0")
        status = "completed"
        final = ""
        error_code: str | None = None
        error_message: str | None = None

        while True:
            reason = await workflow.execute_activity(
                activities.reason_activity,
                activities.ReasonRequest(
                    session_id=session_id,
                    messages=messages,
                    spec=spec,
                    artifact_hash=begin.artifact_hash,
                    trace_id=trace_id,
                    run_id=run_id,
                ),
                start_to_close_timeout=_REASON_TIMEOUT,
                retry_policy=_RETRY,
            )
            prompt_tokens += int(reason.prompt_tokens or 0)
            completion_tokens += int(reason.completion_tokens or 0)
            cost += Decimal(reason.cost or "0")

            action = reason.action or {}
            if action.get("kind") == "final":
                final = str(action.get("content") or "")
                break

            tool = str(action.get("tool") or "")
            args = action.get("args") or {}
            messages = messages + [{"role": "assistant", "content": _render_assistant(action)}]

            digest = _digest(tool, args)
            seen[digest] = seen.get(digest, 0) + 1
            turns += 1

            if seen[digest] >= loop_threshold:
                error_code = LOOP_DETECTED
                error_message = (
                    f"tool {tool!r} was called with identical arguments {seen[digest]} times"
                )
                status = LOOP_DETECTED
                messages = messages + [
                    {"role": "tool", "content": _observed(tool, "blocked", None, LOOP_DETECTED)}
                ]
                break

            observed = await workflow.execute_activity(
                activities.tool_activity,
                activities.ToolRequest(
                    session_id=session_id, tool=tool, args=args, trace_id=trace_id, run_id=run_id
                ),
                start_to_close_timeout=_TOOL_TIMEOUT,
                retry_policy=_RETRY,
            )
            messages = messages + [
                {
                    "role": "tool",
                    "content": _observed(
                        observed.tool, observed.status, observed.output, observed.error
                    ),
                }
            ]

            if turns >= max_turns:
                error_code = MAX_TURNS_EXCEEDED
                error_message = f"exceeded max_turns={max_turns}"
                status = MAX_TURNS_EXCEEDED
                break

        tokens = prompt_tokens + completion_tokens
        finish = await workflow.execute_activity(
            activities.finish_run_activity,
            activities.FinishRunRequest(
                session_id=session_id,
                run_id=run_id,
                trace_id=trace_id,
                artifact_hash=begin.artifact_hash,
                status=status,
                final=final,
                turns=turns,
                tokens=tokens,
                cost=str(cost),
                error_code=error_code,
                error_message=error_message,
            ),
            start_to_close_timeout=_FINISH_TIMEOUT,
            retry_policy=_RETRY,
        )
        return {
            "session_id": session_id,
            "run_id": run_id,
            "status": finish.status,
            "final": finish.final,
            "turns": finish.turns,
            "tokens": finish.tokens,
            "cost": finish.cost,
            "artifact_hash": begin.artifact_hash,
            "trace_id": trace_id,
            "engine": "temporal",
        }


__all__ = ["AgentRunWorkflow", "LOOP_DETECTED", "MAX_TURNS_EXCEEDED"]
