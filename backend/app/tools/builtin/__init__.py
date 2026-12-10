"""Registry of the built-in tools shipped with the platform."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.tools.builtin import calculator, file_read, http_fetch, kb_search, sql_query
from app.tools.context import ToolContext
from app.tools.contracts import ToolContract

BuiltinHandler = Callable[[ToolContext, dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class BuiltinTool:
    contract: ToolContract
    run: BuiltinHandler


BUILTIN_TOOLS: dict[str, BuiltinTool] = {
    tool.CONTRACT.name: BuiltinTool(contract=tool.CONTRACT, run=tool.run)
    for tool in (kb_search, sql_query, http_fetch, file_read, calculator)
}


def builtin_contracts() -> list[ToolContract]:
    """Contracts for every built-in tool, in a stable order."""
    return [BUILTIN_TOOLS[name].contract for name in sorted(BUILTIN_TOOLS)]


def get_builtin(name: str) -> BuiltinTool | None:
    return BUILTIN_TOOLS.get(name)
