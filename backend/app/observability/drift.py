"""Statistical drift detection (M7 / spec §12.6).

Compares a *current* sample distribution against a *baseline* for the signals the platform
cares about: query length, retrieval scores, output quality and cost-per-request. Severity
is derived from two configurable thresholds (spec rule 7 — no hard-coded pass/fail):

* ``drift_z_threshold``  — how many baseline standard deviations the mean may move.
* ``drift_rel_threshold`` — minimum relative mean shift before a move counts (avoids
  flagging noise on tiny absolute values).

The detector is pure: callers feed it sample lists, which lets ``scripts/drift_report.py``
source them from the ledger/eval store and lets tests assert behaviour without a database.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from statistics import mean, pstdev
from typing import Any

_EPS = 1e-9


@dataclass
class Distribution:
    n: int
    mean: float
    std: float
    p50: float
    p95: float
    min: float
    max: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DriftSignal:
    name: str
    severity: str  # ok | warn | critical
    message: str
    z_score: float
    rel_shift: float
    baseline: Distribution
    current: Distribution
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "severity": self.severity,
            "message": self.message,
            "z_score": round(self.z_score, 3),
            "rel_shift": round(self.rel_shift, 4),
            "baseline": self.baseline.to_dict(),
            "current": self.current.to_dict(),
            "meta": self.meta,
        }


def summarize(samples: list[float]) -> Distribution:
    if not samples:
        return Distribution(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    vals = sorted(float(s) for s in samples)
    n = len(vals)
    return Distribution(
        n=n,
        mean=mean(vals),
        std=pstdev(vals) if n > 1 else 0.0,
        p50=_percentile(vals, 50),
        p95=_percentile(vals, 95),
        min=vals[0],
        max=vals[-1],
    )


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(math.floor(k))
    hi = int(math.ceil(k))
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def compare(
    name: str,
    baseline: list[float],
    current: list[float],
    *,
    z_threshold: float = 2.0,
    min_samples: int = 20,
    rel_threshold: float = 0.2,
) -> DriftSignal:
    b = summarize(baseline)
    c = summarize(current)
    if b.n < min_samples or c.n < min_samples:
        return DriftSignal(
            name=name,
            severity="ok",
            message=f"insufficient samples (baseline={b.n}, current={c.n} < {min_samples})",
            z_score=0.0,
            rel_shift=0.0,
            baseline=b,
            current=c,
            meta={"min_samples": min_samples},
        )
    z_score = abs(c.mean - b.mean) / (b.std + _EPS)
    rel_shift = abs(c.mean - b.mean) / (abs(b.mean) + _EPS)
    direction = "longer" if c.mean > b.mean else "shorter"
    if z_score >= z_threshold and rel_shift >= rel_threshold:
        severity = "critical"
        message = (
            f"{name} mean {direction} significantly "
            f"(baseline={b.mean:.2f}, current={c.mean:.2f}, "
            f"z={z_score:.2f}, rel_shift={rel_shift:.1%})"
        )
    elif z_score >= z_threshold * 0.75 or rel_shift >= rel_threshold:
        severity = "warn"
        message = (
            f"{name} mean shifted {direction} "
            f"(baseline={b.mean:.2f}, current={c.mean:.2f}, z={z_score:.2f})"
        )
    else:
        severity = "ok"
        message = f"{name} within expected range (z={z_score:.2f})"
    return DriftSignal(
        name=name,
        severity=severity,
        message=message,
        z_score=z_score,
        rel_shift=rel_shift,
        baseline=b,
        current=c,
    )


#: Standard signals the daily drift report evaluates.
DEFAULT_SIGNALS = ("query_length", "retrieval_score", "output_quality", "cost_per_request")


def detect_all(
    samples: dict[str, tuple[list[float], list[float]]],
    *,
    z_threshold: float = 2.0,
    min_samples: int = 20,
    rel_threshold: float = 0.2,
    signals: tuple[str, ...] = DEFAULT_SIGNALS,
) -> list[DriftSignal]:
    """Run :func:`compare` for every signal present in ``samples``.

    ``samples`` maps signal name -> ``(baseline, current)``. Missing signals are skipped.
    """
    out: list[DriftSignal] = []
    for name in signals:
        pair = samples.get(name)
        if pair is None:
            continue
        baseline, current = pair
        out.append(
            compare(
                name,
                baseline,
                current,
                z_threshold=z_threshold,
                min_samples=min_samples,
                rel_threshold=rel_threshold,
            )
        )
    return out


def has_critical(signals: list[DriftSignal]) -> bool:
    return any(s.severity == "critical" for s in signals)


def format_report(signals: list[DriftSignal]) -> str:
    lines = ["Drift report", "=" * 40]
    for sig in signals:
        mark = {"critical": "!!", "warn": "! ", "ok": "  "}.get(sig.severity, "  ")
        lines.append(f"{mark} [{sig.severity:8}] {sig.message}")
        lines.append(
            f"     baseline n={sig.baseline.n} mean={sig.baseline.mean:.3f} "
            f"p95={sig.baseline.p95:.3f} | current n={sig.current.n} "
            f"mean={sig.current.mean:.3f} p95={sig.current.p95:.3f}"
        )
    critical = [s for s in signals if s.severity == "critical"]
    lines.append("-" * 40)
    lines.append(
        f"{len(critical)} critical, "
        f"{sum(1 for s in signals if s.severity == 'warn')} warn, "
        f"{sum(1 for s in signals if s.severity == 'ok')} ok"
    )
    return "\n".join(lines)


def to_float(value: Any) -> float:
    try:
        return float(Decimal(str(value)))
    except Exception:
        return 0.0
