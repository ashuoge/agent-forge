"""``file_read`` — read a UTF-8 text file from a sandboxed directory.

Any path that escapes the sandbox (absolute paths, ``..`` traversal, symlink targets) is
refused, as are files larger than the configured byte cap.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.tools.context import ToolContext
from app.tools.contracts import ToolContract, ToolExecutionError

CONTRACT = ToolContract(
    name="file_read",
    description="Read a UTF-8 text file from the sandboxed document directory.",
    input_schema={
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "description": "Path relative to the sandbox root.",
            }
        },
        "required": ["path"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
            "bytes": {"type": "integer"},
        },
        "required": ["path", "content", "bytes"],
    },
    timeout_s=5.0,
    idempotent=True,
    risk_level="medium",
)


def sandbox_root(ctx: ToolContext) -> Path:
    root = ctx.settings.tools__file_sandbox_dir or str(ctx.settings.repo_root / "var" / "sandbox")
    return Path(root).resolve()


def resolve_within_sandbox(ctx: ToolContext, raw_path: str) -> Path:
    """Resolve ``raw_path`` under the sandbox root or raise :class:`ToolExecutionError`."""
    if "\x00" in raw_path:
        raise ToolExecutionError("path contains a null byte")
    candidate_input = Path(raw_path)
    if candidate_input.is_absolute():
        raise ToolExecutionError("absolute paths are not permitted")
    root = sandbox_root(ctx)
    candidate = (root / candidate_input).resolve()
    if candidate != root and root not in candidate.parents:
        raise ToolExecutionError("path escapes the sandbox directory")
    return candidate


async def run(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    target = resolve_within_sandbox(ctx, args["path"])
    if not target.exists() or not target.is_file():
        raise ToolExecutionError("file not found")
    size = target.stat().st_size
    limit = ctx.settings.tools__file_max_bytes
    if size > limit:
        raise ToolExecutionError(f"file exceeds the {limit}-byte limit")
    content = target.read_text(encoding="utf-8", errors="replace")
    return {"path": str(target.relative_to(sandbox_root(ctx))), "content": content, "bytes": size}
