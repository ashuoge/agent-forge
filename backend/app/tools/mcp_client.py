"""MCP client: discover and call tools exposed by external MCP servers (M3).

Mounted servers are reached over stdio (spawn a process) or streamable HTTP. Tool contracts
are imported into ``tool_registry`` with ``endpoint_type="mcp"``; the gateway then dispatches
those calls through this module, so ACL, policy, validation, scheduling and audit are shared
with built-in tools.

Connection headers and environment variables may contain credentials, so they are stored
encrypted with the same Fernet key used by :mod:`app.governance.secrets`.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from app.governance.secrets import decrypt_secret, encrypt_secret
from app.tools.contracts import ToolExecutionError

Transport = Literal["stdio", "streamable_http"]


@dataclass(frozen=True)
class McpConnection:
    """Everything needed to open a session with one MCP server."""

    transport: Transport
    timeout_s: float = 20.0
    command: str | None = None
    args: tuple[str, ...] = ()
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.transport == "stdio" and not self.command:
            raise ValueError("stdio MCP servers require a command")
        if self.transport == "streamable_http" and not self.url:
            raise ValueError("streamable_http MCP servers require a url")

    def to_storage(self) -> dict[str, Any]:
        """Serialise for ``contract_json["mcp"]``; secrets are encrypted at rest."""
        data: dict[str, Any] = {
            "transport": self.transport,
            "timeout_s": self.timeout_s,
            "command": self.command,
            "args": list(self.args),
            "cwd": self.cwd,
            "url": self.url,
        }
        if self.env:
            data["env_encrypted"] = encrypt_secret(json.dumps(self.env, sort_keys=True))
        if self.headers:
            data["headers_encrypted"] = encrypt_secret(json.dumps(self.headers, sort_keys=True))
        return data

    @classmethod
    def from_storage(cls, data: dict[str, Any]) -> McpConnection:
        env = _decrypt_json(data.get("env_encrypted"))
        headers = _decrypt_json(data.get("headers_encrypted"))
        return cls(
            transport=str(data.get("transport") or "streamable_http"),  # type: ignore[arg-type]
            timeout_s=float(data.get("timeout_s") or 20.0),
            command=data.get("command"),
            args=tuple(str(item) for item in (data.get("args") or [])),
            cwd=data.get("cwd"),
            env={str(k): str(v) for k, v in env.items()},
            url=data.get("url"),
            headers={str(k): str(v) for k, v in headers.items()},
        )


def _decrypt_json(value: Any) -> dict[str, Any]:
    if not value:
        return {}
    try:
        decoded = json.loads(decrypt_secret(str(value)))
    except (ValueError, json.JSONDecodeError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


@dataclass(frozen=True)
class McpToolInfo:
    name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None = None


@asynccontextmanager
async def _session(connection: McpConnection) -> AsyncIterator[ClientSession]:
    if connection.transport == "stdio":
        params = StdioServerParameters(
            command=connection.command or "",
            args=list(connection.args),
            env={**os.environ, **connection.env} if connection.env else None,
            cwd=connection.cwd,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await asyncio.wait_for(session.initialize(), timeout=connection.timeout_s)
                yield session
    else:
        http_client = create_mcp_http_client(headers=connection.headers or None)
        async with streamable_http_client(connection.url or "", http_client=http_client) as (
            read,
            write,
        ):
            async with ClientSession(read, write) as session:
                await asyncio.wait_for(session.initialize(), timeout=connection.timeout_s)
                yield session


async def discover_mcp_tools(connection: McpConnection) -> list[McpToolInfo]:
    """Connect once and return the tool contracts advertised by the server."""
    async with _session(connection) as session:
        result = await asyncio.wait_for(session.list_tools(), timeout=connection.timeout_s)
    tools: list[McpToolInfo] = []
    for tool in result.tools:
        schema = getattr(tool, "input_schema", None) or {"type": "object", "properties": {}}
        if schema.get("type") != "object":
            schema = {"type": "object", "properties": schema.get("properties", {})}
        output_schema = getattr(tool, "output_schema", None)
        tools.append(
            McpToolInfo(
                name=tool.name,
                description=getattr(tool, "description", "") or "",
                input_schema=schema,
                output_schema=output_schema if isinstance(output_schema, dict) else None,
            )
        )
    return tools


async def call_mcp_tool(
    connection: McpConnection, tool_name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    """Invoke one remote tool and normalise the MCP result for the tool gateway."""
    async with _session(connection) as session:
        result = await asyncio.wait_for(
            session.call_tool(tool_name, arguments), timeout=connection.timeout_s
        )
    payload = result.model_dump(by_alias=True, exclude_none=True)
    if getattr(result, "is_error", False):
        raise ToolExecutionError(
            f"MCP tool {tool_name!r} failed: {_content_text(payload.get('content'))}"
        )
    return payload


def _content_text(content: Any) -> str:
    if not isinstance(content, list):
        return str(content)
    parts: list[str] = []
    for item in content:
        if isinstance(item, dict) and item.get("text"):
            parts.append(str(item["text"]))
    return " ".join(parts) or "remote tool reported an error"
