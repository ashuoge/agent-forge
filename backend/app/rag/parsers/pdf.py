"""PDF parser backed by ``pypdf``.

Each page becomes one segment carrying its 1-based page number. A PDF with no extractable
text (typically a scan) fails with an explicit reason instead of silently producing an empty
document; OCR is intentionally out of scope.
"""

from __future__ import annotations

import io

from app.rag.parsers.base import ParsedSegment, ParseError, normalize_text


def parse_pdf(data: bytes, text: str, *, filename: str) -> list[ParsedSegment]:  # noqa: ARG001
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise ParseError("pdf parsing requires the 'pypdf' package") from exc

    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001 - pypdf raises several unrelated types
        raise ParseError(f"invalid pdf: {exc}") from exc

    segments: list[ParsedSegment] = []
    for index, page in enumerate(reader.pages, start=1):
        try:
            page_text = page.extract_text() or ""
        except Exception as exc:  # noqa: BLE001 - keep going page by page
            raise ParseError(f"failed to extract text from page {index}: {exc}") from exc
        body = normalize_text(page_text)
        if body:
            segments.append(ParsedSegment(text=body, page=index))

    if not segments:
        raise ParseError("no extractable text (scanned PDFs require OCR, which is unsupported)")
    return segments
