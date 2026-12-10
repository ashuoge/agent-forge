"""Asynchronous, resumable ingestion pipeline.

``parse → clean → chunk → embed → upsert → persist`` with the document status written back
to ``kb_documents`` (``pending → processing → ready`` or ``failed`` with a reason). A rerun
is idempotent and *resumable*: chunk rows are keyed by ``seq``, so only rows that are new or
whose text changed are re-embedded and re-upserted — the rest are skipped.
"""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import NotFoundError
from app.core.logging import get_logger
from app.models import KbChunk, KbCollection, KbDocument
from app.rag.chunking import ChunkConfig, split_segments
from app.rag.embedding import EmbeddingService
from app.rag.parsers import ParsedDocument, ParseError, parse_document
from app.rag.retrieval.store import VectorPoint, VectorStore, vector_collection_name

logger = get_logger("rag.ingestion")


def storage_root(settings: Settings) -> Path:
    root = settings.rag__storage_dir or str(settings.repo_root / "var" / "kb")
    return Path(root).resolve()


def document_path(settings: Settings, document: KbDocument) -> Path:
    """Absolute path where a document's raw bytes live."""
    return (
        storage_root(settings) / str(document.collection_id) / str(document.id) / document.filename
    )


class IngestionService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        store: VectorStore,
        embedder: EmbeddingService,
        settings: Settings,
    ) -> None:
        self._session = session
        self._store = store
        self._embedder = embedder
        self._settings = settings

    async def ingest(
        self,
        document: KbDocument,
        *,
        raw: bytes | None = None,
        force: bool = False,
    ) -> KbDocument:
        document.status = "processing"
        document.error = None
        await self._session.flush()
        try:
            data = raw if raw is not None else self._read_raw(document)
            document.checksum = "sha256:" + hashlib.sha256(data).hexdigest()

            collection = await self._session.get(KbCollection, document.collection_id)
            if collection is None:
                raise NotFoundError(
                    "knowledge-base collection not found", code="kb_collection_not_found"
                )

            parsed = parse_document(data, filename=document.filename, mime=document.mime)
            config = ChunkConfig.from_dict(collection.chunk_config_json)
            chunks = split_segments(parsed.segments, config)
            if not chunks:
                raise ParseError("document produced no chunks")

            await self._persist(document, collection, parsed, chunks, force=force)
            document.status = "ready"
            document.error = None
            await self._session.flush()
            return document
        except Exception as exc:
            document.status = "failed"
            document.error = str(exc)[:1000]
            await self._session.commit()
            logger.warning(
                "ingestion failed",
                extra={"document_id": str(document.id), "error": str(exc)},
            )
            raise

    def _read_raw(self, document: KbDocument) -> bytes:
        path = document_path(self._settings, document)
        if not path.exists():
            raise ParseError("stored file not found; re-upload the document")
        return path.read_bytes()

    async def _persist(
        self,
        document: KbDocument,
        collection: KbCollection,
        parsed: ParsedDocument,  # noqa: ARG002 - kept for traceability / future metadata
        chunks,
        *,
        force: bool,
    ) -> None:
        existing = {row.seq: row for row in await self._existing(document.id)}
        vector_name = vector_collection_name(
            self._settings.rag__collection_prefix, str(document.collection_id)
        )
        if force:
            await self._store.delete_document(vector_name, str(document.id))
            for row in existing.values():
                await self._session.delete(row)
            await self._session.flush()
            existing = {}

        pending: list[KbChunk] = []
        wanted_seqs: set[int] = set()
        for chunk in chunks:
            wanted_seqs.add(chunk.seq)
            row = existing.get(chunk.seq)
            if row is None:
                row = KbChunk(
                    tenant_id=document.tenant_id,
                    document_id=document.id,
                    seq=chunk.seq,
                    content=chunk.text,
                    metadata_json=_metadata(document, chunk),
                    embedding_ref=None,
                )
                self._session.add(row)
                pending.append(row)
                continue
            if row.content != chunk.text:
                row.content = chunk.text
                row.metadata_json = _metadata(document, chunk)
                row.embedding_ref = None
            if row.embedding_ref is None:
                pending.append(row)

        for seq, row in existing.items():
            if seq not in wanted_seqs:
                await self._session.delete(row)
        await self._session.flush()

        if not pending:
            return

        vectors = await self._embedder.embed_texts([row.content for row in pending])
        await self._store.ensure_collection(vector_name, len(vectors[0]))
        points = [
            VectorPoint(
                id=str(row.id),
                vector=vector,
                payload=_payload(document, row),
            )
            for row, vector in zip(pending, vectors, strict=True)
        ]
        await self._store.upsert(vector_name, points)
        for row in pending:
            row.embedding_ref = str(row.id)
        await self._session.flush()

    async def _existing(self, document_id: uuid.UUID) -> list[KbChunk]:
        result = await self._session.execute(
            select(KbChunk).where(KbChunk.document_id == document_id)
        )
        return list(result.scalars().all())


def _metadata(document: KbDocument, chunk) -> dict:
    metadata: dict = {
        "collection_id": str(document.collection_id),
        "filename": document.filename,
        "seq": chunk.seq,
    }
    if chunk.page is not None:
        metadata["page"] = chunk.page
    if chunk.heading:
        metadata["heading"] = chunk.heading
    metadata.update(chunk.meta or {})
    return metadata


def _payload(document: KbDocument, row: KbChunk) -> dict:
    metadata = dict(row.metadata_json or {})
    return {
        "tenant_id": str(document.tenant_id),
        "collection_id": str(document.collection_id),
        "document_id": str(document.id),
        "chunk_id": str(row.id),
        "seq": row.seq,
        "text": row.content,
        "filename": document.filename,
        "page": metadata.get("page"),
        "heading": metadata.get("heading"),
        "metadata": metadata,
    }
