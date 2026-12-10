"""``http_fetch`` — fetch an HTTP(S) resource from an allow-listed domain.

The host of both the request and the final redirect target must be allow-listed; when the
allow-list is empty every host is refused. Responses are size-capped.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

from app.tools.context import ToolContext
from app.tools.contracts import ToolContract, ToolExecutionError

CONTRACT = ToolContract(
    name="http_fetch",
    description="Fetch a URL over HTTP(S). Only allow-listed domains are reachable.",
    input_schema={
        "type": "object",
        "properties": {
            "url": {"type": "string", "minLength": 1, "maxLength": 2048},
            "method": {"type": "string", "enum": ["GET", "HEAD"], "default": "GET"},
        },
        "required": ["url"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "status": {"type": "integer"},
            "content_type": {"type": "string"},
            "body": {"type": "string"},
            "truncated": {"type": "boolean"},
        },
        "required": ["status", "body"],
    },
    timeout_s=15.0,
    idempotent=True,
    risk_level="medium",
)


def host_is_allowed(host: str, allowlist: list[str]) -> bool:
    """True when ``host`` equals an entry or is a subdomain of one."""
    host = (host or "").lower().rstrip(".")
    for entry in allowlist:
        candidate = entry.strip().lower().rstrip(".")
        if candidate and (host == candidate or host.endswith("." + candidate)):
            return True
    return False


async def run(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    url = args["url"]
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ToolExecutionError("only http and https URLs are supported")
    allowlist = ctx.settings.tools__http_allowlist
    if not host_is_allowed(parsed.hostname or "", allowlist):
        raise ToolExecutionError("domain is not in the allow-list")

    method = args.get("method", "GET")
    limit = ctx.settings.tools__http_max_bytes
    async with httpx.AsyncClient(
        timeout=ctx.settings.tools__http_timeout_s, follow_redirects=True
    ) as client:
        try:
            response = await client.request(method, url)
        except httpx.HTTPError as exc:
            raise ToolExecutionError(f"request failed: {exc}") from exc

    final_host = urlparse(str(response.url)).hostname or ""
    if not host_is_allowed(final_host, allowlist):
        raise ToolExecutionError("redirect target is not in the allow-list")

    body = response.text
    truncated = len(body) > limit
    return {
        "status": response.status_code,
        "content_type": response.headers.get("content-type", ""),
        "body": body[:limit],
        "truncated": truncated,
    }
