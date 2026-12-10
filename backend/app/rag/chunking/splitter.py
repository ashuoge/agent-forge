"""Text chunking: fixed window + overlap, with an optional heading-aware strategy.

The splitter never truncates silently — it packs consecutive segments up to ``chunk_size``
characters, softening oversize single segments with overlapping windows and repeating the
active heading so each chunk stays self-describing. Every chunk keeps the page/heading
metadata of the segment(s) it came from, which is what citations render.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.core.exceptions import ValidationError
from app.rag.parsers.base import ParsedSegment, normalize_text

STRATEGIES = ("fixed", "heading")


@dataclass(frozen=True)
class ChunkConfig:
    strategy: str = "fixed"
    chunk_size: int = 800
    chunk_overlap: int = 100

    def validate(self) -> None:
        if self.strategy not in STRATEGIES:
            raise ValidationError(
                f"unknown chunk strategy {self.strategy!r}; expected one of {STRATEGIES}",
                code="invalid_chunk_config",
            )
        if self.chunk_size < 50:
            raise ValidationError("chunk_size must be >= 50", code="invalid_chunk_config")
        if self.chunk_overlap < 0 or self.chunk_overlap >= self.chunk_size:
            raise ValidationError(
                "chunk_overlap must satisfy 0 <= overlap < chunk_size",
                code="invalid_chunk_config",
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "chunk_size": self.chunk_size,
            "chunk_overlap": self.chunk_overlap,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ChunkConfig:
        if not data:
            return cls()
        return cls(
            strategy=str(data.get("strategy", "fixed")),
            chunk_size=int(data.get("chunk_size", 800)),
            chunk_overlap=int(data.get("chunk_overlap", 100)),
        )


@dataclass
class Chunk:
    seq: int
    text: str
    page: int | None = None
    heading: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class _Block:
    text: str
    page: int | None
    heading: str | None
    meta: dict[str, Any]


def _window(text: str, size: int, overlap: int) -> list[str]:
    """Split ``text`` into overlapping windows of ``size`` characters (no silent truncation)."""
    if len(text) <= size:
        return [text]
    step = size - overlap
    windows: list[str] = []
    start = 0
    while start < len(text):
        windows.append(text[start : start + size])
        if start + size >= len(text):
            break
        start += step
    return windows


def _pack(blocks: list[_Block], config: ChunkConfig, *, separate_headings: bool) -> list[Chunk]:
    """Greedily pack blocks into chunks; oversize blocks become overlapping windows."""
    chunks: list[Chunk] = []
    buffer = ""
    buffer_block: _Block | None = None

    def flush() -> None:
        nonlocal buffer, buffer_block
        if buffer and buffer_block is not None:
            chunks.append(
                Chunk(
                    seq=len(chunks),
                    text=buffer,
                    page=buffer_block.page,
                    heading=buffer_block.heading,
                    meta=dict(buffer_block.meta),
                )
            )
        buffer = ""
        buffer_block = None

    for block in blocks:
        if len(block.text) > config.chunk_size:
            flush()
            for window in _window(block.text, config.chunk_size, config.chunk_overlap):
                chunks.append(
                    Chunk(
                        seq=len(chunks),
                        text=window,
                        page=block.page,
                        heading=block.heading,
                        meta=dict(block.meta),
                    )
                )
            continue
        if buffer and len(buffer) + len(block.text) + 1 > config.chunk_size:
            flush()
        elif (
            separate_headings and buffer_block is not None and block.heading != buffer_block.heading
        ):
            flush()
        if buffer:
            buffer += "\n" + block.text
        else:
            buffer = block.text
            buffer_block = block
    flush()
    return chunks


def split_segments(segments: list[ParsedSegment], config: ChunkConfig) -> list[Chunk]:
    """Turn parsed segments into chunks according to ``config``."""
    config.validate()
    blocks = [
        _Block(
            text=body,
            page=seg.page,
            heading=seg.heading,
            meta=dict(seg.meta),
        )
        for seg in segments
        if (body := normalize_text(seg.text))
    ]
    if not blocks:
        return []

    if config.strategy == "heading":
        chunks = _pack(blocks, config, separate_headings=True)
    else:
        chunks = _pack(blocks, config, separate_headings=False)
    for index, chunk in enumerate(chunks):
        chunk.seq = index
    return chunks
