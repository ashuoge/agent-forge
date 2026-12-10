"""HTML parser built on the standard-library ``html.parser`` (no third-party dependency).

Script/style content is dropped, block boundaries become segment breaks and ``h1``-``h6``
headings are tracked so downstream chunking can group by section.
"""

from __future__ import annotations

from html.parser import HTMLParser

from app.rag.parsers.base import ParsedSegment, normalize_text

_SKIP_TAGS = {"script", "style", "noscript", "template", "svg"}
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_BLOCK_TAGS = {
    "p",
    "div",
    "li",
    "br",
    "tr",
    "td",
    "th",
    "section",
    "article",
    "header",
    "footer",
    "blockquote",
    "pre",
    "table",
    *_HEADING_TAGS,
}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._segments: list[ParsedSegment] = []
        self._buffer: list[str] = []
        self._skip_depth = 0
        self._heading: str | None = None
        self._capture_heading: int | None = None
        self._heading_buffer: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ARG002
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
        elif tag in _HEADING_TAGS and not self._skip_depth:
            self._flush()
            self._capture_heading = int(tag[1])
            self._heading_buffer = []
        elif tag in _BLOCK_TAGS and not self._skip_depth:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in _HEADING_TAGS and self._capture_heading is not None:
            self._heading = normalize_text("".join(self._heading_buffer)) or self._heading
            self._capture_heading = None
            self._heading_buffer = []
            self._flush()
        elif tag in _BLOCK_TAGS and not self._skip_depth:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._capture_heading is not None:
            self._heading_buffer.append(data)
        else:
            self._buffer.append(data)

    def _flush(self) -> None:
        body = normalize_text("".join(self._buffer))
        self._buffer = []
        if body:
            self._segments.append(ParsedSegment(text=body, heading=self._heading))

    @property
    def segments(self) -> list[ParsedSegment]:
        self._flush()
        return self._segments


def parse_html(data: bytes, text: str, *, filename: str) -> list[ParsedSegment]:  # noqa: ARG001
    extractor = _TextExtractor()
    extractor.feed(text)
    extractor.close()
    return extractor.segments
