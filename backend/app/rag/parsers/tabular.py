"""CSV and Excel (``.xlsx``) parsers.

Both flatten tabular data into ``header-row`` segments: the header is repeated at the start
of every segment so a chunk stays self-describing, and ``meta`` records the sheet/row range
for citation.
"""

from __future__ import annotations

import csv
import io
from typing import Any

from app.rag.parsers.base import ParsedSegment, ParseError, decode_bytes, normalize_text

ROWS_PER_SEGMENT = 30
_MAX_CELL_CHARS = 2000


def _coerce_cell(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip().replace("\n", " ").replace("|", "/")
    return text[:_MAX_CELL_CHARS]


def _render_rows(header: list[str], rows: list[list[str]]) -> str:
    lines = [" | ".join(header)] if any(header) else []
    lines.extend(" | ".join(row) for row in rows)
    return normalize_text("\n".join(lines))


def _group_rows(
    header: list[str], rows: list[list[str]], *, sheet: str | None
) -> list[ParsedSegment]:
    segments: list[ParsedSegment] = []
    for start in range(0, len(rows), ROWS_PER_SEGMENT):
        window = rows[start : start + ROWS_PER_SEGMENT]
        body = _render_rows(header, window)
        if not body:
            continue
        meta: dict[str, Any] = {"row_start": start + 2, "row_end": start + 1 + len(window)}
        if sheet:
            meta["sheet"] = sheet
        segments.append(ParsedSegment(text=body, heading=sheet, meta=meta))
    return segments


def parse_csv(data: bytes, text: str, *, filename: str) -> list[ParsedSegment]:  # noqa: ARG001
    reader = csv.reader(io.StringIO(decode_bytes(data)))
    rows = [[_coerce_cell(cell) for cell in row] for row in reader]
    rows = [row for row in rows if any(cell for cell in row)]
    if not rows:
        return []
    header, body = rows[0], rows[1:]
    return _group_rows(header, body, sheet=None)


def parse_xlsx(data: bytes, text: str, *, filename: str) -> list[ParsedSegment]:  # noqa: ARG001
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise ParseError("xlsx parsing requires the 'openpyxl' package") from exc

    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - openpyxl raises several unrelated types
        raise ParseError(f"invalid xlsx workbook: {exc}") from exc

    segments: list[ParsedSegment] = []
    try:
        for sheet in workbook.worksheets:
            rows = [
                [_coerce_cell(cell) for cell in row] for row in sheet.iter_rows(values_only=True)
            ]
            rows = [row for row in rows if any(cell for cell in row)]
            if not rows:
                continue
            header, body = rows[0], rows[1:]
            segments.extend(_group_rows(header, body, sheet=sheet.title))
    finally:
        workbook.close()

    if not segments:
        raise ParseError("workbook contains no readable rows")
    return segments
