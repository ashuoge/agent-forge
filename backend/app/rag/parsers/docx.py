"""DOCX parser backed by ``python-docx``.

Paragraphs and tables are emitted in document order; a paragraph styled ``Heading N``
becomes the active heading for the following paragraphs, enabling heading-aware chunking.
"""

from __future__ import annotations

import io

from app.rag.parsers.base import ParsedSegment, ParseError, normalize_text

_MAX_CELL_CHARS = 2000


def _clean_cell(value: str) -> str:
    return value.strip().replace("\n", " ").replace("|", "/")[:_MAX_CELL_CHARS]


def _table_text(table) -> str:
    lines: list[str] = []
    for row in table.rows:
        cells = [_clean_cell(cell.text) for cell in row.cells]
        if any(cells):
            lines.append(" | ".join(cells))
    return normalize_text("\n".join(lines))


def parse_docx(data: bytes, text: str, *, filename: str) -> list[ParsedSegment]:  # noqa: ARG001
    try:
        from docx import Document
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise ParseError("docx parsing requires the 'python-docx' package") from exc

    try:
        document = Document(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001 - python-docx raises several unrelated types
        raise ParseError(f"invalid docx: {exc}") from exc

    segments: list[ParsedSegment] = []
    heading: str | None = None
    buffer: list[str] = []

    def flush() -> None:
        body = normalize_text("\n".join(buffer))
        buffer.clear()
        if body:
            segments.append(ParsedSegment(text=body, heading=heading))

    for paragraph in document.paragraphs:
        content = paragraph.text.strip()
        if not content:
            continue
        style = (paragraph.style.name if paragraph.style is not None else "") or ""
        if style.lower().startswith("heading"):
            flush()
            heading = content
            continue
        buffer.append(content)
        if len("\n".join(buffer)) >= 2000:
            flush()
    flush()

    for table in document.tables:
        body = _table_text(table)
        if body:
            segments.append(ParsedSegment(text=body, heading=heading, meta={"type": "table"}))

    if not segments:
        raise ParseError("docx contains no readable text")
    return segments
