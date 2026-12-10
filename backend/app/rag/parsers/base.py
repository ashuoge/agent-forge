"""Parser contract shared by every supported document format.

A parser turns raw bytes into a list of :class:`ParsedSegment` — logical blocks that keep
the provenance (page number, heading, sheet/row range) needed for citations. Parsers never
raise bare exceptions: an unparseable document surfaces as :class:`ParseError` carrying a
human-readable reason, so ingestion status can record *why* a file failed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.exceptions import AgentForgeError


class ParseError(AgentForgeError):
    code = "parse_error"
    http_status = 422
    message = "Document could not be parsed"


@dataclass
class ParsedSegment:
    """One logical block of extracted text with its provenance."""

    text: str
    page: int | None = None
    heading: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParsedDocument:
    filename: str
    mime: str
    segments: list[ParsedSegment]

    @property
    def text(self) -> str:
        return "\n\n".join(seg.text for seg in self.segments if seg.text.strip())


# Extension -> canonical mime. The extension wins over a declared mime because browsers
# routinely send generic types for uploads.
EXTENSION_MIME: dict[str, str] = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".html": "text/html",
    ".htm": "text/html",
    ".csv": "text/csv",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xlsm": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}

GENERIC_MIMES = {"", "application/octet-stream", "binary/octet-stream"}

_WHITESPACE_RE = re.compile(r"[ \t\u00a0]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")


def detect_mime(filename: str, declared: str | None) -> str:
    """Resolve the effective mime type for an uploaded document."""
    suffix = Path(filename or "").suffix.lower()
    if suffix in EXTENSION_MIME:
        return EXTENSION_MIME[suffix]
    if declared and declared not in GENERIC_MIMES:
        return declared.split(";", 1)[0].strip().lower()
    return "text/plain"


def normalize_text(text: str) -> str:
    """Collapse runs of whitespace while preserving paragraph breaks."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = _WHITESPACE_RE.sub(" ", text)
    lines = [line.rstrip() for line in text.split("\n")]
    return _BLANK_LINES_RE.sub("\n\n", "\n".join(lines)).strip()


def decode_bytes(data: bytes) -> str:
    """Decode text bytes, tolerating non-UTF-8 uploads."""
    for encoding in ("utf-8", "utf-16", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")
