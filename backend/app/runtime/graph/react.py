"""The ``react`` graph: a LangGraph template implementing a ReAct tool loop.

The loop is deliberately provider-agnostic. Instead of relying on native function-calling
(which local Ollama models do not all support), the model is asked to answer with a single
JSON object, either ``{"action": "tool", "tool": ..., "args": {...}, "thought": ...}`` or
``{"action": "final", "content": ...}``. That keeps the whole platform runnable on the
zero-cost local path while still going through the model gateway for every call.

Safety valves (spec M2 §6): a maximum number of turns, an overall timeout (applied by the
caller) and loop detection — the same tool with identical arguments three times interrupts
the run with a readable error rather than looping forever.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from app.runtime.events import Event
from app.runtime.spec import AgentSpec

LOOP_DETECTED = "loop_detected"
MAX_TURNS_EXCEEDED = "max_turns_exceeded"
TOOL_NOT_ALLOWED = "tool_not_allowed"


class ReactState(TypedDict, total=False):
    """State threaded through the graph."""

    messages: list[dict[str, Any]]
    turns: int
    seen: dict[str, int]
    pending: dict[str, Any] | None
    final: str | None
    status: str
    error: str | None


@dataclass
class Action:
    """A parsed model decision: call a tool, or produce the final answer."""

    kind: Literal["final", "tool"]
    content: str = ""
    thought: str = ""
    tool: str | None = None
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolOutcome:
    """Minimal tool result contract consumed by the graph (decoupled from the gateway)."""

    tool: str
    status: str
    output: Any = None
    error: str | None = None


Reasoner = Callable[[list[dict[str, Any]], AgentSpec], Awaitable[Action]]
ToolRunner = Callable[[str, dict[str, Any]], Awaitable[ToolOutcome]]
Emit = Callable[[Event], Awaitable[None]]


def parse_action(text: str) -> Action:
    """Parse a model message into an :class:`Action`.

    Any output that is not a well-formed tool directive is treated as the final answer, so
    a model that ignores the protocol degrades gracefully instead of failing the run.
    """
    payload = _extract_json_object(text)
    if payload is None:
        return Action(kind="final", content=text.strip())

    thought = str(payload.get("thought") or "")
    action = str(payload.get("action") or "").lower()
    tool = payload.get("tool")

    if action == "tool" or (tool and action != "final"):
        if not tool:
            return Action(
                kind="final", content=str(payload.get("content") or text).strip(), thought=thought
            )
        args = payload.get("args")
        return Action(
            kind="tool",
            thought=thought,
            tool=str(tool),
            args=args if isinstance(args, dict) else {},
        )

    content = payload.get("content")
    if content is None:
        content = payload.get("final")
    return Action(
        kind="final", content=str(content if content is not None else text).strip(), thought=thought
    )


def args_digest(tool: str, args: dict[str, Any]) -> str:
    """Stable digest of ``(tool, args)`` used for loop detection."""
    canonical = json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(f"{tool}:{canonical}".encode()).hexdigest()


def is_loop(seen_count: int, threshold: int) -> bool:
    """True once the same tool+args has been attempted ``threshold`` times."""
    return seen_count >= threshold


def turn_budget_exhausted(turns: int, max_turns: int) -> bool:
    """True once the number of completed tool turns reaches the budget."""
    return turns >= max_turns


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """Return the first balanced JSON object in ``text``, or ``None``."""
    start = text.find("{")
    if start == -1:
        return None
    depth = 0
    end = -1
    for index in range(start, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                end = index
                break
    if end == -1:
        return None
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _configurable(config: RunnableConfig | None) -> dict[str, Any]:
    if not config:
        return {}
    return config.get("configurable", {}) or {}


def _render_assistant(action: Action) -> str:
    return json.dumps(
        {"thought": action.thought, "tool": action.tool, "args": action.args},
        ensure_ascii=False,
        default=str,
    )


async def reason_node(state: ReactState, config: RunnableConfig) -> dict[str, Any]:
    """Ask the model what to do next and record its decision in the transcript."""
    cfg = _configurable(config)
    spec: AgentSpec = cfg["spec"]
    reasoner: Reasoner = cfg["reasoner"]
    emit: Emit = cfg["emit"]
    messages = list(state.get("messages", []))

    # Per-turn context budget: tool results and retrieved passages may have grown the
    # transcript since the last call. Trim by layer priority and surface what was dropped.
    budgeter = cfg.get("budgeter")
    if budgeter is not None:
        messages, report = budgeter.trim(messages)
        sink = cfg.get("trim_sink")
        if report.changed and isinstance(sink, dict):
            sink["turn_trim_events"] = int(sink.get("turn_trim_events", 0)) + 1
            turn_dropped = sink.setdefault("turn_dropped", {})
            for layer, count in report.dropped.items():
                turn_dropped[layer] = int(turn_dropped.get(layer, 0)) + count

    action = await reasoner(list(messages), spec)

    if action.thought:
        await emit(Event("thought", {"text": action.thought}))

    if action.kind == "tool" and action.tool:
        messages.append({"role": "assistant", "content": _render_assistant(action)})
        return {"messages": messages, "pending": {"tool": action.tool, "args": action.args}}

    messages.append({"role": "assistant", "content": action.content})
    await emit(Event("token", {"text": action.content}))
    return {"messages": messages, "pending": None, "final": action.content}


async def act_node(state: ReactState, config: RunnableConfig) -> dict[str, Any]:
    """Run the pending tool call, applying the allow-list, loop detection and turn budget."""
    cfg = _configurable(config)
    spec: AgentSpec = cfg["spec"]
    tool_runner: ToolRunner = cfg["tool_runner"]
    emit: Emit = cfg["emit"]
    loop_threshold = int(cfg.get("loop_threshold", 3))

    pending = state.get("pending") or {}
    tool = str(pending.get("tool") or "")
    args = pending.get("args") or {}
    digest = args_digest(tool, args)
    seen = dict(state.get("seen", {}))
    seen[digest] = seen.get(digest, 0) + 1
    turns = int(state.get("turns", 0)) + 1
    messages = list(state.get("messages", []))

    if is_loop(seen[digest], loop_threshold):
        await emit(
            Event(
                "error",
                {
                    "code": LOOP_DETECTED,
                    "message": f"tool {tool!r} was called with identical arguments "
                    f"{seen[digest]} times; interrupting the loop",
                },
            )
        )
        messages.append(_tool_message(tool, ToolOutcome(tool, "blocked", error=LOOP_DETECTED)))
        return {
            "messages": messages,
            "pending": None,
            "seen": seen,
            "turns": turns,
            "status": LOOP_DETECTED,
            "error": LOOP_DETECTED,
        }

    await emit(Event("tool_call", {"tool": tool, "args": args}))
    if tool not in set(spec.tools or ()):
        outcome = ToolOutcome(tool=tool, status="blocked", error=TOOL_NOT_ALLOWED)
    else:
        outcome = await tool_runner(tool, args)
    await emit(
        Event(
            "tool_result",
            {
                "tool": tool,
                "status": outcome.status,
                "output": outcome.output,
                "error": outcome.error,
            },
        )
    )
    messages.append(_tool_message(tool, outcome))

    if turn_budget_exhausted(turns, spec.max_turns):
        await emit(
            Event(
                "error",
                {
                    "code": MAX_TURNS_EXCEEDED,
                    "message": f"exceeded max_turns={spec.max_turns}",
                },
            )
        )
        return {
            "messages": messages,
            "pending": None,
            "seen": seen,
            "turns": turns,
            "status": MAX_TURNS_EXCEEDED,
            "error": MAX_TURNS_EXCEEDED,
        }

    return {"messages": messages, "pending": None, "seen": seen, "turns": turns}


def _tool_message(tool: str, outcome: ToolOutcome) -> dict[str, Any]:
    return {
        "role": "tool",
        "content": json.dumps(
            {
                "tool": tool,
                "status": outcome.status,
                "output": outcome.output,
                "error": outcome.error,
            },
            ensure_ascii=False,
            default=str,
        ),
    }


def route_after_reason(state: ReactState) -> str:
    if state.get("final") is not None or state.get("pending") is None:
        return "end"
    return "act"


def route_after_act(state: ReactState) -> str:
    if state.get("status") and state["status"] != "running":
        return "end"
    return "reason"


def initial_state(messages: list[dict[str, Any]]) -> ReactState:
    return {
        "messages": messages,
        "turns": 0,
        "seen": {},
        "pending": None,
        "final": None,
        "status": "running",
        "error": None,
    }


def build_react_graph():  # type: ignore[no-untyped-def]
    """Compile the ``react`` graph. Reasoner/tool-runner/spec/emit are passed via config."""
    graph = StateGraph(ReactState)
    graph.add_node("reason", reason_node)
    graph.add_node("act", act_node)
    graph.add_edge(START, "reason")
    graph.add_conditional_edges("reason", route_after_reason, {"act": "act", "end": END})
    graph.add_conditional_edges("act", route_after_act, {"reason": "reason", "end": END})
    return graph.compile()
