"""Tool catalogue, testing and ACL DTOs."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class ToolOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    risk_level: str
    status: str
    endpoint_type: str
    version: str
    timeout_s: float
    idempotent: bool
    required_permission: str
    input_schema: dict[str, Any]
    mcp_server: str | None = None


class ToolStatusUpdate(BaseModel):
    status: Literal["active", "disabled"]


class McpMountRequest(BaseModel):
    """Mount one external MCP server and import its tools into the registry."""

    server: str = Field(min_length=1, max_length=60, pattern=r"^[A-Za-z0-9_.-]+$")
    transport: Literal["stdio", "streamable_http"] = "streamable_http"
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    cwd: str | None = None
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    env: dict[str, str] = Field(default_factory=dict)
    risk_level: Literal["low", "medium", "high"] = "medium"
    prefix: bool = True
    timeout_s: float = Field(default=20.0, ge=1, le=120)

    @model_validator(mode="after")
    def _validate_transport(self) -> McpMountRequest:
        if self.transport == "stdio" and not self.command:
            raise ValueError("stdio MCP servers require a command")
        if self.transport == "streamable_http" and not self.url:
            raise ValueError("streamable_http MCP servers require a url")
        return self


class McpMountResponse(BaseModel):
    server: str
    tools: list[ToolOut] = Field(default_factory=list)


class McpServerOut(BaseModel):
    server: str
    transport: str
    tool_count: int


class McpUnmountResponse(BaseModel):
    server: str
    deleted: int


class ToolTestRequest(BaseModel):
    args: dict[str, Any] = Field(default_factory=dict)
    agent_id: uuid.UUID | None = Field(
        default=None, description="When set, the agent's ACL is enforced for this test call."
    )


class ToolTestResponse(BaseModel):
    tool: str
    status: str
    output: Any = None
    error: str | None = None
    latency_ms: int = 0
    policy_decision: str | None = None


class ToolAclSetRequest(BaseModel):
    agent_id: uuid.UUID
    allowed: bool = True


class ToolAclOut(BaseModel):
    id: uuid.UUID
    agent_id: uuid.UUID
    tool_id: uuid.UUID
    allowed: bool
