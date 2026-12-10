"""M6 evaluation platform.

Public surface: datasets (import + storage), metrics, the judge and its calibration, the
trajectory assertions, the three-tier gate with bootstrap significance, the runner, the report
renderer and the online review queue. Everything is import-light so the regression CLI can use
it without booting the API.
"""

from __future__ import annotations

from app.evals.attribution import FAILURE_TYPES, classify
from app.evals.gate import GateOutcome, GateResult, bootstrap_ci, evaluate_gates
from app.evals.judge import (
    KAPPA_THRESHOLD,
    CalibrationResult,
    JudgeVerdict,
    LLMJudge,
    calibrate,
    cohens_kappa,
    load_rubric,
)
from app.evals.online import (
    OnlineEvalStore,
    OnlineSample,
    new_sample,
    promote_to_dataset,
    should_sample,
)
from app.evals.regression import RegressionOutcome, Suite, load_suite, run_suite
from app.evals.report import render_report, report_payload, write_report
from app.evals.runner import EvalTarget, FunctionTarget, RunResult, run_evaluation
from app.evals.targets import LocalCorpusTarget, RagServiceTarget
from app.evals.trajectory import evaluate_trajectory
from app.evals.types import CaseOutcome, CaseScore, EvalCase, ToolCallRecord

__all__ = [
    "FAILURE_TYPES",
    "classify",
    "GateOutcome",
    "GateResult",
    "bootstrap_ci",
    "evaluate_gates",
    "KAPPA_THRESHOLD",
    "CalibrationResult",
    "JudgeVerdict",
    "LLMJudge",
    "calibrate",
    "cohens_kappa",
    "load_rubric",
    "OnlineEvalStore",
    "OnlineSample",
    "new_sample",
    "promote_to_dataset",
    "should_sample",
    "RegressionOutcome",
    "Suite",
    "load_suite",
    "run_suite",
    "render_report",
    "report_payload",
    "write_report",
    "EvalTarget",
    "FunctionTarget",
    "RunResult",
    "run_evaluation",
    "LocalCorpusTarget",
    "RagServiceTarget",
    "evaluate_trajectory",
    "CaseOutcome",
    "CaseScore",
    "EvalCase",
    "ToolCallRecord",
]
