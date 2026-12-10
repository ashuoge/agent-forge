"""Database-backed evaluation service.

Owns the persistence side of M6: dataset metadata, runs and per-item results live in
``eval_datasets`` / ``eval_runs`` / ``eval_items``; the run itself is executed by
:mod:`app.evals.runner`. The service never reaches a provider SDK — callers pass in an already
constructed :class:`~app.evals.runner.EvalTarget` (and optionally a judge), which is how the
same code path serves both the API and the regression CLI.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.context import current_tenant_id
from app.core.exceptions import NotFoundError
from app.evals.datasets import evals_root, load_dataset_cases, save_cases
from app.evals.judge import CalibrationResult, LLMJudge
from app.evals.report import report_payload
from app.evals.runner import EvalTarget, RunResult, run_evaluation
from app.evals.types import EvalCase
from app.models import EvalDataset, EvalItem, EvalRun


def _tenant_id() -> uuid.UUID:
    raw = current_tenant_id()
    try:
        return uuid.UUID(str(raw))
    except (TypeError, ValueError) as exc:
        raise NotFoundError("no tenant in context", code="tenant_required") from exc


class EvalService:
    def __init__(self, session: AsyncSession, *, settings: Settings) -> None:
        self._session = session
        self._settings = settings

    # ------------------------------------------------------------------ datasets

    async def create_dataset(
        self,
        *,
        name: str,
        cases: list[EvalCase],
        version: str = "1",
        source: str = "hand",
    ) -> EvalDataset:
        dataset = EvalDataset(
            tenant_id=_tenant_id(),
            name=name,
            version=version,
            item_count=len(cases),
            source=source,
        )
        self._session.add(dataset)
        await self._session.flush()
        save_cases(self._settings, dataset.id, cases)
        return dataset

    async def get_dataset(self, dataset_id: uuid.UUID) -> EvalDataset:
        row = await self._session.get(EvalDataset, dataset_id)
        if row is None:
            raise NotFoundError("dataset not found", code="eval_dataset_not_found")
        return row

    async def list_datasets(self, *, page: int, size: int) -> tuple[list[EvalDataset], int]:
        total = await self._session.scalar(select(func.count()).select_from(EvalDataset))
        rows = await self._session.execute(
            select(EvalDataset)
            .order_by(EvalDataset.created_at.desc())
            .offset((page - 1) * size)
            .limit(size)
        )
        return list(rows.scalars().all()), int(total or 0)

    async def dataset_cases(self, dataset_id: uuid.UUID) -> list[EvalCase]:
        await self.get_dataset(dataset_id)
        return load_dataset_cases(self._settings, dataset_id)

    # ---------------------------------------------------------------------- runs

    async def create_run(
        self,
        *,
        dataset_id: uuid.UUID,
        config: dict[str, Any] | None = None,
        agent_version_id: uuid.UUID | None = None,
    ) -> EvalRun:
        await self.get_dataset(dataset_id)
        run = EvalRun(
            tenant_id=_tenant_id(),
            dataset_id=dataset_id,
            agent_version_id=agent_version_id,
            config_json=dict(config or {}),
            metrics_json={},
            status="pending",
            started_at=datetime.now(UTC),
        )
        self._session.add(run)
        await self._session.flush()
        return run

    async def get_run(self, run_id: uuid.UUID) -> EvalRun:
        row = await self._session.get(EvalRun, run_id)
        if row is None:
            raise NotFoundError("run not found", code="eval_run_not_found")
        return row

    async def list_runs(
        self, *, dataset_id: uuid.UUID | None = None, page: int, size: int
    ) -> tuple[list[EvalRun], int]:
        stmt = select(EvalRun)
        count_stmt = select(func.count()).select_from(EvalRun)
        if dataset_id is not None:
            stmt = stmt.where(EvalRun.dataset_id == dataset_id)
            count_stmt = count_stmt.where(EvalRun.dataset_id == dataset_id)
        total = await self._session.scalar(count_stmt)
        rows = await self._session.execute(
            stmt.order_by(EvalRun.started_at.desc()).offset((page - 1) * size).limit(size)
        )
        return list(rows.scalars().all()), int(total or 0)

    async def execute_run(
        self, run_id: uuid.UUID, *, target: EvalTarget, judge: LLMJudge | None = None
    ) -> EvalRun:
        run = await self.get_run(run_id)
        dataset = await self.get_dataset(run.dataset_id)
        cases = load_dataset_cases(self._settings, dataset.id)
        run.status = "running"
        run.judge_version = judge.version if judge is not None else run.judge_version
        await self._session.flush()
        try:
            result = await run_evaluation(
                cases,
                target,
                dataset_name=dataset.name,
                config=dict(run.config_json or {}),
                judge=judge,
                run_id=str(run.id),
            )
        except Exception as exc:  # persist the failure; never leave a run 'running'
            run.status = "failed"
            run.metrics_json = {"error": str(exc)}
            await self._session.flush()
            raise
        await self._persist_result(run, result)
        return run

    async def _persist_result(self, run: EvalRun, result: RunResult) -> None:
        await self._clear_items(run.id)
        for case in result.cases:
            self._session.add(
                EvalItem(
                    tenant_id=run.tenant_id,
                    run_id=run.id,
                    question=case.question,
                    expected=case.expected,
                    actual=case.actual,
                    scores_json={
                        "retrieval": case.retrieval,
                        "generation": case.generation,
                        "e2e": case.e2e,
                        "trajectory": case.trajectory,
                    },
                    failure_type=case.failure_type,
                    trace_id=case.trace_id or None,
                )
            )
        run.metrics_json = report_payload(result)
        run.status = "completed"
        run.finished_at = datetime.now(UTC)
        await self._session.flush()

    async def _clear_items(self, run_id: uuid.UUID) -> None:
        rows = await self._session.execute(select(EvalItem).where(EvalItem.run_id == run_id))
        for row in rows.scalars().all():
            await self._session.delete(row)

    async def bad_cases(self, run_id: uuid.UUID, *, limit: int = 50) -> tuple[list[EvalItem], int]:
        await self.get_run(run_id)
        total = await self._session.scalar(
            select(func.count())
            .select_from(EvalItem)
            .where(EvalItem.run_id == run_id, EvalItem.failure_type.is_not(None))
        )
        rows = await self._session.execute(
            select(EvalItem)
            .where(EvalItem.run_id == run_id, EvalItem.failure_type.is_not(None))
            .order_by(EvalItem.failure_type)
            .limit(limit)
        )
        return list(rows.scalars().all()), int(total or 0)


# ----------------------------------------------------------------- judge calibration store


def calibration_path(settings: Settings, tenant_id: str | uuid.UUID, judge_version: str) -> Path:
    return evals_root(settings) / "calibrations" / str(tenant_id) / f"{judge_version}.json"


def save_calibration(
    settings: Settings,
    *,
    tenant_id: str | uuid.UUID,
    judge_version: str,
    result: CalibrationResult,
    labels_source: str = "",
) -> Path:
    path = calibration_path(settings, tenant_id, judge_version)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"judge_version": judge_version, "labels_source": labels_source, **result.to_dict()}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_calibration(
    settings: Settings, *, tenant_id: str | uuid.UUID, judge_version: str | None = None
) -> dict[str, Any] | None:
    directory = evals_root(settings) / "calibrations" / str(tenant_id)
    if judge_version:
        path = directory / f"{judge_version}.json"
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    if not directory.exists():
        return None
    files = sorted(directory.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return None
    return json.loads(files[0].read_text(encoding="utf-8"))


__all__ = [
    "EvalService",
    "calibration_path",
    "load_calibration",
    "save_calibration",
]
