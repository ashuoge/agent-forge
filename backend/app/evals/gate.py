"""Three-tier release gates with bootstrap significance.

A behaviour release must clear three independent gates (spec M6):

* **Gate A · regression** — a core metric may not drop below the previous baseline by more
  than the allowed margin. A drop only counts as a *real* regression when the bootstrap 95%
  confidence interval of the new metric still sits below the baseline (its upper bound is
  under the baseline value). With fewer than ``min_sample_size`` cases the test is not
  statistically meaningful, so Gate A is skipped and only Gate B is applied.
* **Gate B · absolute** — a core metric may not fall below a fixed floor.
* **Gate C · cost/latency** — average cost and p95 latency must stay within budget.

Every result carries the metric, the observed value, the reference it was compared against,
the delta and a human-readable message so a failing gate can be rendered as a diff
(spec §11.9: "门禁失败必须输出人可读 diff").
"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.evals.metrics import mean

DEFAULT_BOOTSTRAP_SAMPLES = 1000
DEFAULT_ALPHA = 0.05
DEFAULT_MIN_SAMPLE_SIZE = 30

# Lower-is-better metrics: for these, "regression" means *higher* than baseline.
LOWER_IS_BETTER = {"avg_cost", "avg_latency_ms", "p95_latency_ms", "p95_usd", "avg_turns"}


@dataclass
class GateResult:
    gate: str  # A | B | C
    metric: str
    value: float
    reference: float
    delta: float
    passed: bool
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate": self.gate,
            "metric": self.metric,
            "value": round(self.value, 6),
            "reference": round(self.reference, 6),
            "delta": round(self.delta, 6),
            "passed": self.passed,
            "message": self.message,
        }


@dataclass
class GateOutcome:
    results: list[GateResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(result.passed for result in self.results)

    @property
    def failures(self) -> list[GateResult]:
        return [result for result in self.results if not result.passed]

    def to_dict(self) -> dict[str, Any]:
        return {"passed": self.passed, "results": [r.to_dict() for r in self.results]}


def bootstrap_ci(
    values: Sequence[float],
    *,
    statistic: Callable[[Sequence[float]], float] = mean,
    samples: int = DEFAULT_BOOTSTRAP_SAMPLES,
    alpha: float = DEFAULT_ALPHA,
    rng: random.Random | None = None,
) -> tuple[float, float]:
    """Percentile bootstrap confidence interval for ``statistic`` over ``values``."""
    if not values:
        return 0.0, 0.0
    if len(values) == 1:
        return values[0], values[0]
    rng = rng or random.Random(0)
    n = len(values)
    estimates = sorted(
        statistic([values[rng.randrange(n)] for _ in range(n)]) for _ in range(max(1, samples))
    )
    low_index = int((alpha / 2) * len(estimates))
    high_index = min(len(estimates) - 1, int((1 - alpha / 2) * len(estimates)) - 1)
    return estimates[low_index], estimates[max(low_index, high_index)]


def case_metric(case: Mapping[str, Any], metric: str) -> float | None:
    """Extract one per-case metric value from a serialised :class:`CaseScore`."""
    retrieval = case.get("retrieval") or {}
    generation = case.get("generation") or {}
    e2e = case.get("e2e") or {}
    if metric in retrieval:
        return float(retrieval[metric])
    if metric in generation:
        return float(generation[metric])
    if metric in e2e:
        return float(e2e[metric])
    return None


def _ci(
    per_case: Sequence[Mapping[str, Any]],
    metric: str,
    *,
    samples: int,
    alpha: float,
    rng: random.Random,
) -> tuple[float, float] | None:
    values = [v for v in (case_metric(case, metric) for case in per_case) if v is not None]
    if not values:
        return None
    return bootstrap_ci(values, samples=samples, alpha=alpha, rng=rng)


def evaluate_gates(
    *,
    metrics: Mapping[str, float],
    per_case: Sequence[Mapping[str, Any]],
    gates: Mapping[str, Mapping[str, float]] | None = None,
    baseline: Mapping[str, float] | None = None,
    bootstrap: Mapping[str, Any] | None = None,
) -> GateOutcome:
    """Evaluate Gates A/B/C and return every comparison that was performed."""
    gates = gates or {}
    baseline = baseline or {}
    bootstrap = bootstrap or {}
    samples = int(bootstrap.get("samples", DEFAULT_BOOTSTRAP_SAMPLES))
    alpha = float(bootstrap.get("alpha", DEFAULT_ALPHA))
    min_sample_size = int(bootstrap.get("min_sample_size", DEFAULT_MIN_SAMPLE_SIZE))
    n = len(per_case)
    rng = random.Random(int(bootstrap.get("seed", 0)))

    results: list[GateResult] = []

    # Gate A — regression versus baseline.
    for metric, allowed_drop in (gates.get("regression") or {}).items():
        if metric not in baseline:
            continue
        base = float(baseline[metric])
        value = float(metrics.get(metric, 0.0))
        delta = value - base
        if n < min_sample_size:
            results.append(
                GateResult(
                    gate="A",
                    metric=metric,
                    value=value,
                    reference=base,
                    delta=delta,
                    passed=True,
                    message=(
                        f"skipped: n={n} < {min_sample_size}; statistical test not meaningful "
                        f"(absolute gate still applies)"
                    ),
                )
            )
            continue
        lower_is_better = metric in LOWER_IS_BETTER
        within_margin = delta >= allowed_drop if not lower_is_better else delta <= -allowed_drop
        if within_margin:
            results.append(
                GateResult(
                    gate="A",
                    metric=metric,
                    value=value,
                    reference=base,
                    delta=delta,
                    passed=True,
                    message=f"within allowed margin (delta={delta:+.4f}, allowed={allowed_drop:+.4f})",
                )
            )
            continue
        interval = _ci(per_case, metric, samples=samples, alpha=alpha, rng=rng)
        confirmed = _regression_confirmed(interval, base, lower_is_better)
        results.append(
            GateResult(
                gate="A",
                metric=metric,
                value=value,
                reference=base,
                delta=delta,
                passed=not confirmed,
                message=_regression_message(metric, value, base, delta, interval, confirmed),
            )
        )

    # Gate B — absolute floors.
    for metric, floor in (gates.get("absolute") or {}).items():
        value = float(metrics.get(metric, 0.0))
        passed = value >= float(floor)
        results.append(
            GateResult(
                gate="B",
                metric=metric,
                value=value,
                reference=float(floor),
                delta=value - float(floor),
                passed=passed,
                message=(
                    f"{metric}={value:.4f} >= floor {float(floor):.4f}"
                    if passed
                    else f"BLOCK: {metric}={value:.4f} < floor {float(floor):.4f} "
                    f"(short by {float(floor) - value:.4f})"
                ),
            )
        )

    # Gate C — cost and latency budgets.
    for metric, ceiling in (gates.get("cost") or {}).items():
        value = float(metrics.get(metric, 0.0))
        passed = value <= float(ceiling)
        results.append(
            GateResult(
                gate="C",
                metric=metric,
                value=value,
                reference=float(ceiling),
                delta=value - float(ceiling),
                passed=passed,
                message=(
                    f"{metric}={value:.4f} <= budget {float(ceiling):.4f}"
                    if passed
                    else f"BLOCK: {metric}={value:.4f} > budget {float(ceiling):.4f} "
                    f"(over by {value - float(ceiling):.4f})"
                ),
            )
        )

    return GateOutcome(results=results)


def _regression_confirmed(
    interval: tuple[float, float] | None, baseline: float, lower_is_better: bool
) -> bool:
    if interval is None:
        return False
    low, high = interval
    if lower_is_better:
        # Regression = value got worse (higher). Confirmed when the CI lower bound is above base.
        return low > baseline
    return high < baseline


def _regression_message(
    metric: str,
    value: float,
    baseline: float,
    delta: float,
    interval: tuple[float, float] | None,
    confirmed: bool,
) -> str:
    ci = f"95% CI=[{interval[0]:.4f}, {interval[1]:.4f}]" if interval else "95% CI=n/a"
    if confirmed:
        return (
            f"BLOCK: {metric} regressed beyond margin (value={value:.4f}, baseline={baseline:.4f}, "
            f"delta={delta:+.4f}; {ci} entirely below baseline)"
        )
    return (
        f"drop not statistically significant (value={value:.4f}, baseline={baseline:.4f}, "
        f"delta={delta:+.4f}; {ci} overlaps baseline)"
    )
