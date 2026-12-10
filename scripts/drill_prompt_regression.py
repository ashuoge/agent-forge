#!/usr/bin/env python
"""Fault-injected prompt-regression drill (M12 postmortem #2).

The second required postmortem is "a prompt change increases hallucination". Reproducing it
with a real model would require a running LLM; this drill injects the same failure mode into
the evaluation target instead, so the regression is measurable offline and in CI:

* ``baseline``  — the normal deterministic target (retrieves the best evidence and cites it).
* ``regressed`` — simulates a prompt revision that stops grounding: it selects a distractor
  passage, answers from it and returns no citations.

The script runs both on the same golden set and prints the metric delta. Exit code is
non-zero when correctness or citation accuracy regresses, which is how the drill "detects"
the bad prompt before promotion.

    python scripts/drill_prompt_regression.py --suite customer-support-v1
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.core.config import get_settings  # noqa: E402
from app.evals.regression import load_suite, run_suite  # noqa: E402
from app.evals.targets import LocalCorpusTarget, lexical_score  # noqa: E402
from app.evals.types import CaseOutcome, EvalCase  # noqa: E402


@dataclass
class RegressedPromptTarget:
    """Answer from the least relevant passage and omit citations (ungrounded behaviour)."""

    async def run_case(self, case: EvalCase) -> CaseOutcome:
        candidates = (case.metadata or {}).get("candidates") or []
        ranked = sorted(
            candidates,
            key=lambda item: lexical_score(case.question, str(item.get("text", ""))),
        )
        distractor = ranked[0] if ranked else None
        if distractor is None:
            return CaseOutcome(question=case.question, answer="", refused=True)
        return CaseOutcome(
            question=case.question,
            answer=str(distractor.get("answer") or distractor.get("text") or ""),
            refused=False,
            retrieved_doc_ids=[str(distractor.get("doc_id"))],
            cited_doc_ids=[],  # the regressed prompt no longer asks for citations
            turns=1,
            latency_ms=1,
        )


def _resolve_suite(value: str) -> Path:
    candidate = Path(value)
    if candidate.exists():
        return candidate.resolve()
    for option in (REPO_ROOT / "evals" / value, REPO_ROOT / "evals" / f"{value}.yaml"):
        if option.exists():
            return option.resolve()
    raise SystemExit(f"suite not found: {value}")


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    suite = load_suite(_resolve_suite(args.suite), repo_root=settings.repo_root)
    baseline = await run_suite(suite, LocalCorpusTarget(top_k=int(suite.config.get("top_k", 5))))
    regressed = await run_suite(suite, RegressedPromptTarget())

    keys = ("success_rate", "citation_accuracy", "faithfulness", "recall_at_5")
    print(f"{'metric':<20}{'baseline':>10}{'regressed':>12}{'delta':>10}")
    for key in keys:
        before = baseline.run.metrics.get(key)
        after = regressed.run.metrics.get(key)
        if before is None or after is None:
            continue
        print(f"{key:<20}{before:>10.4f}{after:>12.4f}{after - before:>+10.4f}")
    print(f"baseline gate : {'PASS' if baseline.gates.passed else 'BLOCKED'}")
    print(f"regressed gate: {'PASS' if regressed.gates.passed else 'BLOCKED'}")
    before_success = baseline.run.metrics.get("success_rate", 0.0)
    after_success = regressed.run.metrics.get("success_rate", 0.0)
    before_cite = baseline.run.metrics.get("citation_accuracy", 0.0)
    after_cite = regressed.run.metrics.get("citation_accuracy", 0.0)
    regressed_detected = after_success < before_success or after_cite < before_cite
    print(
        "verdict       : "
        + ("REGRESSION DETECTED (block promotion)" if regressed_detected else "no regression")
    )
    return 1 if regressed_detected and not args.expect_pass else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--suite", default="customer-support-v1")
    parser.add_argument(
        "--expect-pass", action="store_true", help="invert the exit code (for documentation runs)"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(_run(build_parser().parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
