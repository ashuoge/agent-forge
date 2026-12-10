"""Tool contracts: the declarative boundary between a model and an executable tool.

A :class:`ToolContract` is the single source of truth for a tool's I/O shape and execution
policy. Contracts are stored verbatim in ``tool_registry.contract_json`` and validated
against JSON Schema before any handler runs, so an invalid call never reaches a tool.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

RISK_LEVELS = ("low", "medium", "high")
ENDPOINT_TYPES = ("builtin", "mcp")


class ToolExecutionError(Exception):
    """Raised by a tool handler when it cannot complete (a retryable/recorded failure)."""


@dataclass(frozen=True)
class ToolContract:
    """Everything the gateway needs to authorize, validate and schedule one tool."""

    name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] = field(default_factory=dict)
    timeout_s: float = 10.0
    idempotent: bool = True
    required_permission: str = "tool:invoke"
    risk_level: str = "low"
    version: str = "1"
    endpoint_type: str = "builtin"

    def __post_init__(self) -> None:
        if self.risk_level not in RISK_LEVELS:
            raise ValueError(f"risk_level must be one of {RISK_LEVELS}, got {self.risk_level!r}")
        if self.endpoint_type not in ENDPOINT_TYPES:
            raise ValueError(
                f"endpoint_type must be one of {ENDPOINT_TYPES}, got {self.endpoint_type!r}"
            )
        if not self.name:
            raise ValueError("tool contract requires a name")
        if self.input_schema.get("type") != "object":
            raise ValueError(f"tool {self.name!r} input_schema must describe an object")

    def to_json(self) -> dict[str, Any]:
        """Serialise for storage in ``tool_registry.contract_json``."""
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
            "output_schema": self.output_schema,
            "timeout_s": self.timeout_s,
            "idempotent": self.idempotent,
            "required_permission": self.required_permission,
            "risk_level": self.risk_level,
            "version": self.version,
            "endpoint_type": self.endpoint_type,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> ToolContract:
        return cls(
            name=data["name"],
            description=data.get("description", ""),
            input_schema=data.get("input_schema") or {"type": "object", "properties": {}},
            output_schema=data.get("output_schema") or {},
            timeout_s=float(data.get("timeout_s", 10.0)),
            idempotent=bool(data.get("idempotent", True)),
            required_permission=data.get("required_permission", "tool:invoke"),
            risk_level=data.get("risk_level", "low"),
            version=str(data.get("version", "1")),
            endpoint_type=data.get("endpoint_type", "builtin"),
        )

    def validate_args(self, args: Any) -> list[str]:
        """Return a list of human-readable validation errors (empty means valid)."""
        if not isinstance(args, dict):
            return ["arguments must be a JSON object"]
        try:
            validator = Draft202012Validator(self.input_schema)
        except SchemaError as exc:
            return [f"invalid tool schema: {exc.message}"]
        errors: list[str] = []
        for error in sorted(validator.iter_errors(args), key=lambda e: list(e.path)):
            location = "/".join(str(p) for p in error.path) or "(root)"
            errors.append(f"{location}: {error.message}")
        return errors


def args_digest(args: Any) -> str:
    """Deterministic, non-reversible digest of call arguments (for the audit trail)."""
    blob = json.dumps(args, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(blob).hexdigest()
