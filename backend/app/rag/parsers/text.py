"""Plain-text and Markdown parsers.

Markdown additionally tracks ATX headings (``# ...``) so heading-aware chunking can group
sections; plain text yields a single segment.
"""

from __future__ import annotations

import re

from app.rag.parsers.base import ParsedSegment, normalize_text

_ATX_RE = re.compile(r"^(#{1,6})\s+(.*)$")


def parse_text(data: bytes, text: str, *, filename: str) -> list[ParsedSegment]:  # noqa: ARG001
    cleaned = normalize_text(text)
    if not cleaned:
        return []
    return [ParsedSegment(text=cleaned)]


def parse_markdown(data: bytes, text: str, *, filename: str) -> list[ParsedSegment]:  # noqa: ARG001
    """Split Markdown into one segment per heading section."""
    segments: list[ParsedSegment] = []
    current_heading: str | None = None
    buffer: list[str] = []

    def flush() -> None:
        body = normalize_text("\n".join(buffer))
        if body:
            segments.append(ParsedSegment(text=body, heading=current_heading))

    for raw_line in text.replace("\r\n", "\n").split("\n"):
        match = _ATX_RE.match(raw_line.strip())
        if match:
            flush()
            buffer = []
            current_heading = match.group(2).strip() or None
            continue
        buffer.append(raw_line)
    flush()

    if not segments:
        fallback = normalize_text(text)
        if fallback:
            segments.append(ParsedSegment(text=fallback))
    return segments
