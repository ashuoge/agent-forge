"""Knowledge-base application service.

Owns collection/document lifecycle, raw-file storage, chunk preview, retrieval and grounded
answering. Retrieval always goes through :class:`~app.rag.retrieval.retriever.Retriever`,
which applies the tenant ACL; nothing here filters by tenant by hand.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.context import current_tenant_id
from app.core.exceptions import ConflictError, DependencyUnavailable, NotFoundError
from app.models import KbChunk, KbCollection, KbDocument
from app.rag.answer import AnswerResult, answer_question
from app.rag.chunking import Chunk, ChunkConfig, split_segments
from app.rag.embedding import EmbeddingService
from app.rag.ingestion import IngestionService, document_path
from app.rag.parsers import parse_document
from app.rag.retrieval import RetrievalResult, Retriever, VectorStore, build_vector_store
from app.rag.retrieval.store import vector_collection_name


def _tenant_id() -> uuid.UUID:
    raw = current_tenant_id()
    try:
        return uuid.UUID(str(raw))
    except (TypeError, ValueError) as exc:
        raise NotFoundError("no tenant in context", code="tenant_required") from exc


class KbService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        settings: Settings,
        store: VectorStore | None = None,
        gateway: object | None = None,
    ) -> None:
        self._session = session
        self._settings = settings
        self._store = store or build_vector_store(None)
        self._gateway = gateway
        self._embedder = (
            EmbeddingService(gateway, settings=settings) if gateway is not None else None
        )

    # ------------------------------------------------------------------ collections

    async def create_collection(
        self,
        *,
        name: str,
        embedding_model: str | None = None,
        chunk_config: dict | None = None,
    ) -> KbCollection:
        existing = await self._session.execute(
            select(KbCollection).where(KbCollection.name == name)
        )
        if existing.scalars().first() is not None:
            raise ConflictError(
                f"a collection named {name!r} already exists", code="kb_collection_exists"
            )
        config = ChunkConfig.from_dict(chunk_config or self._default_chunk_config())
        config.validate()
        collection = KbCollection(
            tenant_id=_tenant_id(),
            name=name,
            embedding_model=embedding_model or self._settings.qdrant__embedding_model,
            chunk_config_json=config.to_dict(),
        )
        self._session.add(collection)
        await self._session.flush()
        return collection

    async def list_collections(self, *, page: int, size: int) -> tuple[list[KbCollection], int]:
        total = await self._session.scalar(select(func.count()).select_from(KbCollection))
        rows = await self._session.execute(
            select(KbCollection)
            .order_by(KbCollection.created_at.desc())
            .offset((page - 1) * size)
            .limit(size)
        )
        return list(rows.scalars().all()), int(total or 0)

    async def get_collection(self, collection_id: uuid.UUID) -> KbCollection:
        row = await self._session.get(KbCollection, collection_id)
        if row is None:
            raise NotFoundError("collection not found", code="kb_collection_not_found")
        return row

    async def delete_collection(self, collection_id: uuid.UUID) -> None:
        await self.get_collection(collection_id)
        documents = await self._documents_of(collection_id)
        for document in documents:
            await self._purge_document(document)
        await self._store.delete_collection(
            vector_collection_name(self._settings.rag__collection_prefix, str(collection_id))
        )
        collection = await self._session.get(KbCollection, collection_id)
        if collection is not None:
            await self._session.delete(collection)

    # -------------------------------------------------------------------- documents

    async def add_document(
        self, *, collection_id: uuid.UUID, filename: str, mime: str, data: bytes
    ) -> KbDocument:
        await self.get_collection(collection_id)
        document = KbDocument(
            tenant_id=_tenant_id(),
            collection_id=collection_id,
            filename=Path(filename).name or "upload",
            mime=mime,
            size=len(data),
            status="pending",
        )
        self._session.add(document)
        await self._session.flush()

        path = document_path(self._settings, document)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return document

    async def list_documents(
        self, collection_id: uuid.UUID, *, page: int, size: int
    ) -> tuple[list[KbDocument], int]:
        await self.get_collection(collection_id)
        total = await self._session.scalar(
            select(func.count())
            .select_from(KbDocument)
            .where(KbDocument.collection_id == collection_id)
        )
        rows = await self._session.execute(
            select(KbDocument)
            .where(KbDocument.collection_id == collection_id)
            .order_by(KbDocument.created_at.desc())
            .offset((page - 1) * size)
            .limit(size)
        )
        return list(rows.scalars().all()), int(total or 0)

    async def get_document(self, document_id: uuid.UUID) -> KbDocument:
        row = await self._session.get(KbDocument, document_id)
        if row is None:
            raise NotFoundError("document not found", code="kb_document_not_found")
        return row

    async def delete_document(self, document_id: uuid.UUID) -> None:
        document = await self.get_document(document_id)
        await self._purge_document(document)

    async def ingest_document(self, document_id: uuid.UUID, *, force: bool = False) -> KbDocument:
        document = await self.get_document(document_id)
        service = IngestionService(
            self._session,
            store=self._store,
            embedder=self._require_embedder(),
            settings=self._settings,
        )
        return await service.ingest(document, force=force)

    async def preview_chunks(self, document_id: uuid.UUID, *, limit: int) -> list[Chunk]:
        """Return stored chunks, or a fresh parse+chunk preview when nothing is stored yet."""
        document = await self.get_document(document_id)
        rows = await self._session.execute(
            select(KbChunk)
            .where(KbChunk.document_id == document_id)
            .order_by(KbChunk.seq)
            .limit(limit)
        )
        stored = list(rows.scalars().all())
        if stored:
            return [
                Chunk(
                    seq=row.seq,
                    text=row.content,
                    page=row.metadata_json.get("page") if row.metadata_json else None,
                    heading=row.metadata_json.get("heading") if row.metadata_json else None,
                    meta=dict(row.metadata_json or {}),
                )
                for row in stored
            ]

        path = document_path(self._settings, document)
        if not path.exists():
            raise NotFoundError("stored file not found", code="kb_file_missing")
        parsed = parse_document(path.read_bytes(), filename=document.filename, mime=document.mime)
        collection = await self.get_collection(document.collection_id)
        config = ChunkConfig.from_dict(collection.chunk_config_json)
        return split_segments(parsed.segments, config)[:limit]

    # ------------------------------------------------------------------- retrieval

    async def search(
        self,
        query: str,
        *,
        collection_id: uuid.UUID | None = None,
        top_k: int | None = None,
        rerank: bool | None = None,
    ) -> RetrievalResult:
        collection_ids = await self._resolve_collection_ids(collection_id)
        return await self._retriever().retrieve(
            query, collection_ids=collection_ids, top_k=top_k, rerank=rerank
        )

    async def answer(
        self,
        query: str,
        *,
        collection_id: uuid.UUID | None = None,
        top_k: int | None = None,
    ) -> AnswerResult:
        result = await self.search(query, collection_id=collection_id, top_k=top_k, rerank=True)
        gateway = self._require_gateway()
        return await answer_question(gateway, query, result.chunks, settings=self._settings)

    def _retriever(self) -> Retriever:
        return Retriever(
            self._session,
            store=self._store,
            embedder=self._require_embedder(),
            settings=self._settings,
            gateway=self._gateway,
        )

    async def _resolve_collection_ids(self, collection_id: uuid.UUID | None) -> list[str]:
        if collection_id is not None:
            await self.get_collection(collection_id)
            return [str(collection_id)]
        rows = await self._session.execute(select(KbCollection.id).limit(100))
        return [str(value) for value in rows.scalars().all()]

    async def _documents_of(self, collection_id: uuid.UUID) -> list[KbDocument]:
        rows = await self._session.execute(
            select(KbDocument).where(KbDocument.collection_id == collection_id)
        )
        return list(rows.scalars().all())

    async def _purge_document(self, document: KbDocument) -> None:
        await self._store.delete_document(
            vector_collection_name(
                self._settings.rag__collection_prefix, str(document.collection_id)
            ),
            str(document.id),
        )
        chunks = await self._session.execute(
            select(KbChunk).where(KbChunk.document_id == document.id)
        )
        for chunk in chunks.scalars().all():
            await self._session.delete(chunk)
        await self._session.delete(document)
        await self._session.flush()
        path = document_path(self._settings, document)
        if path.exists():
            path.unlink()

    def _default_chunk_config(self) -> dict:
        return {
            "strategy": self._settings.rag__chunk_strategy,
            "chunk_size": self._settings.rag__chunk_size,
            "chunk_overlap": self._settings.rag__chunk_overlap,
        }

    def _require_embedder(self) -> EmbeddingService:
        if self._embedder is None:
            raise DependencyUnavailable(
                "knowledge-base operations require a configured model gateway"
            )
        return self._embedder

    def _require_gateway(self) -> object:
        if self._gateway is None:
            raise DependencyUnavailable(
                "knowledge-base answering requires a configured model gateway"
            )
        return self._gateway
