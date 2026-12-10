"""End-to-end metrics: success rate, average turns, latency percentiles, average cost.

These operate on plain lists so they can be computed per case (for bootstrap) or over the
whole run (for the report).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from decimal import Decimal


def mean(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    return sum(values) / len(values)


def percentile(values: Sequence[float], pct: float) -> float:
    """Linear-interpolation percentile (matches numpy's default ``linear`` method)."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[int(rank)]
    weight = rank - low
    return ordered[low] * (1 - weight) + ordered[high] * weight


def mean_decimal(values: Sequence[Decimal]) -> float:
    if not values:
        return 0.0
    return float(sum(values, Decimal("0")) / Decimal(len(values)))
