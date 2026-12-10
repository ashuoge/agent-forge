"""Markdown evaluation report.

Renders the run metrics, the gate results, a baseline comparison and the Top-10 bad cases with
their attribution into ``docs/evaluation-report.md`` (spec M6.8). Bad-case rows carry the
``trace_id`` so a reader can jump straight to the full trace.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.evals.attribution import FAILURE_TYPES
from app.evals.gate import GateOutcome
from app.evals.judge import CalibrationResult
from app.evals.runner import RunResult

TOP_BAD_CASES = 10
TRACE_URL = "/traces/{trace_id}"


def render_report(
    run: RunResult,
    *,
    baseline: Mapping[str, float] | None = None,
    gates: GateOutcome | None = None,
    calibration: CalibrationResult | None = None,
    title: str = "Evaluation report",
) -> str:
    lines: list[str] = [f"# {title}", ""]
    lines.append(
        f"- Dataset: **{run.dataset_name}**  ·  samples: **{run.sample_size}**  ·  "
        f"run: `{run.run_id}`"
    )
    if run.judge_version:
        lines.append(f"- Judge: `{run.judge_version}`")
    lines.append("")

    lines.append("## Metric table")
    lines.append("")
    lines.append("| Metric | Value | Baseline | Δ |")
    lines.append("| --- | ---: | ---: | ---: |")
    for name, value in run.metrics.items():
        base = None if baseline is None else baseline.get(name)
        if base is None:
            lines.append(f"| {name} | {value:.4f} | – | – |")
        else:
            lines.append(
                f"| {name} | {value:.4f} | {float(base):.4f} | {value - float(base):+.4f} |"
            )
    lines.append("")

    if gates is not None:
        lines.append("## Gate results")
        lines.append("")
        status = "PASS" if gates.passed else "BLOCKED"
        lines.append(f"**Overall: {status}**")
        lines.append("")
        lines.append("| Gate | Metric | Value | Reference | Δ | Result |")
        lines.append("| --- | --- | ---: | ---: | ---: | --- |")
        for result in gates.results:
            verdict = "pass" if result.passed else "**BLOCK**"
            lines.append(
                f"| {result.gate} | {result.metric} | {result.value:.4f} | "
                f"{result.reference:.4f} | {result.delta:+.4f} | {verdict} |"
            )
        lines.append("")
        for failure in gates.failures:
            lines.append(f"- [{failure.gate}] {failure.message}")
        lines.append("")

    if calibration is not None:
        lines.append("## Judge calibration")
        lines.append("")
        verdict = "OK (≥ 0.6)" if calibration.passed else "NEEDS RUBRIC REWRITE (< 0.6)"
        lines.append(
            f"- Cohen's kappa: **{calibration.kappa:.3f}** over n={calibration.n} "
            f"(agreement {calibration.agreement:.3f}) → {verdict}"
        )
        lines.append("")

    _render_bad_cases(run, lines)
    return "\n".join(lines).rstrip() + "\n"


def _render_bad_cases(run: RunResult, lines: list[str]) -> None:
    bad = run.bad_cases
    attribution = Counter(case.failure_type or "unknown" for case in bad)
    lines.append("## Bad-case attribution")
    lines.append("")
    if not bad:
        lines.append("No failed cases — nothing to attribute.")
        lines.append("")
        return
    for failure_type in FAILURE_TYPES:
        if attribution.get(failure_type):
            lines.append(f"- {failure_type}: {attribution[failure_type]}")
    for extra, count in attribution.items():
        if extra not in FAILURE_TYPES:
            lines.append(f"- {extra}: {count}")
    lines.append("")
    lines.append(f"## Top {TOP_BAD_CASES} bad cases")
    lines.append("")
    lines.append("| # | Attribution | Question | Trace |")
    lines.append("| ---: | --- | --- | --- |")
    for index, case in enumerate(bad[:TOP_BAD_CASES], start=1):
        question = case.question.replace("|", "\\|")
        if len(question) > 80:
            question = question[:77] + "..."
        trace = f"[{case.trace_id or 'n/a'}]({TRACE_URL.format(trace_id=case.trace_id)})"
        lines.append(f"| {index} | {case.failure_type} | {question} | {trace} |")
    lines.append("")


def write_report(path: str | Path, content: str) -> Path:
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content, encoding="utf-8")
    return file_path


def report_payload(run: RunResult, gates: GateOutcome | None = None) -> dict[str, Any]:
    """Machine-readable summary embedded in ``eval_runs.metrics_json``."""
    payload: dict[str, Any] = {
        "metrics": {k: round(v, 6) for k, v in run.metrics.items()},
        "sample_size": run.sample_size,
        "bad_cases": len(run.bad_cases),
        "attribution": dict(Counter(c.failure_type or "unknown" for c in run.bad_cases)),
    }
    if gates is not None:
        payload["gates"] = gates.to_dict()
    return payload
