"""The evaluation runner: turn a golden set + a target into scored, gated results.

The runner is deliberately target-agnostic. A *target* is any object exposing
``async run_case(case) -> CaseOutcome`` — the offline CLI uses a deterministic local target,
production uses one wired to the RAG/agent service, and tests inject a stub. Because the
metrics only see :class:`CaseOutcome`, the same gate logic applies to all of them.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from app.core.logging import get_logger
from app.evals.attribution import classify
from app.evals.judge import LLMJudge
from app.evals.metrics import (
    citation_coverage,
    mean,
    mean_decimal,
    percentile,
    refusal_correctness,
    retrieval_scores,
    rule_correctness,
)
from app.evals.metrics.generation import expected_refusal_for
from app.evals.trajectory import evaluate_trajectory
from app.evals.types import CaseOutcome, CaseScore, EvalCase, ToolCallRecord

logger = get_logger("evals.runner")

DEFAULT_RECALL_KS = (1, 5, 10)


class EvalTarget(Protocol):
    """Anything that can answer one golden-set case."""

    async def run_case(self, case: EvalCase) -> CaseOutcome: ...


@dataclass
class FunctionTarget:
    """Wrap a plain coroutine as a target (handy for tests and fixtures)."""

    fn: Callable[[EvalCase], Awaitable[CaseOutcome]]

    async def run_case(self, case: EvalCase) -> CaseOutcome:
        return await self.fn(case)


@dataclass
class RunResult:
    run_id: str
    dataset_name: str
    sample_size: int
    metrics: dict[str, float]
    cases: list[CaseScore]
    judge_version: str | None = None
    config: dict[str, Any] = field(default_factory=dict)

    @property
    def bad_cases(self) -> list[CaseScore]:
        return [case for case in self.cases if case.failure_type is not None]

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "dataset_name": self.dataset_name,
            "sample_size": self.sample_size,
            "metrics": {k: round(v, 6) for k, v in self.metrics.items()},
            "judge_version": self.judge_version,
            "config": dict(self.config),
            "cases": [case.to_dict() for case in self.cases],
        }


async def run_evaluation(
    cases: Sequence[EvalCase],
    target: EvalTarget,
    *,
    dataset_name: str = "dataset",
    config: dict[str, Any] | None = None,
    judge: LLMJudge | None = None,
    run_id: str | None = None,
) -> RunResult:
    """Score every case and aggregate the run metrics."""
    config = config or {}
    recall_ks = tuple(config.get("recall_ks") or DEFAULT_RECALL_KS)
    scored: list[CaseScore] = []
    for case in cases:
        outcome = await _safe_run(target, case)
        score = await _score_case(case, outcome, judge=judge, recall_ks=recall_ks, config=config)
        scored.append(score)

    metrics = aggregate_metrics(scored, recall_ks=recall_ks)
    return RunResult(
        run_id=run_id or uuid.uuid4().hex,
        dataset_name=dataset_name,
        sample_size=len(cases),
        metrics=metrics,
        cases=scored,
        judge_version=judge.version if judge is not None else None,
        config=dict(config),
    )


async def _safe_run(target: EvalTarget, case: EvalCase) -> CaseOutcome:
    try:
        return await target.run_case(case)
    except Exception as exc:  # a broken target must not abort the whole run
        logger.warning(
            "eval target failed", extra={"question": case.question[:80], "error": str(exc)}
        )
        return CaseOutcome(question=case.question, error=str(exc), refused=True)


async def _score_case(
    case: EvalCase,
    outcome: CaseOutcome,
    *,
    judge: LLMJudge | None,
    recall_ks: Sequence[int],
    config: dict[str, Any],
) -> CaseScore:
    retrieval = retrieval_scores(case.relevant_doc_ids, outcome.retrieved_doc_ids, ks=recall_ks)

    rule = rule_correctness(case.expected, outcome.answer)
    expected_refusal = expected_refusal_for(case.expected)
    refusal_score = refusal_correctness(expected_refusal=expected_refusal, refused=outcome.refused)
    citation_accuracy = citation_coverage(outcome.cited_doc_ids, case.relevant_doc_ids)

    correctness = rule
    faithfulness = 1.0 if _supported(outcome, expected_refusal) else 0.0
    if judge is not None and not expected_refusal:
        verdict = await judge.grade(
            question=case.question, expected=case.expected or "", actual=outcome.answer or ""
        )
        correctness = verdict.score
        if verdict.faithful is not None:
            faithfulness = 1.0 if verdict.faithful else 0.0

    generation = {
        "correctness": correctness,
        "rule_correctness": rule,
        "faithfulness": faithfulness,
        "refusal_accuracy": refusal_score,
        "citation_accuracy": citation_accuracy,
    }
    trajectory = _trajectory(case, outcome, config)
    e2e = {
        "success": 1.0 if correctness >= 0.5 else 0.0,
        "turns": float(outcome.turns),
        "cost": float(outcome.cost),
        "latency_ms": float(outcome.latency_ms),
    }

    score = CaseScore(
        question=case.question,
        expected=case.expected,
        actual=outcome.answer,
        retrieval=retrieval,
        generation=generation,
        e2e=e2e,
        trajectory=trajectory,
        trace_id=outcome.trace_id,
        tags=list(case.tags),
    )
    score.failure_type = classify(score)
    return score


def _supported(outcome: CaseOutcome, expected_refusal: bool) -> bool:
    if outcome.refused:
        return expected_refusal
    if not outcome.answer:
        return False
    if not outcome.cited_doc_ids:
        return False
    return bool(set(outcome.cited_doc_ids) & set(outcome.retrieved_doc_ids))


def _trajectory(case: EvalCase, outcome: CaseOutcome, config: dict[str, Any]) -> dict[str, Any]:
    allowed = config.get("allowed_tools")
    max_turns = int(config.get("max_turns") or 0)
    result = evaluate_trajectory(
        outcome.tool_calls,
        allowed_tools=allowed,
        turns=outcome.turns,
        max_turns=max_turns,
    )
    result["calls"] = [
        {"name": call.name, "status": call.status, "error": call.error}
        for call in outcome.tool_calls
    ]
    return result


def aggregate_metrics(cases: Sequence[CaseScore], *, recall_ks: Sequence[int]) -> dict[str, float]:
    """Collapse per-case scores into the flat metric dict the gates and report consume."""
    latencies = [float(case.e2e.get("latency_ms", 0.0)) for case in cases]
    costs = [Decimal(str(case.e2e.get("cost", 0.0))) for case in cases]
    metrics: dict[str, float] = {}
    for k in recall_ks:
        metrics[f"recall_at_{k}"] = _avg(cases, "retrieval", f"recall_at_{k}")
    metrics["mrr"] = _avg(cases, "retrieval", "mrr")
    metrics["hit_rate"] = _avg(cases, "retrieval", "hit_rate")
    metrics["correctness"] = _avg(cases, "generation", "correctness")
    metrics["rule_correctness"] = _avg(cases, "generation", "rule_correctness")
    metrics["faithfulness"] = _avg(cases, "generation", "faithfulness")
    metrics["refusal_accuracy"] = _avg(cases, "generation", "refusal_accuracy")
    metrics["citation_accuracy"] = _avg(cases, "generation", "citation_accuracy")
    metrics["success_rate"] = _avg(cases, "e2e", "success")
    metrics["avg_turns"] = mean([float(case.e2e.get("turns", 0.0)) for case in cases])
    metrics["p50_latency_ms"] = percentile(latencies, 50)
    metrics["p95_latency_ms"] = percentile(latencies, 95)
    metrics["avg_cost"] = mean_decimal(costs)
    metrics["p95_usd"] = percentile([float(c) for c in costs], 95)
    metrics["trajectory_pass_rate"] = mean(
        [1.0 if (case.trajectory or {}).get("passed") else 0.0 for case in cases]
    )
    return metrics


def _avg(cases: Sequence[CaseScore], section: str, key: str) -> float:
    values = [
        float(getattr(case, section).get(key, 0.0))
        for case in cases
        if getattr(case, section).get(key) is not None
    ]
    return mean(values)


__all__ = [
    "EvalTarget",
    "FunctionTarget",
    "RunResult",
    "ToolCallRecord",
    "aggregate_metrics",
    "run_evaluation",
]
