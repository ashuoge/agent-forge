"""Suite-driven regression runs.

A *suite* is a behaviour artifact (``evals/{suite}.yaml``) that ties together the golden set,
the run configuration, the baseline and the gate thresholds. It is the unit the CI gate and
the ``scripts/eval_regression.py`` CLI operate on. Nothing about pass/fail is hard-coded in
Python: the thresholds live in the YAML (spec §11.5).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from app.core.exceptions import ValidationError
from app.evals.datasets import load_cases
from app.evals.gate import GateOutcome, evaluate_gates
from app.evals.judge import LLMJudge
from app.evals.runner import EvalTarget, RunResult, run_evaluation


@dataclass
class Suite:
    name: str
    dataset_ref: str
    config: dict[str, Any] = field(default_factory=dict)
    gates: dict[str, dict[str, float]] = field(default_factory=dict)
    bootstrap: dict[str, Any] = field(default_factory=dict)
    baseline_ref: str | None = None
    judge_version: str | None = None
    source_path: Path | None = None
    repo_root: Path | None = None
    gates_violation: bool = True

    def resolve(self, ref: str) -> Path:
        """Resolve a suite-relative path (falling back to the repo root)."""
        candidate = Path(ref)
        if candidate.is_absolute():
            return candidate
        if self.repo_root is not None:
            from_repo = self.repo_root / candidate
            if from_repo.exists():
                return from_repo
        if self.source_path is not None:
            from_suite = self.source_path.parent / candidate
            if from_suite.exists():
                return from_suite
        return (self.source_path.parent / candidate) if self.source_path else candidate


@dataclass
class RegressionOutcome:
    suite: Suite
    run: RunResult
    gates: GateOutcome
    baseline: dict[str, float]
    report_path: Path | None = None

    @property
    def exit_code(self) -> int:
        return 0 if self.gates.passed else 1

    @property
    def gate_violation(self) -> bool:
        return not self.gates.passed


def load_suite(path: str | Path, *, repo_root: Path | None = None) -> Suite:
    suite_path = Path(path)
    if not suite_path.exists():
        raise ValidationError(f"suite not found: {suite_path}", code="suite_not_found")
    payload = yaml.safe_load(suite_path.read_text(encoding="utf-8")) or {}
    if not isinstance(payload, dict):
        raise ValidationError("suite file must contain a mapping", code="invalid_suite")
    spec = payload.get("spec") or {}
    meta = payload.get("metadata") or {}
    name = str(meta.get("name") or suite_path.stem)
    dataset_ref = spec.get("dataset")
    if not dataset_ref:
        raise ValidationError("suite.spec.dataset is required", code="invalid_suite")
    return Suite(
        name=name,
        dataset_ref=str(dataset_ref),
        config=dict(spec.get("config") or {}),
        gates={key: dict(value or {}) for key, value in (spec.get("gates") or {}).items()},
        bootstrap=dict(spec.get("bootstrap") or {}),
        baseline_ref=spec.get("baseline"),
        judge_version=spec.get("judge_version"),
        source_path=suite_path,
        repo_root=repo_root,
    )


def load_baseline(path: str | Path) -> dict[str, float]:
    file_path = Path(path)
    if not file_path.exists():
        return {}
    payload = json.loads(file_path.read_text(encoding="utf-8"))
    metrics = payload.get("metrics", payload) if isinstance(payload, dict) else {}
    return {str(k): float(v) for k, v in metrics.items() if isinstance(v, (int, float))}


async def run_suite(
    suite: Suite,
    target: EvalTarget,
    *,
    judge: LLMJudge | None = None,
    baseline_override: dict[str, float] | None = None,
) -> RegressionOutcome:
    cases = load_cases(suite.resolve(suite.dataset_ref))
    run = await run_evaluation(
        cases,
        target,
        dataset_name=suite.name,
        config=suite.config,
        judge=judge,
    )
    baseline = (
        baseline_override
        if baseline_override is not None
        else (load_baseline(suite.resolve(suite.baseline_ref)) if suite.baseline_ref else {})
    )
    per_case = [case.to_dict() for case in run.cases]
    gates = evaluate_gates(
        metrics=run.metrics,
        per_case=per_case,
        gates=suite.gates,
        baseline=baseline,
        bootstrap=suite.bootstrap,
    )
    return RegressionOutcome(suite=suite, run=run, gates=gates, baseline=baseline)
