#!/usr/bin/env python
"""Offline evaluation regression CLI (M6).

Runs a behaviour eval suite end-to-end against a deterministic, fully local target and
writes ``docs/evaluation-report.md``. The suite YAML owns the golden-set reference, the run
configuration (``top_k`` etc.) and every gate threshold — nothing about pass/fail is
hard-coded here (spec §11.5).

The exit code is non-zero when any gate is blocked, so the same command is usable as a CI
step:

    python scripts/eval_regression.py --suite customer-support-v1
    python scripts/eval_regression.py --suite evals/customer-support-v1.yaml --top-k 1
    python scripts/eval_regression.py --suite customer-support-v1 --update-baseline
    python scripts/eval_regression.py --calibrate evals/calibration/judge-v1.jsonl

``--calibrate`` computes Cohen's kappa between human labels and judge labels from a JSONL file
(one ``{"human": "pass", "judge": "pass"}`` object per line) and stores the result where the
``GET /api/v1/evals/judge/calibration`` endpoint reads it.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.core.config import get_settings  # noqa: E402
from app.evals.judge import calibrate  # noqa: E402
from app.evals.regression import load_suite, run_suite  # noqa: E402
from app.evals.report import render_report, write_report  # noqa: E402
from app.evals.service import save_calibration  # noqa: E402
from app.evals.targets import LocalCorpusTarget  # noqa: E402

DEFAULT_REPORT = REPO_ROOT / "docs" / "evaluation-report.md"


def _resolve_suite(value: str) -> Path:
    """Accept either a path or a bare suite name resolved under ``evals/``."""
    candidate = Path(value)
    if candidate.exists():
        return candidate.resolve()
    for option in (REPO_ROOT / "evals" / value, REPO_ROOT / "evals" / f"{value}.yaml"):
        if option.exists():
            return option.resolve()
    raise SystemExit(f"suite not found: {value}")


def _print_summary(outcome) -> None:  # noqa: ANN001 - RegressionOutcome
    run = outcome.run
    print(f"suite        : {outcome.suite.name}")
    print(f"samples      : {run.sample_size}")
    print(f"config       : {json.dumps(run.config, sort_keys=True)}")
    print("")
    print(f"{'metric':<24}{'value':>10}{'baseline':>12}{'delta':>10}")
    for name, value in run.metrics.items():
        base = outcome.baseline.get(name)
        if base is None:
            print(f"{name:<24}{value:>10.4f}{'-':>12}{'-':>10}")
        else:
            print(f"{name:<24}{value:>10.4f}{base:>12.4f}{value - base:>+10.4f}")
    print("")
    status = "PASS" if outcome.gates.passed else "BLOCKED"
    print(f"gates        : {status}")
    for failure in outcome.gates.failures:
        print(f"  [{failure.gate}] {failure.message}")


def _run_suite(args: argparse.Namespace) -> int:
    settings = get_settings()
    suite_path = _resolve_suite(args.suite)
    suite = load_suite(suite_path, repo_root=settings.repo_root)
    if args.top_k is not None:
        suite.config["top_k"] = args.top_k
    top_k = int(suite.config.get("top_k", 5))
    target = LocalCorpusTarget(top_k=top_k)
    outcome = asyncio.run(run_suite(suite, target))

    if args.update_baseline and suite.baseline_ref:
        baseline_path = suite.resolve(suite.baseline_ref)
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "metrics": {key: round(value, 6) for key, value in outcome.run.metrics.items()},
            "sample_size": outcome.run.sample_size,
            "suite": suite.name,
        }
        baseline_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"baseline     : updated {baseline_path}")

    report = render_report(
        outcome.run,
        baseline=outcome.baseline,
        gates=outcome.gates,
        title=f"Evaluation report — {suite.name}",
    )
    report_path = Path(args.report) if args.report else DEFAULT_REPORT
    if not report_path.is_absolute():
        report_path = REPO_ROOT / report_path
    write_report(report_path, report)
    _print_summary(outcome)
    print(f"report       : {report_path}")
    return outcome.exit_code


def _load_labels(path: Path) -> tuple[list[str], list[str]]:
    human: list[str] = []
    judge: list[str] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"{path}:{number}: invalid JSON ({exc})") from exc
        human_label = row.get("human") or row.get("human_label")
        judge_label = row.get("judge") or row.get("judge_label")
        if human_label is None or judge_label is None:
            raise SystemExit(f"{path}:{number}: each row needs 'human' and 'judge' labels")
        human.append(str(human_label))
        judge.append(str(judge_label))
    if not human:
        raise SystemExit(f"{path}: no labelled rows found")
    return human, judge


def _run_calibration(args: argparse.Namespace) -> int:
    settings = get_settings()
    path = Path(args.calibrate)
    if not path.is_absolute():
        path = REPO_ROOT / path
    if not path.exists():
        raise SystemExit(f"calibration file not found: {path}")
    human, judge = _load_labels(path)
    result = calibrate(human, judge)
    saved = save_calibration(
        settings,
        tenant_id=args.tenant,
        judge_version=args.judge_version,
        result=result,
        labels_source=str(path),
    )
    print(f"judge        : {args.judge_version}")
    print(f"samples      : {result.n}")
    print(f"kappa        : {result.kappa:.4f}")
    print(f"agreement    : {result.agreement:.4f}")
    print(
        "verdict      : "
        + (
            "may be promoted to production (kappa >= 0.6)"
            if result.passed
            else "NEEDS RUBRIC REWRITE (kappa < 0.6)"
        )
    )
    print(f"stored       : {saved}")
    return 0 if result.passed else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--suite", help="suite name (evals/<name>.yaml) or path to a suite YAML")
    parser.add_argument("--top-k", type=int, default=None, help="override suite spec.config.top_k")
    parser.add_argument(
        "--report",
        default=None,
        help="report output path (default docs/evaluation-report.md)",
    )
    parser.add_argument(
        "--update-baseline",
        action="store_true",
        help="rewrite the suite baseline with this run's metrics (deliberate baseline refresh)",
    )
    parser.add_argument(
        "--calibrate",
        default=None,
        help="JSONL of {human, judge} labels to calibrate the judge",
    )
    parser.add_argument(
        "--judge-version",
        default="judge-v1",
        help="judge version recorded with the calibration",
    )
    parser.add_argument(
        "--tenant", default="default", help="tenant id used for the calibration artifact"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.calibrate:
        return _run_calibration(args)
    if not args.suite:
        raise SystemExit("one of --suite or --calibrate is required")
    return _run_suite(args)


if __name__ == "__main__":
    raise SystemExit(main())
