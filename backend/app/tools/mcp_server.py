"""MCP server exposing the built-in tools over stdio and streamable HTTP.

The exposed handler set is fixed to the built-in tools; each handler forwards to the
tool gateway (via :func:`_invoke_via_gateway` by default), so MCP callers get exactly the
same authorisation, validation, scheduling and audit path as in-process callers.

Run it directly::

    python -m app.tools.mcp_server stdio
    python -m app.tools.mcp_server streamable-http
"""

from __future__ import annotations

import sys
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server.mcpserver import MCPServer

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.tools.builtin import BUILTIN_TOOLS
from app.tools.gateway import ToolGateway

Invoker = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]

SERVER_NAME = "agentforge-tools"


def _description(name: str) -> str:
    return BUILTIN_TOOLS[name].contract.description


async def _invoke_via_gateway(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Default MCP handler: run the tool through the gateway in its own session."""
    factory = get_session_factory()
    async with factory() as session:
        gateway = ToolGateway(session, settings=get_settings())
        result = await gateway.invoke(name, args)
        await session.commit()
    return {"status": result.status, "output": result.output, "error": result.error}


def build_mcp_server(invoke: Invoker | None = None) -> MCPServer:
    """Build an MCP server whose tools mirror the built-in tool contracts."""
    handler = invoke or _invoke_via_gateway
    server = MCPServer(
        SERVER_NAME,
        version=get_settings().app__version,
        instructions="AgentForge built-in tools (kb_search, sql_query, http_fetch, "
        "file_read, calculator).",
    )

    @server.tool(description=_description("calculator"))
    async def calculator(expression: str) -> dict[str, Any]:
        return await handler("calculator", {"expression": expression})

    @server.tool(description=_description("kb_search"))
    async def kb_search(
        query: str, top_k: int = 5, collection: str | None = None
    ) -> dict[str, Any]:
        return await handler(
            "kb_search", {"query": query, "top_k": top_k, "collection": collection}
        )

    @server.tool(description=_description("sql_query"))
    async def sql_query(sql: str, limit: int = 100) -> dict[str, Any]:
        return await handler("sql_query", {"sql": sql, "limit": limit})

    @server.tool(description=_description("http_fetch"))
    async def http_fetch(url: str, method: str = "GET") -> dict[str, Any]:
        return await handler("http_fetch", {"url": url, "method": method})

    @server.tool(description=_description("file_read"))
    async def file_read(path: str) -> dict[str, Any]:
        return await handler("file_read", {"path": path})

    return server


def run_stdio() -> None:
    """Serve the built-in tools over stdio (for MCP clients that spawn a process)."""
    build_mcp_server().run(transport="stdio")


def streamable_http_app():  # type: ignore[no-untyped-def]
    """Return a Starlette app serving the tools over the MCP streamable-HTTP transport."""
    return build_mcp_server().streamable_http_app()


def main(argv: list[str] | None = None) -> None:
    args = argv if argv is not None else sys.argv[1:]
    transport = args[0] if args else "stdio"
    if transport not in ("stdio", "streamable-http"):
        raise SystemExit(f"unknown transport {transport!r}; use 'stdio' or 'streamable-http'")
    build_mcp_server().run(transport=transport)  # type: ignore[arg-type]


if __name__ == "__main__":
    main()
