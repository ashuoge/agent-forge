#!/usr/bin/env python
"""Generate ``docs/model-matrix.md``: quality / latency / cost per model alias (spec §9).

For every alias in the model registry it runs the same golden-set questions through the
model gateway and reports:

* expected-answer hit rate (case-insensitive substring match — a lexical proxy, not an LLM
  judge),
* p50/p95 latency,
* average tokens and cost per request (from the gateway's metering).

Requires reachable providers. With the default local stack start Ollama and pull the models
from ``scripts/seed_dev.py`` first; otherwise every row is recorded as ``unavailable``
instead of inventing numbers.

    python scripts/model_matrix.py --suite customer-support-v1 --max-cases 20
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.core.config import get_settings  # noqa: E402
from app.core.context import tenant_id_var  # noqa: E402
from app.core.database import dispose_engine, get_session_factory  # noqa: E402
from app.evals.datasets import load_cases  # noqa: E402
from app.evals.regression import load_suite  # noqa: E402
from app.gateway.providers.base import ChatMessage  # noqa: E402
from app.gateway.service import ModelGateway  # noqa: E402
from app.models import Tenant  # noqa: E402
from app.models.base import SKIP_TENANT_FILTER  # noqa: E402
from sqlalchemy import select  # noqa: E402

DEFAULT_ALIASES = ("cheap", "balanced", "powerful")


@dataclass
class AliasResult:
    alias: str
    model: str = "-"
    measured: int = 0
    hits: int = 0
    latencies_ms: list[float] = field(default_factory=list)
    costs: list[float] = field(default_factory=list)
    tokens: list[int] = field(default_factory=list)
    error: str | None = None

    @property
    def accuracy(self) -> float:
        return self.hits / self.measured if self.measured else 0.0

    def row(self) -> str:
        if self.error:
            return (
                f"| `{self.alias}` | {self.model} | unavailable | - | - | - | {self.error[:120]} |"
            )
        p50 = statistics.median(self.latencies_ms) if self.latencies_ms else 0
        p95 = (
            sorted(self.latencies_ms)[max(0, int(0.95 * len(self.latencies_ms)) - 1)]
            if self.latencies_ms
            else 0
        )
        avg_cost = sum(self.costs) / len(self.costs) if self.costs else 0
        avg_tokens = sum(self.tokens) / len(self.tokens) if self.tokens else 0
        return (
            f"| `{self.alias}` | {self.model} | {self.accuracy:.1%} | {p50:.0f} / {p95:.0f} ms "
            f"| {avg_tokens:.0f} | ${avg_cost:.6f} | {self.measured} cases |"
        )


def _resolve_suite(value: str) -> Path:
    candidate = Path(value)
    if candidate.exists():
        return candidate.resolve()
    for option in (REPO_ROOT / "evals" / value, REPO_ROOT / "evals" / f"{value}.yaml"):
        if option.exists():
            return option.resolve()
    raise SystemExit(f"suite not found: {value}")


async def _measure(
    session, suite_path: Path, aliases: list[str], max_cases: int
) -> list[AliasResult]:
    settings = get_settings()
    suite = load_suite(suite_path, repo_root=settings.repo_root)
    cases = load_cases(suite.resolve(suite.dataset_ref))[:max_cases]
    tenant = (
        await session.execute(
            select(Tenant)
            .where(Tenant.name == "default")
            .execution_options(**{SKIP_TENANT_FILTER: True})
        )
    ).scalar_one_or_none()
    if tenant is None:
        raise SystemExit("default tenant not found; run scripts/seed_dev.py first")
    tenant_id_var.set(str(tenant.id))

    gateway = ModelGateway(session, settings=settings)
    results: list[AliasResult] = []
    for alias in aliases:
        result = AliasResult(alias=alias)
        try:
            for case in cases:
                outcome = await gateway.complete(
                    [ChatMessage(role="user", content=case.question)],
                    alias=alias,
                    temperature=0.0,
                    max_tokens=128,
                    use_cache=False,
                    tenant_id=tenant.id,
                )
                result.model = outcome.model
                result.measured += 1
                result.latencies_ms.append(float(outcome.latency_ms))
                result.costs.append(float(outcome.cost))
                result.tokens.append(outcome.usage.total_tokens)
                expected = (case.expected or "").strip().lower()
                if expected and expected in outcome.text.lower():
                    result.hits += 1
        except Exception as exc:  # noqa: BLE001 - a missing provider must not abort the matrix
            result.error = f"{type(exc).__name__}: {exc}"
        results.append(result)
    return results


def _render(results: list[AliasResult], suite: str, cases: int) -> str:
    generated = datetime.now(UTC).isoformat()
    lines = [
        "# Model matrix",
        "",
        f"Generated: {generated}",
        "",
        f"Suite: `{suite}` · up to {cases} golden cases per alias · temperature 0 · cache disabled.",
        "",
        "| Alias | Model | Expected-answer hit rate | p50 / p95 latency | Avg tokens | Avg cost/request | Notes |",
        "|---|---|---|---|---|---|---|",
    ]
    lines.extend(result.row() for result in results)
    lines += [
        "",
        "## Method",
        "",
        "- One completion per golden question through `ModelGateway.complete` (alias routing,",
        "  quota, metering and fallback included).",
        "- Hit rate is a **lexical proxy**: the dataset's `expected` string must appear in the",
        "  answer (case-insensitive). It is not an LLM-as-judge score; run",
        "  `scripts/eval_regression.py` for the judge-calibrated metrics.",
        "- Cost comes from the model registry unit price and the gateway's usage metering.",
        "- Rows marked `unavailable` mean the provider was not reachable; no numbers are",
        "  fabricated. Start Ollama (`ollama serve`) or set an OpenAI-compatible endpoint and",
        "  re-run this command.",
        "",
        "Reproduce:",
        "",
        "```bash",
        "python scripts/seed_dev.py",
        "python scripts/model_matrix.py --suite customer-support-v1 --max-cases 20",
        "```",
        "",
    ]
    return "\n".join(lines)


async def _run(args: argparse.Namespace) -> int:
    suite_path = _resolve_suite(args.suite)
    aliases = [item.strip() for item in args.aliases.split(",") if item.strip()]
    factory = get_session_factory()
    async with factory() as session:
        results = await _measure(session, suite_path, aliases, args.max_cases)
    await dispose_engine()

    output = Path(args.output)
    if not output.is_absolute():
        output = REPO_ROOT / output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(_render(results, args.suite, args.max_cases), encoding="utf-8")
    measured = sum(1 for result in results if result.measured)
    print(f"matrix       : {output}")
    print(f"aliases      : {len(results)} ({measured} measured)")
    for result in results:
        state = result.error or f"{result.accuracy:.1%} hit, {result.measured} cases"
        print(f"  {result.alias:<10} {state}")
    if measured == 0 and args.require_models:
        print("no provider was reachable; exiting non-zero because --require-models is set")
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--suite", default="customer-support-v1")
    parser.add_argument("--aliases", default=",".join(DEFAULT_ALIASES))
    parser.add_argument("--max-cases", type=int, default=20)
    parser.add_argument("--output", default="docs/model-matrix.md")
    parser.add_argument("--require-models", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.max_cases < 1:
        raise SystemExit("--max-cases must be positive")
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
