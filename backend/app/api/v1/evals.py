"""M6 evaluation endpoints: datasets, runs, bad cases, judge calibration, online queue.

Runs are triggered asynchronously (the request returns a ``pending`` run and a background task
executes it) mirroring how the knowledge base defers ingestion. The target and judge are built
through overridable dependencies so tests can drive the full HTTP surface with an in-memory
target, exactly like the RAG tests do for the vector store.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.context import current_tenant_id, tenant_id_var
from app.core.database import get_session, get_session_factory
from app.core.exceptions import NotFoundError
from app.core.logging import get_logger
from app.core.qdrant import get_qdrant
from app.core.redis import get_redis
from app.evals.datasets import load_cases_from_text
from app.evals.judge import LLMJudge, load_rubric
from app.evals.online import OnlineEvalStore, OnlineSample, promote_to_dataset
from app.evals.runner import EvalTarget
from app.evals.service import EvalService, load_calibration
from app.evals.targets import RagServiceTarget
from app.evals.types import EvalCase
from app.gateway import ModelGateway
from app.governance.audit import AuditService
from app.governance.auth import Principal, require_permission
from app.rag.retrieval import build_vector_store
from app.rag.service import KbService
from app.schemas.common import Page
from app.schemas.evals import (
    BadCaseOut,
    CalibrationOut,
    DatasetCreateRequest,
    DatasetOut,
    OnlinePromoteRequest,
    OnlineSampleOut,
    RunCreateRequest,
    RunOut,
)

logger = get_logger("api.evals")

router = APIRouter()

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def get_eval_service(session: SessionDep) -> EvalService:
    return EvalService(session, settings=get_settings())


def get_eval_target(session: SessionDep) -> EvalTarget:
    """Production target: the real knowledge base (overridden in tests)."""
    settings = get_settings()
    gateway = ModelGateway(session, settings=settings, redis=get_redis())
    kb = KbService(
        session,
        settings=settings,
        store=build_vector_store(get_qdrant()),
        gateway=gateway,
    )
    return RagServiceTarget(service=kb, collection_id=None)


ServiceDep = Annotated[EvalService, Depends(get_eval_service)]


def _build_judge(settings: Settings, *, gateway: object) -> LLMJudge | None:
    if not settings.evals__judge_enabled:
        return None
    if gateway is None:
        return None
    rubric = load_rubric(settings.repo_root, settings.evals__rubric_path)
    return LLMJudge(gateway, rubric=rubric, version=settings.evals__judge_version)


def _collect_cases(payload: DatasetCreateRequest) -> list[EvalCase]:
    if payload.data:
        fmt = payload.format or "jsonl"
        return load_cases_from_text(payload.data, fmt=fmt)
    if payload.cases:
        return [
            EvalCase(
                question=case.question,
                expected=case.expected,
                relevant_doc_ids=list(case.relevant_doc_ids),
                tags=list(case.tags),
                source=case.source,
                metadata=dict(case.metadata),
            )
            for case in payload.cases
        ]
    return []


def _run_out(run) -> RunOut:  # noqa: ANN001 - ORM row
    return RunOut(
        id=run.id,
        dataset_id=run.dataset_id,
        agent_version_id=run.agent_version_id,
        status=run.status,
        judge_version=run.judge_version,
        config=dict(run.config_json or {}),
        metrics=dict(run.metrics_json or {}),
        started_at=run.started_at,
        finished_at=run.finished_at,
    )


def _bad_case_out(item) -> BadCaseOut:  # noqa: ANN001 - ORM row
    return BadCaseOut(
        id=item.id,
        question=item.question,
        expected=item.expected,
        actual=item.actual,
        failure_type=item.failure_type,
        trace_id=item.trace_id,
        scores=dict(item.scores_json or {}),
    )


def _sample_out(sample: OnlineSample) -> OnlineSampleOut:
    return OnlineSampleOut(**sample.__dict__)


# -------------------------------------------------------------------- datasets


@router.post("/datasets", response_model=DatasetOut, summary="Import a golden-set dataset")
async def create_dataset(
    payload: DatasetCreateRequest,
    principal: Annotated[Principal, Depends(require_permission("eval:run"))],
    service: ServiceDep,
    session: SessionDep,
) -> DatasetOut:
    cases = _collect_cases(payload)
    dataset = await service.create_dataset(
        name=payload.name, cases=cases, version=payload.version, source=payload.source
    )
    await AuditService(session).record(
        action="eval.dataset.create",
        object_type="eval_dataset",
        object_id=str(dataset.id),
        detail={"name": dataset.name, "items": dataset.item_count, "source": dataset.source},
    )
    await session.commit()
    return DatasetOut.model_validate(dataset)


@router.get("/datasets", response_model=Page[DatasetOut], summary="List datasets (paginated)")
async def list_datasets(
    principal: Annotated[Principal, Depends(require_permission("eval:read"))],
    service: ServiceDep,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
) -> Page[DatasetOut]:
    rows, total = await service.list_datasets(page=page, size=size)
    return Page[DatasetOut](
        items=[DatasetOut.model_validate(r) for r in rows], total=total, page=page, size=size
    )


# ------------------------------------------------------------------------ runs


@router.post("/runs", response_model=RunOut, summary="Trigger an evaluation run (async)")
async def create_run(
    payload: RunCreateRequest,
    background: BackgroundTasks,
    principal: Annotated[Principal, Depends(require_permission("eval:run"))],
    service: ServiceDep,
    session: SessionDep,
) -> RunOut:
    run = await service.create_run(
        dataset_id=payload.dataset_id,
        config=payload.config,
        agent_version_id=payload.agent_version_id,
    )
    await AuditService(session).record(
        action="eval.run.start",
        object_type="eval_run",
        object_id=str(run.id),
        detail={"dataset_id": str(run.dataset_id)},
    )
    await session.commit()
    tenant = current_tenant_id() or ""
    background.add_task(_run_in_background, run.id, tenant)
    return _run_out(run)


@router.get("/runs", response_model=Page[RunOut], summary="List evaluation runs (paginated)")
async def list_runs(
    principal: Annotated[Principal, Depends(require_permission("eval:read"))],
    service: ServiceDep,
    dataset_id: uuid.UUID | None = Query(None),
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
) -> Page[RunOut]:
    rows, total = await service.list_runs(dataset_id=dataset_id, page=page, size=size)
    return Page[RunOut](items=[_run_out(r) for r in rows], total=total, page=page, size=size)


@router.get("/runs/{run_id}", response_model=RunOut, summary="Get a run with metrics and gates")
async def get_run(
    run_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("eval:read"))],
    service: ServiceDep,
) -> RunOut:
    return _run_out(await service.get_run(run_id))


@router.get(
    "/runs/{run_id}/bad-cases",
    response_model=Page[BadCaseOut],
    summary="List the failed cases of a run (attribution board)",
)
async def get_bad_cases(
    run_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_permission("eval:read"))],
    service: ServiceDep,
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
) -> Page[BadCaseOut]:
    items, total = await service.bad_cases(run_id, limit=size)
    window = items[(page - 1) * size : (page - 1) * size + size]
    return Page[BadCaseOut](
        items=[_bad_case_out(item) for item in window], total=total, page=page, size=size
    )


# ------------------------------------------------------------- judge calibration


@router.get(
    "/judge/calibration",
    response_model=CalibrationOut,
    summary="Human agreement (Cohen's kappa) for the judge",
)
async def get_calibration(
    principal: Annotated[Principal, Depends(require_permission("eval:read"))],
    judge_version: str | None = Query(None),
) -> CalibrationOut:
    settings = get_settings()
    payload = load_calibration(settings, tenant_id=principal.tenant_id, judge_version=judge_version)
    if payload is None:
        raise NotFoundError("no judge calibration found", code="calibration_not_found")
    return CalibrationOut(**payload)


# --------------------------------------------------------------- online queue


@router.get(
    "/online/queue",
    response_model=Page[OnlineSampleOut],
    summary="Sampled live interactions awaiting review",
)
async def list_online_queue(
    principal: Annotated[Principal, Depends(require_permission("eval:read"))],
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    feedback: str | None = Query(None, description="Filter by feedback (e.g. thumbs_down)"),
) -> Page[OnlineSampleOut]:
    store = OnlineEvalStore(get_settings(), principal.tenant_id)
    samples = store.list(limit=size * page)
    if feedback:
        samples = [sample for sample in samples if sample.feedback == feedback]
    window = samples[(page - 1) * size : (page - 1) * size + size]
    return Page[OnlineSampleOut](
        items=[_sample_out(s) for s in window], total=len(samples), page=page, size=size
    )


@router.post(
    "/online/{sample_id}/promote",
    response_model=DatasetOut,
    summary="Promote a sampled interaction into a golden set",
)
async def promote_sample(
    sample_id: str,
    payload: OnlinePromoteRequest,
    principal: Annotated[Principal, Depends(require_permission("eval:run"))],
    service: ServiceDep,
    session: SessionDep,
) -> DatasetOut:
    settings = get_settings()
    store = OnlineEvalStore(settings, principal.tenant_id)
    sample = store.get(sample_id)
    if sample is None:
        raise NotFoundError("online sample not found", code="online_sample_not_found")
    dataset = await service.get_dataset(payload.dataset_id)
    cases = await service.dataset_cases(payload.dataset_id)
    promote_to_dataset(
        settings,
        tenant_id=principal.tenant_id,
        dataset_id=payload.dataset_id,
        sample=sample,
        expected=payload.expected,
        relevant_doc_ids=payload.relevant_doc_ids,
        tags=payload.tags,
    )
    dataset.item_count = len(cases) + 1
    await AuditService(session).record(
        action="eval.online.promote",
        object_type="eval_dataset",
        object_id=str(dataset.id),
        detail={"sample_id": sample_id},
    )
    await session.commit()
    return DatasetOut.model_validate(dataset)


# ----------------------------------------------------------------- background


async def _run_in_background(run_id: uuid.UUID, tenant: str) -> None:
    """Execute a run on its own session; the run row records success/failure."""
    tenant_id_var.set(tenant)
    settings = get_settings()
    factory = get_session_factory()
    async with factory() as session:
        gateway = ModelGateway(session, settings=settings, redis=get_redis())
        kb = KbService(
            session,
            settings=settings,
            store=build_vector_store(get_qdrant()),
            gateway=gateway,
        )
        target = RagServiceTarget(service=kb, collection_id=None)
        judge = _build_judge(settings, gateway=gateway)
        service = EvalService(session, settings=settings)
        try:
            await service.execute_run(run_id, target=target, judge=judge)
            await session.commit()
        except Exception as exc:
            logger.warning(
                "background eval run failed",
                extra={"run_id": str(run_id), "error": str(exc)},
            )
            await session.rollback()
