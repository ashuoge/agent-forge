"""Parser registry: dispatch an uploaded document to a format parser by mime type.

Supported: ``text/plain``, ``text/markdown``, ``text/html``, ``text/csv``, ``.xlsx``,
``application/pdf`` and DOCX. Unknown types are attempted as UTF-8 text (which covers
``.log``/``.json``/``.yaml`` and similar), never silently dropped.
"""

from __future__ import annotations

from collections.abc import Callable

from app.rag.parsers.base import (
    EXTENSION_MIME,
    ParsedDocument,
    ParsedSegment,
    ParseError,
    decode_bytes,
    detect_mime,
    normalize_text,
)
from app.rag.parsers.docx import parse_docx
from app.rag.parsers.html import parse_html
from app.rag.parsers.pdf import parse_pdf
from app.rag.parsers.tabular import parse_csv, parse_xlsx
from app.rag.parsers.text import parse_markdown, parse_text

SegmentParser = Callable[..., list[ParsedSegment]]

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

PARSERS: dict[str, SegmentParser] = {
    "text/plain": parse_text,
    "text/markdown": parse_markdown,
    "text/x-markdown": parse_markdown,
    "text/html": parse_html,
    "application/xhtml+xml": parse_html,
    "text/csv": parse_csv,
    "application/csv": parse_csv,
    XLSX_MIME: parse_xlsx,
    "application/pdf": parse_pdf,
    DOCX_MIME: parse_docx,
}

MIME_BY_EXTENSION = EXTENSION_MIME


def supported_mimes() -> list[str]:
    return sorted(PARSERS)


def parse_document(data: bytes, *, filename: str, mime: str | None = None) -> ParsedDocument:
    """Parse ``data`` into a :class:`ParsedDocument`, raising :class:`ParseError` on failure."""
    effective = detect_mime(filename, mime)
    parser = PARSERS.get(effective)
    if parser is None:
        # Best-effort text fallback for unknown-but-textual formats.
        text = normalize_text(decode_bytes(data))
        if not text:
            raise ParseError(f"unsupported document type: {effective!r}")
        segments = [ParsedSegment(text=text)]
    else:
        segments = parser(data, decode_bytes(data), filename=filename)

    if not segments:
        raise ParseError("document produced no text content")
    return ParsedDocument(filename=filename, mime=effective, segments=segments)
