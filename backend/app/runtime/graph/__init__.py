"""LangGraph template registry for the agent runtime."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.core.exceptions import ValidationError
from app.runtime.graph.react import build_react_graph


def _build_plan_execute_graph():  # type: ignore[no-untyped-def]
    # Imported lazily: app.runtime.__init__ imports the executor, which imports this
    # registry, so a module-level multiagent import would create a cycle.
    from app.multiagent.graph import build_plan_execute_graph

    return build_plan_execute_graph()


_TEMPLATES: dict[str, Callable[[], Any]] = {
    "react": build_react_graph,
    "plan_execute": _build_plan_execute_graph,
}


def available_templates() -> tuple[str, ...]:
    return tuple(sorted(_TEMPLATES))


def build_graph(template: str):  # type: ignore[no-untyped-def]
    """Compile the graph for ``template``; unknown templates fail loudly."""
    builder = _TEMPLATES.get(template)
    if builder is None:
        raise ValidationError(
            f"graph template {template!r} is not available",
            code="graph_template_unavailable",
            details={"available": list(available_templates())},
        )
    return builder()


__all__ = ["available_templates", "build_graph"]
