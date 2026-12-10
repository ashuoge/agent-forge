"""Ranked root-cause hypotheses with read-only evidence (M12 item 2).

The generator is deliberately deterministic: every hypothesis cites the signal value
that produced it and a read-only verification step (query a metric, a trace or a diff).
It never proposes a mutation — mutations go through the OPA-gated action path.

At most ``sre__max_hypotheses`` hypotheses are returned (spec: <= 3).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.config import Settings, get_settings


@dataclass
class Hypothesis:
    rank: int
    title: str
    confidence: float
    status: str  # supported | inconclusive | falsified
    evidence: list[str]
    verification: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rank": self.rank,
            "title": self.title,
            "confidence": round(self.confidence, 2),
            "status": self.status,
            "evidence": self.evidence,
            "verification": self.verification,
        }


def generate_hypotheses(
    context: dict[str, Any],
    *,
    settings: Settings | None = None,
) -> list[Hypothesis]:
    """Derive up to ``max_hypotheses`` hypotheses from collected signals."""
    settings = settings or get_settings()
    signals = context.get("golden_signals") or {}
    error_rate = float(signals.get("error_rate") or 0)
    tool_failure_rate = float(signals.get("tool_failure_rate") or 0)
    p95 = int(signals.get("p95_latency_ms") or 0)
    llm_p95 = int(signals.get("llm_p95_latency_ms") or 0)
    cost = float(signals.get("llm_cost_usd") or 0)
    failing_tools = context.get("top_failing_tools") or []
    changes = context.get("recent_changes") or []
    error_spans = context.get("error_spans") or []
    slow_spans = context.get("slow_spans") or []

    errors_threshold = settings.observability__alert_error_rate
    latency_threshold = settings.observability__alert_p95_ms
    tool_threshold = settings.observability__alert_tool_failure_rate

    candidates: list[Hypothesis] = []

    if tool_failure_rate >= tool_threshold or failing_tools:
        names = ", ".join(f"{item['tool']} ({item['failures']} failures)" for item in failing_tools)
        candidates.append(
            Hypothesis(
                rank=0,
                title="Cascading tool timeouts or upstream tool degradation",
                confidence=min(0.95, 0.55 + tool_failure_rate),
                status="supported" if tool_failure_rate >= tool_threshold else "inconclusive",
                evidence=[
                    f"tool_failure_rate={tool_failure_rate:.2%} (threshold {tool_threshold:.2%})",
                    f"top failing tools: {names or 'none recorded'}",
                ],
                verification=(
                    "Read-only: inspect failing tool spans and circuit-breaker state; "
                    "compare tool latency with the previous window."
                ),
            )
        )

    behavior_changes = [
        c for c in changes if str(c.get("action", "")).startswith(("behavior.", "tool."))
    ]
    if behavior_changes:
        last = behavior_changes[0]
        candidates.append(
            Hypothesis(
                rank=0,
                title="Recent behaviour or tool-policy change regressed the agent",
                confidence=0.6
                if error_rate >= errors_threshold or p95 >= latency_threshold
                else 0.4,
                status=(
                    "supported"
                    if error_rate >= errors_threshold or p95 >= latency_threshold
                    else "inconclusive"
                ),
                evidence=[
                    f"recent change: {last.get('action')} on {last.get('object_type')} "
                    f"({last.get('object_id')}) at {last.get('at')}",
                    f"error_rate={error_rate:.2%} (threshold {errors_threshold:.2%}), "
                    f"p95={p95}ms (threshold {latency_threshold}ms)",
                ],
                verification=(
                    "Read-only: diff the last artifact hash and re-run the golden eval suite "
                    "against the previous version."
                ),
            )
        )

    if llm_p95 >= latency_threshold * 0.8 or cost > 0:
        candidates.append(
            Hypothesis(
                rank=0,
                title="Model provider latency or routing regression",
                confidence=min(0.9, 0.35 + (llm_p95 / max(1, latency_threshold)) * 0.3),
                status="supported" if llm_p95 >= latency_threshold else "inconclusive",
                evidence=[
                    f"llm_p95_latency_ms={llm_p95} (threshold {latency_threshold})",
                    f"llm_cost_usd={cost:.4f} over the window",
                ],
                verification=(
                    "Read-only: compare per-model latency and fallback counts in llm_calls; "
                    "check alias routing and context-trim events."
                ),
            )
        )

    if error_rate >= errors_threshold and not failing_tools:
        sample = error_spans[0] if error_spans else None
        candidates.append(
            Hypothesis(
                rank=0,
                title="Upstream dependency or traffic saturation",
                confidence=0.5,
                status="supported",
                evidence=[
                    f"error_rate={error_rate:.2%} (threshold {errors_threshold:.2%})",
                    f"sample error span: {sample.get('name') if sample else 'none recorded'}",
                ],
                verification=(
                    "Read-only: read error spans and HTTP dependency latency; check request "
                    "rate versus replica capacity."
                ),
            )
        )

    if not candidates:
        slow = slow_spans[0] if slow_spans else None
        candidates.append(
            Hypothesis(
                rank=0,
                title="Capacity or saturation drift",
                confidence=0.3,
                status="inconclusive",
                evidence=[
                    f"error_rate={error_rate:.2%}, p95={p95}ms, tool_failure_rate="
                    f"{tool_failure_rate:.2%}",
                    f"slowest span: {slow.get('name') if slow else 'none recorded'}",
                ],
                verification=(
                    "Read-only: inspect the slowest spans and compare throughput with the "
                    "nominal replica count."
                ),
            )
        )

    candidates.sort(key=lambda item: item.confidence, reverse=True)
    limit = max(1, settings.sre__max_hypotheses)
    ranked: list[Hypothesis] = []
    for index, hypothesis in enumerate(candidates[:limit], start=1):
        hypothesis.rank = index
        ranked.append(hypothesis)
    return ranked
