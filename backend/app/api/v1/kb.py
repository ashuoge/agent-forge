"""M4 knowledge-base endpoints: collections, documents, chunk preview, retrieval, answers."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, File, Query, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.context import current_tenant_id, tenant_id_var
from app.core.database import get_session, get_session_factory
from app.core.logging import get_logger
from app.core.qdrant import get_qdrant
from app.core.redis import get_redis
from app.gateway import ModelGateway
from app.governance.audit import AuditService
from app.governance.auth import Principal, require_permission
from app.rag.parsers import detect_mime
from app.rag.retrieval import VectorStore, build_vector_store
from app.rag.service import KbService
from app.schemas.common import Page
from app.schemas.kb import (
    AnswerRequest,
    AnswerResponse,
    ChunkOut,
    CitationOut,
    CollectionCreateRequest,
    CollectionOut,
    DocumentOut,
    InjectionOut,
    SearchHitOut,
    SearchRequest,
    SearchResponse,
)

logger = get_logger("api.kb")

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def get_kb_store() -> VectorStore:
    """Vector store dependency (overridable in tests with the in-memory store)."""
    return build_vector_store(get_qdrant())


def get_kb_gateway(session: SessionDep) -> ModelGateway:
    """Model gateway dependency (overridable in tests with a stub gateway)."""
    settings = get_settings()
    return ModelGateway(session, settings=settings, redis=get_redis())


def get_kb_service(
    session: SessionDep,
    store: Annotated[VectorStore, Depends(get_kb_store)],
    gateway: Annotated[ModelGateway, Depends(get_kb_gateway)],
) -> KbService:
    settings: Settings = get_settings()
    return KbService(session, settings=settings, store=store, gateway=gateway)


ServiceDep = Annotated[KbService, Depends(get_kb_service)]


def _chunk_out(chunk) -> ChunkOut:
    return ChunkOut(
        seq=chunk.seq,
        text=chunk.text,
        page=chunk.page,
        heading=chunk.heading,
        metadata=dict(chunk.meta or {}),
    )


def _injection_out(finding) -> InjectionOut:
    return InjectionOut(pattern=finding.pattern, severity=finding.severity, excerpt=finding.excerpt)


# ------------------------------------------------------------------- collections


@router.post("/collections", response_model=CollectionOut, summary="Create a collection")
async def create_collection(
    payload: CollectionCreateRequest,
    principal: Annotated[Principal, Depends(require_permission("kb:write"))],
    service: ServiceDep,
    session: SessionDep,
) -> CollectionOut:
    collection = await service.create_collection(
        name=payload.name,
        embedding_model=payload.embedding_model,
        chunk_config=payload.chunk_config,
    )
    await AuditService(session).record(
        action="kb.collection.create",
        object_type="kb_collection",
        object_id=str(collection.id),
        detail={"name": collection.name},
    )
    await session.commit()
    return CollectionOut.model_validate(collection)


@router.get(
    "/collections",
    response_model=Page[CollectionOut],
    summary="List collections (paginated)",
)
async def list_collections(
    principal: Annotated[Principal, Depends(require_permission("kb:read"))],
    service: ServiceDep,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
) -> Page[CollectionOut]:
    rows, total = await service.list_collections(page=page, size=size)
    return Page[CollectionOut](
        items=[CollectionOut.model_validate(r) for r in rows], total=total, page=page, size=size
    )


@router.get(
    "/collections/{collection_id}", response_model=CollectionOut, summary="Get a collection"
)
async def get_collection(
    collection_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("kb:read"))],
    service: ServiceDep,
) -> CollectionOut:
    return CollectionOut.model_validate(await service.get_collection(collection_id))


@router.delete("/collections/{collection_id}", response_model=dict, summary="Delete a collection")
async def delete_collection(
    collection_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("kb:write"))],
    service: ServiceDep,
    session: SessionDep,
) -> dict:
    await service.delete_collection(collection_id)
    await AuditService(session).record(
        action="kb.collection.delete",
        object_type="kb_collection",
        object_id=str(collection_id),
    )
    await session.commit()
    return {"deleted": True, "collection_id": str(collection_id)}


# --------------------------------------------------------------------- documents


@router.post(
    "/collections/{collection_id}/documents",
    response_model=DocumentOut,
    summary="Upload a document (ingestion runs in the background)",
)
async def upload_document(
    collection_id: uuid.UUID,
    background: BackgroundTasks,
    principal: Annotated[Principal, Depends(require_permission("kb:write"))],
    service: ServiceDep,
    session: SessionDep,
    file: Annotated[UploadFile, File(description="Document to ingest")],
) -> DocumentOut:
    data = await file.read()
    filename = file.filename or "upload"
    mime = detect_mime(filename, file.content_type)
    document = await service.add_document(
        collection_id=collection_id, filename=filename, mime=mime, data=data
    )
    await AuditService(session).record(
        action="kb.document.upload",
        object_type="kb_document",
        object_id=str(document.id),
        detail={"filename": document.filename, "size": document.size},
    )
    await session.commit()

    tenant = current_tenant_id() or ""
    background.add_task(_ingest_in_background, document.id, tenant)
    return DocumentOut.model_validate(document)


@router.get(
    "/collections/{collection_id}/documents",
    response_model=Page[DocumentOut],
    summary="List documents in a collection (paginated)",
)
async def list_documents(
    collection_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("kb:read"))],
    service: ServiceDep,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
) -> Page[DocumentOut]:
    rows, total = await service.list_documents(collection_id, page=page, size=size)
    return Page[DocumentOut](
        items=[DocumentOut.model_validate(r) for r in rows], total=total, page=page, size=size
    )


@router.get("/documents/{document_id}", response_model=DocumentOut, summary="Get a document")
async def get_document(
    document_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("kb:read"))],
    service: ServiceDep,
) -> DocumentOut:
    return DocumentOut.model_validate(await service.get_document(document_id))


@router.post(
    "/documents/{document_id}/reindex",
    response_model=DocumentOut,
    summary="(Re)run ingestion now; resumable and idempotent",
)
async def reindex_document(
    document_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("kb:write"))],
    service: ServiceDep,
    session: SessionDep,
    force: bool = Query(False, description="Re-embed every chunk instead of resuming"),
) -> DocumentOut:
    document = await service.ingest_document(document_id, force=force)
    await AuditService(session).record(
        action="kb.document.reindex",
        object_type="kb_document",
        object_id=str(document_id),
        result="success" if document.status == "ready" else "failure",
        detail={"status": document.status},
    )
    await session.commit()
    return DocumentOut.model_validate(document)


@router.get(
    "/documents/{document_id}/chunks",
    response_model=list[ChunkOut],
    summary="Preview how a document is chunked",
)
async def preview_chunks(
    document_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("kb:read"))],
    service: ServiceDep,
    limit: int = Query(20, ge=1, le=200),
) -> list[ChunkOut]:
    return [_chunk_out(chunk) for chunk in await service.preview_chunks(document_id, limit=limit)]


@router.delete("/documents/{document_id}", response_model=dict, summary="Delete a document")
async def delete_document(
    document_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("kb:write"))],
    service: ServiceDep,
    session: SessionDep,
) -> dict:
    await service.delete_document(document_id)
    await AuditService(session).record(
        action="kb.document.delete",
        object_type="kb_document",
        object_id=str(document_id),
    )
    await session.commit()
    return {"deleted": True, "document_id": str(document_id)}


# --------------------------------------------------------------------- retrieval


@router.post("/search", response_model=SearchResponse, summary="Retrieval debugging endpoint")
async def search(
    payload: SearchRequest,
    principal: Annotated[Principal, Depends(require_permission("kb:read"))],
    service: ServiceDep,
) -> SearchResponse:
    result = await service.search(
        payload.query,
        collection_id=payload.collection_id,
        top_k=payload.top_k,
        rerank=payload.rerank,
    )
    return SearchResponse(
        query=result.query,
        rewritten_queries=result.rewritten_queries,
        channels=result.channels,
        injections=[_injection_out(finding) for finding in result.injections],
        chunks=[
            SearchHitOut(
                chunk_id=chunk.chunk_id,
                document_id=chunk.document_id,
                collection_id=chunk.collection_id,
                filename=chunk.filename,
                seq=chunk.seq,
                score=chunk.score,
                page=chunk.page,
                heading=chunk.heading,
                channels=chunk.channels,
                sanitized=chunk.sanitized,
                text=chunk.text,
            )
            for chunk in result.chunks
        ],
    )


@router.post("/answer", response_model=AnswerResponse, summary="Grounded answer with citations")
async def answer(
    payload: AnswerRequest,
    principal: Annotated[Principal, Depends(require_permission("kb:read"))],
    service: ServiceDep,
) -> AnswerResponse:
    result = await service.answer(
        payload.query, collection_id=payload.collection_id, top_k=payload.top_k
    )
    return AnswerResponse(
        answer=result.answer,
        refused=result.refused,
        citations=[
            CitationOut(
                index=citation.index,
                chunk_id=citation.chunk_id,
                document_id=citation.document_id,
                filename=citation.filename,
                page=citation.page,
                heading=citation.heading,
                snippet=citation.snippet,
            )
            for citation in result.citations
        ],
        injections=[_injection_out(finding) for finding in result.injections],
    )


async def _ingest_in_background(document_id: uuid.UUID, tenant: str) -> None:
    """Run ingestion on its own session; the document row records success/failure."""
    tenant_id_var.set(tenant)
    settings = get_settings()
    factory = get_session_factory()
    async with factory() as session:
        service = KbService(
            session,
            settings=settings,
            store=build_vector_store(get_qdrant()),
            gateway=ModelGateway(session, settings=settings, redis=get_redis()),
        )
        try:
            await service.ingest_document(document_id)
            await session.commit()
        except Exception as exc:  # background task: record, never crash the worker
            logger.warning(
                "background ingestion failed",
                extra={"document_id": str(document_id), "error": str(exc)},
            )
            await session.rollback()
